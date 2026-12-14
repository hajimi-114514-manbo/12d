# -*- coding: utf-8 -*-
"""ModelPool —— 一个模型一个 Node 进程。

## 为什么必须这样（实测数据）

`4话` 这一段有两个立绘交替：
```
k=43  anon
k=167 tsugumi
k=44  anon
k=168 tsugumi
...
```

**单进程方案**下 `_ensure_model` 每帧都要切换 -> 每帧 reload 250ms：
```
renders=58  reloads=56   15.2 秒（30 帧）
```

**ModelPool 方案**下每个模型常驻：
```
renders=35  reloads=2     6.3 秒（30 帧）   -> 快 2.4x
anon:    renders=30  reloads=1
tsugumi: renders=28  reloads=2
```

内存代价：每进程约 180 MB（4 进程 30 分钟 soak 实测稳定，无泄漏）。

## 接口

与 L2DRenderer 一致，可直接替换 `shared_renderer()` 的返回值。
"""
import contextlib
import os
import threading
import time

from node_l2d_renderer import NodeL2DRenderer, DEFAULT_SIZE, _find_script


class ModelPool(object):
    """多模型渲染池：每个 ref 一个独立的 Node 进程。"""

    def __init__(self, size=None):
        self.size = tuple(size) if size else DEFAULT_SIZE
        self.pool = {}              # ref -> NodeL2DRenderer
        self._lock = threading.RLock()
        self._reloads = 0
        self._renders = 0
        self._last_err = ""
        self._last_ms = 0.0
        self._boot_wait = 0.0
        self._sig_by_mid = {}
        self._spawns = 0
        # v3.11.1：_dummy 已删除（它为了路径规范化白起了一个 Node 进程）。
        # 保留同名字段置 None，避免外部代码 getattr 时 AttributeError。
        self._dummy = None

        # ★ P1-4：资源上限与生命周期（2026-12-12）
        #
        # 为什么需要：原实现 `_get()` 对每个新 ref 都新建 Node 进程，
        # 没有任何上限。2 个模型时没问题，但长工程 / 多角色工程会累积
        # 大量进程、GL context、纹理（每进程约 180 MB）。
        #
        # 6 个上限的依据：
        #   每进程 ~180 MB × 6 = 1.1 GB，加上 Python 主进程与 TWE
        #   回退场景，控制在 2 GB 内。实测 6话 只用 2 个模型。
        #   可用 MUPPET_L2D_MAX_PROCS 覆盖。
        try:
            self.MAX_PROCS = max(1, int(
                os.environ.get("MUPPET_L2D_MAX_PROCS", "6") or 6))
        except (TypeError, ValueError):
            self.MAX_PROCS = 6
        # 空闲回收（秒）：0 = 不回收。默认 300 秒（5 分钟）。
        # 动画导出是连续访问，正常不会触发；分段导出之间的间隙会。
        try:
            self.IDLE_EVICT_S = max(0.0, float(
                os.environ.get("MUPPET_L2D_IDLE_EVICT_S", "300") or 300))
        except (TypeError, ValueError):
            self.IDLE_EVICT_S = 300.0

        self._last_use = {}         # ref -> monotonic 时刻
        self._evicted = 0           # 淘汰计数
        self._peak = 0              # 池峰值
        self._spawn_ms = []         # 每次启动耗时
        self._crash_restarts = 0    # 崩溃重启次数

    # ── register ────────────────────────────────
    def register(self, model_dir):
        """注册模型目录，返回 ref（model.json 绝对路径）。

        v3.11.1（GPT 发版评审 P0 修复）：**不再实例化 _dummy**。

        原来这里用 `NodeL2DRenderer(self.size)` 当路径处理器，而它的
        `__init__` 会立刻 `_spawn()` 一个 Node 子进程（约 180 MB）。
        实测（2026-12-12）：
            register() 之后   实际 1 个 renderer.js 进程，stats 报 0
        后果：进程数/内存统计少算、MAX_PROCS 上限不含它、资源预算低估。

        现在走纯函数 `normalize_model_path()`（import 自 node_l2d_renderer），
        零进程开销。统计因此与真实进程数一致。
        """
        try:
            from node_l2d_renderer import normalize_model_path
        except Exception:
            # 极端兜底：模块导入失败时退回本地实现（仍然不起进程）
            def normalize_model_path(d):
                if not d:
                    return None
                p = os.path.abspath(str(d))
                if os.path.isdir(p):
                    jp = os.path.join(p, "model.json")
                    if os.path.isfile(jp):
                        p = jp
                    else:
                        cands = [f for f in os.listdir(p)
                                 if f.endswith(".model.json")]
                        if not cands:
                            return None
                        p = os.path.join(p, sorted(cands)[0])
                return p if os.path.isfile(p) else None
        return normalize_model_path(model_dir)

    # ── 内部：拿 ref 对应的实例（带上限/淘汰/重启）──
    def _get(self, ref):
        """取（必要时创建）ref 对应的渲染进程。

        ★ P1-4：三个保护
          ① 空闲回收：超时未用的主动关掉
          ② 上限 + LRU：池满时淘汰最久未用的
          ③ 崩溃重启：进程死了要重建（并计数）
        """
        now = time.monotonic()
        with self._lock:
            self._evict_idle(now)

            rd = self.pool.get(ref)
            if rd is not None:
                if rd._proc.poll() is None:
                    self._last_use[ref] = now
                    return rd
                # 进程死了：崩溃重启
                self._crash_restarts += 1
                with contextlib.suppress(Exception):
                    rd.close()
                self.pool.pop(ref, None)
                self._last_use.pop(ref, None)

            # 上限：满了先淘汰 LRU
            if len(self.pool) >= self.MAX_PROCS and self.pool:
                victim = min(self._last_use.items(),
                             key=lambda kv: kv[1])[0]
                with contextlib.suppress(Exception):
                    self.pool[victim].close()
                self.pool.pop(victim, None)
                self._last_use.pop(victim, None)
                self._evicted += 1

            # 创建
            t0 = time.perf_counter()
            rd = NodeL2DRenderer(self.size)
            self._spawn_ms.append((time.perf_counter() - t0) * 1000.0)
            if len(self._spawn_ms) > 200:
                del self._spawn_ms[:-100]
            self._spawns += 1
            self.pool[ref] = rd
            self._last_use[ref] = now
            self._peak = max(self._peak, len(self.pool))
            return rd

    def _evict_idle(self, now):
        """关掉空闲超时的进程（调用方需持锁）。"""
        if self.IDLE_EVICT_S <= 0:
            return
        dead = []
        for ref, t in list(self._last_use.items()):
            if now - t > self.IDLE_EVICT_S:
                dead.append(ref)
        for ref in dead:
            with contextlib.suppress(Exception):
                self.pool[ref].close()
            self.pool.pop(ref, None)
            self._last_use.pop(ref, None)
            self._evicted += 1

    # ── ready ───────────────────────────────────
    def ready(self):
        """SDK 与脚本是否就位（v3.11.2：统一路径解析，不再硬编码）。"""
        try:
            from node_l2d_renderer import _find_sdk, _find_script
            lib = _find_sdk()
            if not lib or not os.path.isfile(lib):
                return False
            return bool(_find_script())
        except Exception:
            return False

    # ── render_animated ─────────────────────────
    def render_animated(self, state, model_id=None, k=0,
                        dt_ms=1000.0 / 30.0, max_steps=64, roi=None,
                        timeout=25.0):
        ref = (state or {}).get("ref") or ""
        if not ref:
            self._last_err = "no ref"
            return None, None
        rd = self._get(ref)
        img, nr = rd.render_animated(
            state, model_id=model_id, k=k, dt_ms=dt_ms,
            max_steps=max_steps, roi=roi, timeout=timeout)
        self._renders += 1
        self._last_ms = rd._last_ms
        self._last_err = rd._last_err
        return img, nr

    def probe_params(self, ref, params, timeout=20.0):
        """读模型参数当前值（转发给 ref 对应的渲染进程）。

        v3.11.2：诊断用。pump / NodeL2DRenderer 层已有 probe_params，
        但 ModelPool 原来没转发，导致「多模型导出时读不到参数」
        （实测：7话 复现闭眼问题时返回 -9）。
        """
        try:
            rd = self._get(str(ref or ""))
        except Exception as e:
            return {"ok": False, "err": "no renderer: %r" % (e,)}
        if rd is None:
            return {"ok": False, "err": "no renderer"}
        import contextlib as _cl
        with _cl.suppress(Exception):
            rd._send({"cmd": "probe_params", "params": list(params or [])})
            r = rd._recv_json(timeout=timeout)
            if isinstance(r, dict):
                return r
        return {"ok": False, "err": "probe_params 无响应"}

    # ── _frame_usable（★ 关键：必须有兜底）─────
    def _frame_usable(self, img):
        """与 L2DRenderer 同判据。

        ★ 踩过的坑：早先实现是「遍历 pool 找非 dummy 的实例，用它的
          _frame_usable」。但模型还没注册时 pool 里只有 dummy，
          for 循环不返回任何东西 -> 返回 None -> pump 判定
          usable=False -> served=0 / failed=90 -> 导出中途崩溃。

        正确做法：pool 为空时用 dummy 的判据（或本地兜底）。
        """
        try:
            for rd in self.pool.values():
                if rd is not None and rd._proc.poll() is None:
                    return rd._frame_usable(img)
            if self._dummy is not None:
                return self._dummy._frame_usable(img)
            # 最后兜底：自己算
            if img is None or not getattr(img, "size", 0):
                return False
            if img.ndim != 3 or img.shape[2] < 4:
                return False
            a = img[..., 3]
            px = int(a.shape[0]) * int(a.shape[1])
            if px <= 0:
                return False
            opaque = int((a > 8).sum())
            return (opaque / float(px)) >= NodeL2DRenderer.MIN_OPAQUE_RATIO
        except Exception as e:
            self._last_err = "_frame_usable: %r" % (e,)
            return bool(img is not None and getattr(img, "size", 0))

    # ── 其余接口 ─────────────────────────────────
    def set_manual(self, on):
        return True

    def hard_reset_for_segment(self, *a, **kw):
        for rd in list(self.pool.values()):
            with contextlib.suppress(Exception):
                rd.hard_reset_for_segment(*a, **kw)
        return True

    def model_box(self, mid, margin=24):
        for rd in reversed(list(self.pool.values())):
            b = rd.model_box(mid, margin)
            if b:
                return b
        if self._dummy is not None:
            return self._dummy.model_box(mid, margin)
        return None

    def render(self, state, timeout=25.0):
        """渲染一帧 -> (H,W,4) RGBA uint8；失败 None。

        ★ v3.11.1：**补上 L2DRenderer.render 的兼容接口**

        问题（2026-12-14 实测）：
          ModelPool 原本只有 `render_animated`（返回 `(img, nr)` 元组），
          没有 `render`。而三处调用方都写的是 `shared_renderer().render(...)`：
              l2d_prefetch.py:125
              model_editor.py:93
              video_workbench.py:3293（_grab_model_thumb）
          默认后端从 twe 改成 node 后，`shared_renderer()` 返回 ModelPool，
          于是这些调用全部 AttributeError，被各自的 `except Exception`
          静默吞掉 -> 缩略图/预渲染"静默失败"，返回 False 但不报错。

        实测症状：test_render_thumb 报「渲染返回 True」失败，
        而 _thumb.png 其实还在（是上一次 twe 后端留下的旧文件）。

        这里做适配而不是去改三处调用方，因为：
          · `render(state, timeout)` 是既有契约，三处都按它写
          · 改调用方要动 3 个文件、3 种语义（缩略图/预渲染/预览）
          · 适配层只加一次，且与 L2DRenderer.render 语义对齐

        语义对齐点：
          · 传 timeout 而非 max_steps（render_animated 的 timeout 是
            「等页面回包」的上限，语义一致）
          · k 固定 0、dt_ms 用默认（与 L2DRenderer.render 的
            「seek 到同一相位」一致：同一 state 永远同一画面）
          · 只返回 img，把 (img, nr) 的 nr 丢掉
        """
        try:
            img, _nr = self.render_animated(
                state, model_id=(state or {}).get("modelId"),
                k=0, timeout=timeout)
            return img
        except Exception:
            return None

    def grab_rgba(self, roi=None, timeout=8.0):
        for rd in reversed(list(self.pool.values())):
            r = rd.grab_rgba(roi=roi, timeout=timeout)
            if r is not None:
                return r
        return None

    def lip_readback(self):
        """汇总所有进程的口型回读（对齐 L2DRenderer.lip_readback）。"""
        out = {}
        for ref, rd in list(self.pool.items()):
            try:
                rb = rd.lip_readback()
                if rb:
                    out[str(ref or "")] = rb
            except Exception:
                pass
        return out

    def clear_lip_readback(self):
        for rd in list(self.pool.values()):
            with contextlib.suppress(Exception):
                rd._snap = {}

    def _cmd(self, env, timeout=8.0):
        self._last_err = "_cmd 不适用于 ModelPool"
        return None

    def stats(self):
        per = {}
        for ref, rd in self.pool.items():
            per[(ref or "")[-40:]] = {
                "renders": rd._renders,
                "reloads": rd._reloads,
                "err": (rd._last_err or "")[:60],
            }
        # ★ P1-4：资源与生命周期指标
        spawn_ms = self._spawn_ms or [0.0]
        rss = 0
        try:
            import psutil
            for rd in self.pool.values():
                with contextlib.suppress(Exception):
                    pr = psutil.Process(rd._proc.pid)
                    rss += pr.memory_info().rss
        except Exception:
            pass
        return {
            "backend": "node-pool",
            "processes": len(self.pool),
            "max_procs": self.MAX_PROCS,
            "peak_processes": self._peak,
            "evicted": self._evicted,
            "crash_restarts": self._crash_restarts,
            "idle_evict_s": self.IDLE_EVICT_S,
            "spawns": self._spawns,
            "spawn_ms_avg": round(sum(spawn_ms) / len(spawn_ms), 1),
            "spawn_ms_max": round(max(spawn_ms), 1),
            "child_rss_mb": round(rss / 1048576, 1),
            "renders": self._renders,
            "last_ms": round(self._last_ms, 1),
            "boot_wait": round(self._boot_wait, 2),
            "ready": self.ready(),
            "err": (self._last_err or "")[:200],
            "per_model": per,
        }

    def close(self):
        for rd in list(self.pool.values()):
            with contextlib.suppress(Exception):
                rd.close()
        self.pool.clear()
        if self._dummy is not None:
            with contextlib.suppress(Exception):
                self._dummy.close()
            self._dummy = None
        self._renders = 0


# ══════════════════════════════════════════════════════════
#  池级单例
# ══════════════════════════════════════════════════════════
_POOL = None
_POOL_LOCK = threading.Lock()


def shared_pool(size=None):
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            try:
                _POOL = ModelPool(size or DEFAULT_SIZE)
            except Exception as e:
                import sys
                sys.stderr.write("[model_pool] 初始化失败: %r\n" % (e,))
                _POOL = None
        return _POOL


def lip_readback():
    """模块级口型回读台账（与 L2DRenderer.lip_readback 同签名）。

    ★ 关键：读的是本模块自己的 _POOL，不是 node_l2d_renderer._RENDERER。
      因为调用方 patch 的是 LR.shared_renderer = model_pool.shared_pool，
      而 LR.lip_readback = model_pool.lip_readback —— 两者都来自本模块。
    """
    p = _POOL
    if p is None:
        return {}
    try:
        return p.lip_readback()
    except Exception:
        return {}


def clear_lip_readback():
    """清口型回读台账。"""
    p = _POOL
    if p is None:
        return
    with contextlib.suppress(Exception):
        p.clear_lip_readback()


def shutdown_pool():
    global _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            with contextlib.suppress(Exception):
                _POOL.close()
            _POOL = None
