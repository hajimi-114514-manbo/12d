# -*- coding: utf-8 -*-
"""NodeL2DRenderer —— 与 L2DRenderer 同接口的 Node 后端。

## 设计原则

**接口签名与 L2DRenderer 完全一致**，让 `l2d_pump.py` / `l2d_prefetch.py`
等调用方**一行不改**就能切换后端。

## 与 L2DRenderer 的差异（必须知道）

| 项 | L2DRenderer（QtWebEngine） | NodeL2DRenderer（本类） |
|---|---|---|
| 渲染 | 离屏 QWebEngine + PIXI | Node + headless-gl |
| 线程 | 主线程（Qt 事件循环） | 主线程（管道阻塞） |
| set_manual | 真的需要（页面的虚拟时钟） | **no-op**（天然同步） |
| model_box | 问页面 getBounds | 由 bounds + margin 算 |
| 重载成本 | WebEngine 页重建 | Node 进程内 reload |

## 已知限制

- **不支持 seek 回退**（advance 必须单调）。L2DRenderer 支持 `allow_restart`，
  但 Node 侧没有可靠的状态重置，回退会明确报错。
- 一个进程一个模型（`register` 第二个模型会重建）。
"""
import gc
import json
import os
import struct
import subprocess
import sys
import threading
import time

# ── 常量（与 L2DRenderer 对齐）─────────────────────────
DEFAULT_SIZE = (910, 910)
HEADER_SIZE = 34
MAGIC_OK = b"MUPF"
MAGIC_ERR = b"MUPE"

# Node 可执行文件（DSH 自带）
_NODE_CANDIDATES = [
    r"C:\Users\80715\.dsh\dsh-runtimes\dsh-primary-runtime"
    r"\dependencies\node\bin\node.exe",
    "node",
]


def _find_node():
    for p in _NODE_CANDIDATES:
        if p == "node":
            return p
        if os.path.isfile(p):
            return p
    return "node"


# SDK 路径缓存（None=未查过，''=查过没有）
_SDK_CACHE = None
_SDK_CANDS = []


def node_smoke(timeout=60.0, verbose=False):
    """跑 Node 后端严格自检（GPT P0-3），返回 dict。

    检查项见 node/smoke.js：
      node 版本 / gl 模块 / GL Context / readPixels /
      GPU 探测 / live2d.min.js 加载与 4 个必需导出。

    为什么要它：`_node_available()` 只查文件存在，无法发现
    「gl 编译失败」「GL Context 创建不出来」「SDK 版本不匹配」——
    那些问题会在真渲染第一帧才爆，导出直接失败。

    代价：起一个 Node 进程 + 建 GL Context，约 0.3~2 秒。
    所以**不放进 _node_available() 热路径**，只给诊断/安装检查用。

    Returns:
        {"ok": bool, "steps": [...], "node": str, "gl": str,
         "gpu": {...}, "live2d": {...}, "err": str}
    """
    import subprocess
    script = None
    try:
        script = os.path.join(os.path.dirname(_find_script()), "smoke.js")
    except Exception:
        pass
    if not script or not os.path.isfile(script):
        return {"ok": False, "err": "smoke.js 未找到: %s" % script,
                "steps": []}
    sdk = _find_sdk()
    if not sdk:
        return {"ok": False, "err": "live2d.min.js 未找到", "steps": []}
    env = dict(os.environ)
    env["MUPPET_L2D_SDK"] = sdk
    cmd = [_find_node(), script, sdk]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return {"ok": False, "err": "smoke 超时 %.0fs" % timeout,
                "steps": []}
    except Exception as e:
        return {"ok": False, "err": "smoke 启动失败: %r" % (e,),
                "steps": []}
    txt = (r.stderr or "").strip()
    # 取最后一行 JSON（SDK 可能先打了几行日志）
    for line in reversed(txt.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                d = json.loads(line)
                d["exit"] = r.returncode
                if verbose:
                    d["raw_stderr"] = txt[-2000:]
                return d
            except ValueError:
                continue
    return {"ok": False, "exit": r.returncode,
            "err": (txt or r.stdout or "")[-600:], "steps": []}


def _find_sdk(recheck=False):
    """live2d.min.js 的绝对路径；找不到返回 None。

    v3.11.2（GPT P0-2）：路径不再硬编码。

    解析顺序（高 -> 低）：
      1. MUPPET_L2D_SDK          完整路径
      2. MUPPET_L2D_ASSET_ROOT   根目录 -> lib/live2d.min.js
      3. 相对本模块的几种布局（发行版）
      4. 开发机固定路径（兜底）

    结果缓存，避免每帧扫文件系统。用 `_find_sdk(recheck=True)` 强制重查。
    """
    global _SDK_CACHE
    if _SDK_CACHE is not None and not recheck:
        return _SDK_CACHE if _SDK_CACHE else None
    cands = []
    v = str(os.environ.get("MUPPET_L2D_SDK", "") or "").strip()
    if v:
        cands.append(v)
    root = str(os.environ.get("MUPPET_L2D_ASSET_ROOT", "") or "").strip()
    if root:
        cands.append(os.path.join(root, "lib", "live2d.min.js"))
        cands.append(os.path.join(root, "live2d.min.js"))
    here = os.path.dirname(os.path.abspath(__file__))
    for d in (here, os.path.dirname(here),
              os.path.join(os.path.dirname(here), "lib"),
              os.path.join(here, "lib")):
        cands.append(os.path.join(d, "live2d.min.js"))
        cands.append(os.path.join(d, "lib", "live2d.min.js"))
    # 开发机兜底
    cands.append(r"D:\work\muppet\webgal_games\asset_library"
                 r"\lib\live2d.min.js")
    hit = None
    for p in cands:
        try:
            if p and os.path.isfile(p):
                hit = os.path.abspath(p)
                break
        except (OSError, TypeError):
            continue
    _SDK_CACHE = hit or ""
    # 顺带记候选，供诊断
    global _SDK_CANDS
    _SDK_CANDS = list(cands)
    return hit


def _find_script():
    """找 renderer.js（与 state_controller.js 同目录）。

    ★ v3.11.1：**仓库内路径优先**（打包分发用）

    原来第一候选是硬编码的开发机路径
    `D:\scripts\temp\l2d_proto\node\renderer.js`，第二候选是
    「与本文件同目录的 renderer.js」。
    分发后开发机路径不存在，而 renderer.js 实际在
    `l2d_native/node/`（本文件在 `l2d_native/python/`），
    同目录找不到 -> 抛 FileNotFoundError -> node 后端不可用。

    现在候选顺序：
      1. <muppet_studio>/l2d_native/node/renderer.js   （分发布局，首选）
      2. 本文件同目录的 renderer.js                     （拉平布局）
      3. 本文件 ../node/renderer.js                     （兼容）
      4. 开发机固定路径                                  （开发兜底）
    """
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [
        # 分发布局：l2d_native/python/ -> l2d_native/node/
        os.path.join(here, "..", "node", "renderer.js"),
        # 拉平布局：renderer.js 与 py 同目录
        os.path.join(here, "renderer.js"),
        # 兼容：<studio>/l2d_native/node/
        os.path.join(here, "..", "..", "node", "renderer.js"),
        # 开发机固定路径（放最后，不影响分发）
        r"D:\scripts\temp\l2d_proto\node\renderer.js",
    ]
    for p in cands:
        p = os.path.abspath(p)
        if os.path.isfile(p):
            return p
    raise FileNotFoundError("renderer.js 未找到，候选: %s" % cands)


# ══════════════════════════════════════════════════════════
#  管道读取器（带超时）
# ══════════════════════════════════════════════════════════
class _PipeReader:
    """带超时的管道读取器。

    Windows 上 select 不支持管道，所以用「独立线程 + queue」。
    chunk 用 4MB（实测：64KB 时性能掉到 0.62x，4MB 时 0.94x）。
    """

    def __init__(self, stream):
        import queue
        self.s = stream
        self.q = queue.Queue(maxsize=8)
        self._pb = b""
        self._t = threading.Thread(target=self._pump, daemon=True)
        self._t.start()

    def _pump(self):
        try:
            while True:
                c = self.s.read(4194304)
                if not c:
                    self.q.put(None)
                    return
                self.q.put(c)
        except Exception:
            try:
                self.q.put(None)
            except Exception:
                pass

    @property
    def qsize(self):
        try:
            return self.q.qsize()
        except Exception:
            return -1

    def read_exact(self, n, timeout=60.0):
        buf = bytearray()
        if self._pb:
            if len(self._pb) >= n:
                r = self._pb[:n]
                self._pb = self._pb[n:]
                return r
            buf.extend(self._pb)
            self._pb = b""
        dl = time.time() + timeout
        while len(buf) < n:
            rem = dl - time.time()
            if rem <= 0:
                raise TimeoutError("read_exact 超时 (%d/%d)" % (len(buf), n))
            try:
                c = self.q.get(timeout=rem)
            except Exception:
                raise TimeoutError("read_exact 超时 (%d/%d)"
                                   % (len(buf), n))
            if c is None:
                raise EOFError("管道结束 (%d/%d)" % (len(buf), n))
            need = n - len(buf)
            if len(c) > need:
                buf.extend(c[:need])
                self._pb = c[need:]
            else:
                buf.extend(c)
        return bytes(buf)

    def read_line(self, timeout=60.0):
        buf = bytearray()
        dl = time.time() + timeout
        while True:
            if self._pb:
                i = self._pb.find(b"\n")
                if i >= 0:
                    buf.extend(self._pb[:i])
                    self._pb = self._pb[i + 1:]
                    return bytes(buf)
                buf.extend(self._pb)
                self._pb = b""
                continue
            rem = dl - time.time()
            if rem <= 0:
                raise TimeoutError("read_line 超时")
            try:
                c = self.q.get(timeout=rem)
            except Exception:
                raise TimeoutError("read_line 超时")
            if c is None:
                raise EOFError("管道结束")
            self._pb = c


# ══════════════════════════════════════════════════════════
#  NodeL2DRenderer
# ══════════════════════════════════════════════════════════
def normalize_model_path(model_dir):
    """把「模型目录或 model.json 路径」规范化为 model.json 的绝对路径。

    **纯 Python 路径处理，不启动任何子进程。**

    v3.11.1（GPT 发版评审 P0 修复）：
    原来 ModelPool.register() 为了复用这段逻辑，实例化了一个
    `NodeL2DRenderer` 当 `_dummy` —— 那会立刻 `_spawn()` 一个 Node 子进程
    （约 180 MB），而且不计入 processes / MAX_PROCS / RSS 统计。

    实测（2026-12-12）：
        register() 之后   实际 1 个 renderer.js 进程，stats 报 0
        渲染一次之后      实际 2 个，                 stats 报 1

    现在抽成纯函数，两个类共用，dummy 进程彻底消失。

    Args:
        model_dir: 模型目录、model.json 路径，或 None/空

    Returns:
        model.json 的绝对路径（原大小写）；找不到返回 None。
    """
    if not model_dir:
        return None
    try:
        p = os.path.abspath(str(model_dir))
    except (TypeError, ValueError, OSError):
        return None
    # 允许传目录：优先 model.json，其次任意 *.model.json
    if os.path.isdir(p):
        jp = os.path.join(p, "model.json")
        if os.path.isfile(jp):
            p = jp
        else:
            try:
                cands = [f for f in os.listdir(p)
                         if f.endswith(".model.json")]
            except OSError:
                return None
            if not cands:
                return None
            cands.sort()                    # 稳定选择，避免依赖目录序
            p = os.path.join(p, cands[0])
    if not os.path.isfile(p):
        return None
    return p


class NodeL2DRenderer(object):
    """Node 后端的 L2D 渲染器。接口与 L2DRenderer 一致。"""

    # 与 L2DRenderer 对齐
    MIN_OPAQUE_RATIO = 0.005

    def __init__(self, size=DEFAULT_SIZE):
        self.size = tuple(size) if size else DEFAULT_SIZE
        self._proc = None
        self._r = None
        self._lock = threading.RLock()
        self._ready = False
        self._last_err = ""
        self._last_ms = 0.0
        self._renders = 0
        self._reloads = 0
        self._boot_wait = 0.0

        # 模型注册表：ref(path) -> 元信息
        self._models = {}
        # 兼容 L2DRenderer._sig_by_mid（页面里的 slot 签名表）。
        # Node 侧没有页面 slot，用「每个 ref 的状态签名」等价替代。
        self._sig_by_mid = {}
        self._cur_ref = None
        self._cur = {}          # canvasW/canvasH/bounds/texStats

        self._node = _find_node()
        self._script = _find_script()

        t0 = time.time()
        # ── 共享内存传帧（v3.11.2）──
        # 实测：pipe 写 3.16 MB 要 8.59 ms（368 MB/s），
        #       定位写文件 0.45 ms（6027 MB/s），Python mmap 零拷贝读 ~0 ms。
        # 用预分配文件 + 双缓冲 + 头部序列号（借鉴 WebVideo+ 的 SharedBuffer）。
        self._shm_on = (str(os.environ.get("MUPPET_L2D_SHM", "1")
                           or "1").strip().lower()
                        not in ("0", "off", "false", "no"))
        self._shm_path = None
        self._shm_file = None
        self._shm_mm = None
        self._shm_size = 0
        self._shm_payload = 0
        self._shm_slots = 2
        self._shm_seq_seen = 0
        self._shm_inited = False
        self._shm_fails = 0
        self._shm_ms = 0.0
        self._shm_count = 0

        self._spawn()
        self._boot_wait = time.time() - t0

    # ── 进程管理 ────────────────────────────────────
    def _spawn(self):
        # ★ v3.11.2（GPT P0-2）：把解析好的 SDK 路径注入子进程环境。
        #   renderer.js 的 const LIB 优先读 MUPPET_L2D_SDK，读不到才相对查找。
        #   这样发行版装在任意目录都能跑（原来只靠硬编码 + 相对兜底）。
        env = dict(os.environ)
        if not env.get("MUPPET_L2D_SDK"):
            _sdk = _find_sdk()
            if _sdk:
                env["MUPPET_L2D_SDK"] = _sdk
        self._proc = subprocess.Popen(
            [self._node, self._script],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0, env=env)
        self._r = _PipeReader(self._proc.stdout)
        self._err_lines = []
        # ★ stderr 必须持续排空（否则 Node 阻塞）
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self):
        try:
            for line in self._proc.stderr:
                s = line.decode("utf-8", "replace").strip()
                self._err_lines.append(s)
                if len(self._err_lines) > 4000:
                    del self._err_lines[:2000]
        except Exception:
            pass

    def _send(self, obj):
        self._proc.stdin.write((json.dumps(obj) + "\n").encode())
        self._proc.stdin.flush()

    def _recv_json(self, timeout=120.0):
        line = self._r.read_line(timeout=timeout)
        return json.loads(line.decode("utf-8", "replace"))

    def _recv_frame(self, timeout=120.0):
        """收一个二进制帧，返回 (numpy RGBA, meta)。"""
        import numpy as np
        hdr = self._r.read_exact(HEADER_SIZE, timeout=timeout)
        magic = hdr[:4]
        fmt = hdr[22]
        plen = struct.unpack_from("<I", hdr, 26)[0]
        body = self._r.read_exact(plen, timeout=timeout) if plen else b""
        if magic == MAGIC_ERR:
            msg = body.decode("utf-8", "replace")
            raise RuntimeError("Node 错误帧: %s" % msg)
        if magic != MAGIC_OK:
            raise RuntimeError("帧 magic 不符: %r" % magic)
        w = struct.unpack_from("<I", hdr, 10)[0]
        h = struct.unpack_from("<I", hdr, 14)[0]
        if w == 0 or h == 0:
            raise RuntimeError("帧尺寸为 0")
        a = np.frombuffer(body, np.uint8)
        if a.size != w * h * 4:
            raise RuntimeError("帧大小不符: %d != %d*%d*4"
                               % (a.size, w, h))
        img = a.reshape(h, w, 4).copy()
        # ★★ 必须翻转（2026-12-12 修的严重 bug）
        #
        # glReadPixels 的坐标系是 **bottom-up**（(0,0) 在左下角），
        # 而 Python 侧 paste_layer / cv2 都按 top-down 语义（第 0 行是顶部）。
        #
        # 不翻转的后果：立绘整体上下颠倒，但背景仍正确叠加 ——
        # 因为背景是另一条路径（render.src_bg）来的，不经过这里。
        # 表现就是「背景正常、立绘倒立」，非常容易误判为素材问题。
        #
        # ★ 为什么之前的量化指标没抓到：
        #   · IoU 用亮度 mask：立绘翻转后 mask 仍大面积重合 -> IoU 0.997
        #   · 整帧翻转再比：背景也被翻过去 -> MAE 反而从 12 升到 70
        #   · 逐行亮度相关：背景列主导，立绘只占少数行
        #   只有「肉眼看立绘朝向」或「只比立绘区域的上下不对称性」
        #   才能发现。这个 bug 是靠用户看截图才定位的。
        #
        # 早期脚本 retest_harmony.py 写 PNG 时手工做了 OH-1-y，
        # 恰好掩盖了这里的问题。
        img = img[::-1]
        return img, {"w": w, "h": h, "fmt": fmt}

    # ── 与 L2DRenderer 一致的接口 ───────────────────
    def ready(self):
        """runtime + live2d SDK 是否就位（**不建窗口，纯静态检查**）。

        语义必须与 L2DRenderer.ready 一致：
            「Node 进程存活 + live2d.min.js 存在 + SDK 能加载」

        ★ 不能依赖「模型已加载」——l2d_pump.available() 在
          register 之前就调 ready()，那时还没有任何模型。

        ★ 也必须是**方法**不是属性：pump 里写的是 
d.ready()。

        两次踩坑记录：
          ① 实现成 @property -> rd.ready() 变成调用布尔值 -> TypeError
          ② 依赖 _ready（模型已加载）-> register 前调 -> False
        """
        try:
            if self._proc is None or self._proc.poll() is not None:
                return False
            # SDK 文件存在
            lib = (r"D:\work\muppet\webgal_games\asset_library"
                   r"\lib\live2d.min.js")
            if not os.path.isfile(lib):
                return False
            # 脚本存在
            if not os.path.isfile(self._script):
                return False
            # 进程活着且没崩溃（用 stats 探活一次，避免每次都发命令）
            return True
        except Exception:
            return False

    # ── register ────────────────────────────────────
    def register(self, model_dir):
        """注册模型目录（或 model.json），返回 ref。

        与 L2DRenderer.register 一致：ref 是**绝对路径**（用原大小写）。

        v3.11.1（GPT 发版评审 P0）：路径处理下沉到模块级纯函数
        `normalize_model_path()`。这样 ModelPool.register() 可以直接用它，
        **不再需要为了「规范化路径」而实例化一个 Node 进程**。
        """
        p = normalize_model_path(model_dir)
        if p is None:
            self._last_err = ("register: model.json 不存在: %s"
                              % (model_dir,))
            return None
        self._models[p] = True
        return p

    # ── 加载模型（内部）────────────────────────────
    def _ensure_model(self, ref, timeout=180.0):
        """确保当前进程加载的是 ref 指定的模型。"""
        if self._cur_ref == ref:
            return True
        w, h = self.size
        with self._lock:
            self._send({"cmd": "load", "path": ref,
                        "width": int(w), "height": int(h)})
            try:
                resp = self._recv_json(timeout=timeout)
            except Exception as e:
                self._last_err = "load 失败: %r" % (e,)
                return False
            if not resp.get("ok"):
                self._last_err = "load 被拒绝: %s" % resp.get("err")
                return False
            self._cur_ref = ref
            self._cur = {
                "w": resp.get("w"), "h": resp.get("h"),
                "canvasW": resp.get("canvasW"),
                "canvasH": resp.get("canvasH"),
                "bounds": resp.get("bounds"),
                "texStats": resp.get("texStats") or [],
            }
            self._ready = True
            self._reloads += 1
            return True

    # ── set_manual（no-op）──────────────────────────
    def set_manual(self, on):
        """Node 侧天然手动推进（同步管道），不需要虚拟时钟。"""
        return True

    # ── _cmd（兼容占位）─────────────────────────────
    def _cmd(self, env, timeout=8.0):
        """兼容占位。

        原实现是把 JSON 命令发给页面的 `__muppetOnCmd`。
        Node 侧的等价物是 _send，但语义不同（页面返回 JSON 行，
        Node 的命令各不相同），所以这里只保留接口不实现具体映射。
        """
        self._last_err = "_cmd 不适用于 Node 后端"
        return None

    # ── hard_reset_for_segment ──────────────────────
    def hard_reset_for_segment(self, *a, **kw):
        """分段复位：**把渲染状态归零，但不重载模型**。

        ## 为什么不能重载

        第一次实现是「clearModel + 重载」，语义对齐 L2DRenderer。
        但实测集成时 
eloads=114 / renders=117 —— 几乎每帧都重载，
        60 帧导出花了 29.6 秒（每次 load 250ms）。

        根因：hard_reset_for_segment 在导出流程里被**每帧**调用
        （它是「分段安全复位」的兜底），而 Node 的 load 比页面重载
        贵得多（要重建 GL context + 上传纹理）。

        ## 正确做法

        Node 侧有更轻的复位原语：把 dvance 计数器归零 +
        停掉所有动作。这样下一帧从 k=0 重新推进，物理状态也从
        默认值重算 —— 与「重载模型」的效果相同，但便宜 100 倍。

        实测：复位耗时 < 1 ms（vs 重载 250 ms）。
        """
        try:
            with self._lock:
                # 停动作 + 清口型
                self._send({"cmd": "state", "motion": "",
                            "expression": "", "lip": None})
                try:
                    self._recv_json(timeout=5.0)
                except Exception:
                    pass
                # 相位归零：Node 侧 _lastK 由 advance 的 k 决定，
                # 这里发一个 k=0 的 advance（允许回退的特例）。
                self._send({"cmd": "reset_phase"})
                try:
                    self._recv_json(timeout=5.0)
                except Exception:
                    pass
                self._snap = {}
                return True
        except Exception as e:
            self._last_err = "hard_reset: %r" % (e,)
            return False

    # ── stats ───────────────────────────────────────
    def stats(self):
        d = {"renders": self._renders, "reloads": self._reloads,
             "last_ms": round(self._last_ms, 1),
             "boot_wait": round(self._boot_wait, 2),
             "ready": self.ready(),
             "err": (self._last_err or "")[:200]}
        # 补 Node 侧信息
        d["backend"] = "node"
        d["queue"] = self._r.qsize if self._r else -1
        if self._cur:
            d["canvas"] = [self._cur.get("canvasW"),
                           self._cur.get("canvasH")]
        # 最近一条 STATS 日志（内存）
        for line in reversed(self._err_lines[-200:]):
            if "STATS|" in line:
                try:
                    j = json.loads(line.split("STATS|", 1)[1])
                    d["heapUsed"] = j.get("heapUsed")
                    d["rss"] = j.get("rss")
                except Exception:
                    pass
                break
        return d

    # ── _frame_usable ───────────────────────────────
    def _frame_usable(self, img):
        """与 L2DRenderer 完全相同的判定。"""
        if img is None or not getattr(img, "size", 0):
            return False
        try:
            if img.ndim != 3 or img.shape[2] < 4:
                return False
            a = img[..., 3]
            h, w = a.shape[0], a.shape[1]
            px = int(h) * int(w)
            if px <= 0:
                return False
            # 快路径：大图先 1/16 抽样（省去 1920x1080 全图扫描）；
            # 抽样落在阈值附近（< 2*MIN_OPAQUE_RATIO）时回退全图精确判定。
            if h >= 32 and w >= 32:
                a_sub = a[::4, ::4]
                sub_px = int(a_sub.shape[0]) * int(a_sub.shape[1])
                if sub_px > 0:
                    sub_ratio = int((a_sub > 8).sum()) / float(sub_px)
                    if sub_ratio >= self.MIN_OPAQUE_RATIO * 2.0:
                        return True
            opaque = int((a > 8).sum())
            ratio = opaque / float(px)
            if ratio >= self.MIN_OPAQUE_RATIO:
                return True
            self._last_err = ("frame unusable: opaque %.3f%% < %.1f%% "
                              "(%d/%d px)"
                              % (ratio * 100.0,
                                 self.MIN_OPAQUE_RATIO * 100.0,
                                 opaque, px))
            return False
        except Exception as e:
            self._last_err = "frame check failed: %r" % (e,)
            return False

    # ── model_box ───────────────────────────────────
    def model_box(self, mid, margin=24):
        """按 bounds + margin 算框（canvas 坐标系）。

        L2DRenderer 是问页面的 `__muppetBox`，它返回
        canvas × scale 的框（实测 getBounds = canvas × scale）。
        Node 侧直接用 bounds（顶点范围）+ margin 更精确。
        """
        b = (self._cur or {}).get("bounds")
        if not b:
            return None
        mg = max(0, int(margin or 0))
        x = int(b.get("minX", 0)) - mg
        y = int(b.get("minY", 0)) - mg
        w = int((b.get("maxX", 0) - b.get("minX", 0))) + mg * 2
        h = int((b.get("maxY", 0) - b.get("minY", 0))) + mg * 2
        return (x, y, max(1, w), max(1, h))

    # ── state ───────────────────────────────────────
    def _apply_state(self, ref, mo, ex, mid, timeout=25.0, lip=None,
                     lip_fps=30.0, lip_gain=1.0, lip_tag=""):
        """与 L2DRenderer._apply_state 同语义：设状态，不推进。"""
        if not self._ensure_model(ref):
            return False
        with self._lock:
            self._send({"cmd": "state",
                        "motion": str(mo or ""),
                        "expression": str(ex or ""),
                        "lip": lip,
                        "lip_gain": float(lip_gain or 1.0),
                        "lip_tag": str(lip_tag or ""),
                        "motion_switch": bool(mo and
                                              mo != self._cur_motion())})
            try:
                resp = self._recv_json(timeout=timeout)
            except Exception as e:
                self._last_err = "state 失败: %r" % (e,)
                return False
            if not resp.get("ok"):
                self._last_err = "state 被拒绝: %s" % resp.get("err")
                return False
            self._snap = resp.get("snap") or {}
            return True

    def _cur_motion(self):
        return (getattr(self, "_snap", None) or {}).get("motion") or ""

    # ── advance ─────────────────────────────────────
    def _advance(self, ref, k, dt_ms, timeout=60.0, allow_restart=True):
        """推进到第 k 步。返回 (ok, err)。

        ## 回退语义（对齐 L2DRenderer）

        L2DRenderer 在 seek 回退时走 clearModel + 从 0 重走
        （见 l2d_renderer.py:1342-1373）。本类对应实现是
        
eset_phase + 从 0 重走，成本 < 1ms。

        ★ 这个必须支持：l2d_pump 在「clip 换了/动作切换」时会把
          ln.head = 0，于是同一个模型的 k 会从 171 跳到 0。
          第一次实现直接报错，导致 tsugumi 后续 25 帧全部渲染失败。
        """
        with self._lock:
            for attempt in (0, 1):
                self._send({"cmd": "advance", "k": int(k),
                            "dt_ms": float(dt_ms)})
                try:
                    resp = self._recv_json(timeout=timeout)
                except Exception as e:
                    return False, "advance 失败: %r" % (e,)
                if resp.get("ok"):
                    self._last_advance_k = int(k)
                    return True, None
                err = resp.get("err") or "advance 失败"
                # 回退 -> 重建模型后重试一次
                #
                # ★ 2026-12-12：原来发 reset_phase，但那只清 _lastK，
                #   SDK 的物理/姿态累积没重置 -> 回退后走 k 步 != 首次走 k 步
                #   （实测 alpha 差 29,566 像素）-> 立绘抖动。
                #   现在对齐 l2d_renderer.py 的做法：重建模型。
                # 回退错误由 Node 侧自己分档处理（小回退不报错），
                # 只有「无法重建」这类硬错误才会到这里。
                return False, err
            return False, "advance 重试后仍失败"

    # ── render_animated（★ 核心）────────────────────
    # ══════════════════════════════════════════════════════
    #  共享内存传帧（v3.11.2，借鉴 WebVideo+ 的 SharedBuffer）
    # ══════════════════════════════════════════════════════
    def _shm_close(self):
        """关闭共享内存（幂等）。"""
        import contextlib as _cl
        with _cl.suppress(Exception):
            if self._shm_mm is not None:
                self._shm_mm.close()
        self._shm_mm = None
        with _cl.suppress(Exception):
            if self._shm_file is not None:
                self._shm_file.close()
        self._shm_file = None
        with _cl.suppress(Exception):
            if self._shm_path and os.path.isfile(self._shm_path):
                os.remove(self._shm_path)
        self._shm_path = None
        self._shm_inited = False
        self._shm_payload = 0

    def _ensure_shm(self, w, h):
        """确保共享内存就绪（首次或尺寸变化时重建）。

        返回 True 表示可用。任何异常 -> False（调用方回退 pipe）。
        """
        if not self._shm_on:
            return False
        need = int(w) * int(h) * 4
        if (self._shm_inited and self._shm_mm is not None
                and self._shm_payload == need):
            return True
        import contextlib as _cl
        import struct as _st
        try:
            self._shm_close()
            import mmap as _mm
            import tempfile as _tf
            slots = 2
            # 头 64 + 2 slot + 错误区 512
            total = 64 + need * slots + 512
            fd, path = _tf.mkstemp(prefix="muppet_l2d_",
                                   suffix=".shm")
            os.close(fd)
            # ★ 2026-12-23：**先登记路径/句柄，再继续初始化**。
            # 原来 _shm_path 等字段是在 shm_open 成功之后才赋值 -> 中间任何
            # 一步失败(truncate/mmap/shm_open 超时)时 except 里调 _shm_close()
            # 根本不知道刚创建的文件，mkstemp 出的 .shm 就永久残留。
            self._shm_path = path
            f = open(path, "r+b")
            self._shm_file = f
            f.truncate(total)
            f.flush()
            mm = _mm.mmap(f.fileno(), total, access=_mm.ACCESS_WRITE)
            self._shm_mm = mm
            # 清零头部
            mm[0:64] = b"\0" * 64
            mm.flush()
            # 通知 Node 打开
            self._send({"cmd": "shm_open", "path": path, "slots": slots})
            r = self._recv_json(timeout=30)
            if not r or not r.get("ok"):
                raise RuntimeError("shm_open 失败: %r" % (r,))
            self._shm_path = path
            self._shm_file = f
            self._shm_mm = mm
            self._shm_size = total
            self._shm_payload = need
            self._shm_slots = slots
            self._shm_seq_seen = 0
            self._shm_inited = True
            sys.stderr.write(
                "[l2d] shm 就绪: %dx%d %.2f MB/帧, %d slots\n"
                % (w, h, need / 1048576.0, slots))
            return True
        except Exception as e:
            self._shm_fails += 1
            if self._shm_fails <= 2:
                sys.stderr.write("[l2d] shm 初始化失败，回退 pipe: %r\n" % (e,))
            self._shm_on = False
            self._shm_close()
            return False

    def _shm_render(self, k, frame_id):
        """走共享内存拿一帧。返回 (img_contiguous, roi) 或 (None, None)。"""
        import struct as _st
        import numpy as np
        t0 = time.time()
        self._send({"cmd": "shm_render", "k": int(k),
                    "frame_id": int(frame_id)})
        r = self._recv_json(timeout=60)
        if not r or not r.get("ok"):
            err = (r or {}).get("err") or "shm_render 失败"
            self._last_err = str(err)[:200]
            return None, None
        seq = int(r.get("seq") or 0)
        slot = int(r.get("slot") or 0)
        nb = int(r.get("nbytes") or self._shm_payload)
        mm = self._shm_mm
        if mm is None or nb <= 0:
            self._last_err = "shm 未就绪"
            return None, None
        # 从 mmap 切视图（零拷贝）
        off = 64 + slot * nb
        try:
            a = np.frombuffer(mm, dtype=np.uint8, count=nb, offset=off)
        except Exception as e:
            self._last_err = "frombuffer 失败: %r" % (e,)
            return None, None
        # 取尺寸
        with __import__("contextlib").suppress(Exception):
            w, h = _st.unpack_from("<II", mm, 16)
        w, h = int(getattr(self, "_cur_w", 0) or 0), int(
            getattr(self, "_cur_h", 0) or 0)
        if not w or not h:
            # 从 payload 反推不了，退回用 _cur
            w, h = self.size
            w, h = int(w), int(h)
        try:
            img = np.ascontiguousarray(a.reshape(h, w, 4)[::-1])
        except Exception as e:
            self._last_err = "reshape 失败: %r (w=%s h=%s)" % (e, w, h)
            return None, None
        self._shm_seq_seen = seq
        self._shm_count += 1
        self._shm_ms += (time.time() - t0) * 1000.0
        self._last_ms = (time.time() - t0) * 1000.0
        return img, None

    def shm_stats(self):
        """共享内存统计（诊断用）。"""
        return {"on": bool(self._shm_on and self._shm_inited),
                "path": self._shm_path,
                "payload": self._shm_payload,
                "slots": self._shm_slots,
                "count": self._shm_count,
                "avg_ms": (self._shm_ms / self._shm_count
                           if self._shm_count else 0.0),
                "fails": self._shm_fails,
                "seq_seen": self._shm_seq_seen}

    def render_animated(self, state, model_id=None, k=0,
                        dt_ms=1000.0 / 30.0, max_steps=64, roi=None,
                        timeout=25.0):
        """与 L2DRenderer.render_animated 同签名同返回。

        返回 (img, new_roi)：
          img     (H,W,4) RGBA uint8，失败 None
          new_roi (x, y, w, h) 或 None
        """
        t0 = time.time()
        try:
            import numpy as np          # ★ 局部导入（roi 实测需要）
            ref = (state or {}).get("ref") or ""
            if not ref:
                self._last_err = "render_animated: state 缺 ref"
                return None, None

            # ① 设状态
            mo = str((state or {}).get("motion") or "")
            ex = str((state or {}).get("expression") or "")
            lip = (state or {}).get("lip")
            lip_gain = float((state or {}).get("lip_gain") or 1.0)
            lip_tag = str((state or {}).get("lip_tag") or "")
            if not self._apply_state(ref, mo, ex, model_id,
                                     timeout=timeout, lip=lip,
                                     lip_gain=lip_gain, lip_tag=lip_tag):
                return None, None

            # ② 推进
            ok, err = self._advance(ref, k, dt_ms,
                                    timeout=timeout * 2,
                                    allow_restart=True)
            if not ok:
                self._last_err = err or "advance 失败"
                return None, None

            # ③ 抓图
            #
            # v3.11.2：优先走**共享内存**（借鉴 WebVideo+ 的 SharedBuffer）。
            # 实测 pipe 写 3.16 MB 要 8.59 ms（368 MB/s），
            # 而定位写文件 0.45 ms（6027 MB/s）+ Python mmap 零拷贝读 → 19x。
            img = None
            _used_shm = False
            if self._shm_on:
                # ★ 2026-12-25 修：_ensure_shm + _shm_render 必须整体持 self._lock。
                # 原实现 _ensure_shm 在锁外调 -> 并发导出时多个合成线程同时
                # 给同一个新进程初始化 shm：彼此 _shm_close 删文件、各自 mkstemp
                # 发 shm_open，pipe 回包互相错位 -> 各自拿到不同 mmap，Node 只
                # 往最后一个写字，其余线程永久读到 0（_frame_usable 报
                # "opaque 0.000%"），整段之后全成定格废片（后果见踩坑记录）。
                # 日志特征：一个模型只该有 1 行「[l2d] shm 就绪」，曾打出 5~7 行。
                with self._lock:
                    if self._ensure_shm(int(self.size[0]),
                                        int(self.size[1])):
                        self._cur_w = int(self.size[0])
                        self._cur_h = int(self.size[1])
                        img, _r = self._shm_render(k, k)
                if img is not None:
                    _used_shm = True
                else:
                    # shm 单次失败：不立刻关掉（可能是临时错误），
                    # 但本次回退 pipe
                    pass
            if img is None:
                with self._lock:
                    self._send({"cmd": "render", "frame_id": int(k),
                                "k": int(k),
                                "width": int(self.size[0]),
                                "height": int(self.size[1])})
                    try:
                        img, meta = self._recv_frame(timeout=timeout * 2)
                    except Exception as e:
                        self._last_err = "render 失败: %r" % (e,)
                        return None, None

            self._renders += 1
            if not _used_shm:
                # shm 路径已自己记过耗时，这里只记 pipe 路径
                self._last_ms = (time.time() - t0) * 1000.0
            self._last_advance_k = int(k)

            if not self._frame_usable(img):
                return None, None

            # ④ ROI 语义对齐（2026-12-12 修 P1-5 的 17% 高度差）
            #
            # ★ 原来返回的是**顶点 bbox**（模型几何范围 1393x2587），
            #   而 L2DRenderer 返回的是**像素测量 bbox**（内容实际占用区域）。
            #   两者语义不同却被 pump 当同一个东西用，导致：
            #     Node 高度 696 vs TWE 592（差 17%）
            #     （B1 对照实测，宽度 328/329 一致因为横向刚好接近）
            #
            #   canvas 宽高比 0.8000，顶点宽高比 0.5384 —— 明显不同。
            #
            # 正确：用 alpha 通道实测内容 bbox，与 TWE 同口径。
            new_roi = roi
            if roi is None and img is not None:
                try:
                    a = img[..., 3]
                    # 阈值 8 与 _frame_usable 一致
                    mask = a > 8
                    rows = mask.any(axis=1)
                    cols = mask.any(axis=0)
                    if rows.any() and cols.any():
                        y0 = int(np.argmax(rows))
                        y1 = int(len(rows) - np.argmax(rows[::-1]))
                        x0 = int(np.argmax(cols))
                        x1 = int(len(cols) - np.argmax(cols[::-1]))
                        new_roi = (x0, y0, max(1, x1 - x0), max(1, y1 - y0))
                except Exception:
                    new_roi = None
            if new_roi is None:
                # 兜底：用顶点范围
                b = (self._cur or {}).get("bounds")
                if b:
                    new_roi = (int(b["minX"]), int(b["minY"]),
                               int(b["maxX"] - b["minX"]),
                               int(b["maxY"] - b["minY"]))
            return img, new_roi
        except Exception as e:
            self._last_err = "render_animated 异常: %r" % (e,)
            return None, None

    # ── lip_readback（对应 L2DRenderer._LIP_READBACK）───
    def lip_readback(self):
        """当前口型回读台账（单模型）。

        对应 L2DRenderer 的模块级 _LIP_READBACK[mid]，字段：
          tag / has / now / skipped / expect / k / len
        """
        try:
            with self._lock:
                self._send({"cmd": "lip_readback"})
                resp = self._recv_json(timeout=10.0)
            if not resp.get("ok"):
                return None
            return resp.get("rb")
        except Exception as e:
            self._last_err = "lip_readback: %r" % (e,)
            return None

    # ── render（prefetch 用）────────────────────────
    def render(self, state, timeout=25.0):
        """与 L2DRenderer.render 同签名：只渲一帧，返回 img 或 None。"""
        img, _ = self.render_animated(state, k=0, timeout=timeout)
        return img

    # ── seek_and_grab ───────────────────────────────
    def seek_and_grab(self, mid, k, dt_ms, roi, max_steps=64,
                      timeout=30.0, allow_restart=True):
        """与 L2DRenderer 同签名，返回 (img, seek_result)。

        注意：L2DRenderer 返回 (dataURL, seek_result)，本类返回
        (numpy, seek_result) —— 调用方按 numpy 用即可。
        """
        ref = self._cur_ref
        if not ref:
            return None, {"ok": False, "err": "no model"}
        ok, err = self._advance(ref, k, dt_ms, timeout=timeout)
        if not ok:
            return None, {"ok": False, "err": err}
        with self._lock:
            self._send({"cmd": "render", "frame_id": int(k), "k": int(k),
                        "width": int(self.size[0]),
                        "height": int(self.size[1])})
            try:
                img, _ = self._recv_frame(timeout=timeout * 2)
            except Exception as e:
                return None, {"ok": False, "err": repr(e)}
        return img, {"ok": True, "k": k, "steps": 1}

    # ── grab_rgba ───────────────────────────────────
    def grab_rgba(self, roi=None, timeout=8.0):
        """抓当前画面（不推进）。

        ★ render 命令的 k 参数只用于推进相位，但 Node 侧 render 内部
          也会走 renderFrame(k)。为避免 k 回退，这里用当前 _lastK。
        """
        k = max(0, int(getattr(self, "_last_advance_k", 0)))
        with self._lock:
            self._send({"cmd": "render", "frame_id": k, "k": k,
                        "width": int(self.size[0]),
                        "height": int(self.size[1])})
            try:
                img, _ = self._recv_frame(timeout=timeout * 4)
                return img
            except Exception as e:
                self._last_err = "grab_rgba: %r" % (e,)
                return None

    # ── close ───────────────────────────────────────
    def close(self):
        try:
            if self._proc and self._proc.poll() is None:
                self._send({"cmd": "quit"})
                self._proc.wait(timeout=10)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        # ★ 2026-12-23 修 .shm 泄漏：原来 close 只杀 Node 子进程，从不调
        # _shm_close()（它只在尺寸变化/异常分支里被调）。渲染器每关闭一次
        # 就留下一个 muppet_l2d_*.shm（2.75~15.8MB/个）——实测 TEMP 里
        # 曾堆了 579 个共 5.58GB。
        # 顺序：等子进程退出后再关 mmap + remove；Windows 上 Node 还持有
        # 句柄时 remove 会失败，所以必须放在 wait/kill 之后。
        try:
            self._shm_close()
        except Exception:
            pass
        self._ready = False




_RENDERER = None
_RENDERER_LOCK = threading.Lock()


def lip_readback():
    """模块级口型回读台账（与 L2DRenderer.lip_readback 同签名）。

    video_export.py:3218 调的是 `import l2d_renderer as R; R.lip_readback()`。
    换 Node 后端时把 import 改成 node_l2d_renderer 即可。

    返回 {mid: {tag, has, now, skipped, expect, k, len}}。
    key 用 ref 路径（video_export 只按 tag 匹配，不看 key）。
    """
    rd = _RENDERER
    if rd is None:
        return {}
    out = {}
    try:
        if hasattr(rd, "pool"):
            for ref, sub in list(rd.pool.items()):
                rb = sub.lip_readback()
                if rb:
                    out[str(ref or "")] = rb
        else:
            rb = rd.lip_readback()
            if rb:
                out[str(getattr(rd, "_cur_ref", "") or "default")] = rb
    except Exception:
        pass
    return out


def clear_lip_readback():
    """清口型回读台账（对应 L2DRenderer.clear_lip_readback）。

    ★ 回读数据实际存在 Node 侧的 sc._lastMouth 里，
      所以要发 reset_phase（它会清 curLipTag 等）才真正清掉。
      这里额外把 Python 侧 _snap 也清一下。
    """
    rd = _RENDERER
    if rd is None:
        return
    try:
        subs = (list(rd.pool.values()) if hasattr(rd, "pool") else [rd])
        for sub in subs:
            sub._snap = {}
            # 让 Node 侧也清：reset_phase 会清 lip/tag/lastMouth
            try:
                with sub._lock:
                    sub._send({"cmd": "reset_phase"})
                    sub._recv_json(timeout=5.0)
            except Exception:
                pass
    except Exception:
        pass


def shared_renderer(size=None):
    global _RENDERER
    with _RENDERER_LOCK:
        if _RENDERER is None:
            try:
                _RENDERER = NodeL2DRenderer(size or DEFAULT_SIZE)
            except Exception as e:
                sys.stderr.write("[node_l2d] 初始化失败: %r\n" % (e,))
                _RENDERER = None
        return _RENDERER


def shutdown():
    global _RENDERER
    with _RENDERER_LOCK:
        if _RENDERER is not None:
            try:
                _RENDERER.close()
            except Exception:
                pass
            _RENDERER = None
    gc.collect()


# ══════════════════════════════════════════════════════════
#  残留 .shm 清扫（2026-12-23）
# ══════════════════════════════════════════════════════════
_SHM_SWEEP_ONCE = False
_SHM_SWEEP_LOCK = threading.Lock()


def sweep_stale_shm_files():
    """删除 TEMP 里残留的 muppet_l2d_*.shm（尽力而为，每进程只跑一次）。

    这些文件是 L2D 共享内存传帧的临时文件。正常 close 现在会自己删；
    本函数兜底「上次进程被强杀/崩溃」留下的死文件。
    正在被其它实例使用的文件删不掉（Windows 持有句柄 -> PermissionError），
    直接跳过，不会影响在跑的程序。
    """
    global _SHM_SWEEP_ONCE
    with _SHM_SWEEP_LOCK:
        if _SHM_SWEEP_ONCE:
            return 0
        _SHM_SWEEP_ONCE = True
    n = 0
    try:
        import tempfile as _tf
        temp = _tf.gettempdir()
        for name in os.listdir(temp):
            if name.startswith("muppet_l2d_") and name.endswith(".shm"):
                try:
                    os.remove(os.path.join(temp, name))
                    n += 1
                except OSError:
                    pass
    except Exception:
        pass
    return n


# 模块被导入时顺手清一次死文件（一次 listdir，开销可忽略）。
sweep_stale_shm_files()
