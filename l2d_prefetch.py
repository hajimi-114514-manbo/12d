# -*- coding: utf-8 -*-
"""L2D 立绘预渲染缓存（v3.5.11，方案 B）。

**为什么需要它**：L2D 渲染必须在 GUI 主线程（QWebEngine + QEventLoop），
而导出在 QThread 里跑，两者互斥（实测报
`QObject::startTimer: current thread's event dispatcher has already been
destroyed`，导出线程内渲染必然死锁）。

**方案**：导出开始前，在主线程把全时间线用到的**唯一立绘状态**渲染一遍
（实测真实工程只有 8 个状态、耗时 0.2s、内存 6.5MB），导出线程逐帧只做
「按 clip 查缓存 + 贴图」，零渲染、零线程问题。

代价与取舍：
- 画面是「状态首帧的定格」——不含呼吸/眨眼逐帧变化（同一 clip 内画面
  恒定）。换来的是导出可重现 + 速度。若要逐帧动画，需改方案 A（主线程
  队列式渲染），那是更大的架构改动。
- 状态键 = (模型路径, motion, expression)：clip 内这些字段不变，所以
  同 clip 各帧可复用同一张图。
"""
import os
import sys
import threading

import numpy as np
import cubism_keys

_V_DIR = os.path.dirname(os.path.abspath(__file__))
if _V_DIR not in sys.path: sys.path.insert(0, _V_DIR)


class L2DPrefetch(object):
    """立绘状态 -> RGBA 图的预渲染缓存（线程安全只读）。"""

    def __init__(self):
        self._cache = {}            # key -> ndarray(H,W,4)
        self._lock = threading.RLock()
        self._renderer = None
        self._built = False
        self.stats = {"states": 0, "hit": 0, "miss": 0, "seconds": 0.0}

    # ---------------- 键 ----------------
    @staticmethod
    def state_key(model_path, motion, expression):
        """状态键。模型路径归一化（避免分隔符差异造成重复渲染）。

        motion/expression 统一成字符串：工程里字段可能是 None（缺省）或
        ""（空串），两者语义都是「无」，必须归一成同一个键，否则
        预渲染写 ""、查询用 None 就会 miss（实测踩过）。

        ★ v3.11.27：**动作/表情名也按模型实际键归一化**。

        素世模型的 model.json 用裸键（`smile03`），工程 clip 用角色前缀
        （`soyo/smile03`）。渲染侧（Node/页面）现在会自己剥前缀，所以
        **渲染出来的画面**只取决于归一化后的名字。

        缓存键若还用原始名，就会出现：
            写入键 (path, "soyo/smile03", "")
            查询键 (path, "smile03", "")        <- PuppetSource 传归一化后的
        两边对不上 -> 永久 miss -> 立绘退回剪影占位卡（用户报「立绘没了」）。
        所以键和渲染参数都用归一化后的名字，两边自然对齐。
        """
        p = os.path.normpath(str(model_path or "")).lower()
        return (p,
                cubism_keys.normalize_motion(motion, model_path),
                cubism_keys.normalize_expression(expression, model_path))

    @staticmethod
    def clip_key(clip):
        """从 clip dict 直接取状态键。"""
        src = clip.get("source") or {}
        return L2DPrefetch.state_key(src.get("path"),
                                     clip.get("motion"),
                                     clip.get("expression"))

    # ---------------- 预渲染 ----------------
    def build(self, proj, force=False, render_size=None):
        """主线程调用：收集全工程立绘状态并逐一渲染。

        返回本次缓存里可用的状态数；渲染器不可用时返回 0（导出侧自动
        回退占位卡/原有路径，不阻断导出）。

        ★ v3.11.27：**render_size** —— 按实际输出尺寸渲染。

        原来调 `shared_renderer()` 不带尺寸 -> 渲染器按默认 1920x1080 建。
        而预览只需要 800x450（4 倍少算），于是：
          ① 预渲染每张都按 1080p 出图（慢 4 倍、内存 4 倍）
          ② 泵随后按 800x450 请求 -> `shared_renderer` 发现尺寸变了 ->
             **整个渲染器重建**（关掉旧的、建新的）-> 预览第一帧额外卡一下

        传入 render_size 后，预渲染与泵用同一个尺寸，渲染器不再重建。
        缺省（None）保持原行为（1920x1080），导出侧语义不变。

        v3.8.3 修「导出视频不渲染 L2D」（**真实缺陷，用户实测报告**）：
        原实现开头是
            if self._built and not force: return self.stats["states"]
        而 `_start_export` 调的是 `build_for_project(self.proj)`（没传 force）。
        于是**整个会话只真正渲染第一次**：之后用户改了 clip 的 motion /
        expression 再导出，新状态不在缓存里 -> `PuppetSource.frame()` 取不到
        -> 静默退回剪影占位卡，导出的立绘就「没了」。

        更严重的是所有失败分支（无 keys / 渲染器未就绪 / 导入失败）也会把
        `_built` 置 True 并返回 0 —— 一旦第一次导出赶上渲染器还没就绪
        （冷启动实测约 1.6s），**此后每次导出都只有剪影卡**，且全程不报错。

        现在改成**增量补齐**语义：
          · 每次都按当前工程重新收集状态集合，缺哪个补哪个（已缓存的不重渲）
          · 渲染器不可用**不**置 `_built`，下次还能重试
          · 返回「缓存里可用的状态数」，调用方据此判断要不要提示用户
        开销：已渲染过的状态零成本，只对新增状态付出渲染时间。
        """
        import time
        t0 = time.time()
        keys = self.collect_states(proj)
        if not keys:
            # 工程里没有立绘 clip：不算失败，但**别置 _built**
            # （用户可能随后才加立绘，那时要能重新收集）
            self.stats = {"states": 0, "hit": 0, "miss": 0,
                          "seconds": time.time() - t0}
            return 0

        # ---- 只渲染缓存里还没有的状态（增量补齐）----
        with self._lock:
            # ★ v3.11.27：过滤也用**归一化后的键**（与写入/查询同口径）。
            # 否则已缓存的状态会被判成「缺失」-> 每帧重复渲染 -> 预览更卡。
            pending = [k for k in keys
                       if L2DPrefetch.state_key(k[0], k[1], k[2])
                       not in self._cache]
        if not pending and not force:
            # 全都已缓存：直接返回，不重复渲染（这条才是原实现的
            # 幂等快路径，但不再因为「本次没有新状态」就永久锁死）
            self.stats["seconds"] = time.time() - t0
            return len(self._cache)

        try:
            import l2d_renderer as L2R
        except Exception:
            # 渲染器模块都导不进来：不置 _built，下次重试
            return 0
        rd = L2R.shared_renderer(render_size)
        if rd is None or not rd.ready():
            # **关键**：渲染器未就绪时不置 _built，下次调用还能再试
            return len(self._cache)
        self._renderer = rd

        if force:
            pending = keys            # force = 全部重渲（含已缓存的）

        out = {}
        for model_path, motion, expression in pending:
            try:
                ref = rd.register(model_path)
                if not ref: continue
                # ★ v3.11.27：**渲染参数也用归一化后的名字**。
                # 键（state_key）与渲染参数必须一致 —— 否则存进去的图
                # 对应的是「剥前缀前的名字」，而查询用的是剥前缀后的。
                # 画面本身由渲染侧兜底剥前缀，键则由这里统一，
                # 两边对齐后不会 miss。
                _mo = cubism_keys.normalize_motion(motion, model_path)
                _ex = cubism_keys.normalize_expression(expression, model_path)
                img = rd.render({"ref": ref, "motion": _mo,
                                 "expression": _ex})
                if img is not None and getattr(img, "size", 0):
                    out[L2DPrefetch.state_key(model_path, motion,
                                             expression)] = img
            except Exception:
                continue
        with self._lock:
            self._cache.update(out)
            self._built = True
            total = len(self._cache)
            self.stats = {"states": total, "hit": 0, "miss": 0,
                          "seconds": time.time() - t0}
        return total

    @staticmethod
    def collect_states(proj):
        """全工程立绘 clip 的唯一状态集合（去重、保序）。"""
        seen = []
        seen_set = set()
        try:
            tracks = proj.get("tracks") or []
            for tr in tracks:
                if not isinstance(tr, dict): continue
                if not str(tr.get("name") or "").startswith("FIG"): continue
                for c in (tr.get("clips") or []):
                    if not isinstance(c, dict): continue
                    k = L2DPrefetch.clip_key(c)
                    if not k[0]:            # 无路径，跳过
                        continue
                    if k in seen_set: continue
                    seen_set.add(k)
                    seen.append(k)
            # 多幕工程：每幕的 tracks
            for act in (proj.get("acts") or []):
                if not isinstance(act, dict): continue
                for tr in (act.get("tracks") or []):
                    if not isinstance(tr, dict): continue
                    if not str(tr.get("name") or "").startswith("FIG"): continue
                    for c in (tr.get("clips") or []):
                        if not isinstance(c, dict): continue
                        k = L2DPrefetch.clip_key(c)
                        if not k[0] or k in seen_set: continue
                        seen_set.add(k)
                        seen.append(k)
        except Exception:
            pass
        return seen

    # ---------------- 查询（导出线程用） ----------------
    def get(self, model_path, motion, expression):
        """取预渲染图；没有则 None（调用方回退占位卡）。"""
        k = self.state_key(model_path, motion, expression)
        with self._lock:
            hit = self._cache.get(k)
            if hit is not None:
                self.stats["hit"] += 1
                return hit
            self.stats["miss"] += 1
            return None

    def get_for_clip(self, clip):
        return self.get((clip.get("source") or {}).get("path"),
                        clip.get("motion"), clip.get("expression"))

    def ready(self):
        return bool(self._cache)

    def clear(self):
        with self._lock:
            self._cache.clear()
            self._built = False
            self.stats = {"states": 0, "hit": 0, "miss": 0, "seconds": 0.0}


_PREFETCH = None
_PREFETCH_LOCK = threading.RLock()


def prefetch():
    """进程级预渲染缓存单例。"""
    global _PREFETCH
    with _PREFETCH_LOCK:
        if _PREFETCH is None: _PREFETCH = L2DPrefetch()
        return _PREFETCH


def build_for_project(proj, force=False, render_size=None):
    """便捷入口：主线程调用，预渲染整工程立绘状态。"""
    return prefetch().build(proj, force=force, render_size=render_size)
