# -*- coding: utf-8 -*-
"""多进程并行导出（v3.8.4）—— **实验性，真实负载下无收益，不建议使用**。

# ⚠️ 先看这个结论（2026-12-02 深夜实测）

真实工程（32270 帧 / 1080p / 双人同框 / 160 台词 / 25 特效）实测：

    段 2 单进程（300~306.5s，单立绘）      3.00 fps
    段 3 双进程（600~606.4s，双人同框）    3.28 fps 合计 = 每进程 1.80 fps

    **2 进程加速比 = 1.09x，等于没有加速。**
    而且并行后单个进程从 3.00 掉到 1.80 fps —— 慢 40%，
    因为多个 WebEngine 在抢同一块 GPU。

# 为什么之前测出 2.4x（全是错的方法）

    640x360 合成工程        2.41x   分辨率仅 1/9，GPU 没吃满
    1080p 从第 0 帧起       0.49x   前 2.7 秒**没有立绘**，测的是背景合成
    1080p 从第 600 帧起     2.00x   每进程只跑 55 帧，预热占了大头
    1080p 真实段 2/3        1.09x   ✅ 只有这个接近真实

规律：**序列越短、分辨率越低，加速比越虚高。**

三次同类错误：用合成工程代替真实工程、用短序列代替长序列、
没检查测试段里到底有没有立绘。

# 结论

**不要用这个模块。** 用单进程 `export.run` + `segment_sec`
（实测 3.0~4.2 fps，32270 帧约 113 分钟，是这台机器的真实成本）。

模块保留是因为：
  · 分段/续传/合并的逻辑（export_segments.py）本身是对的
  · 将来如果换了渲染架构（比如原生 GPU 渲染、不依赖 WebEngine），
    多进程可能重新有意义

# 已知缺陷（如果非要用）

  1. `export.stop` 管不到它（只认 VideoExportWorker），只能杀进程
  2. 子进程会变孤儿（父进程死后继续空转）
  3. 子进程没调 cv2.setNumThreads(1)（与主进程不一致，虽然实测不是卡死主因）

---

## 最初的设计说明（保留作背景，加速比那部分已被推翻）

剧本创作会话实测：17:55 的片子导出 113 分钟（6.33 倍实时）。

`l2d_renderer.py` 注释写明：
    「同一进程只能有一个 QWebEngineView 在跑渲染，多个会抢资源」

这限制的是**进程内**。设计意图是让每个子进程持一个独立 WebGL 上下文。
**但实测证明 GPU 是共享瓶颈，多进程只是把争抢从进程内挪到 GPU 上。**

## 架构

    主进程（调度）
      ├─ 读工程 -> 算总帧数 -> 按 segment_sec 切段
      ├─ 起 N 个子进程，每个导【下一个未完成段】
      ├─ 子进程崩了 -> 自动重试一次（换个段继续）
      └─ 全部完成后 -> 整条音频混一次 -> merge_parts 合并

    子进程（worker）
      ├─ 独立 QApplication + 独立 L2D 渲染器
      ├─ 只导自己拿到的段，输出 partNNNN.mp4
      └─ 写完立刻更新 manifest（原子写）

## 与单进程分段的关系

复用 `export_segments` 的 SegmentManifest / plan_segments / merge_parts，
不重复造。区别只在于「谁来跑这些段」：
  · 单进程：VideoExportWorker 内部按顺序切段
  · 多进程：本模块把段分给子进程

## 音频

**整条混一次**，不参与分段（剧本创作会话的建议，已采纳）。
这样配音永远不会在句子中间被切断，且各段音频不需要独立正确。
"""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

import export_segments as SE

# v3.9.7 编码前 RGB 哈希开关（GPT 验收实验用；未设则零开销）
_RGBHASH_PATH = os.environ.get("MUPPET_SEG_RGBHASH") or ""
_RGBHASH_ON = bool(_RGBHASH_PATH)
try:
    _RGBHASH_STEP = max(1, int(os.environ.get("MUPPET_SEG_RGBHASH_STEP")
                               or 30))
except (TypeError, ValueError):
    _RGBHASH_STEP = 30

# 子进程冷启动（QWebEngine + runtime boot）实测 1~3 秒。
# 段太短会让启动开销占比过高，所以给个下限。
MIN_SEG_SEC_PARALLEL = 60.0
MAX_PARALLEL = 4          # 实测 3 进程还有收益，4 未验证，上限先设 4

# v4.0.1（踩坑记录 2.7）：正在跑的并行导出登记表 -> export.stop 能停掉它。
# 以前 export.stop 只认单进程 worker（wb._export_worker），并行导出用的是
# 独立线程 + spawn 子进程，完全摸不到；强杀子进程还会被调度循环立刻补位。
# 现在每个 run_parallel 注册一个 cancel Event，主循环轮询到就杀子进程退出。
_ACTIVE = {}              # 规范化输出路径 -> {"cancel": Event, "out_path": 原文}
_ACTIVE_LOCK = threading.Lock()


def _key_of_path(p):
    return os.path.normcase(os.path.abspath(str(p or "")))


def cancel_active(out_path=None):
    """给正在跑的并行导出置取消标志。返回被取消项的输出路径列表。"""
    with _ACTIVE_LOCK:
        items = list(_ACTIVE.items())
    hit = []
    for key, item in items:
        if out_path and key != _key_of_path(out_path):
            continue
        ev = item.get("cancel")
        if ev is not None:
            with contextlib.suppress(Exception):
                ev.set()
                hit.append(str(item.get("out_path") or key))
    return hit


def active_paths():
    """当前在跑的并行导出输出路径列表（供 export.stop/诊断用）。"""
    with _ACTIVE_LOCK:
        return [str(v.get("out_path") or k) for k, v in _ACTIVE.items()]

# v3.10.3：本进程当前持有的分段目录租约（供 atexit 统一释放）。
# 为什么不用 try/finally：run_parallel 有 8+ 个 return 出口，
# 逐个加 finally 容易漏一个，漏了就永久占住锁、下次导出全被拒。
_LOCK_DIRS = set()

# 子进程脚本源码（写成临时文件后执行）。
# 为什么用子进程而不是 multiprocessing：QWebEngine 在 fork 出来的进程里
# 初始化 GPU 上下文会出问题（Windows 上 spawn 模式才安全），而且我们要
# 每个进程都是全新解释器，避免继承父进程的 Qt 状态。
_CHILD_SRC = r'''
# -*- coding: utf-8 -*-
"""并行导出的子进程：导好一个段就退出。

参数（argv[1] 的 JSON）：
    studio      工程目录
    proj_path   工程 json 路径（子进程自己 load，避免 pickle 复杂对象）
    out_dir     段输出目录
    part_index  要导第几段（1 基）
    start_frame 该段起始帧
    frames      该段帧数
    fps         帧率
    scale       缩放
    aid         幕 id（多幕工程）
    animate     是否逐帧渲染 L2D
    workers     合成线程数
    seg_dir     段目录（manifest 所在）
"""
import hashlib
import json
import os
import sys
import time

argv = json.loads(sys.argv[1])
sys.path.insert(0, argv["studio"])
os.chdir(argv["studio"])
# 必须 **不设** QT_QPA_PLATFORM=offscreen：
# 离屏下 WebGL 拿不到 GPU 上下文（实测 alpha 全空），必须真窗口（移出屏幕）
os.environ.pop("QT_QPA_PLATFORM", None)

# ★ v3.11.1：**子进程显式走 node 后端**（不继承父进程的 twe）
#
# 为什么必须在这里设：
#   父进程可能是 twe（用户没设环境变量，或老工程沿用默认），
#   子进程继承后每个子进程都会拉起**一整套 QtWebEngine**。
#   实测代价（7话 900 帧，parallel=1）：
#       compose 119.5 s = 133 ms/帧   ← 同进程只要 9.9 ms/帧
#   慢 13 倍，而且正是 Qt6WebEngineCore 崩溃的那个组件。
#
#   设成 node 后子进程用独立 child_process + headless-gl，
#   不走 WebEngine，既避开崩溃也快得多。
#
# 保留覆盖能力：父进程显式设了 MUPPET_L2D_BACKEND=twe 时不覆盖
# （便于排查「node 出问题想退回」的场景）。
_bk = str(os.environ.get("MUPPET_L2D_BACKEND", "") or "").strip().lower()
if _bk not in ("twe", "webengine", "qt"):
    os.environ["MUPPET_L2D_BACKEND"] = "node"

import numpy as np
import cv2
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer, QEventLoop

app = QApplication.instance() or QApplication([])

import video_export as VE
import video_model as V
import export_segments as SE

# v3.10.5：接上耗时埋点（用户要求「量清楚 compose 169ms 花在哪」）。
# 子进程是独立解释器，靠环境变量 MUPPET_EXPORT_PROFILE 打开。
# 每个子进程写**自己的**文件（路径加 _<pid>），避免多进程交错。
_PROF_ON = False
_PROF_MOD = None
try:
    # 关键：多进程共享同一个 MUPPET_EXPORT_PROFILE，全部追加到同一文件会交错。
    # 给每个子进程换路径（原路径 + _p<pid>），主进程再合并分析。
    _pv = str(os.environ.get("MUPPET_EXPORT_PROFILE", "")).strip()
    if _pv:
        if _pv.lower() in ("1", "true", "yes", "on"):
            _base = os.path.join(os.environ.get("TEMP") or ".",
                                 "muppet_export_profile.jsonl")
        else:
            _base = _pv
        _root, _ext = os.path.splitext(_base)
        os.environ["MUPPET_EXPORT_PROFILE"] = (
            "%s_p%d%s" % (_root, os.getpid(), _ext or ".jsonl"))
    import export_profiler as _EPF
    if _EPF.enabled():
        _PROF_ON = True
        _PROF_MOD = _EPF
except Exception:
    _PROF_ON = False

# v3.9.7 编码前 RGB 哈希开关（GPT 验收实验用；未设则零开销）
# 必须在**子进程源码内**定义 —— 子进程是独立解释器，
# 看不到主模块的 _RGBHASH_*。
_RGBHASH_PATH = os.environ.get("MUPPET_SEG_RGBHASH") or ""
_RGBHASH_ON = bool(_RGBHASH_PATH)
try:
    _RGBHASH_STEP = max(1, int(os.environ.get("MUPPET_SEG_RGBHASH_STEP")
                               or 30))
except (TypeError, ValueError):
    _RGBHASH_STEP = 30


def load_proj():
    p = argv["proj_path"]
    if p and os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return argv.get("proj") or {}


def main():
    proj = load_proj()
    # v4.0.1（踩坑记录 1.7）：子进程也要知道工程目录，相对 voice.path
    # （口型包络 / 素材相对路径）才解析得了
    if argv.get("proj_dir"):
        with __import__("contextlib").suppress(Exception):
            V.set_proj_context(argv["proj_dir"])
    idx = int(argv["part_index"])
    start = int(argv["start_frame"])
    cnt = int(argv["frames"])
    fps = float(argv["fps"])
    # v3.10.2（**修复 P1-1 的根因**）：区间起点帧号。
    #
    # v3.9.2 就给 payload 加了 frame_base（主进程 522 行确实传了），
    # 注释也写着「子进程用 (frame_base + start + k)/fps」——
    # 但**子进程从来没读过这个字段**，一直在用 `f = start + k`。
    #
    # 后果（2026-12-10 实测复现）：
    #   导出 100~101s（start_frame=0，应为绝对第 3000 帧）
    #   -> t = 0/30 = 0.0  -> **渲染的是片头**
    #   导出 200~201s 也一样 -> 两个区间的画面完全相同
    #   而且耗时一样（3.7s），因为根本就是同一段
    #
    # 非区间导出时 frame_base=0，行为不变（老路径不受影响）。
    frame_base = int(argv.get("frame_base") or 0)
    scale = float(argv.get("scale") or 1.0)
    aid = argv.get("aid")
    animate = bool(argv.get("animate", True))
    workers = int(argv.get("workers") or 4)

    W = max(2, int(round(proj["width"] * scale)) & ~1)
    H = max(2, int(round(proj["height"] * scale)) & ~1)

    part_path = os.path.join(argv["out_dir"], SE.part_name(idx))
    # 已存在就先删（重试时避免叠加写入）
    with __import__("contextlib").suppress(OSError):
        os.remove(part_path)

    t0 = time.time()
    err = ""
    written = 0
    # v3.10.5：每个子进程独立计时（reset 清掉可能的残留）
    if _PROF_ON:
        with __import__("contextlib").suppress(Exception):
            _PROF_MOD.reset()
    # v3.10.5：分项耗时埋点（用户要求「量清楚 4 进程 42.5 fps 卡在哪」）。
    #
    # 子进程之前只有总耗时 t0，没有任何分项 —— 所以「为什么 4 进程只有
    # 42.5 fps」一直没答案。这里拆成 5 段：
    #   pump     pump_events(3) × 2（子进程特有，单进程主路径没有）
    #   compose  compose_frame（含 L2D 取帧 + 滤镜 + 贴图 + 字幕）
    #   cvt      cv2.cvtColor(RGB2BGR)
    #   write    vw.write（编码 + 写盘）
    #   resize   尺寸不符时的 resize（正常为 0）
    # 用 perf_counter（比 time.time 精度高、不受系统时钟调整影响）。
    _sec = {"pump": 0.0, "compose": 0.0, "cvt": 0.0, "write": 0.0,
            "resize": 0.0, "prog": 0.0}
    try:
        # 起泵（animate 时）
        if animate:
            import l2d_pump as LPM
            LPM.pump().configure(True, fps, workers)
            # ★ v3.11.1：**告诉泵实际输出尺寸**（原先子进程漏了这一步）
            #
            # 主进程的 VideoExportWorker.run() 里有（v3.11.2 加的）：
            #     if self.l2d_animate:
            #         _LPM2.pump().set_render_size(W, H)
            # 而子进程这条路径**没有**，于是子进程一直按模型原始分辨率
            # （1920x1080）渲染，再由 compose 缩到 720p —— 白算 2.25 倍像素。
            #
            # 实测（7话 900 帧，scale=0.6667）：
            #     子进程 compose 113204 ms / 900 = 125.8 ms/帧
            #     同进程 compose          10.6 ms/帧
            # 而这 12 倍差里，prefetch 贡献为 0（node 后端下 prefetch
            # 一个状态都渲染不出来），真正的原因就是这个。
            #
            # L2D 官方口径（见 video_export.py 同处注释）：
            #     renderFrame 10.88 ms（1920x1080）-> 4.30 ms（960x540）= 2.5x
            try:
                LPM.pump().set_render_size(W, H)
            except Exception:
                pass          # 老版泵没有这个方法时忽略，行为回到从前
            if not LPM.pump().start():
                err = "pump start failed"
            else:
                # v3.9.2（**分段拼接一致性修复**）：
                #
                # 子进程是新进程，页面的 s.k 从 0 起，而每帧传的 k 是
                # 「片段内相对步号」（t_local*fps，可能几百）。
                # 页面 seek(k) 的语义是「从当前 s.k 走到 k+1」，不是定位，
                # 所以本段的物理状态与整片连续渲染到同一帧**必然不同**。
                #
                # 实测（test_planA_reload.py，roi 固定排除框抖动）：
                #     整片连续到 t  -> 与「清模型重载 + 走 k 步」逐位相同
                #     直接跳步到 t  -> 形状都不同（(884,746) vs (791,494)）
                #
                # 所以段起点做一次硬复位：清 lane + 清页面模型 + 作废
                # 渲染器加载状态 -> 第一帧走全新 loadModel 路径，
                # 物理状态（发丝/布料弹簧/眨眼）回到「首次」。
                #
                # 代价：每 slot 一次 loadModel（~0.7s），一次性。
                # 收益：分段产物与整片逐位一致 —— 预渲染的前提。
                with __import__("contextlib").suppress(Exception):
                    _ri = LPM.pump().reset_for_segment(
                        why="子进程段起点 part=%s" % argv.get("part_index"))
                    print("[段复位] %s" % json.dumps(
                        _ri, ensure_ascii=False))

        vw = cv2.VideoWriter(part_path,
                             cv2.VideoWriter_fourcc(*"mp4v"),
                             fps, (W, H))
        if not vw.isOpened():
            print("RESULT " + json.dumps(
                {"ok": False, "err": "VideoWriter open failed"}))
            return 1

        sm = VE.SourceManager()
        # v3.9.5 修 bug：canvas 必须是**工程原始尺寸**，不能是缩放后的。
        #
        # 原来写的是 `canvas = np.zeros((H, W, 3))`，而 H/W 是缩放后的
        # （W = proj_width * scale）。但 `compose_frame` 内部是：
        #
        #     H_p, W_p = int(proj["height"]), int(proj["width"])   # 原始尺寸
        #     if canvas is None: canvas = np.zeros((H_p, W_p, 3))
        #     else: canvas[...] = 0
        #     ... 往 canvas 上贴**原始尺寸**的图层 ...
        #
        # 所以 scale<1 时，往 540x960 的 canvas 里贴 1080x1920 的图层
        # -> ValueError: could not broadcast input array from shape
        #                 (1080,1920,3) into shape (540,960,3)
        #
        # **实测**：手工 spawn 子进程跑 scale=0.5，30 帧里第一帧就抛这个错，
        # `written=0`，产物 0 字节。也就是说**所有非「跟工程」档位的
        # 多进程导出都是坏的**（720p/540p/480p 全套）。
        #
        # 修法：canvas 用原始尺寸接合成结果，再由下面既有的
        # `if img.shape[0] != H or img.shape[1] != W: cv2.resize(...)`
        # 缩到目标尺寸写盘。既有 resize 逻辑本来就在，只是 canvas 传错了。
        _pw = int(proj["width"])
        _ph = int(proj["height"])
        canvas = np.zeros((_ph, _pw, 3), np.uint8)

        # ---------------- v3.8.5 关键修复：必须让 Qt 事件循环跑起来 ----------------
        #
        # 剧本创作会话实测发现的 **严重 bug**（我写的）：
        #   原来这里是裸的同步 for 循环，全程不回到事件循环 ->
        #   l2d_pump 靠 **QTimer** 驱动（见 l2d_pump.py 注释「被 QTimer 驱动」）
        #   -> timer 永远不响 -> 队列无人服务 ->
        #   response 里 job.done.wait(3.0) 等不到心跳，判 _starved=True ->
        #   **之后所有 request 直接 return None** -> 每帧都写同一张定格图。
        #
        # 后果极其隐蔽：子进程照样"成功"输出 32270 帧、时长正确、
        # 色数也够（4~6 万，因为定格图本身就是真立绘），
        # 但**动作/口型全没有**。而速度会假快（跳过了 38ms/帧的渲染）。
        #
        # 修法：每帧先泵一下事件循环，让 QTimer 有机会推进页面渲染。
        def pump_events(ms=3):
            loop = QEventLoop()
            QTimer.singleShot(int(ms), loop.quit)
            loop.exec()

        for k in range(cnt):
            # v3.10.2：绝对帧号 = 区间起点 + 段内相对帧号（修复 P1-1 根因）
            # 原来写的是 `f = start + k`，漏了 frame_base，
            # 于是「导 100~101s」渲染的是片头第 0~30 帧。
            f = frame_base + start + k
            t = f / fps
            _t_pump0 = time.perf_counter()
            # 先给事件循环一点时间（让上一帧的 QTimer 有机会触发）
            pump_events(3)
            _sec["pump"] += (time.perf_counter() - _t_pump0) * 1000.0
            try:
                _t_c0 = time.perf_counter()
                img = VE.compose_frame(proj, t, sm.get, canvas=canvas,
                                       aid=aid, subtitle=True)
                _sec["compose"] += (time.perf_counter() - _t_c0) * 1000.0
            except Exception as e:
                err = "compose %d: %r" % (k, e)
                break
            # compose_frame 内部会调 pump().request()，那是**阻塞等待**的。
            # 光靠上一行的 pump_events 不够：request 在等 job.done 时
            # 主线程是被占住的，QTimer 依然不响。
            # 所以 request 内部那段 wait 期间必须也有事件循环在转 ——
            # 这一点由 l2d_pump 自己的 _wait 机制保证（它在首次
            # STARVE_CHECK_S 内能吃到心跳就不会判饿死）。
            # 我们能做的是：**每帧都回到事件循环一次**，
            # 让它有机会递增 _beats。
            _t_pump1 = time.perf_counter()
            pump_events(3)
            _sec["pump"] += (time.perf_counter() - _t_pump1) * 1000.0
            if img is None or getattr(img, "size", 0) == 0:
                # 空帧也要写（保持帧数对齐），写黑帧
                img = np.zeros((H, W, 3), np.uint8)
            if img.shape[0] != H or img.shape[1] != W:
                _t_rs = time.perf_counter()
                img = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA)
                _sec["resize"] += (time.perf_counter() - _t_rs) * 1000.0
            # v3.9.7 **编码前 RGB 哈希**（GPT 审查要求的关键实验）：
            #
            # 之前的验收只比了**编码后的 mp4**，所以「PSNR 28.4 dB 是编码差异
            # 还是渲染差异」根本没被证明 —— 相关性 0.988 只能说明「画面在
            # 同样地动」，说明不了「同帧同像素」。
            #
            # 这里在 vw.write() **之前**把 RGB 帧哈希记下来，
            # 就有了一条不经过 H264 的判据：
            #     · 编码前逐位相同 + 编码后不同  -> 编码/合并链路造成
            #     · 编码前就不同                  -> 渲染或时间状态问题
            #
            # 开关：MUPPET_SEG_RGBHASH=<jsonl 路径>
            #   （未设则零开销：下面只是一次模块级 bool 判断）
            # 只记选定帧，避免写盘过大（GPT 建议：段首/段尾/段中各取几帧）。
            if _RGBHASH_ON and (k < 3 or k >= cnt - 3
                                or (k % _RGBHASH_STEP == 0)):
                with __import__("contextlib").suppress(Exception):
                    _hh = hashlib.md5(
                        np.ascontiguousarray(img).tobytes()).hexdigest()[:16]
                    _rec = {"part": int(idx), "k": int(k), "f": int(f),
                            "t": round(float(t), 6), "shape": list(img.shape),
                            "md5": _hh}
                    with open(_RGBHASH_PATH, "a", encoding="utf-8") as _hf:
                        _hf.write(json.dumps(_rec) + "\n")
            _t_cv2bgr = time.perf_counter()
            _bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
            _sec["cvt"] += (time.perf_counter() - _t_cv2bgr) * 1000.0
            _t_w = time.perf_counter()
            vw.write(_bgr)
            _sec["write"] += (time.perf_counter() - _t_w) * 1000.0
            written += 1
            # v3.8.5 进度上报：每 20 帧写一个小文件。
            #
            # 为什么不用「主进程扫段文件帧数」：
            #   正在写入的 mp4 还没写 moov，cv2/ffmpeg 都读不到帧数。
            # 也不用「按文件大小估算」：
            #   编码复杂度段间差异大，且没有已完成段做标定时误差极大
            #   （实测 320x180 的小段只有几十 KB，估出来恒为 0）。
            # 子进程自己最清楚写了多少帧，直接告诉主进程最准。
            if (k % 20 == 0) or (k == cnt - 1):
                with __import__("contextlib").suppress(Exception):
                    _pf = os.path.join(argv["out_dir"],
                                       "_prog_%d.txt" % idx)
                    _tmpf = _pf + ".tmp"
                    with open(_tmpf, "w", encoding="utf-8") as _f:
                        _f.write("%d/%d" % (written, cnt))
                    os.replace(_tmpf, _pf)
        # v3.10.5：把 profiler 的数据 flush 出去（compose_frame 内部的
        # render.src_fig / compose.sub / frame.wait 等 20+ 项都在这）。
        if _PROF_ON:
            with __import__("contextlib").suppress(Exception):
                _PROF_MOD.flush()
        # v3.10.5：把分项耗时写成 jsonl，供主进程汇总分析。
        # 用 jsonl 而不是 json：万一多次调用，追加就行，不用管覆盖。
        with __import__("contextlib").suppress(Exception):
            _tot = time.time() - t0
            _rec = {"part": int(idx), "frames": int(written),
                    "total_s": round(_tot, 3),
                    "sections": {k2: round(v2, 1) for k2, v2 in _sec.items()}}
            with open(os.path.join(argv["out_dir"],
                                   "_prof_%d.jsonl" % idx),
                      "a", encoding="utf-8") as _pf2:
                _pf2.write(json.dumps(_rec) + "\n")
        with __import__("contextlib").suppress(Exception):
            sm.close_all()
        vw.release()          # 必须 release，否则 moov 不写、段不可读
    except Exception as e:
        err = "fatal: %r" % (e,)

    sec = time.time() - t0
    # 回读校验：帧数对不对
    got = SE.count_frames(part_path)
    ok = (not err) and written == cnt and got > 0 and abs(got - cnt) <= 2
    print("RESULT " + json.dumps({
        "ok": bool(ok), "part": idx, "written": written, "got": got,
        "expect": cnt, "sec": round(sec, 2), "err": err[:200]}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
'''


def _write_child_script(work_dir):
    p = os.path.join(work_dir, "_parallel_child.py")
    with open(p, "w", encoding="utf-8") as f:
        f.write(_CHILD_SRC)
    return p


def _python_exe():
    """当前解释器路径（子进程用同一个）。"""
    return sys.executable or "python"


def run_parallel(proj, out_path, fps, size, segment_frames,
                 proj_path=None, aid=None, animate=True, workers=4,
                 scale=1.0, parallel=2, on_progress=None,
                 timeout_per_part=7200, time_range=None, proj_dir=None,
                 cancel_event=None):
    """多进程并行导出的**公开入口**（负责锁的生命周期）。

    ## 为什么不把锁写在 impl 里

    v3.10.4（GPT 审查指出 P1-A）：**锁必须在本次导出结束时释放**。

    初版把 `acquire_lock` 写在主体里、释放只靠 `atexit` —— 于是同一
    应用连续导两次到同一目录时，第二次被拒（报「另一个导出任务正在
    使用这个分段目录（PID = 自己）」）。批量导出会立刻踩到。

    改成「外层 wrapper 拿锁 + finally 释放」的理由：
      · 主体有 6 个函数级 return 出口，逐个加 finally 容易漏
        （这正是当初图省事用 atexit 的动机，结果引入了 bug）
      · 包一层只需要一处 try/finally，且不动那 400 行主体
      · atexit 保留作兜底（进程被强杀时 acquire 的 _pid_alive 也能抢死锁）

    ## seg_dir 的算法必须与主体一致

    两处都算 `dirname(abspath(out_path)) + "_segments"`，
    抽成 `_seg_dir_of()` 避免哪天改了一处忘了另一处。
    """
    seg_dir = _seg_dir_of(out_path)
    got, msg = SE.acquire_lock(seg_dir, note=out_path)
    if not got:
        return False, msg, {}
    # v4.0.1：登记取消事件（export.stop 通过 cancel_active() 置位）
    _ev = cancel_event if cancel_event is not None else threading.Event()
    _key = _key_of_path(out_path)
    with _ACTIVE_LOCK:
        _ACTIVE[_key] = {"cancel": _ev, "out_path": str(out_path)}
    try:
        return _run_parallel_impl(
            proj, out_path, fps, size, segment_frames,
            proj_path=proj_path, aid=aid, animate=animate,
            workers=workers, scale=scale, parallel=parallel,
            on_progress=on_progress, timeout_per_part=timeout_per_part,
            time_range=time_range, proj_dir=proj_dir, cancel_ev=_ev)
    finally:
        with _ACTIVE_LOCK:
            _cur = _ACTIVE.get(_key)
            if _cur is not None and _cur.get("cancel") is _ev:
                _ACTIVE.pop(_key, None)
        # 正常结束 / 异常 / 提前 return / 取消 —— 都释放
        with contextlib.suppress(Exception):
            SE.release_lock(seg_dir)


def _seg_dir_of(out_path):
    """分段目录（与主体内的算法保持一致）。"""
    outdir = os.path.dirname(os.path.abspath(str(out_path))) or "."
    return os.path.join(outdir, "_segments")


def _run_parallel_impl(proj, out_path, fps, size, segment_frames,
                 proj_path=None, aid=None, animate=True, workers=4,
                 scale=1.0, parallel=2, on_progress=None,
                 timeout_per_part=7200, time_range=None, proj_dir=None,
                 cancel_ev=None):
    """多进程并行导出。**阻塞**直到完成（调用方应放在线程里）。

    参数：
        proj            工程 dict（用于算段与合并；子进程会自己 load）
        out_path        成品路径
        fps             帧率
        size            (W, H)
        segment_frames  每段帧数
        proj_path       工程 json 路径（子进程优先用它 load；None 则传 proj）
        aid             幕 id
        animate         是否逐帧渲染 L2D
        workers         每进程的合成线程数
        scale           缩放
        parallel        并行进程数（1~4）
        on_progress     回调 (done_parts, total_parts, msg)
        timeout_per_part 单段超时秒
        time_range      v3.9.2：只导 (start_sec, end_sec) 区间；None=全片。
                        **帧号仍是工程绝对帧号**（子进程按 start/fps 算 t），
                        只是段规划与合并范围被限制在区间内。

    返回 (ok, msg, info)。

    v3.9.2 补 time_range 的原因：
        原来这个函数**只导全片**（total = project_duration * fps），
        而 video_workbench._start_export_parallel 里只把 time_range 拿去算
        seg_sec，实际仍然导全片 —— 用户在对话框选「只导 10~20 秒」，
        多进程路径会把整片重导一遍（实测 8 秒的测试区间被切成 128 段、
        跑一整夜也跑不完）。
    """
    import video_model as V

    parallel = max(1, min(MAX_PARALLEL, int(parallel or 1)))
    full_total = max(1, int(round(V.project_duration(proj, aid) * fps)))
    # ---- v3.9.2：区间裁到帧范围 ----
    # _f0：本区间第一帧的**工程绝对帧号**（子进程用它算 t = f/fps）
    # total：本区间的帧数（段规划与进度用）
    _f0 = 0
    total = full_total
    if time_range is not None:
        with contextlib.suppress(Exception):
            a, b = float(time_range[0]), float(time_range[1])
            if b > a:
                _f0 = max(0, int(round(a * fps)))
                _f1 = min(full_total, int(round(b * fps)))
                if _f1 > _f0:
                    total = _f1 - _f0
    # v3.10.3：**段长要跟着进程数走**。
    #
    # 原来直接 `plan_segments(total, segment_frames)`，而它不知道有几个进程 ——
    # 用户设「每段 60 秒」导 55 秒区间时只切出 1 段，4 进程里 3 个白起停。
    # 2026-12-10 实测踩到：三轮基准全部 1 段，据此得出的
    # 「多进程负收益」结论完全无效。
    _seg_before = int(segment_frames or 0)
    segment_frames = SE.fit_segment_frames(total, segment_frames, parallel)
    segs = SE.plan_segments(total, segment_frames)
    if not segs:
        return False, "没有可导的帧", {}
    if _seg_before and segment_frames != _seg_before:
        with contextlib.suppress(Exception):
            print("[并行] 段长按进程数修正：%d -> %d 帧（%d 秒，切出 %d 段供 %d 进程）"
                  % (_seg_before, segment_frames,
                     round(segment_frames / max(1e-9, fps)), len(segs), parallel))

    outdir = os.path.dirname(os.path.abspath(out_path)) or "."
    seg_dir = os.path.join(outdir, "_segments")
    os.makedirs(seg_dir, exist_ok=True)

    # v3.10.3：**并发互斥**。
    #
    # `_segments` 目录名固定，两个导出任务同时跑会争抢 part0001.mp4 和
    # manifest（原来无任何锁）。这里拿一个 pid 租约，拿不到就明确拒绝，
    # 而不是让两个任务互相覆盖、产出一个「看起来正常但内容混乱」的成片。
    #
    # v3.10.4（GPT 审查指出 P1-A）：**锁现在由外层 run_parallel() 拿和放**。
    #
    # 这里不能自己再 acquire 一次 —— 那会和外层自己抢锁，第二次同目录
    # 导出立刻被拒（报「另一个导出任务正在使用这个分段目录（PID = 自己）」）。
    # 锁的生命周期统一由 wrapper 的 try/finally 管理。

    sig = SE.proj_hash(proj, aid)
    # v3.10.2：区间指纹（修复 P1-1：不同区间复用错误分段）
    _rsig = SE.range_sig(time_range, fps, full_total)
    # v3.10.4（GPT 审查指出 P1-C）：**渲染配置指纹**。
    # 只有 proj_hash + range_sig 不够 —— 先导 1080p 再导 720p 会复用旧段。
    # ★ v3.11.1：**后端也必须进指纹**。
    # 实测踩到：默认后端从 twe 切到 node 后重跑同一区间，
    # check_project 判「配置一致」-> 复用 twe 的旧段 ->
    # 看起来 612 fps 飞快，实际一帧没渲染；且 twe/node 出图不同
    # （同段 6 帧比对 mean=21.8、37.8% 像素有差异），复用等于混后端。
    _bk_now = ""
    try:
        import l2d_renderer as _LR
        _bk_now = str(getattr(_LR, "L2D_BACKEND", "") or "")
    except Exception:
        _bk_now = ""
    _rendsig = SE.render_sig(scale=scale, animate=animate, fps=fps,
                             backend=_bk_now)
    # 编码档也要进（它影响段文件体积，换档后复用没意义）
    # 注意：run_parallel 没有 codec 参数（子进程写死 mp4v），
    # 所以这里不加 codec，避免写一个不存在的配置进指纹。
    mf = SE.SegmentManifest(seg_dir, total_frames=total, fps=fps,
                            segment_frames=segment_frames,
                            out_path=out_path, proj_sig=sig,
                            range_sig=_rsig, render_sig=_rendsig)
    mf.load()
    ok_sig, why = mf.check_project(sig, _rsig, _rendsig)
    if not ok_sig:
        # ★ v3.11.1：配置变了 -> **归档旧段，不再直接删**
        #
        # 用户实测（2026-12-14）：
        #   「我用它补导段 5（只导 480~600s），结果第七章已完成的 5 段
        #     （约 136 MB）全部被清掉，manifest 的 out_path 被改写成新任务路径」
        #
        # 原来这里直接 `os.remove(part*.mp4)` + 删 manifest。问题在于：
        #   · 用户可能只是**换区间补导**，旧段仍有价值（另有 out_path 可拼）
        #   · 136 MB 的重渲染成本可能是几十分钟
        #   · 删除不可逆，且没有任何提示
        #
        # 现在：挪到 seg_dir/_archive_<时间戳>_<原因>/ 下，
        # 并打印归档路径。磁盘不够时**仍然归档失败就报错**，
        # 绝不静默删数据。
        _archived = None
        try:
            import time as _time
            _tag = _time.strftime("%Y%m%d_%H%M%S")
            # 原因压缩成安全短名（why 可能是中文长句）
            _why_key = "changed"
            _wl = str(why or "").lower()
            if "range" in _wl:
                _why_key = "range"
            elif "render" in _wl or "config" in _wl:
                _why_key = "config"
            elif "proj" in _wl or "工程" in _wl:
                _why_key = "proj"
            _adir = os.path.join(seg_dir, "_archive_%s_%s" % (_tag, _why_key))
            _moved = 0
            _targets = []
            for f in os.listdir(seg_dir):
                if f.startswith("part") and f.endswith(".mp4"):
                    _targets.append(f)
            if os.path.isfile(mf.path):
                _targets.append(os.path.basename(mf.path))
            if _targets:
                os.makedirs(_adir, exist_ok=True)
                for f in _targets:
                    src = os.path.join(seg_dir, f)
                    if os.path.isfile(src):
                        os.replace(src, os.path.join(_adir, f))
                        _moved += 1
                if _moved:
                    _archived = _adir
                    print("[export_parallel] 配置变更(%s)，已归档 %d 个旧段到 %s"
                          % (why or "?", _moved, _adir), flush=True)
        except Exception as _e:
            # 归档失败：宁可中止，也不能删用户数据
            return (False,
                    "配置变更需要重建分段，但归档旧段失败：%r。"
                    "为免误删，本次导出已中止（旧段仍在 %s）"
                    % (_e, seg_dir), {})
        mf = SE.SegmentManifest(seg_dir, total_frames=total, fps=fps,
                                segment_frames=segment_frames,
                                out_path=out_path, proj_sig=sig,
                                range_sig=_rsig, render_sig=_rendsig)
        if _archived:
            mf.data["archived_from"] = os.path.basename(_archived)
    mf.data["total_frames"] = total
    mf.data["fps"] = fps
    mf.data["segment_frames"] = segment_frames
    mf.data["proj_hash"] = sig
    mf.data["range_sig"] = _rsig
    mf.data["render_sig"] = _rendsig
    mf.plan()
    done_n, all_n = mf.verify()

    if on_progress:
        with contextlib.suppress(Exception):
            on_progress(_frames_of_parts(done_n), total,
                        "已有 %d/%d 段完成" % (done_n, all_n))

    child = _write_child_script(seg_dir)
    py = _python_exe()

    # 把工程写到临时文件（子进程 load 比传 dict 更稳，b64 太大）
    tmp_proj = None
    if not (proj_path and os.path.isfile(proj_path)):
        tmp_proj = os.path.join(seg_dir, "_proj_snapshot.json")
        with open(tmp_proj, "w", encoding="utf-8") as f:
            json.dump(proj, f, ensure_ascii=False)
        proj_path = tmp_proj

    # ---------- 调度循环 ----------
    lock = threading.Lock()
    results = {}
    running = {}                 # proc -> (part_index, start, cnt)
    failed_parts = set()
    retried = set()

    # v4.0.1（踩坑记录 3.3）：清掉上一轮残留的 _prog_*.txt（旧任务帧数，
    # 段号变了以后会被误读成本轮进度）
    with contextlib.suppress(Exception):
        for _fn in os.listdir(seg_dir):
            if _fn.startswith("_prog_") and _fn.endswith(".txt"):
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(seg_dir, _fn))

    pending = list(mf.pending())     # [(idx, start, cnt)]

    # v3.8.5：on_progress 统一成**帧数**语义（原来有段级/帧级两套，
    # 命令层要猜是哪一种，容易错）。段级调用点在这里换算。
    def _frames_of_parts(_done_count=None):
        """已完成段 -> 已写帧数。

        两个坑（实测踩到）：
          ① 之前生成这段代码时 `"parts"` / `"frames"` 的引号丢了，
             变成裸变量名 -> 运行时 NameError（被 suppress 吞掉 -> 恒返回 0）
          ② **不能按「前 N 段」算**：并行导出是乱序完成的，
             第 3 段可能先于第 1 段完成。原来按 sorted(keys)[:N] 取，
             并行下经常算错。
        正确做法：遍历 manifest，把 done=True 的段的 frames 全加起来。
        """
        with contextlib.suppress(Exception):
            ps = (mf.data.get("parts") or {})
            acc = 0
            for k in ps:
                p = ps.get(k) or {}
                if p.get("done"):
                    acc += int(p.get("frames") or 0)
            return acc
        return 0
    t_all = time.time()

    def spawn(part):
        idx, start, cnt = part
        payload = {
            "studio": os.path.dirname(os.path.abspath(__file__)),
            "proj_path": proj_path, "out_dir": seg_dir,
            # v3.9.2：start 是**区间内**的相对帧号，frame_base 是区间的
            # 工程绝对起始帧号。子进程用 (frame_base + start + k)/fps
            # 算 t，保证区间导出也落在正确的时间线上。
            "part_index": idx, "start_frame": start, "frames": cnt,
            "frame_base": int(_f0),
            "fps": fps, "scale": scale, "aid": aid,
            "animate": bool(animate), "workers": workers,
            "seg_dir": seg_dir,
            "proj_dir": str(proj_dir or ""),
        }
        cmd = [py, child, json.dumps(payload, ensure_ascii=False)]
        try:
            p = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=os.path.dirname(os.path.abspath(__file__)),
                creationflags=0x08000000)
        except Exception as e:
            with lock:
                results[idx] = {"ok": False, "err": "spawn: %r" % (e,)}
                failed_parts.add(idx)
            return None
        with lock:
            running[p.pid] = (p, idx, start, cnt, time.time())
        return p

    def collect(p, timeout):
        """读子进程 RESULT 行。"""
        try:
            out, errb = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(Exception):
                p.kill()
            return {"ok": False, "err": "timeout"}
        txt = (out or b"").decode("utf-8", "replace")
        for line in txt.splitlines():
            if line.startswith("RESULT "):
                with contextlib.suppress(Exception):
                    return json.loads(line[7:])
        tail = (errb or b"").decode("utf-8", "replace").strip().splitlines()
        return {"ok": False, "err": "no RESULT; " + (tail[-1][:120]
                                                    if tail else "")}

    # 启动初始批次
    while pending and len(running) < parallel:
        if cancel_ev is not None and cancel_ev.is_set():
            break
        part = pending.pop(0)
        if spawn(part) is None:
            continue

    # 主循环：谁先完就补谁
    _last_scan = 0.0
    _seen_frames = {}            # part idx -> 已判定为"完成"（=满帧）
    _done_bytes = {}             # part idx -> 该段最终字节数
    _bytes_per_frame = 0.0       # 由已完成段标定，用于估算进行中段的进度
    # 初始批次启动前就被取消（pending 为空时 while 不执行）也要算取消
    _cancelled = bool(cancel_ev is not None and cancel_ev.is_set())
    while running:
        # v4.0.1（踩坑记录 2.7）：取消标志 —— 杀子进程并退出调度循环
        # （以前 export.stop 摸不到并行导出；杀掉子进程还会被立刻补位）
        if cancel_ev is not None and cancel_ev.is_set():
            _cancelled = True
            with lock:
                for _pid, (_p, _i, _s, _c, _t) in list(running.items()):
                    with contextlib.suppress(Exception):
                        _p.kill()
            break
        # v3.8.5 帧级进度：每 2 秒扫一次段目录，统计已写帧数。
        #
        # 为什么需要（剧本创作会话指出的缺陷）：
        #   原来只靠 on_progress 在**段完成时**回调，短工程只有 1 段，
        #   全程 frames_done 都是 0，轮询方以为没在动。
        #   而段长 5 分钟的话，一个段内也有 40+ 秒看不到任何进展。
        #
        # 为什么不靠子进程主动上报：那要改子进程协议（写文件/走管道），
        # 而且子进程崩了上报就断。主进程自己扫描更可靠 ——
        # 段文件是子进程逐帧写的，cv2 读帧数很快（几十毫秒）。
        if on_progress is not None:
            _now_p = time.time()
            if _now_p - _last_scan >= 0.5:
                _last_scan = _now_p
                with contextlib.suppress(Exception):
                    _written = 0
                    for _idx, _st, _cnt in segs:
                        # 优先读子进程上报的进度文件（最准）
                        _pf = os.path.join(seg_dir,
                                           "_prog_%d.txt" % _idx)
                        _got = None
                        if os.path.isfile(_pf):
                            with contextlib.suppress(Exception):
                                with open(_pf, encoding="utf-8") as _f:
                                    _txt = _f.read().strip()
                                if "/" in _txt:
                                    _got = int(_txt.split("/")[0])
                        if _got is not None:
                            _written += max(0, min(_cnt, _got))
                            continue
                        # 没上报文件：已完成的段按记录算
                        if _seen_frames.get(_idx) == _cnt:
                            _written += _cnt
                    if _written > 0:
                        with contextlib.suppress(Exception):
                            on_progress(_written, total,
                                        "并行导出 %d/%d 帧"
                                        % (_written, total))

        # 轮询已完成（不用 wait 阻塞，便于响应全部）
        finished = []
        for pid, (p, idx, start, cnt, t0) in list(running.items()):
            if p.poll() is not None:
                finished.append(pid)
            elif (time.time() - t0) > timeout_per_part:
                with contextlib.suppress(Exception):
                    p.kill()
                finished.append(pid)
        if not finished:
            time.sleep(0.4)
            continue

        for pid in finished:
            with lock:
                item = running.pop(pid, None)
            if not item:
                continue
            p, idx, start, cnt, t0 = item
            r = collect(p, timeout=120)
            ok = bool(r.get("ok"))
            with lock:
                results[idx] = r
            if ok:
                mf.mark_done(idx, cnt)
                # 标定「字节/帧」：用这个已完成段的实际数据，
                # 后续进行中段的进度估算才有依据
                with contextlib.suppress(Exception):
                    _fp2 = os.path.join(seg_dir, SE.part_name(idx))
                    if os.path.isfile(_fp2) and cnt > 0:
                        _done_bytes[idx] = os.path.getsize(_fp2)
                        _seen_frames[idx] = cnt
                        _tot_b = sum(_done_bytes.values())
                        _tot_f = sum(
                            int((mf.data.get("parts") or {})
                                .get(str(k), {}).get("frames") or 0)
                            for k in _done_bytes)
                        if _tot_f > 0:
                            _bytes_per_frame = _tot_b / float(_tot_f)
                if on_progress:
                    dn, an = mf.verify(strict_frames=False)
                    with contextlib.suppress(Exception):
                        on_progress(_frames_of_parts(dn), total,
                                    "段 %d 完成" % idx)
            else:
                with lock:
                    failed_parts.add(idx)
                # 重试一次
                if idx not in retried:
                    retried.add(idx)
                    with lock:
                        pending.insert(0, (idx, start, cnt))
                else:
                    if on_progress:
                        with contextlib.suppress(Exception):
                            on_progress(
                                _frames_of_parts(
                                    sum(1 for x in results.values()
                                        if x.get("ok"))),
                                total,
                                "段 %d 两次失败：%s"
                                % (idx, str(r.get("err"))[:60]))

        # 补位
        while pending and len(running) < parallel:
            if cancel_ev is not None and cancel_ev.is_set():
                break
            part = pending.pop(0)
            if spawn(part) is None:
                continue

    # ---------- 收尾 ----------
    all_sec = time.time() - t_all
    done_n, all_n = mf.verify()
    if tmp_proj:
        with contextlib.suppress(OSError):
            os.remove(tmp_proj)

    if _cancelled:
        # 回收被杀子进程；已完成段保留在 manifest/段目录里，可同区间续传
        with lock:
            _left = list(running.values())
        for _p, _i, _s, _c, _t in _left:
            with contextlib.suppress(Exception):
                _p.wait(timeout=5)
        return False, ("已取消并行导出（已完成 %d/%d 段；未完成段保留，"
                       "可用同区间再次导出续传）" % (done_n, all_n)), {
            "cancelled": True, "done_parts": done_n, "total_parts": all_n,
            "elapsed": round(all_sec, 1)}

    if failed_parts:
        return False, ("%d 段导出失败（%s），其他段已完成。"
                       "可以稍后重试（已完成的段不会重导）"
                       % (len(failed_parts),
                          ", ".join(str(x) for x in sorted(failed_parts)[:5]))), {
            "failed_parts": sorted(failed_parts),
            "done_parts": done_n, "total_parts": all_n,
            "elapsed": round(all_sec, 1)}

    if not mf.all_done():
        return False, "还有段未完成（%d/%d）" % (done_n, all_n), {
            "done_parts": done_n, "total_parts": all_n}

    if on_progress:
        with contextlib.suppress(Exception):
            on_progress(total, total, "全部段完成，开始合并")

    # 音频整条混一次
    wavp = None
    try:
        import video_export as VE
        audio = VE.mix_audio(proj, 44100, aid, proj_dir=proj_dir)
        if audio is not None and len(audio) and (audio != 0).any():
            wavp = tempfile.mktemp(suffix=".wav")
            VE.write_wav(wavp, audio)
    except Exception:
        wavp = None

    # 合并进度回调：on_progress 可能为 None，不能直接传 lambda（会抛）
    _merge_cb = None
    if on_progress is not None:
        def _merge_cb(d, t):
            with contextlib.suppress(Exception):
                on_progress(-1, -1, "合并 %d/%d 帧" % (d, t))

    ok_m, msg_m, info_m = SE.merge_parts(
        seg_dir, out_path, fps, size, manifest=mf, audio_path=wavp,
        on_progress=_merge_cb)
    if wavp:
        with contextlib.suppress(OSError):
            os.remove(wavp)
    if not ok_m:
        return False, "合并失败：%s" % msg_m, {"done_parts": done_n,
                                              "total_parts": all_n}
    mf.set_merged(True)
    # v3.10.0：info 带上区间信息。配 time_range 时，调用方看 parts/frames
    # 才知道那是区间内的量还是全片的。
    return True, ("已导出（%d 进程并行，%d 段，%s%s）"
                  % (parallel, all_n, msg_m,
                     ("，区间 %.1f~%.1fs" % (time_range[0], time_range[1]))
                     if time_range else "")), {
        "parallel": parallel, "parts": all_n,
        "elapsed": round(all_sec, 1),
        "path": out_path,
        "time_range": [float(time_range[0]), float(time_range[1])]
                      if time_range else None,
        "frames_total": total,
        "frames_full": full_total}
