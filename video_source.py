# -*- coding: utf-8 -*-
"""视频素材统一来源层（解码 / 帧缓存 / 波形）—— v3.0 视频工作台。

纯 Python（numpy + cv2 + PIL + 标准库），**不 import 任何 Qt**；
**绝不 import l2d_rig_qt**（__main__ 双实例坑），PuppetSource 只懒加载
无 UI 的 l2d_rig_core。

统一契约（外层预览/导出只依赖这个）：
    class FrameSource:                    # 基类
        width: int   height: int          # 素材原生尺寸
        fps: float                        # 视频源帧率；image=0；puppet=工程 fps
        src_dur: float                    # 素材总时长秒；image=0（表示无限长）
        frame(t: float) -> np.ndarray     # RGB uint8 (H,W,3)；t 越界夹到 [0, src_dur]
        close()
    open_source(source: dict) -> FrameSource   # source = clip["source"]
    probe_source(path) -> source dict          # kind 自动判定

音频工具（预览时间轴/波形图用）：
    AudioLoader.load_samples(path) -> (np.int16 单声道, sr)  失败 (None, 0)
    waveform(path, buckets=200) -> list[float] 0..1 包络     失败 []

已知坑（都已处理）：
  - Windows 下 cv2.imread 读中文路径返回 None -> np.fromfile + cv2.imdecode 兜底
  - ffmpeg.exe 找不到 -> 子进程不抛异常，返回 (None, 0) / src_dur=0
  - subprocess 一律 DEVNULL/临时文件，不用管道（GUI 无黑框、沙箱兼容）
"""
import json
import os
import subprocess
import sys
import tempfile
import wave
from collections import OrderedDict

import numpy as np
import cv2
from PIL import Image
import contextlib

# 应用目录（本文件所在处）。FFMPEG_CANDIDATES 值复制自 l2d_rig_qt.py:119
# ——规格要求"复制常量不要 import"，两处若挪动需同步。
V_DIR = os.path.dirname(os.path.abspath(__file__))
FFMPEG_CANDIDATES = [os.path.join(V_DIR, "ffmpeg.exe"),
                     r"D:\BaiduNetdiskDownload\Vocal2Midi\ffmpeg.exe"]


# ==================== 素材路径解析（绝对 / 相对都认）====================
#
# 2026-12-04（剧本创作报 + 用户要求「同时兼容绝对路径和相对路径」）：
#
# 原来 `PuppetSource.__init__` 直接 `self.path = str(project_dir)` 后拼
# `layers_meta.json` / `model.json` 判存在。传相对路径时：
#   · 相对**当前工作目录**拼 —— 而导出/预览进程的 CWD 未必是素材库
#   · 于是判存在失败 -> 抛 ValueError -> 上游 `except: return None, None`
#     -> **立绘静默消失，字幕照常显示，一句报错都没有**
# 剧本创作实测三种写法：
#   PuppetSource(r"D:\...\figure\anon\school_winter-2023")  -> OK
#   PuppetSource("figure/anon/school_winter-2023")           -> ValueError
#   PuppetSource("figure\\anon\\school_winter-2023")         -> ValueError
#
# 但 **WebGAL 脚本的标准写法就是相对路径**（`changeFigure:figure/anon/xxx`），
# 手写脚本、第三方分享的脚本、官方素材包全是这个形式。所以必须认。
#
# 解析策略（按顺序试，第一个「真实存在」的赢；都不存在就原样返回，
# 让下游按原行为报错/占位 —— 绝不因为解析不出来而改变既有语义）：
#   ① 绝对路径  -> normpath 直接用
#   ② 相对路径  -> 依次拼这些基准目录：
#        a. 素材库根（asset_paths.asset_library_dir()，最权威）
#        b. 应用目录 V_DIR
#        c. 当前工作目录
#        d. 素材库根的上一级（聊天记录里见过 `webgal_games/asset_library/...`
#           被写成相对路径带 asset_library 前缀的情况）
#   ③ 正斜杠统一转成平台分隔符再试（Windows 上 `figure/anon/x` 直接拼
#      其实也能 isfile，但显式转更稳，且便于打印规范路径）
_ASSET_ROOT_CACHE = {"root": None, "ts": 0.0}


def _asset_library_root():
    """素材库根目录（带缓存；拿不到返回 ""）。"""
    import time as _t
    now = _t.time()
    if _ASSET_ROOT_CACHE["root"] is not None and \
            (now - _ASSET_ROOT_CACHE["ts"]) < 30.0:
        return _ASSET_ROOT_CACHE["root"]
    root = ""
    try:
        import asset_paths as AP
        d = AP.asset_library_dir() or ""
        if d and os.path.isdir(d):
            root = os.path.normpath(d)
    except Exception:
        # asset_paths 不可用（比如在纯脚本环境跑）：退回候选里找。
        # 只认**程序目录旁**的 asset_library —— 公开版本不能硬编码开发机
        # 路径（D:\work\puppet\webgal_games\asset_library），装到别人机器上
        # 那目录不存在，白跑一次 isdir 且会让排查的人误以为"应该在那"。
        with contextlib.suppress(Exception):
            for c in (os.path.join(V_DIR, "asset_library"),
                      os.path.join(os.path.dirname(V_DIR), "asset_library")):
                if os.path.isdir(c):
                    root = os.path.normpath(c)
                    break
    _ASSET_ROOT_CACHE["root"] = root
    _ASSET_ROOT_CACHE["ts"] = now
    return root


def _resolve_asset_path(p):
    """把素材路径解析成**真实存在**的绝对路径；解析不出来就原样返回。

    这是「绝对路径 / 相对路径都认」的唯一入口。设计原则：
      · 只做**加法**：找到存在的就返回它；找不到原样返回，行为与旧版一致
      · 不抛异常：绝不让路径解析成为新的失败点
      · 幂等：绝对路径且存在的，原样 normpath 返回（不做多余 IO）

    为什么「找不到就原样返回」而不是抛错：下游有既有的优雅降级
    （图集占位卡 / 静默回落），贸然抛错会把「能出图只是路径怪」变成
    「整个导出崩掉」。
    """
    raw = str(p or "").strip()
    if not raw:
        return raw
    # color: / 其它伪协议前缀：不碰
    low = raw.lower()
    if low.startswith(("color:", "http://", "https://", "data:")):
        return raw

    # ① 绝对路径
    if os.path.isabs(raw):
        cand = os.path.normpath(raw)
        return cand if os.path.exists(cand) else raw

    # ② 相对路径：统一分隔符后再逐基准试
    rel = raw.replace("/", os.sep).replace("\\", os.sep)
    # 去掉开头的分隔符，避免 os.path.join 把绝对路径当相对丢弃基准
    rel = rel.lstrip(os.sep)

    bases = []
    root = _asset_library_root()
    if root:
        bases.append(root)
        # d. 素材库的上一级（`asset_library/figure/...` 这种带前缀写法）
        bases.append(os.path.dirname(root))
    bases.append(V_DIR)
    with contextlib.suppress(Exception):
        bases.append(os.getcwd())

    for b in bases:
        try:
            cand = os.path.normpath(os.path.join(b, rel))
        except Exception:
            continue
        if os.path.exists(cand):
            return cand

    # ③ 都不存在：原样返回（保持旧语义，下游自行降级/报错）
    return raw


def resolve_path(p):
    """对外别名：给其它模块（webgal_import / 命令层）复用的路径解析。"""
    return _resolve_asset_path(p)

VIDEO_EXTS = (".mp4", ".avi", ".mov", ".mkv", ".webm")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".tga", ".webp")
AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".flac")

CREATE_NO_WINDOW = 0x08000000      # Windows：子进程不弹控制台黑框


class SourceClosed(RuntimeError):
    """close() 之后再取帧——明确抛这个，不静默返回黑帧（方便外层定位生命周期 bug）。"""


# ---------------- 基类 ----------------
class FrameSource(object):
    """统一帧来源基类。子类负责填 width/height/fps/src_dur 并实现 frame/close。"""
    width = 0
    height = 0
    fps = 0.0
    src_dur = 0.0
    placeholder = ""      # 非空 = 占位预览源（如 "cubism2_atlas"），UI 可提示
                          # 「图集预览，导出后为真模型」；真素材恒 ""
    is_static = False     # v3.5.8（task-74）：frame() 恒返回同一 ndarray
                          # （无逐帧变化）——合成端可对贴层结果做静态缓存

    def frame(self, t):
        raise NotImplementedError

    def close(self):
        raise NotImplementedError

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


# ---------------- 静态图片 ----------------
def _imread_any(path, flag):
    """读图统一入口。Windows 下 `cv2.imread` 按 ANSI 代码页解析窄字符串，
    **非 ASCII 路径必然失败**——旧写法先让它失败一次（还打一条 WARN）再走
    fromfile+imdecode 兜底。并行导出里 stderr 写是进程级串行的，素材名带
    中文时每线程每次开源都要白付一次失败 open + 一次日志锁（23 线程实测把
    吞吐拖到 28fps 的帮凶之一）。这里非 ASCII 直接走兜底，行为完全一致，
    只是不再绕那条注定失败的路。"""
    img = None
    if str(path).isascii():
        img = cv2.imread(path, flag)
    if img is None:
        try:
            raw = np.fromfile(path, dtype=np.uint8)
            img = cv2.imdecode(raw, flag)
        except Exception:
            img = None
    return img


def _imread_rgb(path):
    """BGR imread + 中文路径 imdecode 兜底 -> RGB uint8 (H,W,3)。失败抛 ValueError。"""
    img = _imread_any(path, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("无法解码图片: %s" % path)
    return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)


def _imread_rgba(path):
    """v3.4.0：保 alpha 读图。IMREAD_UNCHANGED + 中文路径 imdecode 兜底。
    返回 RGB (H,W,3)（无 alpha 素材，行为同 _imread_rgb）或
    RGBA (H,W,4)（素材带 alpha 通道；BGRA 已转 RGBA）。失败抛 ValueError。
    消费端 video_export.paste_layer 已按通道数自动走混合/直贴。"""
    img = _imread_any(path, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError("无法解码图片: %s" % path)
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2RGB)
    ch = img.shape[2]
    if ch == 4:
        return cv2.cvtColor(img, cv2.COLOR_BGRA2RGBA)
    if ch == 3:
        return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    return cv2.cvtColor(img[:, :, 0], cv2.COLOR_GRAY2RGB)


class ImageSource(FrameSource):
    """静态图片：解码一次常驻缓存，frame(t) 恒返回同一帧（src_dur=0 表示无限长）。
    v3.4.0 起带 alpha 的素材返回 RGBA (H,W,4)——合成端自动走透明混合。"""
    is_static = True      # v3.5.8：恒返回 self._img 同一对象（贴层可缓存）

    def __init__(self, path):
        self.path = str(path)
        self._img = _imread_rgba(self.path)
        self.height, self.width = self._img.shape[:2]
        self.fps = 0.0
        self.src_dur = 0.0
        self._closed = False

    def frame(self, t=0.0):
        if self._closed:
            raise SourceClosed("ImageSource 已关闭: %s" % self.path)
        return self._img

    def close(self):
        self._closed = True
        self._img = None


# ---------------- 纯色源（color: 前缀，v3.7.10 / 3.6-c）----------------
_NAMED_COLORS = {
    "black": (0, 0, 0), "white": (255, 255, 255), "red": (255, 0, 0),
    "lime": (0, 255, 0), "green": (0, 128, 0), "blue": (0, 0, 255),
    "yellow": (255, 255, 0), "cyan": (0, 255, 255), "aqua": (0, 255, 255),
    "magenta": (255, 0, 255), "fuchsia": (255, 0, 255),
    "gray": (128, 128, 128), "grey": (128, 128, 128),
    "silver": (192, 192, 192), "orange": (255, 165, 0),
    "purple": (128, 0, 128), "pink": (255, 192, 203),
    "brown": (165, 42, 42), "navy": (0, 0, 128),
}


def _parse_color_spec(spec):
    """'color:black' / 'color:#112233' / '#11223344' / 'color:255,0,0[,128]'
    -> (r, g, b, a)。认不出的按纯黑不透明（宁可见黑，不抛异常）。"""
    s = str(spec or "").strip()
    if s[:6].lower() == "color:":
        s = s[6:].strip()
    low = s.lower()
    if low in ("", "black"):
        return (0, 0, 0, 255)
    if low in ("transparent", "none"):
        return (0, 0, 0, 0)
    if low.startswith("#"):
        hx = low[1:]
        if len(hx) in (3, 4):
            hx = "".join(c * 2 for c in hx)
        if len(hx) == 6:
            hx += "ff"
        if len(hx) == 8:
            try:
                return (int(hx[0:2], 16), int(hx[2:4], 16),
                        int(hx[4:6], 16), int(hx[6:8], 16))
            except ValueError:
                return (0, 0, 0, 255)
    if "," in s:
        try:
            v = [int(round(float(p))) for p in s.split(",") if p.strip() != ""]
        except ValueError:
            v = []
        if len(v) == 3:
            v = v + [255]
        if len(v) == 4:
            return tuple(max(0, min(255, int(x))) for x in v)   # type: ignore[return-value]
    if low in _NAMED_COLORS:
        return _NAMED_COLORS[low] + (255,)
    return (0, 0, 0, 255)


class ColorSource(FrameSource):
    """纯色源：`{"kind":"image", "path":"color:black", "w":…, "h":…}`。

    为什么需要（3.6-c）：工程背景轨里存在 `path="color:black"` 的纯色 clip，
    旧版 open_source 按 kind=image 直接丢给 ImageSource 解码 ->
    `ValueError: 无法解码图片: color:black`（与 cv::findDecoder 警告同源）。
    导出主链路对纯色另有填充分支，所以成片没暴露问题；但任何「取背景轨
    第一帧」的验证脚本都会当场崩，只能在脚本里手动跳过 color: 源。

    这里补一个真源：恒返回同一张纯色 RGBA（is_static=True，贴层可缓存），
    尺寸取 source 的 w/h（缺省 1920×1080，钳在 1~8192），无帧率/时长。
    """

    is_static = True

    def __init__(self, spec, w=0, h=0):
        self.path = str(spec)
        self.rgba = _parse_color_spec(self.path)
        try:
            w = int(w or 0)
            h = int(h or 0)
        except (TypeError, ValueError):
            w = h = 0
        self.width = max(1, min(w if w > 0 else 1920, 8192))
        self.height = max(1, min(h if h > 0 else 1080, 8192))
        r, g, b, a = self.rgba
        self._img = np.empty((self.height, self.width, 4), np.uint8)
        self._img[:, :, 0] = r
        self._img[:, :, 1] = g
        self._img[:, :, 2] = b
        self._img[:, :, 3] = a
        self.fps = 0.0
        self.src_dur = 0.0
        self._closed = False

    def frame(self, t=0.0):
        if self._closed:
            raise SourceClosed("ColorSource 已关闭: %s" % self.path)
        return self._img

    def close(self):
        self._closed = True
        self._img = None


# ---------------- 视频文件 ----------------
class VideoSource(FrameSource):
    """cv2.VideoCapture 封装：顺序读优先 + 近邻 seek 兜底 + LRU 帧缓存。

    取帧策略（_decode）：
      - 目标帧在当前位置**之后 0..SEQ_MAX(16) 帧内** -> 连续 read() 走过去
        （避免关键帧 seek 的解码器重置，顺序小跳远比 seek 快）；
      - 否则（更远的未来帧、或任何回退帧）-> CAP_PROP_POS_FRAMES seek。
    缓存：OrderedDict 键=帧号，上限 64 帧；重复取同帧 0 解码（cache_hits 计数）。
    解码失败（坏帧/越界）返回上一好帧，没有则纯黑。
    """
    SEQ_MAX = 16
    CACHE_MAX = 64

    def __init__(self, path):
        self.path = str(path)
        self._cap = cv2.VideoCapture(self.path)
        if not self._cap.isOpened():
            raise ValueError("无法打开视频: %s" % self.path)
        fps = self._cap.get(cv2.CAP_PROP_FPS)
        if not np.isfinite(fps) or fps <= 0:
            fps = 30.0                       # 属性异常/0 -> 兜底 30
        self.fps = float(fps)
        n = self._cap.get(cv2.CAP_PROP_FRAME_COUNT)
        self.frames = max(0, int(round(n))) if np.isfinite(n) else 0
        self.width = int(self._cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        self.height = int(self._cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        if self.width <= 0 or self.height <= 0:
            # 属性缺失：读第一帧拿真实尺寸（该帧顺手进缓存，不多解码一次）
            ok, im = self._cap.read()
            if ok:
                self.height, self.width = im.shape[:2]
                self._pos = 1
                rgb = cv2.cvtColor(im, cv2.COLOR_BGR2RGB)
                self._last_good = rgb
            else:
                self.width = self.height = 0
        else:
            self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)   # 归零；_pos=0 表示下次 read 得帧 0
            self._pos = 0
        self.src_dur = (self.frames / self.fps) if self.fps > 0 and self.frames > 0 else 0.0
        self._cache = OrderedDict()          # 帧号 -> RGB uint8
        self._last_good = None
        self._closed = False
        self.stats = {"cache_hits": 0, "decodes": 0, "seeks": 0, "seq_reads": 0}

    def _decode(self, idx):
        """解码帧 idx -> RGB uint8 或 None（失败）。"""
        if idx < self._pos or idx - self._pos > self.SEQ_MAX:
            self._cap.set(cv2.CAP_PROP_POS_FRAMES, float(idx))
            self._pos = idx
            self.stats["seeks"] += 1
        else:
            while self._pos < idx:
                if not self._cap.grab():   # cv2 5: grab() 返回 bool；只推进不解码
                    return None
                self._pos += 1
                self.stats["seq_reads"] += 1
        ok, im = self._cap.read()
        self.stats["decodes"] += 1
        if not ok or im is None:
            self._pos = self.frames          # 已到末尾，后续都算越界
            return None
        self._pos += 1
        rgb = cv2.cvtColor(im, cv2.COLOR_BGR2RGB)
        return rgb

    def frame(self, t=0.0):
        if self._closed:
            raise SourceClosed("VideoSource 已关闭: %s" % self.path)
        t = float(t)
        if self.src_dur > 0:
            t = min(max(t, 0.0), self.src_dur)
        else:
            t = max(t, 0.0)
        idx = int(round(t * self.fps))
        idx = max(0, min(idx, max(0, self.frames - 1)))
        hit = self._cache.get(idx)
        if hit is not None:
            self._cache.move_to_end(idx)
            self.stats["cache_hits"] += 1
            return hit
        img = self._decode(idx)
        if img is None:
            # 坏帧：回退上一好帧，没有则纯黑；不进缓存（允许下次重试）
            if self._last_good is not None:
                return self._last_good
            h = self.height or 1
            w = self.width or 1
            return np.zeros((h, w, 3), np.uint8)
        self._last_good = img
        self._cache[idx] = img
        if len(self._cache) > self.CACHE_MAX:
            self._cache.popitem(last=False)
        return img

    def close(self):
        if not self._closed:
            self._closed = True
            with contextlib.suppress(Exception): self._cap.release()
        self._cache = OrderedDict()
        self._last_good = None


# ---------------- 木偶工程（伪 L2D 实时渲染） ----------------
class PuppetSource(FrameSource):
    """木偶工程目录（含 layers_meta.json）：每帧用 l2d_rig_core 纯 Python 合成。

    加载：C.load_layers(meta, dir) -> (layers, W, H)；C.build_rig(layers, W, H)。
    再读同目录 rig_project.json 的 keyframes（dict，可无）与 anim.duration（默认 4.0）、
    anim.fps（默认 30）。keyframes 塞进 rig["keyframes"]，core 的 _cum_transforms
    会自动走「sin 基线 + 关键帧覆盖」。

    合成方式：**直接复用 core 的现成纯合成函数** C.render_frame(rig, t)
    （规格允许“若 core 已有可复用纯合成函数就直接用”）——它内部即
    _cum_transforms（BFS 累积 3x3）+ 按 rig["draw_order"] 从底到顶 warpAffine
    子矩形 warp + 预乘 src-over 混合 + 黑底展平为 RGB uint8。
    确定性：同 t 两次调用逐像素相等（无随机/时间源/缓存副作用）。

    **类级默认值**（`_l2d_*`）：`frame()` 会无条件读这几个属性，但只有
    `_cubism2_atlas`（真 L2D 分支）才显式赋值；骨架工程走主构造路径
    （有 layers_meta.json）根本不调它 —— 早先只在 cubism2 分支设默认，
    骨架工程 `frame()` 直接 AttributeError 崩导出（video_preset_test 抓到）。
    放类级兜底，任何构造分支都安全，默认关动画/关预渲染。
    """

    _l2d_prefetch = None
    _l2d_animate = False
    _l2d_miss_logged = False
    # v3.6.4 口型：按帧的开口度序列（None = 不管嘴，交给模型自己的动作）。
    # 类级兜底，任何构造分支都安全，理由同上。
    _lip_vals = None
    _lip_gain = 1.0
    # v3.7.3：口型表 tag（= 该表所属 clip 标识）。同 ref 连续多 clip 时，
    # 渲染层靠它区分「换了台词」并强制重发 setLip；compose_frame 每帧灌。
    _lip_tag = ""
    # Cubism 模型自己的动作/表情键集合。大多数模型使用角色前缀
    #（anon/nf01、tomori/nf01），素世的 model.json 是裸键（nf01、smile03）。
    # 由 _cubism2_atlas 读取，set_preset 统一做兼容归一化。
    _l2d_motion_keys = frozenset()
    _l2d_expression_keys = frozenset()

    def __init__(self, project_dir):
        # 相对路径解析（v3.8.11，见 _resolve_asset_path 的长注释）：
        # WebGAL 脚本标准写法是 `figure/anon/school_winter-2023` 这种相对路径，
        # 原来直接拼 layers_meta.json 判存在会失败 -> 抛 ValueError ->
        # 上游静默回落 -> 立绘消失且无报错。这里先解析成真实存在的绝对路径。
        self.path = _resolve_asset_path(project_dir)
        self._atlas = None
        meta = os.path.join(self.path, "layers_meta.json")
        if not os.path.isfile(meta):
            # H2r 回退：不是木偶工程但是 Cubism2 模型目录（model.json+.chara）
            # -> 剪影占位卡常驻（图集内容不渲染，吓人）。挂在"缺 layers_meta"
            # 分支上，真木偶工程路径逐字节不变；图集也缺/坏 -> 维持抛 ValueError。
            mj = os.path.join(self.path, "model.json")
            if os.path.isfile(mj):
                self._cubism2_atlas(mj)
                self._closed = False
                return
            # 失败要「响一点」：把「可能是相对路径没解析到」直接写进异常文本，
            # 否则下一个人还要再花半小时定位（剧本创作实测踩过）。
            _hint = ""
            if not os.path.isabs(str(project_dir)):
                _root = _asset_library_root()
                _hint = ("\n（注意：这是相对路径 %r，已按素材库根 %r / 应用目录 / "
                         "当前目录依次尝试，都没找到。若模型在素材库里，"
                         "请核对路径或改用绝对路径）"
                         % (str(project_dir), _root or "（未定位到）"))
            raise ValueError("不是木偶工程目录（缺 layers_meta.json）: %s%s"
                             % (self.path, _hint))
        if V_DIR not in sys.path:
            sys.path.insert(0, V_DIR)
        import l2d_rig_core as C       # 无 UI 核心层，纯 numpy/cv2/PIL/scipy
        self._C = C
        layers, W, H = C.load_layers(meta, self.path)
        self._rig = C.build_rig(layers, W, H)
        self.width, self.height = int(W), int(H)
        self.fps = 30.0
        self.src_dur = 4.0
        self._keyframes = {}
        proj = os.path.join(self.path, "rig_project.json")
        if os.path.isfile(proj):
            try:
                p = json.load(open(proj, encoding="utf8"))
            except Exception:
                p = {}
            if isinstance(p.get("keyframes"), dict):
                self._keyframes = p["keyframes"]
            an = p.get("anim")
            if isinstance(an, dict):
                d = an.get("duration")
                if isinstance(d, (int, float)) and 0.2 <= float(d) <= 600:
                    self.src_dur = float(d)
                f = an.get("fps")
                if isinstance(f, int) and 1 <= f <= 120:
                    self.fps = float(f)
        self._rig["keyframes"] = self._keyframes
        self._closed = False
        # C2：preset 是 clip 级状态，**不进 source_key**（SourceManager 按素材缓存）。
        # 由调用方在 render 前 set_preset，frame 时叠加到渲染链路。
        self._motion_id = ""
        self._expression_id = ""
        self._preset_role_warned = set()   # 匹配不到节点的 role，首次计一次警告

    # C2 role -> 节点名关键词（匹配不到的 role 跳过，首次计一次警告）
    _ROLE_KEYWORDS = {
        "head": ("head", "脸", "顔"),
        "arm": ("arm", "hand", "手", "臂"),
        "body": ("body", "躯干", "身体"),
        "hair": ("hair", "发"),
    }

    def set_preset(self, motion_id, expression_id):
        """设置该 clip 的预置动作/表情（不进 source_key，不影响缓存键）。

        调用方（video_workbench）在 render 前按当前 clip 字段灌入，因此
        seek/撤销/重做后重设，不会残留错值。
        v3.5.11：真 L2D 渲染分支下，这两个字段直接透传给渲染后端。
        """
        self._motion_id = self._normalize_cubism_key(
            motion_id, self._l2d_motion_keys)
        self._expression_id = self._normalize_cubism_key(
            expression_id, self._l2d_expression_keys)
        self._l2d_motion = self._motion_id
        self._l2d_expression = self._expression_id

    @staticmethod
    def _normalize_cubism_key(value, keys):
        """把工程的角色前缀键映射到模型实际键；无法确认则原样透传。

        例如素世模型只声明 ``smile03``，工程和全局动作表使用
        ``soyo/smile03``。其他角色模型声明了完整的 ``anon/smile03``，
        因而不会被这个兼容逻辑改变。
        """
        v = str(value or "")
        if not v or not keys or v in keys:
            return v
        if "/" in v:
            short = v.rsplit("/", 1)[-1]
            if short in keys:
                return short
        return v

    @staticmethod
    def _cubism_keys(model, field):
        """Collect motion/expression names from flat and FileReferences JSON.

        Cubism model manifests occur in both the app's flat lowercase form
        and standard FileReferences form. Array entries use either Name/name
        (or id/Id in some converted manifests); dictionaries use their keys.
        """
        values = []
        if isinstance(model, dict):
            values.append(model.get(field))
            refs = model.get("FileReferences")
            if isinstance(refs, dict):
                refs_field = "Motions" if field == "motions" else "Expressions"
                values.append(refs.get(refs_field))
        keys = set()
        for value in values:
            if isinstance(value, dict):
                keys.update(str(k) for k in value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        name = (item.get("Name") or item.get("name") or
                                item.get("id") or item.get("Id"))
                        if name:
                            keys.add(str(name))
        return frozenset(keys)

    def set_layout(self, layout):
        """v3.5.11：保留接口（布局由导出侧 _paste_rgba 应用）。

        预渲染产物是**未定位的透明底立绘本体**，x/y/scale/rot 仍由
        导出侧统一应用（与图片源/占位卡同一条路径），所以这里不需要
        把布局传给渲染器——保留空实现只为兼容既有调用点。"""
        return

    def _role_nodes(self, role, nodes):
        """role -> 匹配的节点名列表（按关键词子串匹配，全部命中）。"""
        kws = self._ROLE_KEYWORDS.get(role)
        if not kws:
            return []
        out = []
        for name in nodes:
            ln = str(name).lower()
            if any(str(k).lower() in ln for k in kws):
                out.append(name)
        return out

    def _to_params(self, d, role):
        """增量 dict -> anim 参数增量：rot(度) / ty(像素=dy*H) / sc(倍率)。"""
        out = {}
        if "rot" in d:
            out["rot"] = float(d["rot"])
        if "dy" in d:
            out["ty"] = float(d["dy"]) * float(self.height)
        if "dscale" in d:
            out["sc"] = float(d["dscale"])
        return out

    def _preset_tracks(self, t):
        """把 motion/expression 折成 rig keyframes（沿用 animation_for 通路）。

        增量应用：rot+=v、y+=dy*H、scale*=1+dscale。为让叠加发生在
        现有「sin 基线 + 关键帧覆盖」之上，先取该节点的 base 值，再把
        增量加到 base 上，作为一条 t 时刻的关键帧注入 rig 副本。
        """
        try:
            import anim
            import motion_table as MT
        except Exception:
            return None
        rig = self._rig
        nodes = {n["node"]: n for n in (rig.get("nodes") or [])}
        base_kf = rig.get("keyframes") or {}
        deltas = {}          # node -> {param: delta}
        used_roles = set()
        if self._motion_id:
            try:
                mv = MT.eval_motion(self._motion_id, t)
            except Exception:
                mv = {}
            for role, d in mv.items():
                used_roles.add(role)
                for node in self._role_nodes(role, nodes):
                    deltas.setdefault(node, {}).update(self._to_params(d, role))
        if self._expression_id:
            try:
                e = MT.get_expression(self._expression_id)
                fade = float(e.get("fade") or 0.0)
                p = min(1.0, max(0.0, t / fade)) if fade > 0 else 1.0
                ex = MT.eval_expression(self._expression_id, p)
            except Exception:
                ex = {}
            for role, d in ex.items():
                used_roles.add(role)
                for node in self._role_nodes(role, nodes):
                    deltas.setdefault(node, {}).update(self._to_params(d, role))
        if not deltas:
            # 有 role 但没匹配到节点 -> 首次计一次警告
            for role in used_roles:
                if not self._role_nodes(role, nodes) \
                        and role not in self._preset_role_warned:
                    self._preset_role_warned.add(role)
            return None
        merged = {}
        for node, dd in deltas.items():
            nd = nodes.get(node)
            if nd is None:
                continue
            try:
                base = self._C.animation_for(node, t, nd, base_kf)
            except Exception:
                continue
            tracks = {}
            for param, delta in dd.items():
                b = base.get(param, anim.DEFAULTS.get(param, 0.0))
                if b is None:
                    continue
                if param == "sc":
                    val = float(b) * (1.0 + float(delta))
                else:
                    val = float(b) + float(delta)
                tracks[param] = [anim.new_keyframe(t, val)]
            if tracks:
                merged[node] = tracks
        return merged or None

    def _silhouette_card(self, w, h, label):
        """H2r 去吓人化：剪影占位卡（不渲染图集内容）。
        圆头+圆肩躯干人形剪影，~55% 半透明浅灰、描边略深（同心椭圆模拟，
        不依赖 PIL ellipse width 参数的版本差异）；底部模型目录名
        （msyh.ttc，size≈h/18，加载失败静默跳过）。RGBA，尺寸=图集尺寸。"""
        from PIL import Image, ImageDraw, ImageFont
        img = Image.new("RGBA", (max(1, int(w)), max(1, int(h))), (0, 0, 0, 0))
        dr = ImageDraw.Draw(img)
        cx = w / 2.0
        hr = max(2.0, h * 0.10)                    # 头半径
        hy = h * 0.10 + hr                         # 头圆心 y
        sw = max(2.0, h * 0.018)                   # 描边宽度
        dome_bottom = h * 0.76
        # 肩拱顶与头下缘重叠 0.3r（先画肩后画头）——消除头身缝隙
        dome_h = max(hr, dome_bottom - (hy + hr * 0.70))
        dome_w = max(hr * 2.6, w * 0.36)
        fill = (212, 215, 220, 140)                # 浅灰 ~55% 半透明
        edge = (148, 153, 162, 215)                # 描边略深
        # 躯干（圆肩拱形：椭圆中心落在底线上，露出上半 = 经典人形图标肩）
        dr.ellipse([cx - dome_w / 2 - sw, dome_bottom - dome_h - sw,
                    cx + dome_w / 2 + sw, dome_bottom + dome_h + sw], fill=edge)
        dr.ellipse([cx - dome_w / 2, dome_bottom - dome_h,
                    cx + dome_w / 2, dome_bottom + dome_h], fill=fill)
        # 头（后画压肩，同套描边）
        dr.ellipse([cx - hr - sw, hy - hr - sw, cx + hr + sw, hy + hr + sw],
                   fill=edge)
        dr.ellipse([cx - hr, hy - hr, cx + hr, hy + hr], fill=fill)
        try:                                       # 字体缺失/异常 -> 静默跳过文字
            fnt = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc",
                                     max(10, int(h / 18)))
            tb = dr.textbbox((0, 0), label, font=fnt)
            dr.text((cx - (tb[2] - tb[0]) / 2 - tb[0],
                     h * 0.88 - (tb[3] - tb[1]) / 2 - tb[1]),
                    label, font=fnt, fill=(228, 231, 236, 235))
        except Exception:
            pass
        return np.asarray(img)

    def _cubism2_atlas(self, mj_path):
        """Cubism2/Cubism3 模型目录 -> 立绘帧源（v3.5.11）。

        **优先走真渲染后端**（l2d_renderer：离屏 QWebEngine + pixi-live2d-
        display，与实时预览同一套渲染，画面完整）；后端不可用（没装
        WebEngine / runtime 缺失 / 渲染失败）才回退**剪影占位卡**——
        占位卡是历史上的兜底形态（用户实机判"保龄球"，只在无法渲染时
        才该出现）。

        返回：真渲染就绪 -> self.is_static=False（每帧可能不同，逐帧问
        后端要图）；占位 -> is_static=True（恒定图，贴层可缓存）。"""
        try:
            d = json.load(open(mj_path, encoding="utf8"))
        except Exception:
            raise ValueError("model.json 解析失败: %s" % mj_path)
        if not isinstance(d, dict):
            raise ValueError("model.json 结构非法: %s" % mj_path)
        # 模型级动作/表情键：不要假设所有角色都和全局 motion_table
        # 使用同一种命名。素世模型的 motions 是裸键，其他模型通常带
        # 角色前缀；set_preset 会据此做最小范围的兼容映射。
        self._l2d_motion_keys = self._cubism_keys(d, "motions")
        self._l2d_expression_keys = self._cubism_keys(d, "expressions")
        fr = d.get("FileReferences")
        holder = fr if isinstance(fr, dict) else d
        tex = None
        for key in ("Textures", "textures"):
            for src in (holder, d):
                v = src.get(key) if isinstance(src, dict) else None
                if v:
                    tex = v
                    break
            if tex:
                break
        first = None
        if isinstance(tex, str):
            first = tex
        elif isinstance(tex, (list, tuple)):
            for x in tex:
                if isinstance(x, str):
                    first = x
                    break
                if isinstance(x, (list, tuple)):
                    for y in x:
                        if isinstance(y, str):
                            first = y
                            break
                if first:
                    break
        if not first:
            raise ValueError("model.json 无可用图集: %s" % mj_path)
        ap = os.path.join(self.path, first.replace("/", os.sep)
                          .replace("\\", os.sep))
        atlas = _imread_rgba(ap)      # 校验语义：缺文件/解不出 -> ValueError
        self.height, self.width = atlas.shape[:2]

        # ---- v3.5.11：真 L2D 立绘（方案 B：主线程预渲染 + 导出线程查缓存）----
        # 为什么不在导出线程直接渲染：QWebEngine 渲染依赖主线程事件循环，
        # 在导出 QThread 里会死锁（实测 startTimer 报事件分发器已销毁）。
        # 所以导出前由主线程把唯一状态渲染好（真实工程仅 8 个状态/0.2s），
        # 这里只做查表，零渲染开销、零线程问题。
        #
        # 动画模式（方案 A）：l2d_pump 开着时，本方法**逐帧向主线程泵取图**
        # （呼吸/眨眼真的在动），定格预渲染图退化成兜底 —— 泵超时/失败
        # 仍回落到定格，再回落到占位卡，导出永不因此挂住。
        self._l2d_prefetch = None
        try:
            import l2d_prefetch as LP
            pf = LP.prefetch()
            if pf.ready():
                self._l2d_prefetch = pf
        except Exception:
            self._l2d_prefetch = None
        self._l2d_animate = False
        try:
            import l2d_pump as LPM
            self._l2d_animate = bool(LPM.pump().enabled)
        except Exception:
            self._l2d_animate = False

        if self._l2d_prefetch is not None or self._l2d_animate:
            self._atlas = None
            self.is_static = False      # 状态可随 clip 变（motion/expression）
            self.fps = 30.0
            self.src_dur = 600.0
            self.placeholder = ""
            self._l2d_layout = None
            self._l2d_motion = ""
            self._l2d_expression = ""
            self._l2d_miss_logged = False
            # 预渲染分支提前 return，必须自己补齐 __init__ 末尾那批字段
            # （否则 frame() 里 self._motion_id 直接 AttributeError，
            #  导出侧 getattr 吞掉后静默退回占位卡——实测踩过）
            self._motion_id = ""
            self._expression_id = ""
            self._preset_role_warned = set()
            return

        label = os.path.basename(os.path.normpath(self.path)) or "model"
        self._atlas = self._silhouette_card(self.width, self.height, label)
        self.is_static = True    # v3.5.8：占位卡路径 frame() 恒返回
                                 # self._atlas 同一对象（贴层可缓存）；
                                 # 真模型渲染分支保持 False
        self.fps = 0.0
        self.src_dur = 0.0                  # 静态占位：无限长（image 语义）
        self.placeholder = "cubism2_atlas"

    def frame(self, t=0.0):
        if self._closed:
            raise SourceClosed("PuppetSource 已关闭: %s" % self.path)
        # v3.5.11：真 L2D 立绘 —— 先问主线程泵要**这一帧的动画画面**，
        # 拿不到才回落预渲染定格图（动画没开/泵不可用/超时都走这条）。
        if self._l2d_animate:
            try:
                import l2d_pump as LPM
                img = LPM.pump().request(self.path, self._motion_id,
                                         self._expression_id, t,
                                         lip=self._lip_vals,
                                         lip_gain=self._lip_gain,
                                         lip_tag=self._lip_tag)
            except Exception:
                img = None
            if img is not None and getattr(img, "size", 0):
                return img
        if self._l2d_prefetch is not None:
            with contextlib.suppress(Exception):
                img = self._l2d_prefetch.get(
                    self.path, self._motion_id, self._expression_id)
                if img is not None and getattr(img, "size", 0):
                    return img
                if not self._l2d_miss_logged:
                    self._l2d_miss_logged = True
            # 未命中（该状态没预渲染到）：回退占位卡，绝不阻断导出
            if self._atlas is not None:
                return self._atlas
            if not hasattr(self, "_miss_card"):
                self._miss_card = self._silhouette_card(
                    self.width, self.height,
                    os.path.basename(os.path.normpath(self.path)) or "model")
            return self._miss_card
        if self._atlas is not None:
            return self._atlas              # H2r 回退：恒返回同一张剪影占位卡
        t = min(max(float(t), 0.0), self.src_dur)
        preset = self._preset_tracks(t)
        if preset:
            # 浅拷贝 rig，注入合并后的 keyframes；不改动原 rig 的用户关键帧
            rig2 = dict(self._rig)
            kf = dict(self._rig.get("keyframes") or {})
            for node, tracks in preset.items():
                node_tracks = dict(kf.get(node) or {})
                node_tracks.update(tracks)
                kf[node] = node_tracks
            rig2["keyframes"] = kf
            rgb = self._C.render_frame(rig2, t)
        else:
            rgb = self._C.render_frame(self._rig, t)
        return rgb   # 黑底 RGB uint8 (H,W,3)

    def close(self):
        self._closed = True
        self._rig = None
        self._keyframes = None
        self._atlas = None
        # v3.5.11：预渲染缓存是进程级单例，这里只放弃自己的引用
        self._l2d_prefetch = None
        self._l2d_motion = ""
        self._l2d_expression = ""


# ---------------- 统一入口 ----------------
_KIND_FACTORY = {"image": ImageSource, "video": VideoSource, "puppet": PuppetSource}


def open_source(source):
    """source = video_model 的 clip["source"] dict：{"kind","path","w","h","fps","src_dur"}。
    尺寸/帧率一律以实际解码为准（dict 里的只是缓存值）。audio 无画面帧 -> ValueError。
    v3.7.10（3.6-c）：`path` 以 `color:` 开头时返回纯色源 ColorSource（背景轨
    的 `color:black` 就是这种），不再误当成图片路径去解码报错。"""
    if not isinstance(source, dict):
        raise ValueError("source 必须是 dict")
    kind = source.get("kind")
    if kind == "audio":
        raise ValueError("audio 素材没有视频帧（请用 AudioLoader 取波形/采样）")
    path = source.get("path")
    if kind == "color" or (isinstance(path, str)
                           and path.strip().lower().startswith("color:")):
        return ColorSource(path, w=source.get("w"), h=source.get("h"))
    fac = _KIND_FACTORY.get(kind)
    if fac is None:
        raise ValueError("未知素材 kind: %r" % (kind,))
    # v3.8.11：统一在这里把相对路径解析成绝对路径（唯一入口，见
    # _resolve_asset_path）。所有 Source 类都从这儿进，改一处全生效，
    # 不用每个类各改一遍（剧本创作建议的方案②）。
    # 注意 ColorSource 已在上面提前返回，不会走到这里。
    return fac(_resolve_asset_path(path))


# ---------------- 音频探测辅助 ----------------
def _find_ffmpeg():
    return next((c for c in FFMPEG_CANDIDATES if os.path.exists(c)), None)


def _ffprobe_candidates():
    """ffprobe.exe 与 ffmpeg.exe 同目录（候选路径同源）。"""
    out = []
    for ff in FFMPEG_CANDIDATES:
        p = os.path.join(os.path.dirname(ff), "ffprobe.exe")
        if os.path.exists(p):
            out.append(p)
    return out


def _run_no_pipe(argv, stdout_file=None, timeout=60):
    """子进程一律不建管道（沙箱/无黑框都稳）：stdout 可重定向到临时文件。
    返回 (returncode 或 None)。"""
    try:
        fh = open(stdout_file, "wb") if stdout_file else subprocess.DEVNULL
    except OSError:
        return None
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL,
                           stdout=fh, stderr=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW, timeout=timeout)
        return r.returncode
    except Exception:
        return None
    finally:
        if stdout_file:
            with contextlib.suppress(Exception): fh.close()


def _ffprobe_duration(path):
    """非 wav 音频时长；所有 ffprobe 候选都失败 -> 0.0。"""
    for probe in _ffprobe_candidates():
        fd, tmp = tempfile.mkstemp(suffix=".txt")
        os.close(fd)
        try:
            rc = _run_no_pipe([probe, "-v", "error", "-show_entries", "format=duration",
                               "-of", "default=noprint_wrappers=1:nokey=1",
                               str(path)], stdout_file=tmp, timeout=30)
            if rc != 0:
                continue
            txt = open(tmp, encoding="utf8", errors="ignore").read().strip()
            with contextlib.suppress(ValueError):
                d = float(txt)
                if np.isfinite(d) and d >= 0:
                    return d
        finally:
            with contextlib.suppress(OSError): os.remove(tmp)
    return 0.0


def _wav_duration(path):
    try:
        with wave.open(path, "rb") as w:
            sr = w.getframerate()
            return (w.getnframes() / float(sr)) if sr > 0 else 0.0
    except Exception:
        return None


def probe_source(path):
    """探测素材 -> source dict（kind 自动判定），字段与 video_model.new_source 对齐。
    目录且含 layers_meta.json -> puppet；视频/图片/音频按扩展名；未知 -> ValueError。

    v3.8.11：先解析相对路径（`_resolve_asset_path`）。否则
    `os.path.isdir("figure/anon/x")` 会按 CWD 判，从别的目录调用就不认。
    """
    path = _resolve_asset_path(path)
    if os.path.isdir(path):
        # H2：木偶工程（layers_meta.json）或 Cubism2 模型目录（model.json）
        # 都归 puppet kind——后者由 PuppetSource 内部走图集占位回退。
        if (os.path.isfile(os.path.join(path, "layers_meta.json"))
                or os.path.isfile(os.path.join(path, "model.json"))):
            s = PuppetSource(path)
            try:
                src = {"kind": "puppet", "path": path, "w": s.width, "h": s.height,
                       "fps": float(s.fps), "src_dur": float(s.src_dur)}
            finally:
                s.close()
            return src
        raise ValueError("目录不是木偶工程（缺 layers_meta.json）: %s" % path)
    ext = os.path.splitext(path)[1].lower()
    if ext in VIDEO_EXTS:
        s = VideoSource(path)
        try:
            return {"kind": "video", "path": path, "w": int(s.width), "h": int(s.height),
                    "fps": float(s.fps), "src_dur": float(s.src_dur)}
        finally:
            s.close()
    if ext in IMAGE_EXTS:
        w = h = 0
        try:
            with Image.open(path) as im:      # PIL 原生支持中文路径
                w, h = im.size
        except Exception:
            rgb = _imread_rgb(path)
            h, w = rgb.shape[:2]
        return {"kind": "image", "path": path, "w": int(w), "h": int(h),
                "fps": 0.0, "src_dur": 0.0}
    if ext in AUDIO_EXTS:
        dur = _wav_duration(path) if ext == ".wav" else None
        if dur is None:
            dur = _ffprobe_duration(path) if ext != ".wav" else 0.0
        return {"kind": "audio", "path": path, "w": 0, "h": 0,
                "fps": 0.0, "src_dur": float(dur)}
    raise ValueError("未知素材类型: %s" % path)


# ---------------- 音频采样 / 波形 ----------------
class AudioLoader(object):
    """音频 -> int16 单声道采样。wav 走标准库 wave（零依赖零进程）；
    其余容器/编码走 ffmpeg.exe 子进程转 16bit mono wav 临时文件再读。
    ffmpeg 不存在或解码失败 -> (None, 0)，**绝不抛**（外层波形显示按空处理）。"""

    @staticmethod
    def _read_wav(path):
        with wave.open(path, "rb") as w:
            sr = int(w.getframerate())
            ch = max(1, int(w.getnchannels()))
            sw = int(w.getsampwidth())
            data = w.readframes(w.getnframes())
        if sr <= 0 or not data:
            return None, 0
        if sw == 2:
            a = np.frombuffer(data, dtype=np.int16)
        elif sw == 1:
            a = (np.frombuffer(data, dtype=np.uint8).astype(np.int32) - 128) * 256
            a = np.clip(a, -32768, 32767).astype(np.int16)
        elif sw == 4:
            a = (np.frombuffer(data, dtype=np.int32) >> 16).astype(np.int16)
        else:
            raise ValueError("不支持的 wav 位宽: %d" % sw)
        if ch > 1:
            n = a.size // ch
            a = a[:n * ch].reshape(n, ch).mean(axis=1)
            a = np.clip(np.rint(a), -32768, 32767).astype(np.int16)
        return np.ascontiguousarray(a, np.int16), sr

    @staticmethod
    def _ffmpeg_wav(path, out_wav):
        ff = _find_ffmpeg()
        if ff is None:
            return False
        rc = _run_no_pipe([ff, "-y", "-i", str(path), "-ac", "1",
                           "-acodec", "pcm_s16le", out_wav], timeout=300)
        return rc == 0 and os.path.isfile(out_wav) and os.path.getsize(out_wav) > 44

    @staticmethod
    def load_samples(path):
        """-> (np.int16 单声道混, sr)；失败 (None, 0) 不崩。"""
        path = str(path)
        if not os.path.isfile(path):
            return None, 0
        if os.path.splitext(path)[1].lower() == ".wav":
            try:
                return AudioLoader._read_wav(path)
            except Exception:
                pass                        # 怪 wav（浮点/非常规头）-> 走 ffmpeg 兜底
        fd, tmp = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            os.remove(tmp)                  # 让 ffmpeg -y 自己创建，避免句柄占用
            if AudioLoader._ffmpeg_wav(path, tmp):
                with contextlib.suppress(Exception): return AudioLoader._read_wav(tmp)
        except Exception:
            pass
        finally:
            with contextlib.suppress(OSError):
                if os.path.isfile(tmp):
                    os.remove(tmp)
        return None, 0


def load_samples(path):
    """AudioLoader.load_samples 的模块级别名。"""
    return AudioLoader.load_samples(path)


def waveform(path, buckets=200):
    """0..1 幅度包络（每桶 abs 均值 / 32768）。任何失败 -> []。"""
    try:
        buckets = int(buckets)
    except (TypeError, ValueError):
        return []
    if buckets <= 0:
        return []
    samples, sr = AudioLoader.load_samples(path)
    if samples is None or sr <= 0 or samples.size == 0:
        return []
    a = np.abs(samples).astype(np.float32)
    n = a.size
    edges = np.linspace(0, n, buckets + 1).astype(np.int64)
    out = []
    for i in range(buckets):
        s, e = int(edges[i]), int(edges[i + 1])
        if e <= s:
            e = s + 1
        e = min(e, n)
        out.append(float(min(1.0, a[s:e].mean() / 32768.0)) if e > s else 0.0)
    return out
