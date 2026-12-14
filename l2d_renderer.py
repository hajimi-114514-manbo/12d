# -*- coding: utf-8 -*-
"""离屏 L2D 渲染器（v3.5.11）。

问题：导出视频里 Cubism2 立绘曾是剪影占位卡（用户报「保龄球模型」），
而**实时预览里是完整的**——因为预览走 WebGAL 运行时自带的
pixi-live2d-display（WebGL 真渲染），导出侧却没有渲染器可用（`.moc`
是专有格式，Python 无解析器）。

本模块复用 webgal_preview 那套已验证的机制（muppet:// scheme + 宿主页
stage_preview.html + PIXI.Application(preserveDrawingBuffer)），把
「推状态给页面显示」变成「推状态 + 抓一帧像素回来」，供导出逐帧取图。

关键实测结论（都踩过了）：
- QWebEngine 离屏 WebGL 可行：`move(-2000,-2000)+show()` 或正常 show
  都能真渲染并 grab；`WA_DontShowOnScreen` **不可用**（WebGL 不出图）。
- 宿主页的 PIXI.Application 已开 preserveDrawingBuffer，`view.grab()`
  能拿到完整合成结果——比 canvas.toDataURL 更稳（无需页面配合）。
- 必须等宿主页 `boot()` 完成（runtime 主包 + live2dPromise）再 loadModel，
  否则命令被丢弃。
- 同一进程只能有一个 QWebEngineView 在跑渲染，全程加锁。

对外 API：
    rd = shared_renderer()          # 进程级单例（懒创建）
    rd.ready()                      # runtime/SDK 是否就位
    ref = rd.register(model_dir)    # 注册模型目录 -> scheme 引用
    img = rd.render(state)          # {ref, layout, motion, expression, t}
                                    # -> (H,W,4) RGBA uint8 或 None
    rd.close()
"""
import os
import sys
import time
import json
import re
import threading

# v3.9.2 P0 埋点开关（模块级缓存，render_animated 每帧读这个 bool）。
# 拆出 seek / grab 两段，配合 pump.serve 的 render.total 定位
# 「WebEngine 是否随时间变慢」——GPT 要求的三段计时。
# 与 video_export._PROF_ON 同一个环境变量控制（MUPPET_EXPORT_PROFILE）。
try:
    import export_profiler as _REPF
    _RPROF_ON = bool(_REPF.enabled())
except Exception:
    _REPF = None
    _RPROF_ON = False

import numpy as np
import contextlib

_V_DIR = os.path.dirname(os.path.abspath(__file__))
if _V_DIR not in sys.path: sys.path.insert(0, _V_DIR)

# 默认画布：**必须与页面 STAGE_W×STAGE_H 同比例**
#
# v3.8.3（用户：「修一下立绘导出时会有边框截断问题」）：
# 原来是 (1080, 1920) 竖构图，而页面 stage_preview.html 的
# PIXI 缓冲是 STAGE_W×STAGE_H = 1280×720（16:9）。
# 视口 9:16 vs 缓冲 16:9 相差 3.16 倍比例 —— WebGL 缓冲被非等比
# 拉伸后再按容器尺寸 grab，立绘变形且**上下被切**。
#
# 实测证据（羽泽鸫 school_winter-2023，改前）：
#   grab 出来 1024×1024
#   立绘内容 y 83~1023 —— **距底边 0px**，下边缘 358 个像素非零
#   -> 脚部被硬切一条
#
# 改成 16:9（1280×720 的 1.5 倍 = 1920×1080，保持 16:9 且够清晰）。
# 舞台坐标仍按 STAGE_W/STAGE_H 归一化，比例一致就不会再变形。
DEFAULT_SIZE = (1920, 1080)

_RENDERER = None
_RENDERER_LOCK = threading.Lock()

# ══════════════════════════════════════════════════════════════════
#  后端选择（2026-12-12 新增）：QtWebEngine（默认）或 Node + headless-gl
# ══════════════════════════════════════════════════════════════════
#
# ## 为什么加这个开关
#
# Node 后端（node_l2d_renderer.py + model_pool.py）在 2026-12-12 的
# 真实导出对比中（workers=4，项目默认）：
#
#     TWE    69.12 s   230.4 ms/帧   渲染占 86.7%
#     NODE   25.81 s    86.0 ms/帧   渲染占 ~41%
#
#     -> 2.68x 快，画质 IoU 0.9990
#
# 但 Node 后端依赖 gl 原生模块（需预编译 .node）+ 把 live2d.min.js
# 放进 Node 环境运行（授权待核实），所以**默认仍是 TWE 后端**，
# 由环境变量开启。
#
# ## 取值
#
#     （未设/空）  -> node（v3.11.1 起默认，见下方崩溃记录）
#     twe          -> 强制 QtWebEngine（**已知会崩，仅兼容保留**）
#     node         -> 强制 Node；初始化失败**不自动回退**（便于暴露问题）
#     auto         -> 优先 Node，失败回退 twe
#
# ## 回退
#
#     set MUPPET_L2D_BACKEND=twe     回到 QtWebEngine（不推荐，见下）
#
# ## ★ v3.11.1：默认从 twe 改成 node（修「export.run 让进程消失」）
#
# 2026-12-14 用户报「调用 export.run 后主进程直接崩溃（连接被 reset，
# Studio 进程消失）」。用 CrashDumps 里的 minidump 定位到：
#
#     python.exe.7980.dmp  00:22:40  BREAKPOINT 0x80000003
#     python.exe.9436.dmp  00:21:37  BREAKPOINT 0x80000003
#     两者地址完全相同：Qt6WebEngineCore.dll + 0x492C1B3
#
# 也就是说：崩溃发生在 **QtWebEngine 内部**，不是 Python 异常，
# 所以「连接被 reset」而拿不到任何错误回包 —— 整个进程被带走了。
# export.run 走的是同进程渲染（wb._start_export -> 主线程预渲染 + 泵），
# 一旦 WebEngine 断言/崩，Studio 就没了。
#
# 同类崩溃还有两次（Qt6Gui / Qt6Quick 的 ACCESS_VIOLATION），
# 说明这套 WebEngine 在长时导出 + 多线程下的稳定性本来就成问题。
#
# Node 后端不走 WebEngine（独立 child_process + headless-gl），
# 从根上避开这条崩溃路径，且实测比 TWE 快 2.68x（画质 IoU 0.9990）。
# 所以默认切过去。要回到老行为：set MUPPET_L2D_BACKEND=twe
_L2D_BACKEND_RAW = str(
    os.environ.get("MUPPET_L2D_BACKEND", "") or "").strip().lower()
if _L2D_BACKEND_RAW in ("", "node", "gl", "native", "1", "true"):
    # v3.11.1：默认 node（空值也走 node）。
    # 注意：node 依赖 gl 原生模块 + live2d.min.js，缺任何一项
    # 由 _node_available() 在首次使用时判定并给出明确原因，
    # 不会静默失败（v3.11.0 已修过「silently fall back to TWE」）。
    L2D_BACKEND = "node"
elif _L2D_BACKEND_RAW in ("twe", "webengine", "qt"):
    L2D_BACKEND = "twe"
elif _L2D_BACKEND_RAW == "0" or _L2D_BACKEND_RAW == "false":
    L2D_BACKEND = "twe"
elif _L2D_BACKEND_RAW == "auto":
    L2D_BACKEND = "auto"
else:
    # 未知值：保守回退到 node（而不是 twe）—— twe 会崩，
    # 回退到一个会崩的后端没有意义。
    L2D_BACKEND = "node"

_NODE_RENDERER = None
_NODE_LOCK = threading.Lock()


# ══════════════════════════════════════════════════════════════════
# Node 后端模块的路径解析（v3.11.2，GPT 发版评审 P0-2）
# ══════════════════════════════════════════════════════════════════
#
# ## 为什么必须做
#
# 实测（2026-12-12）：
#     [l2d] Node 后端不可用: ModuleNotFoundError("No module named
#           'node_l2d_renderer'")
#     shared_renderer() = NoneType
#     -> pump 静默回退 TWE，用户以为在用 Node 其实是 TWE
#
# 根因：`node_l2d_renderer.py` 在 D:\scripts\temp\l2d_proto\python\，
# 不在 sys.path 里，只有手工 insert 的脚本才能用。
#
# ## 解析顺序（高 -> 低）
#
#   1. MUPPET_L2D_PY_DIR     显式指定目录
#   2. <项目目录>/l2d_native               （发行版布局）
#   3. <项目目录>/../l2d_proto/python      （开发机布局）
#   4. D:\scripts\temp\l2d_proto\python   （开发机固定路径，兜底）
#
# 找到含 node_l2d_renderer.py 的目录就加进 sys.path。
_NODE_PY_DIR_CACHE = {"dir": None, "cands": []}


def _ensure_node_py_dir():
    """把含 node_l2d_renderer.py 的目录加进 sys.path。返回该目录或 None。"""
    if _NODE_PY_DIR_CACHE["dir"]:
        return _NODE_PY_DIR_CACHE["dir"]
    cands = []
    v = str(os.environ.get("MUPPET_L2D_PY_DIR", "") or "").strip()
    if v:
        cands.append(v)
    here = os.path.dirname(os.path.abspath(__file__))
    cands += [
        # ★ v3.11.1：**仓库内布局**（首选，用于打包分发）
        # l2d_native/python/node_l2d_renderer.py
        # 原来只写了 l2d_native（少一层 python），导致打包后
        # 这里判「不存在」-> 落到开发机兜底路径 -> 用户机上找不到 -> 崩。
        os.path.join(here, "l2d_native", "python"),
        # 兼容：万一哪天把 python/ 拉平了
        os.path.join(here, "l2d_native"),
        # 开发机布局（相对 ../l2d_proto/python）
        os.path.join(here, "..", "l2d_proto", "python"),
        os.path.join(here, "..", "..", "scripts", "temp",
                     "l2d_proto", "python"),
        # 开发机固定路径（兜底，仅本机有效）
        r"D:\scripts\temp\l2d_proto\python",
    ]
    _NODE_PY_DIR_CACHE["cands"] = list(cands)
    for d in cands:
        try:
            d = os.path.abspath(d)
        except (OSError, TypeError):
            continue
        if not os.path.isdir(d):
            continue
        if not os.path.isfile(os.path.join(d, "node_l2d_renderer.py")):
            continue
        if d not in sys.path:
            sys.path.insert(0, d)
        _NODE_PY_DIR_CACHE["dir"] = d
        return d
    return None


def _node_available():
    """Node 后端能否加载。

    v3.11.2（GPT P0-2/P0-3）：比原来严格。

    原来只判 `import node_l2d_renderer` + `_find_script()`，
    现在再加：
      · 模块目录能被解析（_ensure_node_py_dir 成功）
      · live2d.min.js 能找到（_find_sdk 非 None）
      · gl 模块能被 Node 加载（由 smoke 缓存的结论决定，见下）

    注意：gl 的真实探测要起进程，太慢，所以这里**不跑 smoke**，
    只在真正 spawn 时由 renderer 自己报错。但至少保证前两项就位。
    """
    d = _ensure_node_py_dir()
    if not d:
        sys.stderr.write(
            "[l2d] Node 后端不可用: 找不到 node_l2d_renderer.py\n"
            "      候选目录: %s\n"
            "      请设 MUPPET_L2D_PY_DIR 指向该目录\n"
            % (_NODE_PY_DIR_CACHE.get("cands") or []))
        return False
    try:
        import node_l2d_renderer as _NLR
    except Exception as e:
        sys.stderr.write("[l2d] Node 后端不可用: import 失败 %r\n" % (e,))
        return False
    if not getattr(_NLR, "NodeL2DRenderer", None):
        sys.stderr.write("[l2d] Node 后端不可用: 缺 NodeL2DRenderer 类\n")
        return False
    try:
        script = _NLR._find_script()
    except Exception as e:
        sys.stderr.write("[l2d] Node 后端不可用: renderer.js 未找到 %r\n"
                         % (e,))
        return False
    if not script:
        sys.stderr.write("[l2d] Node 后端不可用: renderer.js 未找到\n")
        return False
    # SDK（live2d.min.js）
    try:
        sdk = _NLR._find_sdk() if hasattr(_NLR, "_find_sdk") else None
    except Exception:
        sdk = None
    if not sdk:
        # 兼容：老版本没有 _find_sdk，退回直接判已知路径
        lib = (r"D:\work\puppet\webgal_games\asset_library"
               r"\lib\live2d.min.js")
        if not os.path.isfile(lib):
            sys.stderr.write(
                "[l2d] Node 后端不可用: live2d.min.js 未找到\n"
                "      请设 MUPPET_L2D_SDK 或 MUPPET_L2D_ASSET_ROOT\n")
            return False
    return True


def node_diag():
    """Node 后端路径诊断（给 CLI / 日志用）。"""
    d = _ensure_node_py_dir()
    out = {"py_dir": d, "py_cands": _NODE_PY_DIR_CACHE.get("cands") or []}
    try:
        import node_l2d_renderer as _NLR
        out["script"] = (_NLR._find_script()
                         if hasattr(_NLR, "_find_script") else None)
        out["sdk"] = (_NLR._find_sdk()
                      if hasattr(_NLR, "_find_sdk") else None)
        if hasattr(_NLR, "l2d_paths"):
            pass
    except Exception as e:
        out["err"] = repr(e)[:200]
    return out


def _node_shared(size=None):
    """Node 后端单例（ModelPool：每个模型一个进程）。

    v3.11.2：**size 变化时重建**。

    原来只在首次创建时用 size，之后忽略 —— 于是导出 960x540 时
    L2D 仍按 1920x1080 渲染（多算 4 倍像素再缩小）。

    实测（GPU 已确认在用，见 l2d_gpu/split_timing）：
        1920x1080  readPixels 4.52 + 反预乘 4.16 + draw 1.62 = 10.88 ms
         960x540   readPixels 1.36 + 反预乘 0.75 + draw 1.67 =  4.30 ms
        -> 2.5x
    """
    global _NODE_RENDERER
    want = tuple(size) if size else DEFAULT_SIZE
    with _NODE_LOCK:
        if _NODE_RENDERER is not None:
            cur = getattr(_NODE_RENDERER, "size", None)
            if cur and tuple(cur) != tuple(want):
                # 尺寸变了：关掉旧的再建（重建只发生一次，可接受）
                sys.stderr.write(
                    "[l2d] 渲染尺寸 %s -> %s，重建渲染器\n"
                    % (cur, want))
                with contextlib.suppress(Exception):
                    _NODE_RENDERER.close()
                _NODE_RENDERER = None
        if _NODE_RENDERER is None:
            import model_pool as _MP
            _NODE_RENDERER = _MP.ModelPool(want)
        return _NODE_RENDERER


def _use_node():
    """当前是否走 Node 后端（已解析 auto）。"""
    if L2D_BACKEND == "node":
        return True
    if L2D_BACKEND == "auto":
        return _node_available()
    return False


def backend_info():
    """当前后端信息（诊断用）。"""
    d = {"backend": L2D_BACKEND, "raw": _L2D_BACKEND_RAW}
    if L2D_BACKEND != "twe":
        d["node_available"] = _node_available()
        d["use_node"] = _use_node()
    return d

# ══════════════════════════════════════════════════════════════════


# ---------------- 方案 B：姿态插值（Live2D 参数空间） ----------------
# 切 clip / 换表情时，页面在 beforeModelUpdate 里用「切换瞬间的姿态快照」把新
# 姿态按 smoothstep 拉过去 n 帧，从根上消除图像交叉溶解的双层半透明重影。
# 时长可用环境变量 MUPPET_POSE_MS 覆盖（0 = 关掉，退回硬切/纯图像淡入）。
POSE_MS = float(os.environ.get("MUPPET_POSE_MS", "400") or 0.0)

_POSE_PARAMS_BY_REF = {}
_MOC_PARAM_CACHE = {}
_MOC_PARAM_RE = re.compile(rb"PARAM_[A-Za-z0-9_]+")


def _moc_pose_params(model_dir):
    """从 Cubism2 模型目录的 model.json -> *.moc 里抽参数 id 名单。

    只读模型文件；异常或非 Cubism2 模型一律返回 []（页面侧就不做参数插值，
    自动退回原行为）。结果按 model.json 的 mtime 缓存。
    """
    try:
        p = str(model_dir or "").strip()
        if not p: return []
        if p.lower().startswith("file:"):
            from urllib.parse import urlparse, unquote
            from urllib.request import url2pathname
            p = url2pathname(unquote(urlparse(p).path))
            if len(p) > 2 and p[0] == "\\" and p[2] == ":":
                p = p[1:]
        p = p.replace("/", os.sep)
        if os.path.isdir(p): mj = os.path.join(p, "model.json")
        elif p.lower().endswith(".json"): mj = p
        else: return []
        if not os.path.isfile(mj): return []
        key = (os.path.normcase(os.path.abspath(mj)), os.path.getmtime(mj))
        if key in _MOC_PARAM_CACHE: return _MOC_PARAM_CACHE[key]
        with open(mj, "r", encoding="utf-8") as f:
            d = json.load(f)
        rel = str((d or {}).get("model") or (d or {}).get("file") or "")
        if not rel.lower().endswith(".moc"):
            _MOC_PARAM_CACHE[key] = []
            return []
        moc = os.path.join(os.path.dirname(mj), rel.replace("/", os.sep))
        if not os.path.isfile(moc):
            _MOC_PARAM_CACHE[key] = []
            return []
        with open(moc, "rb") as f: raw = f.read()
        names = sorted({m.decode("ascii", "ignore")
                        for m in _MOC_PARAM_RE.findall(raw)})
        _MOC_PARAM_CACHE[key] = names
        return names
    except Exception:
        return []



def _qt_imports():
    from PySide6.QtCore import Qt, QTimer, QEventLoop, QBuffer, QByteArray, \
        QIODevice
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication, QWidget
    return Qt, QTimer, QEventLoop, QBuffer, QByteArray, QIODevice, QImage, \
        QApplication, QWidget


# v3.7.3 渲染侧口型回读台账：mid -> {tag,has,now,skipped,expect,k}
# 只在下发/切换口型表后的那一帧采一次（一次 JS 往返），供导出侧
# video_export._lip_check_warn 做「页面到底有没有按我们的表画嘴」的校验。
_LIP_READBACK = {}
_LIP_READBACK_LOCK = threading.Lock()


def lip_readback():
    """返回回读台账快照（导出侧只读，加锁复制）。

    2026-12-12：按 `MUPPET_L2D_BACKEND` 分派 —— Node 后端有自己的台账。
    """
    if _use_node():
        r = _NODE_RENDERER
        if r is not None:
            try:
                return r.lip_readback()
            except Exception:
                pass
        return {}
    with _LIP_READBACK_LOCK:
        return {k: dict(v) for k, v in _LIP_READBACK.items()}


def clear_lip_readback():
    """清口型回读台账（2026-12-12：按后端分派）。"""
    if _use_node():
        r = _NODE_RENDERER
        if r is not None:
            with contextlib.suppress(Exception):
                r.clear_lip_readback()
        return
    with _LIP_READBACK_LOCK:
        _LIP_READBACK.clear()


def hard_reset_for_segment(mid=None):
    """把渲染器的「已加载状态」全部作废，让下一次 render_animated 走全新加载。

    v3.9.2（分段拼接一致性修复）背景：

        页面 seek(k) 的语义是「从当前 s.k 走到 k+1」，**不是**「定位到第 k 步」。
        而 s.k 是页面内本进程的累计步号。于是三条路径的物理历史不同：

            连续渲染  -> s.k 已很大 -> seek(k) 判定回拖 -> _restartMotion
            分段跳步  -> s.k=0      -> 直接走到 k+1
            resetPhase-> s.k=0 但 elapsedTime/vclock.t 没归零

        实测（test_planA_reload.py，roi 固定排除框抖动）：
            A 首次加载 + seek(43)              e8409ae58c698301  (791,494)
            B 走到343 + clearModel+重载 + seek(43)  e8409ae58c698301  (791,494)  <- 与 A 逐位相同
            C 走到343 + 直接回拖 seek(43)        23dbb8020c8116aa  (884,746)  <- 形状都不同

        **结论：clearModel + 重载 + 走 k 步 == 首次加载（逐位相同）。**
        所以每段起点做一次「硬复位」，分段产物就能与整片一致。

    本函数只清 Python 侧的状态表（真正的 clearModel 命令由 pump 发）：
        _sig_by_mid      -> 让 fresh 判定为真 -> 重新 loadModel
        _lip_sig_by_mid  -> 让口型表重新下发（模型都重建了，旧表指纹无意义）
        _manual_on 保持不动（段内仍需手动时钟）

    mid=None 时清全部 slot。返回被清的 slot 数。
    """
    n = 0
    try:
        with _RENDERER_LOCK:
            rd = _RENDERER
            if rd is None:
                return 0
        with rd._lock:
            if mid is None:
                n = len(rd._sig_by_mid)
                rd._sig_by_mid.clear()
                rd._lip_sig_by_mid.clear()
                with contextlib.suppress(Exception):
                    rd._lip_pend.clear()
            else:
                if rd._sig_by_mid.pop(mid, None) is not None:
                    n += 1
                rd._lip_sig_by_mid.pop(mid, None)
                with contextlib.suppress(Exception):
                    rd._lip_pend.pop(mid, None)
    except Exception:
        return 0
    return n


# ---------------- v3.7.5 取像素通道的实测记录（**结论：保持同步 PNG**）----
# 导出逐帧动画时渲染泵是唯一瓶颈（实测 239s 工程：导出 123.7 s，其中
# 泵服务 6212 帧 × 18.7 ms = 116 s，占 94%）。泵每帧 18.7 ms =
#   seek 3.55 ms（WebGL 渲染，必须主线程，无法挪走）
# + grab_rgba 13.56 ms（取像素，其中页面侧 toDataURL('image/png') 编码 7.9 ms）
# + 泵/队列开销 ~1.6 ms
#
# 试过把「取像素」整块搬到 Web Worker 后台（页面复用 2D canvas 取原始
# RGBA 字节 -> Worker 压缩 -> 回传），结论是**反而更慢，已回退**：
#   · Worker + deflate（无损，像素 maxdiff=0）：Worker 内压缩约 20 ms/帧
#     （deflate 比 PNG 慢），主线程虽只占 2 ms，但导出线程必须**等这一帧
#     的像素**才能继续合成 -> 整片 116 s 变成 159 s（泵 53.5 -> 39.0 fps）。
#   · Worker + convertToBlob('image/png')：约 15 ms/帧，且 OffscreenCanvas
#     颜色空间转换有损（3 个像素差 1），破坏「导出逐位可复现」。
#   · WebP 21-33 ms、JPEG 11.9 ms（且有损）、原始 RGBA 字符串直传 20.6 ms。
#   => PNG 编码放主线程反而是最快的，**保留原路径**。
# 真正的提速点在别处：编码档可选（avc1 快 42%）与合成侧缓存。


# v3.8.4（用户 2026-12-06：「立绘是会运动的,动起来就容易被裁」）：
# 动图 roi 的留白。**必须覆盖整段动作的最大摆幅** —— 因为 roi 是
# 「k=0 定框、整段沿用」（为保证导出逐位可复现，不能逐帧重算框）。
#
# 实测（grab 整张 canvas 逐帧量像素范围，对照 k=0 帧）：
#   爱音   anon/nf01          左+0  右+6  上+1  下+0
#   爱音   anon/surprised01   左+36 右+30 上+1  下+0
#   爱音   anon/smile01       左+44 右+7  上+4  下+0
#   爱音   anon/shame01       左+0  右+0  上+6  下+0
#   羽泽  tsugumi/serious     左+16 右+15 上+2  下+0
#   羽泽  tsugumi/surprised   左+38 右+15 上+14 下+0
#   羽泽  tsugumi/smile       左+71 右+85 上+17 下+0
#
# 最大 85px。原来用 24（只够发丝/呼吸）-> 动作一展开就切。
# 取 96：85 的上限 + 11 余量（覆盖未测过的模型/动作）。
#
# 代价：立绘区四周多 ~72px 透明边，成片里人物略小
# （_paste_prep 的缩放基准来自整图尺寸，多 144px 见方约缩 3~4%）。
# 若要补偿，把 FIG_LAYOUT_SCALE 从 0.85 往上调。
ROI_MARGIN = 96


class L2DRenderer(object):
    """离屏逐帧渲染 Carnism2 立绘。线程安全（内部串行化）。"""

    def __init__(self, size=DEFAULT_SIZE):
        self._size = (int(size[0]), int(size[1]))
        self._lock = threading.RLock()
        self._view = None
        self._preview = None          # webgal_preview.WebPreviewView
        self._ready = False
        self._booted = False
        self._boot_wait = 0.0
        self._last_err = ""
        self._renders = 0
        # v3.9.3 P0 埋点：最近一次抓图的 PNG 字节数（_decode_dataurl 写）。
        # 用于判断「grab 变慢是 ROI 变大，还是同样面积下编码/传输退化」。
        self._last_png_bytes = 0
        self._reloads = 0           # 重载+重走次数（ring 盖不住/回拖才触发）
        self._manual_on = None      # 页面手动时钟的本地镜像（幂等用）
        self._last_ms = 0.0
        self._last_sig = None         # 上次 (ref, motion, expression) 签名
        # 手动时钟下每个 slot 已推到的状态签名（render_animated 用，
        # 同签名不再重发 loadModel/playMotion，省 3-4 次 JS 往返）
        self._sig_by_mid = {}
        # v3.8.7：mid -> 上一次已下发过「动作/表情切换指令」的状态签名。
        # 为什么需要：页面侧 playMotion / setExpression **各自**会调一次
        # _poseArm 拍姿态快照。并发导出时同一处切换会被拆成多个 job 重复
        # 携带 motion_switch，导致快照被反复重拍、一次平滑插值被打成多段
        # （实测切换帧帧差 3.558 vs 中位 0.339 = 10.5 倍顿跳）。
        # 记下「已经为哪个签名下发过切换」，同签名就不再重复下发。
        self._mswitch_done = {}
        # v3.7.3 口型表签名：mid -> (lip_tag, 表长)。
        # 为什么必须单独记：同一 model_path 在**整条时间线上共用一个 slot**，
        # 相邻 clip 换台词但 ref/motion/expression 一模一样时，原来只有
        # fresh 分支才下发 setLip —— 新 clip 会继续用上一个 clip 的表，
        # 按 clip 内偏移去取就整体错位/越界（projects.mp4 465.7s 起嘴定死）。
        self._lip_sig_by_mid = {}
        # mid -> {"tag","vals","k","gain"}：刚下发过表，下一帧顺手回读页面
        # 的 lipNow / lipHookStat，供导出侧做「渲染侧回读校验」。
        self._lip_pend = {}

    # ---------------- 初始化 ----------------
    def ready(self):
        """runtime + live2d SDK 是否就位（不建窗口，纯静态检查）。"""
        try:
            import webgal_preview as WP
            return bool(WP.available()) and bool(WP.runtime_ready())
        except Exception:
            return False

    def _ensure_view(self):
        """懒建离屏 WebPreviewView（移出屏幕，不打扰用户）。"""
        if self._preview is not None: return True
        try:
            import webgal_preview as WP
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance()
            if app is None: return False
            # 复用预览视图：它把 scheme/宿主页/WebChannel 都装好了
            self._preview = WP.WebPreviewView()
            v = self._preview
            # 移出屏幕（实测 WA_DontShowOnScreen 会让 WebGL 不出图）
            v.resize(self._size[0], self._size[1])
            v.move(-20000, -20000)
            v.show()
            self._view = v
            return True
        except Exception as e:
            self._last_err = "ensure_view: %r" % (e,)
            self._preview = None
            return False

    def _wait(self, cond, timeout):
        """等条件成立（渲染/页面加载都是异步的）。

        v3.8.7：改用分片等待，不再开嵌套 QEventLoop。
        原来 loop.exec() 会把主线程「接管」一段时间，多层嵌套时
        （泵 tick -> render_animated -> grab -> _js/_wait）
        外层预算要等内层全返回才检查，实测能假死 6 秒以上。
        现在每 5ms 让出一次，GUI 全程可用。
        """
        return self._pump_until(cond, timeout)

    def _bootn(self, timeout=25.0):
        """等宿主页 module script 求值完成（命令入口 __muppetOnCmd 出现）。

        实测：页面 loadFinished 后 module 还需 ~1-2s 才把 __muppetOnCmd 挂上
        （runtime 主包 body 很大）；检测太早会误判"未就绪"（我踩过）。
        """
        if self._booted: return True
        if not self._ensure_view(): return False
        t0 = time.time()
        self._preview.start()
        ok = self._wait(lambda: self._api_ready(), timeout)
        self._booted = ok
        self._boot_wait = time.time() - t0
        if not ok: self._last_err = "boot timeout (%.1fs)" % self._boot_wait
        return ok


    # v3.8.7：可中断等待（消 GUI 假死）。
    #
    # 为什么不用 QEventLoop().exec()：
    #   嵌套事件循环会在等待期间**接管**主线程，但它只服务于
    #   「当前层关心的事件」。GUI 的鼠标/重绘虽然也能收到，
    #   可是多层嵌套（L0->L1->L2->L3->L5）时，每层退出条件不同，
    #   外层 12ms 的 tick 预算要等内层全部返回才检查 —— 实测卡 6 秒。
    #
    # 改用 processEvents 分片等待：
    #   · 每片 5ms，逐片检查条件
    #   · 主线程在每个 5ms 边界都有机会处理别的队列
    #   · 到点立刻返回，不再依赖嵌套循环的退出时机
    @staticmethod
    def _pump_until(cond, timeout, slice_ms=5):
        """分片等待 cond() 变真。返回是否在超时前成立。

        v3.8.7 修正（重要）：**必须用带 maxTime 的 processEvents**。

        原来写的是 pp.processEvents()（无参）—— 它的语义是「处理当前
        待办的**所有**事件」，没有超时。WebEngine 的事件处理器会不断产生
        新事件，于是它一直不返回，循环体永远回不到 deadline 检查。
        实测表现为：_pump_until 明明有 timeout，却把主线程卡死 20+ 分钟。

        py-spy 抓到的栈（两次完全一致）：
            _pump_until (l2d_renderer.py:270)  <- app.processEvents()
            _js -> grab_rgba -> _grab_ready -> render_animated
            -> L2DAnimPump._serve -> _tick

        这是我在 afe280f 引入的**回归** —— 改造前用 QEventLoop().exec()
        至少还受 singleShot(timeout, quit) 控制，改成无参 processEvents
        反而彻底失去了超时能力。

        现在双保险：
          ① processEvents(flags, maxTime) —— 每次最多占 slice_ms 毫秒
          ② 循环次数硬上限 —— 即使 processEvents 骗人，也不会死循环

        == v3.10.0 实测：不要动这个 sleep ==

        曾试图「去掉 processEvents 之后多余的 sleep，并把 slice 降到 1 ms」，
        微基准确实快 40%（单次 JS 往返 17.16 -> 10.22 ms），但**完整导出只快 4%**，
        而**单独去掉 sleep（slice 仍 5）反而慢 25%**：

            A 原实现（slice5+sleep）   18.25s
            B 只去 sleep（slice5）     31.8s   <- 慢 25%
            C 都改（slice1 无 sleep）  17.55s  <- 快 4%

        原因：	ime.sleep 是**让出 CPU 给 WebEngine 渲染线程**的必要手段。
        slice=1 时 processEvents 频繁轮询、天然让出，所以不需要额外 sleep；
        但 slice=5 时如果不 sleep，WebEngine 会被 Python 侧的轮询饿死。

        结论：4% 的收益不值得动这个时序敏感的循环，**保持原样**。
        """
        try:
            from PySide6.QtWidgets import QApplication
            from PySide6.QtCore import QEventLoop as _QEL
            from PySide6.QtCore import QCoreApplication
        except Exception:
            return bool(cond())
        app = QApplication.instance()
        bud = max(0.0, float(timeout))
        t0 = time.time()
        deadline = t0 + bud
        # 硬上限：按 slice 算的轮数 × 3 倍余量（防止 processEvents 内部
        # 耗时远超 slice 但条件始终不成立时无限转）
        max_iters = int(bud / max(0.001, slice_ms / 1000.0)) * 3 + 16
        _slice = max(1, int(min(slice_ms, 5)))
        it = 0
        while True:
            if cond():
                return True
            if time.time() >= deadline:
                return False
            it += 1
            if it > max_iters:
                return bool(cond())
            if app is not None:
                # **带 maxTime**：最多处理 _slice 毫秒就返回，绝不无限阻塞
                try:
                    app.processEvents(
                        _QEL.ProcessEventsFlag.AllEvents, _slice)
                except TypeError:
                    # 老 Qt 不支持 maxTime 重载 -> 退回 processEvents()，
                    # 但靠 max_iters 兜底，不会无限循环
                    app.processEvents()
            time.sleep(_slice / 1000.0)

    def _js(self, code, timeout=6.0):
        """同步执行 JS 并拿回结果（阻塞式，导出逐帧要用）。"""
        if self._preview is None: return None
        Qt, QTimer, QEventLoop, *_ = _qt_imports()
        # WebPreviewView 内部真正的 QWebEngineView 是 .view（见 grab_shot）
        wv = getattr(self._preview, "view", None)
        page = wv.page() if wv is not None else None
        if page is None:
            self._last_err = "_js: no page"
            return None
        box = {"v": None, "done": False}

        def cb(res):
            box["v"] = res
            box["done"] = True

        try:
            page.runJavaScript(code, cb)
        except Exception as e:
            self._last_err = "_js: %r" % (e,)
            return None
        # v3.8.7：分片等待，不再开嵌套 QEventLoop。
        # 主线程每 5ms 让出一次，GUI 不会因为等 JS 回调而假死。
        self._pump_until(lambda: box["done"], timeout)
        if not box["done"]:
            self._last_err = "_js: timeout %.1fs" % float(timeout)
        return box["v"]

    def _api_ready(self):
        """宿主页命令入口是否就绪（module script 已求值）。"""
        r = self._js("(function(){try{return !!(window.__muppetOnCmd);}"
                     "catch(e){return false;}})()", timeout=2.0)
        return bool(r)

    # ---------------- 模型注册 ----------------
    def register(self, model_dir):
        """注册模型目录 -> scheme 引用（如 model/ab12cd34/relative/dir）。

        v3.8.11：**先解析相对路径**（2026-12-04 用户报「相对路径问题好像没修」）。

        为什么这里也要解析：`video_source.PuppetSource` 和 `open_source`
        已经能认相对路径了，但**渲染器是另一条独立的链路** ——
        预览/导出实际调的是 `pump.request()` -> `render_animated()`
        -> 需要先 `register(path)` 拿到页面 scheme 引用，而这里原来
        直接把 model_dir 原样丢给 `register_model_dir`，相对路径会
        注册失败（返回 None）-> 上层回落剪影/空图。

        实测（projects\3话）：json 里 FIG 轨存的是
            figure/anon/school_winter-2023
            figure/tomori/school_winter-2023
        都是 WebGAL 风格相对路径。`video_source._resolve_asset_path`
        能把它们正确解析成素材库绝对路径，但渲染器这条链没走那个函数，
        所以画面上立绘仍然不出现。
        """
        if self._preview is None and not self._ensure_view(): return None
        try:
            import video_source as _VS
            _resolved = _VS._resolve_asset_path(model_dir)
        except Exception:
            _resolved = model_dir
        try:
            ref = self._preview.register_model_dir(_resolved)
            if ref:
                # 方案 B：顺手把该模型的参数 id 名单备好（Cubism2 的 moc 里是
                # 明文 PARAM_*，抽一次缓存住），loadModel 时下发页面做姿态插值。
                # 抽不到就下发 []，页面自动降级为不插值（等价旧行为）。
                _POSE_PARAMS_BY_REF[ref] = _moc_pose_params(_resolved)
            return ref
        except Exception as e:
            self._last_err = "register: %r" % (e,)
            return None

    # ---------------- 渲染 ----------------
    def _cmd(self, env, timeout=8.0):
        """发一条命令信封并拿回页面返回值（seek / setManualClock 有返回）。

        宿主页 `__muppetOnCmd` 只对这些新命令回传结果，其余返回
        undefined；这里统一 JSON.stringify 后回传再解析，避开
        QJsonValue 的类型分歧（runJavaScript 对 object 的转换不稳定）。"""
        js = ("(function(){try{"
              " var r=window.__muppetOnCmd(JSON.stringify(%s));"
              " return (r===undefined||r===null) ? '' : JSON.stringify(r);"
              "}catch(e){return 'ERR:'+(e&&e.message||e);}})()"
              % json.dumps(env))
        r = self._js(js, timeout=timeout)
        if not isinstance(r, str): return {"err": "no_return"}
        if r.startswith("ERR:"):
            self._last_err = r[:200]
            return {"err": r[4:][:200]}
        if not r: return {}
        try:
            return json.loads(r)
        except Exception as e:
            self._last_err = "cmd json: %r %s" % (e, r[:120])
            return {"err": "bad_json"}

    def _apply_state(self, ref, mo, ex, mid, timeout=25.0, lip=None,
                     lip_fps=30.0, lip_gain=1.0, lip_tag=""):
        """把 (模型, 动作, 表情[, 口型]) 推到页面 slot `mid` 并等模型真正进场。

        render() 与 render_animated() 共用（原先内联在 render 里）。
        居中 + scale=1：让模型以自身尺寸铺在透明舞台中间，输出即本体，
        真正的 layout 交回导出侧的 _paste_rgba 应用。

        v3.6.4：lip 是**开口度序列**（list[float]，按片段内帧序）。
        传了就先下发 setLip，之后 seek 每步都会按 k 取一帧写进嘴部参数；
        不传则解除绑定（回到「不控嘴」，由模型自己的动作/物理决定）。
        表要在这里下发而不是每帧发：序列可能几千个 float，逐帧发会拖死
        IPC（每帧一次 JSON 往返）。
        """
        cmds = [
            {"cmd": "loadModel", "args": {"modelId": mid, "modelRef": ref,
                                     "poseParams": _POSE_PARAMS_BY_REF.get(ref) or []}},
            {"cmd": "setTransform", "args": {"modelId": mid, "x": 0.5,
                                             "y": 0.5, "scale": 1.0,
                                             "rot": 0.0}},
        ]
        if mo:
            cmds.append({"cmd": "playMotion",
                         "args": {"modelId": mid, "name": mo, "fadeMs": POSE_MS}})
        if ex:
            cmds.append({"cmd": "setExpression",
                         "args": {"modelId": mid, "name": ex, "fadeMs": POSE_MS}})
        if lip:
            cmds.append({"cmd": "setLip",
                         "args": {"modelId": mid, "vals": list(lip),
                                  "fps": float(lip_fps),
                                  "gain": float(lip_gain),
                                  "tag": str(lip_tag or "")}})
        elif lip_tag and self._lip_sig_by_mid.get(mid):
            # 换了 clip 且新 clip 没有台词（lip=None）：必须**显式解除**，
            # 否则页面还挂着上一个 clip 的表，按新 clip 内偏移去取就是错位的嘴。
            cmds.append({"cmd": "setLip",
                         "args": {"modelId": mid, "vals": [],
                                  "fps": float(lip_fps),
                                  "gain": float(lip_gain),
                                  "tag": str(lip_tag or "")}})
        js = (
            "(function(){\n"
            " try{\n"
            "  var cs = %s;\n"
            "  for (var i=0;i<cs.length;i++){"
            "window.__muppetOnCmd(JSON.stringify(cs[i]));}\n"
            "  return 'ok';\n"
            " }catch(e){ return 'ERR:'+(e&&e.message||e); }\n"
            "})()" % json.dumps(cmds)
        )
        r = self._js(js, timeout=timeout)
        if isinstance(r, str) and r.startswith("ERR:"):
            self._last_err = r
            return False
        deadline = time.time() + max(8.0, timeout - 2.0)
        while time.time() < deadline:
            if self._model_ready(mid): return True
            self._wait(lambda: False, 0.15)
        self._last_err = "model wait timeout (%s)" % mid
        return False

    def _set_expression(self, mid, ex, keep_phase=True, timeout=8.0):
        """只换表情：补发一条 setExpression，**不重载模型、不清 roi**。

        方案 C 的落点。页面侧 setExpression 收到 keepPhase=True 时只改表情
        权重，不写 s.k、不 _resetClock —— 相位（elapsedTime）保持连续，
        动作/呼吸/物理因此不会「归零再起步」。

        ex 为空串 = 清空表情（回到模型默认脸），走页面侧 resetExpression。

        v3.7.18：**恢复 SDK 原生渐变**。v3.7.15~17 为了「消灭表情残留」把
        表情改成硬切（instant），实际把预览里自然的交叉淡化一并砍掉了 ——
        用户明确要求「动作过渡和表情自然过渡要有」。机制核查（bundle
        index.es 的 MotionQueueManager.startMotion）：新条目进场时会给所有
        旧条目重设 fadeOut = 模型定义的 expressionFadingDuration（Cubism2
        默认 500ms），因此旧条目权重 1→0、新条目 0→1，是真正的交叉淡化，
        **mult 类参数不会连乘**。之前测到的「13 帧残留」就是这 500ms 的
        渐变本体（30fps ≈ 15 帧），不是缺陷。
        """
        r = self._cmd({"cmd": "setExpression", "args": {
            "modelId": mid, "name": str(ex or ""), "fadeMs": POSE_MS,
            "keepPhase": bool(keep_phase)}},
            timeout=timeout)
        if r.get("err"):
            self._last_err = "setExpression: %s" % r["err"]
            return False
        return True

    def _lip_mark_pending(self, mid, tag, k, n):
        """登记「口型表已下发、等高值帧回读」的待验记录。

        v3.7.4：没有这条记录，导出侧没法区分「表压根没到页面」（真故障）
        与「表在手上、只是在等第一个有开口度的帧」（静音前奏长的 clip，
        如 c21 前 21s 全 0）。两者混为一谈就会误报 LIPWARN。
        """
        with _LIP_READBACK_LOCK:
            _LIP_READBACK[mid] = {"tag": str(tag or ""),
                                  "has": None, "now": None, "skipped": None,
                                  "expect": None, "expect1": None,
                                  "k": (int(k) if k is not None else 0),
                                  "len": int(n or 0), "pending": True}

    def _set_lip(self, mid, lip, lip_fps, lip_gain, tag="", timeout=10.0,
                 k=None):
        """只重下发口型表（不动模型/动作/表情），并登记回读探针。

        v3.7.3 新增：同一 ref 连续多个 clip 共用 slot 时，动作与表情都可能
        不变，只有台词变了 —— 这时既不走 loadModel 也不走 playMotion，
        旧代码里 setLip 只在 fresh 分支发，页面就一直用上一个 clip 的表。
        """
        vals = list(lip) if lip else []
        r = self._cmd({"cmd": "setLip",
                       "args": {"modelId": mid, "vals": vals,
                                "fps": float(lip_fps),
                                "gain": float(lip_gain),
                                "tag": str(tag or "")}}, timeout=timeout)
        if r.get("err"):
            self._last_err = "setLip: %s" % r["err"]
            return False
        self._lip_sig_by_mid[mid] = (str(tag or ""), len(vals))
        # v3.7.4：表一下发就登记一条「已落地待验」记录（见 _lip_mark_pending）。
        self._lip_mark_pending(mid, tag, k, len(vals))
        if vals and k is not None:
            self._lip_pend[mid] = {"tag": str(tag or ""), "vals": vals,
                                   "k": int(k), "gain": float(lip_gain)}
        else:
            self._lip_pend.pop(mid, None)
        return True

    def _lip_probe(self, mid, timeout=6.0):
        """回读页面口型证据（hasLip / lipNow / lipHookStat），供回读校验。

        只读，不写任何参数；失败返回 None，绝不影响出图。
        """
        try:
            r = self._js("(function(){ try{ var f=window.__muppetClock;"
                         " if(!f) return ''; return JSON.stringify("
                         "f(%s)); }catch(e){ return ''; } })()"
                         % json.dumps(mid), timeout=timeout)
        except Exception:
            return None
        if not r:
            return None
        try:
            return json.loads(r) if isinstance(r, str) else r
        except Exception:
            return None

    def render(self, state, timeout=25.0):
        """渲染一帧 -> (H,W,4) RGBA uint8；失败 None。

        state = {ref, layout, motion, expression, t, stage}
        产物约定（**为了能直接喂导出侧的 _paste_rgba**）：
        - 输出**透明底、未应用 layout 的立绘本体**：stage 里模型被居中、
          按立绘自身宽高铺满，导出的 layout（x/y/scale/rot）由 _paste_rgba
          再应用一次（与占位卡/图片源同一条路径，语义统一）。
        - 因此这里传的 layout 恒为「居中、scale=1、rot=0」，真正的位置
          变换交回导出侧。

        v3.6.4 **确定性修复**（实测驱动的重构，别退回自动时钟）：
        原来这里不开手动时钟，模型挂 Ticker.shared 吃墙上时间 ——
        连续抓 6 次同一参数，画面尺寸会一路 333→332→331→330 地漂，
        逐次 maxdiff=255。那意味着：
          · 呼吸/眨眼/发丝物理在两次抓图之间推进了
          · 任何像素级验证都无法归因（分不清是参数变了还是渲染在动）
          · 导出重复跑同一帧会得到不同结果
        现在改为：开手动时钟 → 每帧 seek 到**同一相位**（k 由 state.t
        决定，默认 0）→ 抓图。同一 state 永远同一画面。
        """
        with self._lock:
            if not self._bootn(): return None
            ref = state.get("ref") or ""
            if not ref: return None
            mid = state.get("modelId") or ("m%d" % (abs(hash(ref)) % 997))
            mo = str(state.get("motion") or "")
            ex = str(state.get("expression") or "")
            lip = state.get("lip")
            # 先接管时钟：之后画面只按 seek 的相位走，不吃墙上时间
            if not self.set_manual(True):
                return None
            sigc = (ref, mo, ex, id(lip) if lip else None,
                    self._lip_sig_of(lip))
            fresh = self._sig_by_mid.get(mid) != (ref, mo, ex)
            if fresh or sigc != self._last_sig:
                if not self._apply_state(ref, mo, ex, mid, timeout, lip=lip,
                                         lip_fps=state.get("lip_fps") or 30.0,
                                         lip_gain=state.get("lip_gain") or 1.0):
                    return None
                if fresh:
                    self._sig_by_mid[mid] = (ref, mo, ex)
                self._last_sig = sigc
                # 首帧宽限：纹理上传是异步的，立刻 render 会拿到空画布
                self._wait(lambda: False, 0.05)
            # 固定相位：k 由 state 给（静止渲染恒 0），dt 用帧时长
            k = int(state.get("k") or 0)
            dt_ms = float(state.get("dt") or (1000.0 / 30.0))
            r = self.seek(mid, k, dt_ms, 64)
            if r.get("err"):
                self._last_err = "render seek: %s" % r["err"]
                return None
            # 口型已由宿主页 _bindLip 挂在 internalModel 的 beforeModelUpdate
            # 事件上写入（动作结算后、coreModel.update() 烘焙前），seek 内部的
            # render 会触发钩子。这里**不再**显式写嘴——seek 之后再写会在
            # 帧尾留下脏参数（下一帧 loadParam 才还原），且旧的
            # __muppetSetMouth 顺序是为「无钩子」架构设计的，与钩子叠加会
            # 互相干扰。
            t0 = time.time()
            img = self._grab_ready(None)
            self._renders += 1
            self._last_ms = (time.time() - t0) * 1000.0
            if img is None: return None
            return self._autocrop(img)

    @staticmethod
    def _lip_sig_of(lip):
        """口型表的轻量指纹（只取几个点，别每次哈希整个列表）。"""
        if not lip:
            return None
        try:
            n = len(lip)
            if n == 0:
                return None
            return (n, round(float(lip[0]), 3),
                    round(float(lip[n // 2]), 3),
                    round(float(lip[-1]), 3))
        except Exception:
            return None

    def _write_mouth(self, mid, v, advance=False):
        """把开口度 v 写进页面 slot `mid` 的嘴部参数（并重画）。

        必须走页面内函数：宿主页是 `<script type="module">`，里面的
        slots / coreModel 都是模块私有，外部 runJavaScript 在全局作用域，
        直接写会报 "slots is not defined"（实测踩了很多次）。

        advance=False（默认）**不推进动作相位** —— 导出要求同一 k 永远
        同一画面。开 advance 会让页面 update 一次、elapsedTime 累积，
        实测连续 5 次同参数画面每次差 255。实测不 update 也能让画布吃
        到新参数（maxdiff=255），所以导出走默认。
        """
        return self._js(
            "(function(){try{"
            " var r = window.__muppetSetMouth(%s, %s, %s);"
            " return r ? JSON.stringify(r) : '';"
            "}catch(e){return 'ERR:'+(e&&e.message||e);}})()"
            % (float(v), json.dumps(mid),
               "false" if not advance else "true"), timeout=8.0)

    # ---------------- 逐帧动画（手动时钟，导出泵用） ----------------
    def set_manual(self, on):
        """开/关页面手动时钟。

        开 = 所有模型 `autoUpdate=false`（脱离 Ticker.shared 的墙上时间）
        + app.ticker 暂停，时间只能由 `seek` 推进；关 = 交还给墙上时钟
        （预览的正常播放语义）。

        **为什么非要做**：导出吞吐远高于实时（实测 100fps+），模型若继续
        吃墙上时间，成片里的呼吸/眨眼会被压缩成快进——画面在动但动得不对。
        宿主页原有的 setPaused 只关 app.ticker，**管不住模型时间**（模型
        的 onTickerUpdate 挂在 Ticker.shared 上，见 bundle），所以必须
        单独有这条。"""
        with self._lock:
            if on and not self._bootn(): return False
            if self._manual_on == bool(on):
                return True        # 幂等：连 JS 往返都省掉（页面侧同样有
                                   # noop 保护，防止把相位重置成 0）
            r = self._cmd({"cmd": "setManualClock", "args": {"on": bool(on)}})
            if r.get("err"):
                self._last_err = "set_manual: %s" % r["err"]
                return False
            self._manual_on = bool(on)
            if not on:
                self._sig_by_mid.clear()        # 退出手动：slot 状态作废，防脏签名
                # v3.7.3：口型表签名同步作废 —— 页面 lipTable 还在，但相位
                # 基准已换（不再是导出逐帧泵），留着签名会挡掉重下发
                self._lip_sig_by_mid.clear()
                self._lip_pend.clear()
            return True

    def seek(self, mid, k, dt_ms, max_steps=64, timeout=30.0, allow_restart=True):
        """把 slot `mid` 推进到第 k 步（每步 dt_ms），返回页面回执。

        `max_steps` 是单次调用的推进上限：长片段回拖时要从头重走上千步，
        一次 JS 调用连跑会把主线程独占好几秒，所以切片跑。

        `allow_restart=False` 时**禁用回拖重启**——clip 切换时 t_local 从 0
        重新开始，k 变小，页面侧会误判「回拖」而 _restartMotion。导出动作
        连续性要求新 clip 从当前相位继续走（由 FORCE playMotion 接管），
        不需要重启。此时调用方应保证已先把 s.k 归零（见 resetPhase）。"""
        return self._cmd({"cmd": "seek", "args": {
            "modelId": mid, "k": int(k), "dt": float(dt_ms),
            "max": int(max_steps), "allowRestart": bool(allow_restart)}},
            timeout=timeout)

    # ---------------- v3.10.3：seek + 抓图合并 ----------------

    def seek_and_grab(self, mid, k, dt_ms, roi, max_steps=64, timeout=30.0,
                      allow_restart=True):
        """一次 JS 完成 seek + 抓图。返回 (dataURL|None, seek_result)。

        ## 为什么

        原来每帧两趟 `page.runJavaScript`（`_cmd(seek)` 一趟、
        `_grab_ready(roi)` 一趟），而记忆卡实测**空 JS 往返 10.56 ms**。
        合并后只在页面侧走一趟，像素完全一致（同一套 clockAPI.seek +
        同一套 `_offCv.toDataURL`）。

        ## 返回约定

        `(url, seek_result)`：
          url 非空  -> 已顺手抓到，调用方直接解码，**跳过 _grab_ready**
          url 为空  -> 走原路径（steps=0 未到达 / 需重载 / 页面没这函数）

        ## 为什么不在 steps=0 时也抓

        页面侧 `clockAPI.seek` 的注释写明：一步没走时 `render` 出的是
        **全透明空图**（v2 SDK 的 draw 依赖"本模型刚 update 过"），
        必须由 Python 侧走 `clearModel + 重载 + 从 0 重走`。那条路实测
        与首次渲染逐位相同。
        """
        if roi is None:
            roi_js = "null"
        else:
            roi_js = "[%d,%d,%d,%d]" % (int(roi[0]), int(roi[1]),
                                        int(roi[2]), int(roi[3]))
        js = ("(function(){try{"
              "var r=window.__muppetSeekAndGrab("
              "%s,%d,%s,%d,%s,%s);"
              "return (r===undefined||r===null) ? '' : JSON.stringify(r);"
              "}catch(e){return 'ERR:'+(e&&e.message||e);}})()"
              % (json.dumps(str(mid)), int(k), repr(float(dt_ms)),
                 int(max_steps), "true" if allow_restart else "false",
                 roi_js))
        r = self._js(js, timeout=timeout)
        if not isinstance(r, str):
            return None, {"err": "no_return"}
        if r.startswith("ERR:"):
            self._last_err = r[:200]
            return None, {"err": r[4:][:200]}
        if not r:
            # 页面没有 __muppetSeekAndGrab（老缓存页）-> 调用方走原路径
            return None, {"err": "no_func"}
        try:
            obj = json.loads(r)
        except Exception as e:
            return None, {"err": "bad_json: %r" % (e,)}
        if not isinstance(obj, dict):
            return None, {"err": "bad_type"}
        url = obj.get("grab") or ""
        seek = obj.get("seek")
        return (url or None), (seek if isinstance(seek, dict) else obj)

    def model_box(self, mid, margin=24):
        """问页面要该 slot 的立绘包围盒（画布坐标 [x,y,w,h]）。

        框来自**模型几何**而不是像素测量 —— 见 stage_preview.html 里
        `__muppetBox` 的注释（用像素量会让导出不可复现）。margin 给
        呼吸/发丝留出余量。失败 None。"""
        r = self._js("window.__muppetBox ? (function(){var b=window.__muppetBox(%s,%d);"
                     "return b?JSON.stringify(b):'';})() : ''"
                     % (json.dumps(str(mid)), int(margin)), timeout=4.0)
        if not isinstance(r, str) or not r: return None
        try:
            v = json.loads(r)
        except Exception:
            return None
        return tuple(int(x) for x in v) if len(v) == 4 else None

    # v3.8.6：单帧抓图的**总时长预算**（秒）。见 _grab_ready 的说明。
    #
    # 为什么是 6 秒：正常一帧渲染只要 18.7ms（实测），首帧纹理上传慢些
    # 也只需 3~5 秒。6 秒给足余量，同时保证「主线程最多被占 6 秒」——
    # 这是 GUI 卡顿的可忍受上限。超了就回落定格，由导出层的
    # pump.skipped / ratio>20% 自动停止兜底（不再静默）。
    GRAB_BUDGET_S = 6.0

    # 判定「这张图算不算真的渲染出来了」。
    #
    # v3.8.9（2026-12-04，剧本创作报「多惠静默缺失 28.8 秒」）：
    #
    # 原来是 `int(img[..., 3].max()) > 8` —— **整帧里只要有 1 个不透明像素
    # 就算成功**。这留下一个极隐蔽的失效通道：
    #
    #   主线程被占死/纹理没上传完时，页面可能吐出一张「几乎全透明，
    #   只剩边缘几个像素」的 PNG。旧判据让它通过，于是：
    #     · _grab_ready 返回这张图 -> pump._serve 判定 img 非空 -> served+1
    #     · 成品里那一帧的立绘区是空的（背景透出来）
    #     · **pump.skipped / failed 全是 0，哨兵报告一切正常**
    #   实测现场：s_6m33_7m16.mp4 有 885/1290 帧（68.6%）缺立绘，
    #   而 .done 里 pump 全 0 —— 就是这个判据放过去的。
    #
    # 新判据：看**不透明像素的占比**，而不是「最大值」。
    #   · 正常立绘 bbox 裁剪图：alpha>8 的占比 ~40~60%（实测 anon 342x629
    #     约 46%，tae 339x647 约 44%）
    #   · 全透明图：0
    #   · 只有边缘几个像素：< 0.1%
    # 取 0.5% 作阈值 —— 比真实立绘低两个数量级，不会误伤窄条立绘；
    # 又能挡住「只剩几个像素」的残废帧。
    #
    # 为什么不用绝对像素数：bbox 尺寸随模型变化（274 宽的 tae 到 345 宽的
    # anon），绝对数不好定；占比天然归一。
    MIN_OPAQUE_RATIO = 0.005      # 0.5%

    def _frame_usable(self, img):
        """这张抓图算不算「真的画出来了」。返回 bool。"""
        if img is None or not getattr(img, "size", 0):
            return False
        try:
            if img.ndim != 3 or img.shape[2] < 4:
                return False
            a = img[..., 3]
            px = int(a.shape[0]) * int(a.shape[1])
            if px <= 0:
                return False
            opaque = int((a > 8).sum())
            ratio = opaque / float(px)
            if ratio >= self.MIN_OPAQUE_RATIO:
                return True
            # 不合格：记清楚原因，让上层/日志能看见（不再静默）
            self._last_err = ("frame unusable: opaque %.3f%% < %.1f%% "
                              "(%d/%d px)"
                              % (ratio * 100.0, self.MIN_OPAQUE_RATIO * 100.0,
                                 opaque, px))
            return False
        except Exception as e:
            self._last_err = "frame check failed: %r" % (e,)
            return False

    def _grab_ready(self, roi, tries=6, budget=None):
        """抓一帧，空图就重画再抓（**不推进相位**）。

        Live2D 模型刚 loadModel 完时纹理还在上传，第一次 render 画不出
        东西（实测 k=0 alpha 全 0，第二次才有画面）。`_render` 只在
        deltaTime 非零时结算参数，所以 `__muppetRedraw` 的重试不会让
        相位前进 —— 拿到的一定还是第 k 帧。

        为什么必须重试而不是放过：放过就会 fallback 到松散的几何框，
        于是「这一道用紧框还是松框」取决于预热快慢，导出立刻不可复现
        （实测同一模型两个 slot 一个 640×349、一个 720×624，整段全帧
        对不上）。

        ## v3.8.6：加总时长预算（用户报「工作室老是卡死」的根因）

        2026-12-03 用 py-spy 抓到实际卡死栈（两次完全一致）：

            MainThread
              L2DRenderer._js              (l2d_renderer.py:270)  <- 死等
              L2DRenderer.grab_rgba        (l2d_renderer.py:979)
              L2DRenderer._grab_ready      (l2d_renderer.py:655)
              L2DRenderer.render_animated  (l2d_renderer.py:890)
              L2DAnimPump._serve           (l2d_pump.py:530)
              L2DAnimPump._tick            (l2d_pump.py:501)

        **问题**：原来只有「每次尝试」的超时（grab_rgba 8s + redraw 4s），
        没有「整帧」的预算。tries=6 时最坏 6×(8+4)=72 秒；而这段代码跑在
        **泵的 QTimer 回调里**（同步阻塞主线程），于是：

          · 主线程被占死几十秒 -> GUI 完全不响应（Responding=False）
          · export.progress 走 HTTP 线程也要挤主线程 -> 查询超时
          · 几十秒 × 若干帧 = 看起来像永久卡死

        **修法**：给整帧一个总预算（默认 20s），超了就立刻返回已有的
        最差结果（让上层回落定格），绝不允许无限重试。
        回落不再是静默的 —— 导出层有 pump.skipped / ratio>20% 自动停止兜底。

        v3.7.5 实测记录（**为什么这里仍是同步 PNG 抓图**）：
        试过把像素编码搬到 Web Worker 后台（原始 RGBA -> deflate ->
        回传），像素确实逐位一致（maxdiff=0），但**吞吐反而更差**：
          同步 toDataURL('image/png')：页面 7.94ms/帧 -> 泵 18.7ms/帧
          Worker deflate 无损压缩：Worker 内约 20ms/帧（deflate 比 PNG
            慢），主线程虽然只占 2ms，但**导出线程要等这一帧的像素**，
            整片实测从 116s 变成 159s（泵 53.5 -> 39.0 帧/秒）。
        Worker 里 convertToBlob('image/png') 也更慢（~15ms），且
        OffscreenCanvas 颜色空间转换有损（3 个像素差 1，破坏逐位复现）。
        结论：PNG 编码放主线程反而是最快的，保留原路径。"""
        img = None
        bud = self.GRAB_BUDGET_S if budget is None else float(budget)
        t0 = time.time()
        # ===== v3.8.8：给整帧加**绝对截止时刻**，并逐次收窄单次超时 =====
        #
        # 为什么原来的「每次尝试前检查预算」不够（2026-12-04 第 5 次卡死实测）：
        #
        #   检查点确实在 grab_rgba 之前，但 grab_rgba 内部是
        #   `self._js(js, timeout=8.0)` —— **一次就能阻塞主线程 8 秒**。
        #   预算 6 秒只是「不再开新一轮」，管不住当前这一轮已经进去的 8 秒。
        #   tries=6 时最坏 6×8 = 48 秒 / 帧，连续几帧就是分钟级的假死
        #   （用户看到 Responding=False、文件 4 分钟不涨）。
        #
        #   py-spy 两次采样都停在：
        #       _pump_until (l2d_renderer.py:313)  <- time.sleep
        #       _wait      (l2d_renderer.py:226)
        #       _grab_ready(:774)  <- _wait(lambda: False, 0.02)
        #   即卡在重试循环里反复转，而不是单次长阻塞。
        #
        # 现在两道硬约束：
        #   ① deadline —— 绝对时刻，任何一次循环体开始前都必须早于它
        #   ② 单次 grab 的超时 = min(原始 8s, 剩余预算) —— 不许超支
        # 这样「整帧最多占用主线程 bud 秒」是**可证的**，不是估算。
        deadline = t0 + bud
        left = int(tries)
        for i in range(tries):
            remain = deadline - time.time()
            if remain <= 0.05:
                self._last_err = ("grab budget exhausted (%.1fs) at try %d/%d"
                                  % (time.time() - t0, i, tries))
                break
            # ===== 单次超时按「剩余次数」均分，而不是吃掉全部余额 =====
            #
            # 第一版写成 one = min(8.0, remain - 0.05)，测出 grab=1 就退出：
            # 第一次抓图吃光预算，重试一次都轮不到。而重试是**必需**的 ——
            # loadModel 后纹理上传是异步的，首帧常拿到全透明图（实测 k=0
            # alpha 全 0，第二次才有画面）。砍掉重试会让首帧永久丢画面，
            # 还会 fallback 到松散几何框，导出不可复现。
            #
            # 现在：把剩余预算切成 left 份，每次只用一份（下限 0.3s 保证
            # 真的能试一次，上限 8s 是 _js 的原始超时）。最后一份自然用掉
            # 余额，所以整帧仍严格不超 bud。
            share = remain / max(1, left)
            one = min(8.0, max(0.3, share))
            one = min(one, max(0.2, remain - 0.05))   # 仍不许超支
            img = self.grab_rgba(roi, timeout=one)
            if self._frame_usable(img):
                return img
            left = max(1, left - 1)
            # redraw 的超时同样按剩余预算动态给，**不是固定门槛 4.2s**。
            #
            # 原来写 `if remain <= 4.2: break` 是把「redraw 最长 4s」当硬门槛，
            # 结果预算 6s 时：第 1 次抓图用掉 2s，剩 4s < 4.2s -> 一次都不 redraw，
            # 重试形同虚设（实测 grab=2 redraw=1 就退出了，而首帧纹理上传
            # 往往要 3~5 秒、需要更多轮）。
            #
            # 现在：只要还有余量（> 0.3s）就发 redraw，超时取 min(4s, 余额-0.1)。
            remain = deadline - time.time()
            if remain <= 0.3:
                self._last_err = ("grab budget exhausted before redraw "
                                  "(%.1fs)" % (time.time() - t0))
                break
            self._js("window.__muppetRedraw && window.__muppetRedraw()",
                     timeout=min(4.0, max(0.2, remain - 0.1)))
            # 让出一小段；也不许把剩余预算耗尽（取和剩余的一半，防饿死）
            self._wait(lambda: False, min(0.02, max(0.001, remain / 2.0)))
        return img

    def render_animated(self, state, model_id=None, k=0, dt_ms=1000.0 / 30.0,
                        max_steps=64, roi=None, timeout=25.0):
        """推进到第 k 步并抓一帧 -> (RGBA uint8 或 None, 新 roi 或 None)。

        与 `render` 的本质区别：画面由**调用方给的时间**决定。第 k 帧永远
        等于「从 0 起走 k 步、每步 dt_ms」的结果（页面侧实现见
        stage_preview.html 的 clockAPI.seek），因此与请求到达顺序无关。

        roi 语义：调用方存好上一轮返回的框，下一帧原样传回来。roi=None
        （该道第一帧）时向页面要**模型几何框**（`model_box`），不再抓整张
        画布去量 alpha —— 那样会让"用哪一帧定框"随预热时序漂移，实测
        A/B 两 slot 量出的框差 1px，导致整段导出逐帧全不相同（可复现性
        杀手）。几何框与时序无关，所以逐帧动画**仍然逐位可复现**。

        代价：每帧都要 update+render 成对推进（bundle 里 update() 只累计
        deltaTime、参数在 _render 里结算，所以 N 次不渲染的 update 不等于
        N 帧动画），再加一次抓图。"""
        t0 = time.time()
        with self._lock:
            if not self._bootn(): return None, None
            if not self.set_manual(True):        # 幂等；确保时钟已接管
                return None, None
            ref = state.get("ref") or ""
            if not ref: return None, None
            mid = model_id or ("m%d" % (abs(hash(ref)) % 997))
            mo = str(state.get("motion") or "")
            ex = str(state.get("expression") or "")
            # **动作连续性修复**（pump 配合）：
            # state_key 现在只按 model_path，同一模型在整条导出时间线上共用
            # 一个 slot。这里把「ref/expression 变了」（必须重载）和「只有
            # motion 变了」（用 FORCE 切换、保留相位）分开判断，避免每个
            # 新 clip 都把动作从头再播一遍。
            #
            # **方案 C（v3.7.1，动作切换生硬修复）**：再把「换模型」与
            # 「换表情」拆开。原来 sig=(ref, ex) 一体判断，expression 一变
            # 就 fresh -> loadModel 重建模型：姿态/物理/呼吸/眨眼全部归零、
            # 单次 ~0.7s。实测 hspdz_uika_mv 的 36 个 clip 边界里 33 个走了
            # 这条路 —— 切点后第 1~2 帧速度只剩片内中位的 29%（先顿），
            # 第 6~9 帧冲到 214%（再冲），就是用户看到的「生硬切换」。
            # 现在：只有 **ref 变了**才 need_load；只有 ex 变了就补发一条
            # setExpression（页面侧 keepPhase=True：不重置相位、不动时钟、
            # 不清 roi），模型不重建、动作不断档。
            sig = (ref, ex)
            prev_sig = self._sig_by_mid.get(mid)
            need_load = prev_sig is None or prev_sig[0] != ref
            ex_changed = (prev_sig is not None) and (not need_load) \
                and prev_sig[1] != ex
            fresh = need_load       # 语义收窄：fresh 现在只表示「必须重载」
            lip = state.get("lip")
            lip_gain = float(state.get("lip_gain") or 1.0)
            motion_switch = state.get("motion_switch") or False
            # ===== v3.7.3 口型表「按签名下发」=====
            # 原来只有 fresh 分支才发 setLip。但同一 model_path 在整条时间线
            # 上共用一个 slot：相邻 clip 换台词时 ref/motion/expression 往往
            # 一字不变（projects.mp4 的 c21/c39/c41 就是同 ref 同动作同表情），
            # 于是新 clip 的表**从来没下发过**，页面继续用上一个 clip 的表，
            # 按 clip 内偏移去取 —— 表长不匹配就越界、夹到末值，嘴从此定死
            # （465.7s 之后一条横线）。现在改成：表签名（lip_tag + 表长）一变
            # 就下发，与是否 fresh 无关。
            lip_tag = str(state.get("lip_tag") or "")
            lip_fps = 1000.0 / max(1.0, float(dt_ms))
            lip_sig = (lip_tag, len(lip) if lip else 0)
            lip_changed = self._lip_sig_by_mid.get(mid) != lip_sig
            if fresh:
                # 重载 = 页面模型重建：旧表签名一律作废（防脏签名挡住重发）
                had_tbl = bool(self._lip_sig_by_mid.pop(mid, None))
                # v3.8.7：模型重建后页面侧 s.k / 姿态全归零，
                # 「已下发过切换」的记录必须一起清掉，否则新模型
                # 第一次切换会被旧签名挡住（动作不切）。
                self._mswitch_done.pop(mid, None)
                if not self._apply_state(ref, mo, ex, mid, timeout,
                                         lip=lip, lip_fps=lip_fps,
                                         lip_gain=lip_gain, lip_tag=lip_tag):
                    return None, None
                self._sig_by_mid[mid] = sig
                self._lip_sig_by_mid[mid] = lip_sig
                if lip:
                    self._lip_mark_pending(mid, lip_tag, k, len(lip))
                    self._lip_pend[mid] = {"tag": lip_tag, "vals": list(lip),
                                           "k": int(k), "gain": lip_gain}
                elif had_tbl:
                    # 新 clip 没台词但旧表还挂着：显式解除，别让旧表继续画嘴
                    self._set_lip(mid, None, lip_fps, lip_gain,
                                  tag=lip_tag, k=None)
                roi = None                       # 换模型/动作：旧框作废
                # 首帧宽限：loadModel 后纹理上传是异步的，立刻 render 会
                # 拿到空画布（实测 "empty alpha (no model drawn)"）。
                self._wait(lambda: False, 0.05)
            elif motion_switch and mo:
                # 同模型、同表达式，只换 motion：FORCE 切换（优先级 3 > NORMAL 2），
                # 让新动作立刻接管而**不重置 elapsedTime/相位**。与预览
                # stage_preview.html 的 playMotion FORCE 路径一致。
                #
                # v3.8.7（**动作切换顿跳修复**，2026-12-03 实测）：
                # playMotion 与 setExpression 在页面侧**各自**会调一次
                # _poseArm 拍快照。并发导出时，同一处切换可能被拆成两个
                # job 分别携带（一个带 motion_switch、一个带 ex_changed），
                # 于是快照被拍两次；更糟的是排队 job 会重复带 motion_switch
                # （已由 l2d_pump 的 wants_switch 收敛，但这里再兜一层）。
                #
                # 实测：workers=4 时同一次切换 arms 记到 10 次（应 2 次），
                # 一次 12 帧的平滑插值被打成多段 —— 成品切换帧帧差
                # 3.558（中位 0.339，10.5 倍）。收敛后降到 0.741（2.0 倍）。
                #
                # 守卫：**同一 (mid, sig) 组合只下发一次切换指令**。
                # sig=(ref, ex) 未变说明这一帧没有新的「状态跃迁」，
                # 只是在重渲染同状态的别的 k —— 再发 FORCE 只会白拍快照。
                _sw_key = (mid, sig)
                if self._mswitch_done.get(mid) != _sw_key:
                    self._cmd({"cmd": "playMotion", "args": {
                        "modelId": mid, "name": mo, "fadeMs": POSE_MS,
                        "keepPhase": True}})
                    if ex_changed:
                        # 动作与表情同时换：表情单独补一条（走 SDK 原生渐变），
                        # **不重载模型**
                        self._set_expression(mid, ex)
                    self._mswitch_done[mid] = _sw_key
                self._sig_by_mid[mid] = sig
            elif ex_changed:
                # **方案 C**：只换表情 -> 不重载、不清 roi、不重置相位。
                # 表情按页面 expressionFadingDuration 自行淡入，动作/物理/
                # 呼吸沿着同一条 lane 继续走（这正是「生硬」的另一半）。
                # v3.8.7：同样按 (mid, sig) 去重，避免并发下重复下发。
                _sw_key = (mid, sig)
                if self._mswitch_done.get(mid) != _sw_key:
                    self._set_expression(mid, ex)
                    self._mswitch_done[mid] = _sw_key
                self._sig_by_mid[mid] = sig
            # v3.7.3：非重载路径下的口型换表（**与上面对动作/表情的分支并列，
            # 不是 else**）—— 同一 ref 连续多个 clip 就是靠这一条把新台词表
            # 送进页面。放到最后是因为它只动嘴参数，与动作/表情互不影响。
            if (not fresh) and lip_changed:
                self._set_lip(mid, lip, lip_fps, lip_gain,
                              tag=lip_tag, k=k)
            first = False
            if roi is None:
                # 两道框：几何框（与时序无关，用来抓 k=0）→ 从 k=0 的
                # alpha 收出**紧框**（与定格模式的裁剪语义一致，人物不会
                # 因为留白变多而缩水）。之后整段沿用这个紧框。
                #
                # v3.8.4（用户 2026-12-06：「立绘是会运动的,动起来就容易被裁」）：
                # margin 必须覆盖**整段动作的摆幅**，因为 roi 是
                # 「k=0 定框、整段沿用」—— 后续帧的手臂/头发超出这个框
                # 就被硬切。
                #
                # 实测（grab 整张 canvas 逐帧量像素范围，对照 k=0）：
                #   爱音   anon/nf01         左+0  右+6  上+1  下+0
                #   爱音   anon/surprised01  左+36 右+30 上+1  下+0
                #   爱音   anon/smile01      左+44 右+7  上+4  下+0
                #   羽泽  tsugumi/serious   左+16 右+15 上+2  下+0
                #   羽泽  tsugumi/surprised 左+38 右+15 上+14 下+0
                #   羽泽  tsugumi/smile     左+71 右+85 上+17 下+0
                #   => 最大超 85px，而当时 margin 只有 24 -> 必切
                #
                # ROI_MARGIN = 96：留 11px 余量覆盖 85 的上限。
                # 代价：立绘区四周多 ~72px 透明边，成片里人物略小
                # （_paste_prep 的缩放基准来自整图尺寸）。这个代价
                # 换「动作不被切」，值得。
                geo = self.model_box(mid, margin=ROI_MARGIN)
                if geo is None:
                    full = self._grab_ready(None)   # 老缓存页没这两个函数
                    # v3.10.0 修 bug：原来写的是 `if full else None`，
                    # 而 full 是 numpy 数组 -> `if full` 会抛
                    # ValueError: The truth value of an array with more than
                    # one element is ambiguous。
                    # 这条路径只在「页面没 model_box 函数」时走到（老缓存页），
                    # 平时不触发，所以一直没暴露。
                    box = (self._autocrop_box(full, margin=ROI_MARGIN)
                           if full is not None else None)
                    if box is None: return None, None
                    y0, y1, x0, x1 = box
                    img = np.ascontiguousarray(full[y0:y1, x0:x1])
                    return img, (x0, y0, x1 - x0, y1 - y0)
                roi = geo
                first = True
            deadline = t0 + max(10.0, timeout)
            reached = False
            reloaded = False
            r = {}
            # v3.9.2 P0 埋点：render.total 只给了总耗时，GPT 要求拆成
            # JS/seek/grab 三段看「WebEngine 是否随时间变慢」。
            # 这里累计本帧所有 seek 往返（含多次切片 + 重载）。
            _seek_ms = 0.0
            _n_seek = 0
            # v3.9.5（GPT 审查 `木偶-60秒复验推翻旧结论.md` 第三点）：
            # **seek_calls 比 seek_ms 更有诊断价值** —— 实测 workers=4 时
            # seek_calls 从 1.10 涨到 1.42，而 workers=1 恒为 1.00。
            # 说明 4 线程下 42% 的帧需要**第二次 seek 才能到达目标**。
            #
            # 原因：seek 命令的 max_steps=64 是单次推进上限（页面侧按
            # max 切片跨 tick 推进，防止长时间独占主线程）。落后超过
            # 64 步时 reached=false，这里就要再调一次。
            #
            # 所以补 8 个诊断字段，分清「单次变慢」与「需要重试」：
            _head_before = None      # 首次调用前页面的 head
            _head_after = None       # 最后一次调用后的 head
            _attempts = 0            # 实际调用次数（= _n_seek）
            _restarts = 0            # 触发 _restartMotion 的次数
            _reloads_n = 0           # 触发重载的次数
            _reached_first = False   # 是否第一次就到达
            while time.time() < deadline:
                _t_sk = time.perf_counter() if _RPROF_ON else None
                # v3.10.3：**首次 seek 走合并版**（顺带抓图，省一次 JS 往返）。
                #
                # 只在「第一轮」尝试：此时 roi 已经确定（k=0 定框后整段沿用），
                # 且绝大多数帧第一次就能到达（max_steps=64 覆盖正常步进）。
                # 页面侧会在 steps>0 && reached && 无 restart/needReload 时
                # 顺手 toDataURL —— 那些条件不满足就返回空 url，这里照常
                # 走后面的 reached 判断与 _grab_ready。
                _grab_url = None
                # v3.10.5：**口径修正**。原来 _seek_ms 直接用 _t_sk 计，
                # 而首次迭代走 seek_and_grab（内部含 grab + PNG 解码），
                # 于是 render.seek 混进了抓图时间 —— 实测 32 ms/次，
                # 但页面侧钩子量 clockAPI.seek 只有 2.68 ms/次。
                #
                # 现在拆成两个指标：
                #   render.seek     纯 seek（页面侧 clockAPI.seek 的耗时）
                #                   页面会回 seek_ms 字段（自己量的）
                #   render.sag_all  合并版整趟（含 grab + decode）
                _sag_ms = None
                if _n_seek == 0 and roi is not None:
                    _t_sag = time.perf_counter() if _RPROF_ON else None
                    _grab_url, r = self.seek_and_grab(
                        mid, k, dt_ms, roi, max_steps,
                        allow_restart=not motion_switch)
                    if _t_sag is not None:
                        _sag_ms = (time.perf_counter() - _t_sag) * 1000.0
                    if r.get("err") == "no_func":
                        # 老缓存页没有 __muppetSeekAndGrab：回退成普通 seek
                        _grab_url = None
                        _sag_ms = None
                        r = self.seek(mid, k, dt_ms, max_steps,
                                      allow_restart=not motion_switch)
                else:
                    r = self.seek(mid, k, dt_ms, max_steps,
                                  allow_restart=not motion_switch)
                if _t_sk is not None:
                    # 优先用页面自己回的 seek_ms（最准确，排除 IPC 与解码）
                    _page_seek = r.get("seek_ms") if isinstance(r, dict) else None
                    if _page_seek is not None:
                        _seek_ms += float(_page_seek)
                    else:
                        # 页面没回（老页面 / 回退路径）-> 只有真走 seek 时才计入
                        if _sag_ms is None:
                            _seek_ms += (time.perf_counter() - _t_sk) * 1000.0
                    _n_seek += 1
                    if _sag_ms is not None and _REPF is not None:
                        with contextlib.suppress(Exception):
                            _REPF.record("render.sag_all", _sag_ms)
                if _RPROF_ON:
                    with contextlib.suppress(Exception):
                        if _head_before is None:
                            # 页面回的 head 是本次调用**之后**的步号；
                            # 用它反推调用前：head_after - steps
                            _hb = int(r.get("head", -1))
                            _st = int(r.get("steps", 0) or 0)
                            if _hb >= 0:
                                _head_before = max(0, _hb - _st)
                        if int(r.get("head", -1)) >= 0:
                            _head_after = int(r.get("head", -1))
                        if r.get("restarted"):
                            _restarts += 1
                        _attempts = _n_seek
                        if _n_seek == 1 and (
                                r.get("reached")
                                or int(r.get("head", -1)) >= int(k) + 1):
                            _reached_first = True
                if r.get("err"):
                    self._last_err = "seek: %s" % r["err"]
                    return None, None
                if (r.get("restarted") or r.get("needReload")) and not reloaded:
                    # 两种情况必须**重载模型 + 从 0 重走**，不能就地抓图：
                    # ① restarted：回拖跨出 ring —— 物理（发丝/布料弹簧）带
                    #    速度状态，stopAllMotions 不倒推它，实测「重启后重走
                    #    到 k」与首次差 max=255、20% 像素；
                    # ② needReload：一步没走但 _solo 刚把本道从隐藏切回可见
                    #    —— v2 SDK 的 draw 依赖"本模型刚 update 过"，此时
                    #    直接 render 抓回来是**全透明空图**（实测 bbox 非零
                    #    占比 0.00000）。
                    # 重载后走 k+1 步与首次逐位相同（实测三个新 slot 的 k=0
                    # 完全一致）。代价 ~0.7s，只在 ring 盖不住时发生。
                    self._cmd({"cmd": "clearModel", "args": {"modelId": mid}})
                    self._sig_by_mid.pop(mid, None)
                    # 模型已 clear：口型表签名同样作废，重发一遍当前表
                    had_tbl2 = bool(self._lip_sig_by_mid.pop(mid, None))
                    if not self._apply_state(ref, mo, ex, mid, timeout,
                                             lip=lip, lip_fps=lip_fps,
                                             lip_gain=lip_gain,
                                             lip_tag=lip_tag):
                        return None, None
                    self._sig_by_mid[mid] = sig
                    self._lip_sig_by_mid[mid] = lip_sig
                    if lip:
                        self._lip_mark_pending(mid, lip_tag, k, len(lip))
                        self._lip_pend[mid] = {"tag": lip_tag,
                                               "vals": list(lip), "k": int(k),
                                               "gain": lip_gain}
                    elif had_tbl2:
                        self._set_lip(mid, None, lip_fps, lip_gain,
                                      tag=lip_tag)
                    reloaded = True
                    self._reloads += 1
                    continue
                if r.get("reached") or int(r.get("head", -1)) >= int(k) + 1:
                    reached = True
                    break
            if not reached:
                self._last_err = "seek timeout (k=%d head=%s)" % (k, r.get("head"))
                return None, None
            # 口型由宿主页 _bindLip 的 beforeModelUpdate 钩子在烘焙前写入，
            # seek 内部的 render 已经触发过了。这里**不再**显式写嘴——旧写法
            # 会在帧尾留下脏参数、且与钩子叠加会互相干扰。
            # ===== v3.7.3 渲染侧回读 =====
            # 刚下发/切换过口型表的这一帧，顺手问页面一次：手上是哪张表、
            # 钩子写进去多少、有没有因为越界被跳过。每张表只采一次
            # （一次 JS 往返），不影响逐帧耗时；失败只丢证据，不丢画面。
            # v3.7.4：回读必须落在**有开口度的那一帧**才有判伪能力。
            # 换表帧通常是 clip 首帧（k=0），而口型表首值普遍是 0 —— 那时
            # 回读只能证明「表在手上」，证明不了「值真写进了模型」。所以
            # 现在把 pend 留在 lane 上，等到本表第一个高值帧（期望 ≥0.2）
            # 再采一次；此时 expect 非零，now 与 expect 不一致才是真问题。
            # 一直等不到高值帧的（整段静音）就不采，只留 has 层面的证据。
            pend = self._lip_pend.get(mid)
            if pend is not None:
                vals = pend.get("vals") or []
                gn = float(pend.get("gain") or 1.0)
                k0 = max(0, int(pend.get("k") or 0))
                kk = max(k0, int(k or 0))
                # 当前帧在本表网格里的期望开口度（probe 读的是当前帧的
                # lipNow，必须同帧对齐，不能用换表帧的 k）
                exp = None
                if vals and kk < len(vals):
                    exp = float(vals[kk]) * gn
                elif vals:
                    exp = float(vals[-1]) * gn
                if exp is None or exp >= 0.2:
                    self._lip_pend.pop(mid, None)
                    try:
                        pr = self._lip_probe(mid, timeout=6.0) or {}
                        with _LIP_READBACK_LOCK:
                            _LIP_READBACK[mid] = {
                                "tag": pend.get("tag") or "",
                                "has": bool(pr.get("hasLip")),
                                "now": pr.get("lipNow"),
                                "skipped": (pr.get("lipHookStat") or {}).get(
                                    "skipped"),
                                "expect": exp,
                                # 相邻帧期望值：钩子在 beforeModelUpdate 里
                                # 按 lipK 写，与抓帧用的 k 可能差 1 帧，
                                # 校验时两个都算通过，避免 ±1 帧误报
                                "expect1": (
                                    float(vals[kk - 1]) * gn
                                    if (vals and 0 < kk <= len(vals)) else None),
                                "k": kk,
                                "len": len(vals),
                            }
                    except Exception:
                        pass
            self._renders += 1
            _t_gr = time.perf_counter() if _RPROF_ON else None
            # v3.10.3：seek 那趟顺手抓到了图就直接解码，省掉一次 JS 往返。
            # 没抓到（steps=0 / 需重载 / 老页面）就走原来的 _grab_ready。
            img = None
            if _grab_url:
                img = self._decode_dataurl(_grab_url)
                if img is not None and not self._frame_usable(img):
                    # 合并抓到的图不合格（正常不该发生，因为页面侧只在
                    # steps>0 && reached 时才抓）—— 回退到 _grab_ready 的
                    # 重画再抓逻辑，避免把空图当成成功。
                    img = None
            if img is None:
                img = self._grab_ready(roi)
            # v3.9.2 P0 埋点：grab 段（toDataURL + base64 + PNG 解码）。
            # 与上面的 seek 段分开记，才能回答 GPT 的问题：
            #   「PNG 编码时间是否随时间退化 / IPC 是否变慢」
            #
            # v3.9.3 补充（GPT 审查 `木偶-v3.9.2-P0埋点审查.md` 第 3 点）：
            # 只记 grab 总耗时**无法判断是不是 ROI 变大导致变慢**。
            # 补三组统计：
            #   render.roi_pixels  ROI 像素量（wg×ht）—— 看面积是否随时间增长
            #   render.png_bytes   解码后的 PNG 字节数（页面压缩结果）
            #   render.out_pixels  返回图的像素量（最终解码尺寸）
            # 若 roi_pixels 稳定而 grab 涨 -> 是编码/传输/解码退化；
            # 若 roi_pixels 也涨 -> 是 ROI 生命周期问题（lane 重建/换装/段复位）。
            if _t_gr is not None:
                with contextlib.suppress(Exception):
                    _REPF.record("render.grab",
                                 (time.perf_counter() - _t_gr) * 1000.0)
                    _REPF.record("render.seek", _seek_ms)
                    if _n_seek:
                        _REPF.observe("render.seek_calls", float(_n_seek))
                    if roi is not None:
                        with contextlib.suppress(Exception):
                            _REPF.observe("render.roi_pixels",
                                          float(int(roi[2]) * int(roi[3])))
                    if img is not None and getattr(img, "size", 0):
                        _REPF.observe("render.out_pixels",
                                      float(img.shape[0] * img.shape[1]))
                    # PNG 字节数由 _decode_dataurl 顺手记（那里才拿得到 raw）
                    _pg = self._last_png_bytes
                    if _pg:
                        _REPF.observe("render.png_bytes", float(_pg))
                    # ---- v3.9.5：seek 重试原因诊断（GPT 第三点）----
                    # 核心问题：workers=4 时 seek_calls 涨到 1.42，
                    # 是「单次推进不够（要重试）」还是「请求顺序造成回拖」？
                    # 这组字段能直接分辨：
                    if _n_seek > 1:
                        _REPF.count("seek.retried_frames", 1)
                    if _reached_first:
                        _REPF.count("seek.first_hit", 1)
                    if _restarts:
                        _REPF.count("seek.restarts", _restarts)
                    if _head_before is not None and _head_after is not None:
                        # gap_before：首次调用前距离目标还差多少步
                        # 若 > max_steps(64)，说明**单次上限**是被重试的
                        # 结构性原因（与并发无关，workers=1 也该重试）
                        _gap = int(k) + 1 - _head_before
                        _REPF.observe("seek.gap_before", float(_gap))
                        _REPF.observe("seek.steps_done",
                                      float(_head_after - _head_before))
                        if _gap > 64:
                            _REPF.count("seek.gap_gt_maxsteps", 1)
                    _REPF.observe("seek.target_k", float(int(k)))
            self._last_ms = (time.time() - t0) * 1000.0
            if img is None or not getattr(img, "size", 0): return None, None
            if not first: return img, None
            # k=0：把几何框收到立绘实际占用的紧框。
            #
            # v3.8.4（用户 2026-12-06 报「左右手被切，预览正常导出才缺」）：
            # 原来 margin=4 —— 只给发丝/呼吸留动量。但**手臂动作的摆幅远大于
            # 4px**：叉腰/前伸时手掌可以外扩十几到几十像素，而 roi 是
            # 「k=0 定框、整段沿用」，于是后续帧的手被这个框直接切掉，
            # 边缘呈硬直切口（alpha 从 0 跳到实心值）。
            #
            # 改成 margin=24：与 model_box 的默认余量一致（两处对齐，
            # 不再出现「几何框留 24、紧框留 4」的不一致）。
            # 代价：立绘区四周多 20px 透明边，但 **_paste_prep 的缩放基准
            # 来自整图尺寸**，多 20px 会让立绘被缩到 0.95 倍左右 —— 这点
            # 误差比「手被切」可接受得多。
            #
            # 注：完整修法是「逐帧重算框」，但那会让导出不可复现
            # （框随帧漂移，见 render_animated 的 docstring），所以不用。
            gx, gy, gw, gh = roi
            box = self._autocrop_box(img, margin=ROI_MARGIN)
            if box is None: return img, (gx, gy, gw, gh)
            y0, y1, x0, x1 = box
            tx, ty = gx + x0, gy + y0
            tw, th = x1 - x0, y1 - y0
            tight = (tx, ty, tw, th)
            out = np.ascontiguousarray(img[y0:y1, x0:x1])
            return out, tight

    def _model_ready(self, mid=None):
        """宿主页里**这个 slot** 的模型是否已进 stage（loadModel 真正完成）。

        必须按 slot 判定：`__muppetState().models` 是**所有** slot 的 id
        列表，早先版本只数 `length`，于是多路立绘时 B 道看到 A 道的模型
        就报 ready（实测：trace_b 自己的模型还没加载完就开始 seek，
        前两次拿到 no_model，后续帧的定框也跟着漂 -> 导出不可复现）。

        __muppetState 是**函数**（返回快照对象），不是属性。"""
        if mid is None:
            r = self._js(
                "(function(){try{"
                " if (typeof window.__muppetState !== 'function') return false;"
                " var st = window.__muppetState();"
                " return !!(st && st.models && st.models.length);"
                "}catch(e){return false;}})()", timeout=1.5)
            return bool(r)
        r = self._js(
            "(function(){try{"
            " if (typeof window.__muppetState !== 'function') return false;"
            " var st = window.__muppetState();"
            " return !!(st && st.models && st.models.indexOf(%s) >= 0);"
            "}catch(e){return false;}})()" % json.dumps(str(mid)), timeout=1.5)
        return bool(r)

    def _autocrop(self, rgba):
        """裁到 alpha 非零包围盒 -> 干净的立绘本体（去掉大片透明边距）。

        导出侧按 layout 摆位时以「素材自身尺寸」计算 fit 基准；留着视口
        大小的透明边会让 fit 基准失真（人物缩水）。裁掉后与普通图片源
        语义一致，_paste_rgba 直接可用。"""
        box = self._autocrop_box(rgba)
        if box is None: return None
        y0, y1, x0, x1 = box
        return np.ascontiguousarray(rgba[y0:y1, x0:x1])

    def _autocrop_box(self, rgba, margin=0):
        """alpha 非零包围盒 (y0,y1,x0,x1)，**画布坐标**；空图返回 None。

        margin 给描边/发丝留余量。逐帧动画里这个框每帧算一次会带来两个
        问题：autocrop 本身 0.7ms/帧，以及头发丝出框让 bbox 逐帧微变 ->
        导出侧 fit 基准抖动。所以首帧算出框后固定沿用（见 l2d_pump）。"""
        a = rgba[..., 3]
        rows = np.any(a > 8, axis=1)
        if not rows.any():
            self._last_err = "empty alpha (no model drawn)"
            return None
        cols = np.any(a > 8, axis=0)
        ys = np.nonzero(rows)[0]
        xs = np.nonzero(cols)[0]
        y0, y1 = int(ys[0]), int(ys[-1]) + 1
        x0, x1 = int(xs[0]), int(xs[-1]) + 1
        if margin:
            y0 = max(0, y0 - margin)
            x0 = max(0, x0 - margin)
            y1 = min(rgba.shape[0], y1 + margin)
            x1 = min(rgba.shape[1], x1 + margin)
        return (y0, y1, x0, x1)

    def grab_rgba(self, roi=None, timeout=8.0):
        """抓一帧 -> (H,W,4) RGBA uint8。

        `roi=(x,y,w,h)`（画布坐标）时走页面侧固定框：只 drawImage+编码立绘
        包围盒，1080p 实测全链路 15.4→10.3ms（webp 更慢且透明区 RGB 会烂，
        已否决）。roi=None 抓整张画布。失败 None。

        `timeout` 是**同步阻塞主线程的上限**（v3.8.8 新增）：调用方
        （`_grab_ready`）会把「本帧剩余预算」传进来，避免单次抓图吃掉
        整帧预算。默认 8.0 保持旧行为。
        """
        if roi is None:
            js = "(window.__muppetGrab ? window.__muppetGrab(null) : " \
                 "(function(){try{var cv=document.querySelector('canvas');" \
                 "return cv?cv.toDataURL('image/png'):'';}catch(e){return '';}})())"
        else:
            js = "window.__muppetGrab ? window.__muppetGrab(%s) : ''" % (
                json.dumps([int(roi[0]), int(roi[1]), int(roi[2]), int(roi[3])]),)
        try:
            to = float(timeout)
        except (TypeError, ValueError):
            to = 8.0
        url = self._js(js, timeout=max(0.2, to))
        return self._decode_dataurl(url)

    def _decode_dataurl(self, url):
        """data:image/png;base64,... -> RGBA uint8（失败 None）。

        v3.8.3 解码器选型（实测 720x624 bbox PNG，40 次平均）：
            PIL (Image.open)      6.258 ms   <- 原来用的
            imagecodecs (spng)    2.798 ms   <- 现在优先
            cv2.imdecode          5.053 ms
        spng 比 PIL 快 **55%**（省 3.46 ms/帧），逐像素与 PIL 完全一致。
        相对整帧 18.7 ms 的开销，这一项省 3.46 ms 约等于总时长的 18%，
        是几乎零风险的改动（纯解码器替换，不涉及异步/调度）。

        为什么 PIL 作为兜底：imagecodecs 是新增依赖，打包到别人机器上
        可能没装。缺了就自动退回 PIL，行为与旧版一致，不影响可用性。
        """
        import base64
        if not isinstance(url, str) or not url.startswith("data:image/png"):
            self._last_err = "toDataURL unavailable"
            return None
        try:
            raw = base64.b64decode(url.split(",", 1)[1])
        except Exception as e:
            self._last_err = "b64: %r" % (e,)
            return None
        # v3.9.3 P0 埋点：记下本次 PNG 字节数（解码前），供 grab 侧统计。
        # GPT 要求区分「同样面积下编码/传输退化」与「ROI 变大」，
        # 这个值配合 render.roi_pixels 就能判断。
        self._last_png_bytes = len(raw)

        # ① 首选 imagecodecs 的 spng（快 55%，逐像素等价）
        try:
            import imagecodecs
            arr = imagecodecs.png_decode(raw)
            if arr is not None and getattr(arr, "size", 0):
                arr = np.asarray(arr)
                if arr.ndim == 3 and arr.shape[2] == 3:
                    arr = np.dstack(
                        [arr, np.full(arr.shape[:2], 255, np.uint8)])
                elif arr.ndim == 2:
                    # 灰度 PNG：补成 RGBA（立绘不会走到这里，防御性处理）
                    g = np.ascontiguousarray(arr)
                    arr = np.dstack([g, g, g,
                                     np.full(g.shape, 255, np.uint8)])
                return np.ascontiguousarray(arr)
        except ImportError:
            pass                         # 没装 -> 走 PIL
        except Exception as e:
            # 装了但解这张图失败（坏流/不支持的特性）-> 也退 PIL，
            # 不能因为快路径异常就整帧丢
            self._last_err = "spng: %r" % (e,)

        # ② 兜底 PIL（原路径，逐位一致）
        try:
            from PIL import Image
            import io as _io
            img = Image.open(_io.BytesIO(raw))
            arr = np.array(img)
            if arr.ndim == 3 and arr.shape[2] == 3:
                arr = np.dstack([arr, np.full(arr.shape[:2], 255, np.uint8)])
            return np.ascontiguousarray(arr)
        except Exception as e:
            self._last_err = "decode: %r" % (e,)
            return None

    def _grab(self):
        """抓一帧 -> numpy RGBA。

        **优先从 canvas 取（toDataURL）**：宿主页 PIXI.Application 已开
        preserveDrawingBuffer，canvas 里是**透明底立绘本体**；
        view.grab() 抓的是整个 QWidget（含深色窗口背景，alpha 全 255，
        裁不出立绘边界——实测踩过）。toDataURL 失败才退回 grab。
        """
        img = self._grab_canvas()
        if img is not None: return img
        return self._grab_widget()

    def _grab_canvas(self):
        """canvas.toDataURL() -> numpy RGBA（真正的透明底画面）。

        v3.6：实现挪到 `grab_rgba`（多了页面侧固定 ROI 一条快路），这里
        保留名字给既有调用点/测试用。"""
        return self.grab_rgba(None)

    def _grab_widget(self):
        """view.grab() -> numpy RGBA。"""
        Qt, QTimer, QEventLoop, QBuffer, QByteArray, QIODevice, QImage, \
            QApplication, QWidget = _qt_imports()
        wv = getattr(self._preview, "view", None)
        if wv is None:
            self._last_err = "grab: no view"
            return None
        try:
            pix = wv.grab()
        except Exception as e:
            self._last_err = "grab: %r" % (e,)
            return None
        if pix is None or pix.isNull(): return None
        img = pix.toImage().convertToFormat(QImage.Format_RGBA8888)
        w, h = img.width(), img.height()
        if w <= 0 or h <= 0: return None
        ptr = img.bits()
        try:
            buf = np.frombuffer(ptr, np.uint8, count=w * h * 4)
        except TypeError:
            buf = np.frombuffer(bytes(ptr), np.uint8)[:w * h * 4]
        # **必须 copy**：QImage.bits() 返回的是 Qt 内部缓冲的视图，QImage
        # 离开作用域后内存即被释放/复用——直接把视图交出去会让下游拿到
        # 悬垂数据（实测保存成 0 字节/进程崩溃）。
        return np.array(buf.reshape(h, w, 4), copy=True)

    # ---------------- 生命周期 ----------------
    def close(self):
        with self._lock:
            p = self._preview
            self._preview = None
            self._view = None
            self._booted = False
            self._sig_by_mid.clear()
            self._lip_sig_by_mid.clear()
            self._lip_pend.clear()
            clear_lip_readback()        # v3.7.3：回读台账一并清（防跨工程脏证据）
            self._manual_on = None      # 页面没了，幂等镜像必须一起作废
            if p is not None:
                with contextlib.suppress(Exception): p.clear_all()
                # v3.5.11：先把内部 QWebEngineView 的页面置空再销毁，
                # 否则 Qt 报 "WebEnginePage still not deleted"
                wv = getattr(p, "view", None)
                if wv is not None:
                    with contextlib.suppress(Exception): wv.setPage(None)
                    with contextlib.suppress(Exception): wv.deleteLater()
                with contextlib.suppress(Exception):
                    p.close()
                    p.deleteLater()
                # 让 Qt 真正处理 deleteLater（否则退到解释器清理时报错）
                with contextlib.suppress(Exception):
                    from PySide6.QtWidgets import QApplication
                    app = QApplication.instance()
                    if app is not None:
                        for _ in range(8):
                            app.processEvents()

    def stats(self):
        return {"renders": self._renders, "reloads": self._reloads,
                "last_ms": round(self._last_ms, 1),
                "boot_wait": round(self._boot_wait, 2),
                "ready": self._ready if hasattr(self, "_ready") else None,
                "err": self._last_err[:200]}


def shared_renderer(size=None):
    """进程级单例渲染器（导出/预览共用）。

    ★ 2026-12-12：按 `MUPPET_L2D_BACKEND` 选择后端。
      默认 "twe"（QtWebEngine），与历史行为完全一致。
    """
    global _RENDERER

    # ── Node 后端 ──
    if L2D_BACKEND == "node":
        if not _node_available():
            # 显式要求 node 却不可用：明确报错，不静默回退
            sys.stderr.write(
                "[l2d] MUPPET_L2D_BACKEND=node 但 Node 后端不可用；"
                "请检查 gl 模块与 live2d.min.js，"
                "或设 MUPPET_L2D_BACKEND=twe 回退\n")
            return None
        return _node_shared(size)

    # ── auto：优先 node ──
    if L2D_BACKEND == "auto" and _node_available():
        return _node_shared(size)

    # ── TWE（默认）──
    with _RENDERER_LOCK:
        if _RENDERER is None:
            try:
                _RENDERER = L2DRenderer(size or DEFAULT_SIZE)
            except Exception:
                _RENDERER = None
        return _RENDERER


def shutdown():
    """关全部后端（TWE + Node），并清口型台账。"""
    global _RENDERER, _NODE_RENDERER
    with _RENDERER_LOCK:
        if _RENDERER is not None:
            with contextlib.suppress(Exception):
                _RENDERER.close()
            _RENDERER = None
    with _NODE_LOCK:
        if _NODE_RENDERER is not None:
            with contextlib.suppress(Exception):
                _NODE_RENDERER.close()
            _NODE_RENDERER = None
    with _LIP_READBACK_LOCK:
        _LIP_READBACK.clear()
