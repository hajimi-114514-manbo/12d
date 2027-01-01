# -*- coding: utf-8 -*-
"""视频工程导出与逐帧合成（v3.0.0 第一阶段）。

- compose_frame(proj, t, src_get)：按轨道时间线合成一帧 RGB（预览与导出共用，
  保证"所见即所得"是同一条代码路径）。
- VideoExportWorker(QThread)：cv2.VideoWriter 写无声 mp4 -> 有音轨时
  ffmpeg 合流（候选路径与 l2d_rig_qt 一致，但本模块不 import 它，常量复制）。
- 混音：音频轨 clip + 视频 clip 自带音（能探到就混）按 start 摆放相加，
  溢出截断、int16 饱和。

约定：第一阶段预览**无声**（QTimer 逐帧合成画面），声音在导出里体现。
"""
import contextlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import wave

import numpy as np

import video_model as V

# ---------------- 字幕烧录（v3.5.5：WebGAL 引擎对话框皮肤 + 打字机） ----------------
# 参照 = 引擎真实渲染截图（textbox.scss 北风主题，运行时确认生效）。
# 布局基准 2560×1440（入口 index.html 对 #root 强制 scale = 视口高/1440），
# scss 里全部 px 值按 scale 换算到画布：
#   面板：全宽贴底，高 430px@1440；118deg 蓝灰三色渐变
#   (147,165,207,.9)→(182,198,222,.82)@48%→(228,239,233,.82)，
#   叠双向 mask 渐隐（to bottom 0.04→0.28@10%→1@75%；to right 0.08→0.28@10%→1@42%）
#   文字区：左缩进 490px@2560，右 50px@1440，上 (1em+100px)，下 70px
#   正文：白字 + #2e2312 描边 0.12em + 右下阴影 + 字距 0.2em，左对齐，≤4 行
#   名字：85% 字号，面板顶部，下方白色渐隐分割线（min-width 50%）
#   打字机：逐字浮现（~60ms/字，自适应压缩保证打字+渐显 ≤ dur 的 70%），
#   单字 0.5s 渐显（引擎 TextDelayShow 的近似）。
# 性能：面板/布局/整句图层缓存；打字期间逐字符绘制，打完走整句缓存。

_SUB_PANEL_CACHE = {}      # (W, H) -> (y0, band)
_SUB_LAYOUT_CACHE = {}     # (W, H, text) -> [(ch, x, y), ...]
_SUB_TEXT_CACHE = {}       # (W, H, text) -> (y0, band)  整句（打完后的稳定态）
_SUB_CACHE_MAX = 24
# v3.5.8（task-74 追加 A）：打字机"稳定区增量带"——a==1 的前缀字符像素
# 恒定（alpha-over 满足结合律：先叠进透明带再叠 canvas == 逐字直接叠
# canvas，PIL u8 混合与 float 混合的舍入差 ≤1 级，subtitle_burn 断言内）。
# (W, H, text) -> {"img": PIL RGBA 带, "drawn": 已画前缀字符数, "arr":
#                  np 拷贝（drawn 变化才刷新）, "x0","y0","used_x1", ...}
#
# **必须线程局部**（v3.5.8 并行导出）：这条缓存是**有状态增量累积**——
# drawn 单调推进、p/al 缓冲原地累加。多线程共享会互相推进 drawn（A 线程
# 画到第 10 字时 B 线程以为已画 10 字而跳过自己的 1..9 字 -> 缺字/串色，
# 实测 maxdiff 154~186）。thread-local 后每线程独立累积，语义与单线程
# 完全一致（只是多占一点内存）。
_SUB_LOCAL = threading.local()
# v3.5.8 并行导出：混合中间缓冲**必须线程局部**（同 _SUB_LOCAL.typing 的教训：
# 共享 scratch 会被两个线程先后覆盖 -> 串色）。按 (h, w, dtype) 复用，省掉
# 每帧一次全宽临时分配（1080p 面板带 6MB）。
_BUF_LOCAL = threading.local()


def _scratch(shape, dtype):
    """线程局部复用缓冲（键含 dtype，u8/u16 不互踩）。"""
    d = getattr(_BUF_LOCAL, "bufs", None)
    if d is None: d = _BUF_LOCAL.bufs = {}
    key = (shape[0], shape[1], shape[2] if shape[2:] else 1, dtype)
    buf = d.get(key)
    if buf is None:
        if len(d) > 8: d.clear()
        buf = d[key] = np.empty(shape, dtype)
    return buf


def _sub_typing_cache():
    c = getattr(_SUB_LOCAL, "typing", None)
    if c is None: c = _SUB_LOCAL.typing = {}
    return c


_SUB_TYPING_MAX = 8
_FONT_CACHE = {}
# v3.5.8 并行导出：字幕静态缓存（面板/布局/整句）是只读幂等的「算一次存
# 起来」，多线程共享仅需保证字典结构操作互斥（读多写少，锁粒度极小）。
_SUB_LOCK = threading.RLock()

_TYPEWRITER_MS = 60        # 打字机每字符毫秒
_TYPEWRITER_FADE = 0.5     # 单字渐显秒数
_TEXT_BASE_PX = 55         # 正文字号（1440 布局基准 px，从引擎截图实测）
# 字幕文字 / 名字的左边界（2560 基准 px）。2026-12-19 用户反馈「字幕有点
# 不居中，往左挪一点」：原值 490（19.1%，1920 宽时左边距 368px）偏右，
# 下调到 360（14.1%，1920 宽时 270px），名字与正文共用此常量保持对齐。
_SUB_LEFT_2560 = 360

# v3.9.0 P0 性能埋点开关（模块级缓存，导出热路径只读这个 bool）。
#
# 为什么缓存：compose_frame 每帧调多次，每次都 os.environ.get() 会累积开销。
# 副作用：进程中途改环境变量需重启导出才生效（可接受，埋点本就是开/关两态）。
# 值由 export_profiler.enabled() 统一判定（它自己也会缓存）。
try:
    import export_profiler as _EPF_MOD
    _PROF_ON = bool(_EPF_MOD.enabled())
except Exception:
    _EPF_MOD = None
    _PROF_ON = False


def _timed_pass(name, fn, submit_at=None):
    """把计时包进任务**体内**执行（v3.9.3，GPT 审查要求的口径）。

    为什么必须在任务内部计时：

        f1 = pool.submit(_bg_pass)      # bg 与 fig 同时开始
        f2 = pool.submit(_fig_pass)
        f1.result()                     # 等 bg
        t0 = perf_counter(); f2.result(); fig_ms = ...

    上面这种「在调用方计时」的写法，测到的是「bg 完成后 fig 还剩多少」，
    不是 fig 的总执行时间 —— 如果 fig 比 bg 快，结果接近 0。

    v3.9.5（GPT 审查 `木偶-60秒复验推翻旧结论.md` 第二点）修正一处表述错误：

        旧注释说本函数「包含线程池排队时间」——**这是错的**。
        `_timed_pass` 是在工作线程**真正开始执行后**才被调用的，
        所以它只测「执行到结束」，**不含提交后的排队**。

        要独立测排队，必须把 submit 时刻一起传进来：

            submit_at = perf_counter()
            fut = pool.submit(_timed_pass, name, fn, submit_at)

        此时 queue_ms = 进入任务时刻 - submit 时刻。

    GPT 给的实测证据：workers=1 差 0.2ms、workers=4 差 3.9ms
    （wait_both - fig_exec）。所以排队**存在但很小**。

    关闭埋点时开销 = 一次 bool 判断 + 直接调用 fn()，无额外计时。
    """
    if not _PROF_ON:
        return fn()
    _t_start = time.perf_counter()
    if submit_at is not None:
        with contextlib.suppress(Exception):
            _EPF_MOD.record(name + ".queue",
                            (_t_start - float(submit_at)) * 1000.0)
    try:
        return fn()
    finally:
        with contextlib.suppress(Exception):
            _EPF_MOD.record(name + ".exec",
                            (time.perf_counter() - _t_start) * 1000.0)

# 字幕描边宽度 = 字号 × 此比例（引擎原值 0.12em，#2e2312）。
# v3.6.x 用户反馈「黑边太粗」，收到 0.075（55px 字 -> 7px 降到 4px）。
# **预览 stage_view._SUB_OUTLINE 必须同步**，否则预览/导出两套观感。
_SUB_STROKE_RATIO = 0.075
_SUB_STROKE_MIN = 1        # 下限 1px（旧值 2 在小字号下也显粗）


def _stroke_of(body_px):
    """字幕描边宽度（px）。所有画字路径都走这里，避免各处比例漂移。"""
    return max(_SUB_STROKE_MIN, int(round(_SUB_STROKE_RATIO * float(body_px))))

_FONT_CANDIDATES = (
    # 江城圆体 500W = MyGO 主题的标准台词字体（用户 2026-11-26 指定）。
    # 项目内 ttf 优先，预览（stage_view，QFontDatabase）与导出（PIL）
    # 共用同一个文件，保证字形一致。
    "JiangChengYuanTi.ttf",
    "ResourceHanRoundedCN-Regular",     # 引擎默认正文字体：资源圆体
    "msyh.ttc", "msyhbd.ttc", "simhei.ttf",
)

_APP_DIR = os.path.dirname(os.path.abspath(__file__))


def _pil():
    """PIL 惰性加载；缺 Pillow 返回 None（无字幕降级，不崩导出）。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
        return Image, ImageDraw, ImageFont
    except Exception:
        return None


def _font_files():
    """项目字体优先（江城圆体 = MyGO 台词同款），再退 runtime/系统。"""
    out = []
    own = os.path.join(_APP_DIR, "templates", "webgal", "fonts",
                       "JiangChengYuanTi.ttf")
    if os.path.isfile(own):
        out.append(own)          # 用户指定字体：排第一
    rt = os.path.join(_APP_DIR, "templates", "webgal_runtime", "assets")
    with contextlib.suppress(OSError):
        if os.path.isdir(rt):
            out.extend(os.path.join(rt, f) for f in sorted(os.listdir(rt))
                       if f.lower().startswith("resourcehanrounded")
                       and f.lower().endswith((".ttf", ".otf", ".ttc")))
    out.extend((r"C:\Windows\Fonts\msyh.ttc",
                r"C:\Windows\Fonts\msyhbd.ttc",
                r"C:\Windows\Fonts\simhei.ttf"))
    return out


def _get_font(px, bold=False):
    key = (int(px), bool(bold))
    f = _FONT_CACHE.get(key)
    if f is not None: return f
    mod = _pil()
    if mod is None: return None
    ImageFont = mod[2]
    px = max(1, int(px))
    f = None
    if bold:
        for p in _font_files():
            if "msyhbd" in p:
                with contextlib.suppress(Exception):
                    f = ImageFont.truetype(p, px)
                    break
    if f is None:
        for p in _font_files():
            try:
                f = ImageFont.truetype(p, px)
                break
            except Exception:
                continue
    if f is None:
        try:
            f = ImageFont.load_default(size=px)
        except Exception:
            f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _engine_scale(H):
    return H / 1440.0


def _body_px(H):
    return max(16, min(110, int(round(H * _TEXT_BASE_PX / 1440))))


def _band_premul(band):
    """band(RGBA) -> (pre, inv, amin, amax)「混合辅助件」（字幕提速，本档）。

    pre = round(src*a/255)（u8 直写混合的唯一被加数）、
    inv = (255-a) 展成 3 通道（u8，逐帧不再 cvtColor+subtract）、
    amin/amax = 全幅 alpha 极值（逐帧不再 min/any 扫交错平面）。

    逐帧混合退化成 **两条 u8 pass**：
        out = sat_u8(pre + round(dst*inv/255))
    旧 u16 管线是 6 条 pass（cvtColor/subtract/multiply/add/convertScaleAbs
    +min/any 扫描），1080p 面板带（1920×322）实测 4.97→0.48ms。

    分母仍是 255（cv2.multiply 的 scale=1/255，与 float 原式
    src*a/255 + dst*(1-a/255) 只差两次 ±0.5 舍入 ≤1 灰阶；早期 /256 版
    之所以半透明边缘偏亮 0.4%，是 pre 与 dst 项分母不一致——这里两项都
    走 /255，subtitle_burn 27 项 + typing 缓存 8 项 + blend 精度探针把关）。

    **纯空间预乘**：时间性滤镜的逐帧变化在滤镜层缓存（_FX_TIMEVARYING_KEYS）
    之外，与字幕静态缓存无关。"""
    import cv2
    rgb = band[..., :3]
    a = np.ascontiguousarray(band[..., 3])
    if a.size == 0:                        # 空带（0 行/0 列）：给个恒等辅助件
        z = np.zeros(band.shape[:2] + (3,), np.uint8)
        return (z, z, 0, 0)
    amin = int(a.min())
    amax = int(a.max())
    a3 = cv2.cvtColor(a, cv2.COLOR_GRAY2BGR)
    pre = cv2.multiply(rgb, a3, dtype=cv2.CV_8U, scale=1.0 / 255.0)
    inv = cv2.subtract(255, a3)
    return (pre, inv, amin, amax)


def _blend_band(canvas, y0, band, x0=0, pre=None):
    """band（RGBA）alpha 混合进 canvas 的 y0..、x0.. 区域（就地）。

    字幕提速：`pre` 传 `_band_premul` 的辅助件 → 两条 u8 pass 定点混合（见
    该函数注释）；传 None（老调用点/测试手搭的 band）时现算辅助件，结果
    同一条算式。全透明跳过 / 全不透明直写用缓存里的 amin/amax 判定：
    切片区域用全幅极值做**保守**判定——全 0 切片恒等、全 255 切片必然
    仍可直写，判不出只是少走快路径，像素结果不变。"""
    import cv2
    h, w = band.shape[:2]
    reg = canvas[y0:y0 + h, x0:x0 + w]
    if reg.size == 0: return
    if pre is None or not (isinstance(pre, tuple) and len(pre) == 4):
        pre = _band_premul(band)
    p, inv, amin, amax = pre
    if amax == 0: return
    if amin == 255:
        reg[...] = band[..., :3]
        return
    if p.shape[1] != w:                    # 打字带按 used_x1 切片
        p = p[:, :w]
        inv = inv[:, :w]
    buf = _scratch(reg.shape, np.uint8)
    cv2.multiply(reg, inv, dst=buf, dtype=cv2.CV_8U, scale=1.0 / 255.0)
    cv2.add(p, buf, dst=reg)


def _panel_layer(W, H):
    """底部渐变面板（textbox.scss TextBox_Background 复刻）。缓存 (W,H)。"""
    key = (W, H)
    with _SUB_LOCK:
        hit = _SUB_PANEL_CACHE.get(key)
    if hit is not None: return hit
    scale = _engine_scale(H)
    hp = max(8, int(round(430 * scale)))
    y0 = H - hp
    import math
    ang = math.radians(118.0)
    ux, uy = math.sin(ang), -math.cos(ang)
    gx, gy = np.meshgrid(np.linspace(0, 1, W), np.linspace(0, 1, hp))
    proj = (gx - 0.5) * ux + (gy - 0.5) * uy
    lo, hi = float(proj.min()), float(proj.max())
    t = (proj - lo) / max(1e-6, hi - lo)
    c0 = np.array([147, 165, 207], np.float32); a0 = 0.90
    c1 = np.array([182, 198, 222], np.float32); a1 = 0.82
    c2 = np.array([228, 239, 233], np.float32); a2 = 0.82
    t48 = np.clip(t / 0.48, 0, 1)[..., None]
    rgb = c0 * (1 - t48) + c1 * t48
    a = a0 + (a1 - a0) * t48[..., 0]
    t52 = np.clip((t - 0.48) / 0.52, 0, 1)[..., None]
    rgb = rgb * (1 - t52) + c2 * t52
    a = a + (a2 - a) * t52[..., 0]
    m1 = np.interp(gy.ravel(), [0.0, 0.10, 0.75, 1.0],
                   [0.04, 0.28, 1.0, 1.0]).reshape(hp, W)
    m2 = np.interp(gx.ravel(), [0.0, 0.10, 0.42, 1.0],
                   [0.08, 0.28, 1.0, 1.0]).reshape(hp, W)
    alpha = np.clip(a * m1 * m2 * 255.0, 0, 255)
    band = np.dstack([rgb.astype(np.uint8),
                      alpha.astype(np.uint8)])
    out = (y0, band, _band_premul(band))
    with _SUB_LOCK:
        if len(_SUB_PANEL_CACHE) >= 4: _SUB_PANEL_CACHE.clear()
        _SUB_PANEL_CACHE[key] = out
    return out


# ---------------- v3.7.1 字幕排版：行距 / 避头尾 / 不拆词 ----------------
# 用户反馈（2026-11-30 截图）：「行间距有点小了，另外这个布局有点怪」。
# 实测根因三条（都是**真 bug**，不是口味问题）：
#   ① 行距 1.02em —— line_h 直接取字体 metrics（41px 字 -> 42px 行），
#      中文正常需要 1.4~1.6em；1.0em 会让上下行描边几乎相接，读起来糊成
#      一片。中文没有英文字母的下伸部（descender），metrics 的间隙对中文
#      远远不够。
#   ② 标点跑到行首 —— 断行只看宽度，`，` 恰好落在行尾放不下就另起一行，
#      于是「，在镜子前面说了三遍…」这种行首逗号。这是**避头尾**（kinsoku）
#      规则：逗号/句号/右括号等不能出现在行首，左括号不能留在行尾。
#   ③ `Nice` 被拆成 `Ni`/`ce` —— 逐字符断行不认拉丁单词。
#
# 修法：改成「按可断点切分」的排版 —— 先把文本切成不可拆分的**单元**
# （中文单字 / 拉丁单词 / 避头标点吸附到前一个单元），再按宽度贪心装行。
# 这样既修好①的行距观感，也从根上消除②③。
_LINE_HEIGHT_EM = 1.55      # 行高系数（相对字号）。中文舒适区间 1.4~1.6
# 避头（不能出现在行首）：句读、右半边括号引号、以及中文省略号等。
# **破折号「—」不在其中**：`——回来了。` 这种行首破折号是正确的中文排版
# （对白提示 / 转折起头），把它吸附到上一行反而破坏了语义。日文行头禁则
# 也**不含**破折号（日文「—」同理），别顺手加进来。
# v3.7.10（3.5）：并入日文行头禁则（JIS X 4051）——长音符「ー」、叠字符
# 「々〻ゝゞヽヾ」、小假名「ぁぃ…ッャ…」、中点「・」「‥」等。中日共用
# 一套常量；预览侧 stage_view._wrap_text 直接引用这里的集合（同一对象），
# 两套规则不会再各自漂移。
_NO_LINE_START = set(
    "，。、；：？！）】》」』”’,.;:?!)]}>…～·%"          # 中文/西文（原有）
    "ー々〻ゝゞヽヾ"                                      # 日文长音符 + 叠字符
    "ぁぃぅぇぉっゃゅょゎゕゖ"                              # 日文平假名小字
    "ァィゥェォッャュョヮヵヶ"                              # 日文片假名小字
    "・‥〳〴〵゠"                                          # 日文中点/双连字符
)
# 避尾（不能留在行尾）：左半边括号引号（v3.7.10 补日文〈《〔［｛）
_NO_LINE_END = set("（【《「『“‘([{<〈〔［｛")


def _is_word_char(ch):
    """拉丁字母/数字算「词内字符」（这些要整词不拆）。"""
    return ch.isascii() and (ch.isalnum() or ch in "'-_")


def _text_units(text):
    """把文本切成排版单元：中文单字 / 拉丁整词 / 避头标点吸附前一个单元。

    返回 [str, ...]，每个单元不可再拆。`\\n` 单独成单元（硬换行）。
    """
    raw = []
    buf = []
    for ch in text:
        if ch == "\n":
            if buf:
                raw.append("".join(buf)); buf = []
            raw.append("\n")
            continue
        if _is_word_char(ch):
            buf.append(ch)
        else:
            if buf:
                raw.append("".join(buf)); buf = []
            raw.append(ch)
    if buf:
        raw.append("".join(buf))
    # 避头标点吸附到前一个单元（不能让它自己起一行）
    out = []
    for u in raw:
        if out and u != "\n" and len(u) == 1 and u in _NO_LINE_START:
            out[-1] = out[-1] + u
        else:
            out.append(u)
    return out


def _dialog_layout(W, H, text):
    """台词排版：字距 0.2em + 按可断点贪心换行（≤4 行，v3.7.1 重写）。

    与旧版的差别（都修的是真实排版缺陷）：
      · 行高 = 字号 × _LINE_HEIGHT_EM（1.55），不再用字体 metrics（1.02em）
      · 避头尾：标点不会出现在行首、左括号不会留在行尾
      · 拉丁单词整词不拆（`Nice` 不会再变 `Ni`/`ce`）
    返回 [(ch, x, y), ...]（y = 行顶），缓存 (W,H,text)。
    """
    key = (W, H, text)
    with _SUB_LOCK:
        hit = _SUB_LAYOUT_CACHE.get(key)
    if hit is not None: return hit
    mod = _pil()
    body = _get_font(_body_px(H), bold=False)
    if mod is None or body is None: return []
    scale = _engine_scale(H)
    body_px = _body_px(H)
    x0 = int(round(_SUB_LEFT_2560 * W / 2560))
    x1 = W - int(round(50 * scale))
    sp = 0.2 * body_px
    y_first = H - int(round(430 * scale)) + int(round((_TEXT_BASE_PX + 100) * scale))
    # v3.7.1：行高按字号算，不用字体 metrics（中文 metrics 太紧）。
    # 但 1.55em × 4 行会顶出画面底部（1080p 下第 4 行文字底 1130 > 1080），
    # 所以行数多时按可用高度反算行高 —— **宁可同屏略紧，也不能让字跑到画外**。
    line_h = max(int(round(body_px * _LINE_HEIGHT_EM)), body_px + 2)

    def _uw(s):
        """单元像素宽（含字距）。拉丁词按整串量，中文按单字量。"""
        try:
            return body.getlength(s) + sp * len(s)
        except Exception:
            return body_px * max(1, len(s))

    units = _text_units(str(text or ""))
    # 先装行：每行是单元列表
    rows = []
    cur, cur_w = [], 0.0
    max_w = max(50, x1 - x0)
    for u in units:
        if u == "\n":
            rows.append(cur); cur, cur_w = [], 0.0
            continue
        w = _uw(u)
        if cur and cur_w + w > max_w:
            # 避尾：若行末是左括号类，把它推到下一行（跟着内容走）
            if len(cur) > 1 and cur[-1][-1] in _NO_LINE_END:
                moved = cur.pop()
                rows.append(cur)
                cur, cur_w = [moved], _uw(moved)
            else:
                rows.append(cur)
                cur, cur_w = [], 0.0
        cur.append(u)
        cur_w += w
    if cur:
        rows.append(cur)
    rows = rows[:4]                 # 面板只放得下 4 行

    # v3.7.1：行数多时压缩行高，保证最后一行文字不越过画面底边。
    # 可用高度 = 屏幕底边 - 首行顶部 - 一点底部留白（描边/降部不贴边）。
    if len(rows) > 1:
        bottom_pad = max(4, int(round(10 * scale)))
        avail = H - y_first - bottom_pad
        fit_h = int(avail / len(rows))
        if fit_h < line_h:
            # 不低于 1.15em：再紧就不如少一行（下面会按 4 行截断）
            line_h = max(int(round(body_px * 1.15)), fit_h)

    # 再落坐标（逐字符，保持字距与原实现一致）
    out = []
    for li, row in enumerate(rows):
        y = y_first + li * line_h
        x = x0
        for u in row:
            for ch in u:
                try:
                    cw = body.getlength(ch) + sp
                except Exception:
                    cw = body_px
                out.append((ch, x, y))
                x += cw
    with _SUB_LOCK:
        if len(_SUB_LAYOUT_CACHE) >= 48:
            _SUB_LAYOUT_CACHE.pop(next(iter(_SUB_LAYOUT_CACHE)), None)
        _SUB_LAYOUT_CACHE[key] = out
    return out


def _draw_engine_text(d, x, y, ch, font, body_px, alpha=1.0):
    """引擎文字三层：右下阴影 → #2e2312 描边 → 白色本体。"""
    stroke = _stroke_of(body_px)
    soff = max(1, int(round(0.05 * body_px)))
    fill = (255, 255, 255, int(255 * alpha))
    sf = (0, 0, 0, int(150 * alpha))
    st = (46, 35, 18, int(255 * alpha))
    d.text((x + soff, y + soff), ch, font=font, fill=sf, anchor="la",
           stroke_width=stroke, stroke_fill=sf)
    d.text((x, y), ch, font=font, fill=fill, anchor="la",
           stroke_width=stroke, stroke_fill=st)


def _name_band(W, H, who):
    """名字区（面板顶部）：85% 字号 + 白色渐隐分割线。缓存 (W,H,who)。"""
    key = (W, H, who)
    with _SUB_LOCK:
        hit = _SUB_TEXT_CACHE.get(("name",) + key)
    if hit is not None: return hit
    mod = _pil()
    if mod is None or not who: return (0, None)
    Image, ImageDraw, _ = mod
    scale = _engine_scale(H)
    name_px = max(14, int(round(_body_px(H) * 0.85)))
    font = _get_font(name_px, bold=True)
    if font is None: return (0, None)
    hp = int(round(430 * scale))
    panel_top = H - hp
    x0 = int(round(_SUB_LEFT_2560 * W / 2560))
    top = panel_top + int(round(26 * scale))
    h = int(round(90 * scale))
    y0 = panel_top + int(round(26 * scale)) - 8
    bh = h + 24
    img = Image.new("RGBA", (W, bh), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    _draw_engine_text(d, x0, top - y0, who, font, name_px, alpha=1.0)
    # 分割线：showName 底部 2px 白，border-image 渐隐（5% 处最白 → 50% 消失）
    ly = top + h - int(round(2 * scale)) - y0
    lx1 = x0 + int(round((W - x0) * 0.5))
    seg = max(1, lx1 - x0)
    for i in range(seg):
        t = i / seg
        a = int(255 * (0.95 if t < 0.05 else max(0.0, 1.0 - (t - 0.05) / 0.45)) * 0.3)
        if a <= 0: continue
        yy = ly + int(round(2 * scale))
        if 0 <= yy < bh: d.point((x0 + i, yy), fill=(255, 255, 255, a))
    band = np.asarray(img).copy()
    img.close()
    out = (y0, band, _band_premul(band))
    with _SUB_LOCK:
        if len(_SUB_TEXT_CACHE) >= _SUB_CACHE_MAX:
            _SUB_TEXT_CACHE.pop(next(iter(_SUB_TEXT_CACHE)), None)
        _SUB_TEXT_CACHE[("name",) + key] = out
    return out


def _full_text_band(W, H, text):
    """打字完成后的整句图层。缓存 (W,H,text)。"""
    key = (W, H, text)
    with _SUB_LOCK:
        hit = _SUB_TEXT_CACHE.get(key)
    if hit is not None: return hit
    mod = _pil()
    body = _get_font(_body_px(H), bold=False)
    if mod is None or body is None: return (0, None)
    Image, ImageDraw, _ = mod
    chars = _dialog_layout(W, H, text)
    if not chars: return (0, None)
    body_px = _body_px(H)
    stroke = _stroke_of(body_px)
    soff = max(1, int(round(0.05 * body_px)))
    xs = [c[1] for c in chars]
    ys = [c[2] for c in chars]
    x0 = max(0, int(min(xs) - stroke - soff - 2))
    x1 = min(W, int(max(xs) + max(body.getlength(c[0]) for c in chars)
                     + stroke + soff + 2))
    y0 = max(0, int(min(ys) - stroke - soff - 2))
    y1 = min(H, int(max(ys) + int(sum(body.getmetrics())) + stroke + soff + 2))
    img = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for ch, x, y in chars:
        _draw_engine_text(d, x - x0, y - y0, ch, body, body_px, alpha=1.0)
    band = np.asarray(img).copy()
    img.close()
    out = (y0, x0, band, _band_premul(band))
    with _SUB_LOCK:
        if len(_SUB_TEXT_CACHE) >= _SUB_CACHE_MAX:
            _SUB_TEXT_CACHE.pop(next(iter(_SUB_TEXT_CACHE)), None)
        _SUB_TEXT_CACHE[key] = out
    return out


def _tile_of_char(ch, body, body_px, alpha):
    """单字符三层文字的 RGBA tile 数组（与 _draw_char_now 同源构造）。
    返回 (arr, pad, bw, bh) 或 None。"""
    mod = _pil()
    if mod is None or body is None or alpha <= 0.02: return None
    Image, ImageDraw, _ = mod
    stroke = _stroke_of(body_px)
    soff = max(1, int(round(0.05 * body_px)))
    bb = body.getbbox(ch) or (0, 0, int(body_px), int(body_px * 1.2))
    pad = stroke + soff + 2
    bw = int(bb[2] - bb[0]) + pad * 2
    bh = int(sum(body.getmetrics())) + pad * 2
    if bw <= 0 or bh <= 0: return None
    tile = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    _draw_engine_text(d, pad - bb[0], pad, ch, body, body_px, alpha=alpha)
    arr = np.asarray(tile)
    return arr, pad, bw, bh


def _tile_over_pband(p, al, x, y, arr, pad):
    """tile 以与 _draw_char_now **完全相同的算式序**累积进 premul float
    带（p=rgb*a 累积、al=a 累积）。premul 空间 source-over 线性可结合：
    over(P, T1⊕T2) == over(over(P,T1),T2)（浮点舍入 ≤1ulp），
    这是稳定区带缓存与逐字路径逐像素一致的正确性根基——
    PIL ImageDraw 直接叠 PIL 带是 lerp 语义，相邻字半透明交叠处
    实测差 236 级，故带必须用本函数积累。"""
    ta = arr[..., 3:4].astype(np.float32) / 255.0
    trgb = arr[..., :3].astype(np.float32)
    h, w = p.shape[:2]
    px, py = int(x) - pad, int(y) - pad
    sx0, sy0 = max(0, px), max(0, py)
    sx1, sy1 = min(w, px + arr.shape[1]), min(h, py + arr.shape[0])
    if sx1 <= sx0 or sy1 <= sy0: return
    sub_a = ta[sy0 - py:sy1 - py, sx0 - px:sx1 - px]
    sub_rgb = trgb[sy0 - py:sy1 - py, sx0 - px:sx1 - px]
    ep = p[sy0:sy1, sx0:sx1]
    ep *= (1.0 - sub_a)
    ep += sub_rgb * sub_a
    ea = al[sy0:sy1, sx0:sx1]
    ea *= (1.0 - sub_a)
    ea += sub_a


def _typing_band(W, H, text, chars, n_stable):
    """打字机稳定前缀增量带（v3.5.8 追加 A，premul float 版）。

    返回 dict {"arr","aux","x0","y0","used_x1","drawn"} 或 None。
    带几何取整句 bbox（与 _full_text_band 同式，区域随台词固定不漂移）；
    n_stable 增长时只把**新稳定的字符**经 _tile_over_pband 增量累积并
    刷新 arr/aux；n_stable 不变时零绘制零刷新；n_stable 回退（scrub
    往回拖）时重建。arr 是 premul 语义 band（rgb=p 已是 0..255 显示量级
    的 src*a，故 aux.pre 直接取 p，不再像 straight band 那样重乘 a），
    aux.inv/amin/amax 由 al 生成，供 _blend_band 两条 u8 pass。
    调用方把活跃字符（n_stable..vis）继续逐字直接叠 canvas。"""
    mod = _pil()
    body = _get_font(_body_px(H), bold=False)
    if mod is None or body is None or n_stable <= 0: return None
    key = (W, H, text)
    _tc = _sub_typing_cache()
    e = _tc.get(key)
    if e is None or n_stable < e["drawn"]:
        body_px = _body_px(H)
        stroke = _stroke_of(body_px)
        soff = max(1, int(round(0.05 * body_px)))
        xs = [c[1] for c in chars]
        ys = [c[2] for c in chars]
        x0 = max(0, int(min(xs) - stroke - soff - 2))
        x1 = min(W, int(max(xs) + max(body.getlength(c[0]) for c in chars)
                         + stroke + soff + 2))
        y0 = max(0, int(min(ys) - stroke - soff - 2))
        y1 = min(H, int(max(ys) + int(sum(body.getmetrics()))
                        + stroke + soff + 2))
        if x1 <= x0 or y1 <= y0: return None
        e = {"p": np.zeros((y1 - y0, x1 - x0, 3), np.float32),
             "al": np.zeros((y1 - y0, x1 - x0, 1), np.float32),
             "drawn": 0, "arr": None, "aux": None,
             "x0": x0, "y0": y0, "used_x1": x0}
        _tc.pop(key, None)
        while len(_tc) >= _SUB_TYPING_MAX:
            _tc.pop(next(iter(_tc)), None)
        _tc[key] = e
    if n_stable > e["drawn"]:
        body_px = _body_px(H)
        for ch, x, y in chars[e["drawn"]:n_stable]:
            t = _tile_of_char(ch, body, body_px, 1.0)
            if t is not None:
                arr, pad, _bw, _bh = t
                _tile_over_pband(e["p"], e["al"], x - e["x0"], y - e["y0"],
                                 arr, pad)
        e["drawn"] = n_stable
        a_u8 = np.clip(e["al"] * 255.0, 0.0, 255.0).astype(np.uint8)
        pre = np.rint(np.clip(e["p"], 0.0, 255.0)).astype(np.uint8)
        e["arr"] = np.dstack([pre[..., 0], pre[..., 1], pre[..., 2],
                              a_u8[..., 0]])
        # premul 带：p 本身已是 src*a（0..255 显示量级），直接当 pre，
        # 不能再走 _band_premul（那会把 a 乘第二遍）
        e["aux"] = (pre,
                    np.repeat(np.subtract(255, a_u8, dtype=np.uint8), 3, axis=2),
                    int(a_u8.min()), int(a_u8.max()))
        # v3.7.6 修「多行字幕打字时整行消失」：原来只按**最后一个稳定字**的
        # x 算带宽，单行时没问题；一旦打字推进到第二行，末字回到行首
        # （x 很小），used_x1 就塌成 70 这种值 —— 而带子是**整个文本块**
        # 的 band，于是第一行整行被裁掉、画面上只剩第二行开头的两个字。
        # 实测 idx55（两行，35 字）在 t=470.53 触发：used_x1 1509 -> 70，
        # 第一行需要 1501 列。多行字幕每次换行都会闪一下。
        #
        # 现在取**所有已稳定字**的最大右边界：band 的宽度必须覆盖到当前
        # 已经画进去的每一个字，不能只看最后一个。
        stroke = _stroke_of(body_px)
        soff = max(1, int(round(0.05 * body_px)))
        pad_x = 2 * (stroke + soff + 2)
        max_right = 0.0
        for _ch, _x, _y in chars[:n_stable]:
            try:
                _w = body.getlength(_ch)
            except Exception:
                _w = body_px
            max_right = max(max_right, _x + _w)
        # 尾部余量 0.2em 是给斜体/描边溢出留的（与原式一致）
        e["used_x1"] = min(e["arr"].shape[1],
                           int(max_right - e["x0"] + 0.2 * body_px + pad_x))
    if e["arr"] is None or e["drawn"] <= 0: return None
    return e


def _draw_char_now(canvas, x, y, ch, alpha):
    """打字中的单个渐显字符（小图层局部混合）。"""
    mod = _pil()
    body = _get_font(_body_px(canvas.shape[0]), bold=False)
    if mod is None or body is None or alpha <= 0.02: return
    Image, ImageDraw, _ = mod
    body_px = _body_px(canvas.shape[0])
    stroke = _stroke_of(body_px)
    soff = max(1, int(round(0.05 * body_px)))
    bb = body.getbbox(ch) or (0, 0, int(body_px), int(body_px * 1.2))
    pad = stroke + soff + 2
    bw = int(bb[2] - bb[0]) + pad * 2
    bh = int(sum(body.getmetrics())) + pad * 2
    if bw <= 0 or bh <= 0: return
    tile = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    _draw_engine_text(d, pad - bb[0], pad, ch, body, body_px, alpha=alpha)
    arr = np.asarray(tile)
    H, W = canvas.shape[:2]
    px, py = int(x) - pad, int(y) - pad
    sx0, sy0 = max(0, px), max(0, py)
    sx1, sy1 = min(W, px + bw), min(H, py + bh)
    if sx1 <= sx0 or sy1 <= sy0: return
    sub = arr[sy0 - py:sy1 - py, sx0 - px:sx1 - px]
    sub_a = sub[..., 3:4].astype(np.float32) / 255.0
    reg = canvas[sy0:sy1, sx0:sx1]
    reg[:] = (sub[..., :3] * sub_a + reg * (1 - sub_a)).astype(np.uint8)


def _typewriter_per(text, dur):
    n = max(1, len(text))
    p = _TYPEWRITER_MS / 1000.0
    budget = max(0.3, float(dur) * 0.7 - _TYPEWRITER_FADE)
    return min(p, budget / n)


def _over_rgba_band(dst, src, dy, dx=0):
    """src RGBA 以 source-over 叠到 dst RGBA 的 (dy,dx) 区域（就地，非预乘）。
    v3.5.9：panel+name 预合成用（结合律成立，差异仅 uint8 舍入 ≤2 灰阶）。"""
    h, w = src.shape[:2]
    reg = dst[dy:dy + h, dx:dx + w]
    if reg.size == 0: return
    a_s = src[..., 3:4].astype(np.float32) / 255.0
    a_d = reg[..., 3:4].astype(np.float32) / 255.0
    out_a = a_s + a_d * (1 - a_s)
    num = (src[..., :3].astype(np.float32) * a_s
           + reg[..., :3].astype(np.float32) * a_d * (1 - a_s))
    denom = np.maximum(out_a, 1e-6)
    reg[..., :3] = np.clip(num / denom, 0, 255).astype(np.uint8)
    reg[..., 3] = np.clip(out_a[..., 0] * 255, 0, 255).astype(np.uint8)


_PANEL_NAMED_CACHE = {}


def _panel_named_layer(W, H, who):
    """panel+name 预合成（v3.5.9）：名字同句不变 → 缓存 (W,H,who)，
    每帧 blend 从 3 次（panel/name/text）减到 2 次。who 为空退化为 panel。"""
    if not who: return _panel_layer(W, H)
    key = (W, H, who)
    with _SUB_LOCK:
        hit = _PANEL_NAMED_CACHE.get(key)
    if hit is not None: return hit
    y0, band, bpre = _panel_layer(W, H)
    if band is None or not band.size: return (y0, band, bpre)
    ny0, nband, npre = _name_band(W, H, who)
    if nband is None or not nband.size: return (y0, band, bpre)
    band = band.copy()                    # 不污染 _panel_layer 的共享缓存
    _over_rgba_band(band, nband, ny0 - y0)
    bpre = _band_premul(band)             # 预乘重算（一次性，随缓存存放）
    out = (y0, band, bpre)
    with _SUB_LOCK:
        if len(_PANEL_NAMED_CACHE) >= 16: _PANEL_NAMED_CACHE.clear()
        _PANEL_NAMED_CACHE[key] = out
    return out


def _draw_dialogue(canvas, proj, t, aid, panel_alpha=1.0):
    """把 t 时刻活跃台词画到 canvas（引擎皮肤：面板 + 名字 + 打字机）。

    v3.7.1：`panel_alpha` —— 底部渐变面板的**不透明度**（0..1，默认 1）。
    背景转场时背景压到全黑，而这块面板若保持全亮，画面
    下半截还是灰亮的，与黑场割裂。传 panel_alpha 让**面板跟着暗**，但
    文字仍按满不透明度画 —— 黑场里台词照样读得清，又不破坏「黑场」的
    叙事效果（实测：面板区均值 103.8 -> 约 30，文字仍 255）。
    """
    mod = _pil()
    if mod is None: return
    try:
        dlg = V.act_view(proj, aid).get("dialogue") or []
    except Exception:
        return
    eps = 1e-6
    active = None
    for d in dlg:
        if not isinstance(d, dict): continue
        try:
            t0 = float(d.get("t"))
            dur = float(d.get("dur"))
        except Exception:
            continue
        if t0 - eps <= t < t0 + dur - eps: active = d
    if active is None: return
    who = str(active.get("who") or "")
    text = str(active.get("text") or "")
    if not text: return
    H, W = canvas.shape[:2]
    # v3.5.9：panel+name 预合成缓存（名字同句不变），blend 3→2 次
    y0, band, bpre = _panel_named_layer(W, H, who)
    if band is not None and band.size:
        if panel_alpha >= 0.999:
            _blend_band(canvas, y0, band, pre=bpre)
        elif panel_alpha > 0.01:
            # v3.7.1：面板按 alpha 压暗（只改背景带，不改文字）
            pb = band.copy()
            pb[..., 3] = (pb[..., 3].astype(np.float32)
                          * float(panel_alpha)).astype(np.uint8)
            _blend_band(canvas, y0, pb, pre=_band_premul(pb))
    chars = _dialog_layout(W, H, text)
    if not chars: return
    n = len(chars)
    t_el = t - float(active.get("t"))
    per = _typewriter_per(text, float(active.get("dur") or 3.0))
    fade = _TYPEWRITER_FADE
    if t_el >= (n - 1) * per + fade:
        sy0, sx0, sband, spre = _full_text_band(W, H, text)
        if sband is not None and sband.size:
            _blend_band(canvas, sy0, sband, sx0, pre=spre)
        return
    vis = min(n, int(t_el / per) + 1)
    # v3.5.8 追加 A：a==1 的稳定前缀走增量带（每帧一次区域 blend，零
    # 重复 PIL 绘制）；仍在 fade 中的尾部字符逐字直接叠 canvas（原路径）。
    n_stable = 0
    if t_el >= fade: n_stable = min(vis, int((t_el - fade) / per) + 1)
    if n_stable > 0:
        e = _typing_band(W, H, text, chars, n_stable)
        if e is not None:
            ux = e["used_x1"]
            band = e["arr"][:, :ux]
            if band.size:
                # aux 是全幅的，_blend_band 里按 band 宽切 pre/inv 两列
                _blend_band(canvas, e["y0"], band, e["x0"], pre=e["aux"])
    for i in range(n_stable, vis):
        ch, x, y = chars[i]
        a = min(1.0, max(0.0, (t_el - i * per) / fade))
        if a > 0.02: _draw_char_now(canvas, x, y, ch, a)


def _draw_dialogue_rgba(rgba_canvas, proj, t, aid, panel_alpha=1.0):
    """把 t 时刻活跃台词画到 4 通道透明 RGBA 画布（供透明字幕/分层导出使用）。"""
    mod = _pil()
    if mod is None:
        return
    try:
        dlg = V.act_view(proj, aid).get("dialogue") or []
    except Exception:
        return
    eps = 1e-6
    active = None
    for d in dlg:
        if not isinstance(d, dict):
            continue
        try:
            t0 = float(d.get("t"))
            dur = float(d.get("dur"))
        except Exception:
            continue
        if t0 - eps <= t < t0 + dur - eps:
            active = d
    if active is None:
        return
    who = str(active.get("who") or "")
    text = str(active.get("text") or "")
    if not text:
        return
    H, W = rgba_canvas.shape[:2]
    y0, band, _bpre = _panel_named_layer(W, H, who)
    if band is not None and band.size:
        if panel_alpha >= 0.999:
            _over_rgba_band(rgba_canvas, band, y0, 0)
        elif panel_alpha > 0.01:
            pb = band.copy()
            pb[..., 3] = (pb[..., 3].astype(np.float32)
                          * float(panel_alpha)).astype(np.uint8)
            _over_rgba_band(rgba_canvas, pb, y0, 0)
    chars = _dialog_layout(W, H, text)
    if not chars:
        return
    n = len(chars)
    t_el = t - float(active.get("t"))
    per = _typewriter_per(text, float(active.get("dur") or 3.0))
    fade = _TYPEWRITER_FADE
    if t_el >= (n - 1) * per + fade:
        sy0, sx0, sband, _spre = _full_text_band(W, H, text)
        if sband is not None and sband.size:
            _over_rgba_band(rgba_canvas, sband, sy0, sx0)
        return
    vis = min(n, int(t_el / per) + 1)
    n_stable = 0
    if t_el >= fade:
        n_stable = min(vis, int((t_el - fade) / per) + 1)
    if n_stable > 0:
        e = _typing_band(W, H, text, chars, n_stable)
        if e is not None:
            ux = e["used_x1"]
            tband = e["arr"][:, :ux]
            if tband.size:
                _over_rgba_band(rgba_canvas, tband, e["y0"], e["x0"])
    Image, ImageDraw, _ = mod
    body_px = _body_px(H)
    body = _get_font(body_px, bold=False)
    if body is None:
        return
    stroke = _stroke_of(body_px)
    soff = max(1, int(round(0.05 * body_px)))
    pad = stroke + soff + 2
    for i in range(n_stable, vis):
        ch, x, y = chars[i]
        a = min(1.0, max(0.0, (t_el - i * per) / fade))
        if a <= 0.02:
            continue
        bb = body.getbbox(ch) or (0, 0, int(body_px), int(body_px * 1.2))
        bw = int(bb[2] - bb[0]) + pad * 2
        bh = int(sum(body.getmetrics())) + pad * 2
        if bw <= 0 or bh <= 0:
            continue
        tile = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        d = ImageDraw.Draw(tile)
        _draw_engine_text(d, pad - bb[0], pad, ch, body, body_px, alpha=a)
        arr = np.asarray(tile)
        px, py = int(x) - pad, int(y) - pad
        sx0, sy0 = max(0, px), max(0, py)
        sx1, sy1 = min(W, px + bw), min(H, py + bh)
        if sx1 > sx0 and sy1 > sy0:
            sub = arr[sy0 - py:sy1 - py, sx0 - px:sx1 - px]
            _over_rgba_band(rgba_canvas, sub, sy0, sx0)


def clear_subtitle_cache():
    """换工程/换幕时清台词图层缓存（测试与外层管理用）。

    v3.5.8：打字增量带是**线程局部**的，这里只能清当前线程那份。导出
    并行线程的缓存随线程结束自然释放（每个导出任务用新线程池），因此
    跨工程导出不会有脏数据；同线程反复导出由本函数清理。"""
    with _SUB_LOCK:
        _SUB_PANEL_CACHE.clear()
        _SUB_LAYOUT_CACHE.clear()
        _SUB_TEXT_CACHE.clear()
        _FONT_CACHE.clear()
        _PANEL_NAMED_CACHE.clear()     # v3.5.9 panel+name 预合成
    _sub_typing_cache().clear()


# ---------------- 滤镜映射（v3.5.6 立项：setTransform → numpy 逐帧） ----------------
# 数据链：webgal_import 把 setTransform 原样留档到 proj["effects"]（[{t, cmd}]），
# cmd 形如 `setTransform:{...json 参数...} -target=bg-main -duration=2000`。
# 引擎语义：同 target 的新 setTransform 覆盖旧状态并持续到再被覆盖；
# -duration 是过渡动画时长（本版忽略过渡，直接切换）。
# 视频分层合成：背景层（cover/BG 轨，黑底）→ bg-main 滤镜 → 立绘层（FIG-*
# 轨，透明底）→ fig-* 滤镜 → 其余轨按列表序叠上 → 字幕。
# 无活跃滤镜时走旧逐轨叠加路径（逐像素零 diff 保证）。
# 参数语义按常见 pixi filter 近似；验收 = 引擎截图对照（webgal_engine_shot.py）。

_FX_PARSE_CACHE = {}

# ================= v3.8.3 导出取帧失败留痕 =================
#
# 剧本创作会话实测报告（2026-12-02）：
#   「失败可以不阻断导出，但不能不留痕。」
#
# 真实事故：立绘 clip 的 source.path 写成了 `.../model.json`（应该是目录），
# PuppetSource 抛 ValueError，而取帧处是
#     except Exception: continue
# 于是**该 clip 整条不画** —— 数据齐全（tracks=4 clips=129 dialogue=160）、
# clip 计数正常、零报错，导出的 mp4 里一个人都没有。排查花了一个多小时。
#
# 这里加一个**线程安全**的失败登记表：取帧失败时记下 clip id / 异常类型 /
# 素材路径 / 出现次数，导出结束时随 done 消息一起报出来。
# 不阻断导出（照旧跳过该 clip），但不再「悄无声息」。
_FRAME_ERR_LOCK = threading.Lock()
_FRAME_ERRS = {}          # key -> {"n": 次数, ...明细}
_FRAME_ERR_CAP = 64       # 最多记 64 种不同失败，防极端工程把内存撑爆


# ---------------- v3.8.3 导出进度快照（供 DSH 联动查询）----------------
#
# 背景（剧本创作会话实测需求）：
#   export.run 只返回 {path, async:true}，之后完全不知道进度，
#   只能靠「文件大小反推」—— 而 mux 在末尾才写索引，反推很不准。
#   它每 5 分钟轮询一次猜进度，有 eta 就能准确判断还要多久。
#
# 设计：
#   · 导出线程在写循环里更新**进程级内存快照**（无 IO、无锁竞争压力）
#   · export.progress 读这份快照（HTTP 线程直读，不碰 Qt、不排主线程队列）
#   · 导出结束保留最后一份（completed=True），「刚跑完」那一下也查得到
_PROG_LOCK = threading.Lock()
_PROG = {
    "active": False,        # 正在导出？
    "completed": False,     # 最近一次已完成？（区分「没跑过」与「跑完了」）
    "ok": None,             # 完成的成败（None=还没结束）
    "msg": "",
    "path": "",
    "frames_done": 0,
    "frames_total": 0,
    "fps": 0.0,
    "elapsed": 0.0,
    "speed_fps": 0.0,
    "eta_sec": -1.0,        # -1 = 不可估算
    "stage": "",            # composing / merging / muxing / finalizing / done
    "started_at": 0.0,
    "finished_at": 0.0,
    # v3.8.6：L2D 渲染泵健康度。**这是判断「成片是不是定格废片」的唯一快速信号**
    # （剧本创作会话来问过三次，每次都得等 20 分钟导完才能靠帧间差发现）。
    #   served  正常取到动画的帧数
    #   skipped 泵不可用而跳过的帧数（>0 就说明有帧回落成静态图）
    #   starved 泵饿死次数（>0 表示整轮已降级）
    #   fatal   硬故障标记
    #   ratio   skipped/已写帧 的比例，>0.2 会触发自动安全停止
    "pump": {},
}
# 泵健康度的独立缓冲：导出线程写、HTTP 线程读，用同一把锁保护。
_PROG_PUMP = {}


def export_progress_reset(path="", fps=0.0, frames_total=0):
    """导出开始时调用。"""
    with _PROG_LOCK:
        _PROG.update({
            "active": True, "completed": False, "ok": None, "msg": "",
            "path": str(path or ""), "frames_done": 0,
            "frames_total": int(frames_total or 0),
            "fps": float(fps or 0.0),
            "elapsed": 0.0, "speed_fps": 0.0, "eta_sec": -1.0,
            "stage": "composing", "started_at": time.time(),
            "finished_at": 0.0,
            "pump": {},
        })
        _PROG_PUMP.clear()


def export_progress_update(frames_done, stage=None):
    """逐帧（按节流）更新。只动内存。"""
    with _PROG_LOCK:
        if not _PROG.get("active"):
            return
        _PROG["frames_done"] = int(frames_done)
        if stage:
            _PROG["stage"] = str(stage)
        t0 = float(_PROG.get("started_at") or 0.0)
        if t0 > 0:
            el = max(1e-6, time.time() - t0)
            _PROG["elapsed"] = round(el, 2)
            sp = float(frames_done) / el
            _PROG["speed_fps"] = round(sp, 2)
            total = int(_PROG.get("frames_total") or 0)
            if total > 0 and sp > 1e-9:
                _PROG["eta_sec"] = round(max(0.0, (total - frames_done) / sp), 1)


def export_progress_set_stage(stage):
    with _PROG_LOCK:
        _PROG["stage"] = str(stage or "")


def export_progress_done(ok, msg=""):
    """结束时调用（成败都调），保留快照供事后查询。"""
    with _PROG_LOCK:
        _PROG["active"] = False
        _PROG["completed"] = True
        _PROG["ok"] = bool(ok)
        _PROG["msg"] = str(msg or "")
        _PROG["stage"] = "done"
        _PROG["finished_at"] = time.time()
        _PROG["eta_sec"] = 0.0
        t0 = float(_PROG.get("started_at") or 0.0)
        if t0 > 0:
            _PROG["elapsed"] = round(time.time() - t0, 2)


def export_progress():
    """读当前进度快照（拷贝，可安全序列化）。

    v3.8.6：附带 L2D 泵健康度 `pump` 字段。调用方据此判断
    「这批帧有没有定格」，不用等导出完再算帧间差。
    """
    with _PROG_LOCK:
        snap = dict(_PROG)
        snap["pump"] = dict(_PROG_PUMP)
        return snap


def _write_done_sentinel(worker, ok, msg):
    """写导出完成哨兵：<output>.done（成功）或 <output>.failed（失败）。

    为什么需要（剧本创作会话提了三次）：
        它判断「导出完成没有」只能靠文件大小、CPU、ffprobe，
        而这几个信号在收尾期（写 moov / ffmpeg 混音）同时失效。
        实测因此误判过三次，其中一次白排查了半小时。

    设计要点：
      · **不碰 bridge** —— 调用方读文件即可，不会抢占主线程
      · 写完先删同名反类文件（避免上一轮的 .done 残留误导）
      · 内容含帧数/大小/耗时/泵健康度，一次读全
      · 任何异常都吞掉：哨兵是辅助信号，绝不能因为它让导出失败
    """
    import json as _json
    out = str(getattr(worker, "path", "") or "")
    if not out:
        return
    done_p = out + ".done"
    fail_p = out + ".failed"
    # 先清掉反类，避免「上一轮 .done + 这一轮 .failed」同时存在
    for _p in (done_p, fail_p):
        with contextlib.suppress(OSError):
            os.remove(_p)

    snap = {}
    with contextlib.suppress(Exception):
        snap = dict(_PROG)
    pump = {}
    with contextlib.suppress(Exception):
        pump = dict(_PROG_PUMP)

    body = {
        "ok": bool(ok),
        "msg": str(msg or ""),
        "path": out,
        "frames_done": int(snap.get("frames_done") or 0),
        "frames_total": int(snap.get("frames_total") or 0),
        "elapsed_sec": float(snap.get("elapsed") or 0.0),
        "speed_fps": float(snap.get("speed_fps") or 0.0),
        "finished_at": time.time(),
        "finished_text": time.strftime("%Y-%m-%d %H:%M:%S"),
        "pump": pump,
    }
    with contextlib.suppress(OSError):
        body["bytes"] = os.path.getsize(out)

    target = done_p if ok else fail_p
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        _json.dump(body, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, target)


def frame_error_reset():
    """每次导出开始前清空（导出线程入口调用）。"""
    with _FRAME_ERR_LOCK:
        _FRAME_ERRS.clear()


def _frame_error_note(clip, exc, where=""):
    """记一条取帧失败（同 key 只累加次数，不重复存明细）。"""
    try:
        src = clip.get("source") or {}
        path = str(src.get("path") or "")
        kind = src.get("kind") or ""
        key = (str(clip.get("id") or ""), path, type(exc).__name__)
        with _FRAME_ERR_LOCK:
            hit = _FRAME_ERRS.get(key)
            if hit is not None:
                hit["n"] += 1
                return
            if len(_FRAME_ERRS) >= _FRAME_ERR_CAP:
                return
            _FRAME_ERRS[key] = {
                "n": 1,
                "clip": str(clip.get("id") or ""),
                "kind": kind,
                "path": path,
                "err": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
                "where": where,
            }
    except Exception:
        pass


def frame_errors():
    """当前累计的取帧失败列表（按次数降序）。"""
    with _FRAME_ERR_LOCK:
        rows = [dict(v) for v in _FRAME_ERRS.values()]
    rows.sort(key=lambda r: -int(r.get("n") or 0))
    return rows


def frame_error_summary(limit=3):
    """给 done 消息用的一句话摘要；无失败返回 ""。"""
    rows = frame_errors()
    if not rows:
        return ""
    total = sum(int(r.get("n") or 0) for r in rows)
    head = rows[0]
    more = "" if len(rows) <= limit else "（另有 %d 种）" % (len(rows) - limit)
    return ("%d 次取帧失败，画面可能缺内容%s；首个：clip=%s %s"
            % (total, more, head.get("clip") or "?",
               (head.get("err") or "")[:100]))


# ================= v3.8.3 占位卡检测 =================
#
# 剧本创作会话实测发现的问题：导出后人物是**灰色剪影**，
# 但一点错都不报 —— 因为占位卡不是异常，它是一张正常返回的图。
# 他们靠人工放大看缩略图才发现「只有 19 种颜色，真实立绘不可能这么少」。
#
# 这个判据很好用，落成代码：
#   立绘源返回的图，若唯一颜色数低于阈值 -> 记一条告警「疑似剪影占位卡」
#
# 为什么用颜色数而不是别的：
#   · 占位卡是两色灰（填充 212,215,220 + 描边 148,153,162）加抗锯齿渐变
#     实测 19~87 色；真实 L2D 立绘实测 3 万+ 色，差两个数量级，阈值极易分。
#   · 比"检测是否等于占位卡数组"更稳：占位卡按模型尺寸生成，尺寸不同的
#     两张卡内容也不同，没法直接比对。
#   · 计算成本：np.unique 在 RGBA 上较慢，这里抽样 + 只数 RGB 三元组，
#     单帧 < 1ms，且只在切 clip 时查一次（不是逐帧）。
_PLACEHOLDER_WARN = {}
_PH_LOCK = threading.Lock()
PH_COLOR_THRESHOLD = 50          # 低于此值判为疑似占位卡
# alpha 覆盖率下限（v3.8.3，剧本创作会话提醒后加）。
# 为什么必须有：几乎空白但非全透明的帧，颜色数也极少（实测 1% 覆盖
# 的单色帧只有 1 种颜色），不加这个前提会把「人物刚进场/刚退场、
# 只剩一点点边缘」的帧误判成占位卡。
# 真实剪影卡的覆盖实测 28.7%，立绘类似，取 5% 既能挡住稀疏帧，
# 又不会漏掉真正的人形剪影。
PH_MIN_ALPHA_COVER = 0.05


def _looks_like_placeholder(img):
    """判断一张 RGBA 图是否疑似剪影占位卡（颜色数过少）。

    两道判据缺一不可：
      ① alpha 非零覆盖率 >= PH_MIN_ALPHA_COVER（5%）
         —— 挡住「几乎空白但非全透明」的稀疏帧（实测 1~2% 覆盖的
            单色帧只有 1 种颜色，会被误判）
      ② 唯一 RGB 颜色数 < PH_COLOR_THRESHOLD（50）
         —— 真实剪影卡实测 18~19 色，真实立绘 3 万+ 色

    v3.8.3 性能优化（实测：14.153ms -> 2.184ms，快 6.5 倍）：
      · 整图粗抽样（::3,::3）：颜色数统计不需要原分辨率。
        实测剪影卡抽样后仍 2 色、立绘仍 49847 色，判定不变。
      · 打包成 24 位单整数再 unique：np.unique(axis=0) 要排序二维行，
        很慢；打成一维整数后是一次普通排序，快一个数量级。
    为什么值得优化：它原先对单帧渲染（75ms）占 20%，虽然只在切 clip
    时调用，但场景切换多的工程会明显拖慢导出。
    """
    try:
        import numpy as _np
        if img is None or getattr(img, "size", 0) == 0:
            return False
        if getattr(img, "ndim", 0) != 3 or img.shape[2] < 4:
            return False
        # ① 整图粗抽样（1/9 工作量，颜色数统计不受影响）
        sub = img[::3, ::3]
        a = sub[..., 3]
        mask = a > 8
        n = int(mask.sum())
        if n < 8:                       # 抽样后阈值同比降低（原 64 / 9 ≈ 7）
            return False
        # ② 覆盖率门槛：稀疏帧不算（避免误报）
        total = int(a.size) or 1
        if n / float(total) < PH_MIN_ALPHA_COVER:
            return False
        rgb = sub[..., :3][mask].astype(_np.uint32)
        if len(rgb) > 20000:
            step = len(rgb) // 20000 + 1
            rgb = rgb[::step]
        # ③ 打包成 24 位单整数 -> 一维 unique（比 axis=0 快得多）
        packed = (rgb[:, 0] << 16) | (rgb[:, 1] << 8) | rgb[:, 2]
        return len(_np.unique(packed)) < PH_COLOR_THRESHOLD
    except Exception:
        return False


def placeholder_note(clip, src_path=""):
    """记录一条「疑似占位卡」告警（同 clip 只记一次）。"""
    try:
        cid = str((clip or {}).get("id") or "")
        with _PH_LOCK:
            if cid in _PLACEHOLDER_WARN:
                return
            if len(_PLACEHOLDER_WARN) >= 32:
                return
            key = os.path.basename(str(src_path or "")) or "?"
            _PLACEHOLDER_WARN[cid] = key
    except Exception:
        pass


# ---------------- v3.10.3：疑似占位卡的**逐 clip 缓存** ----------------
#
# ## 为什么需要
#
# `_looks_like_placeholder(img)` 本身 v3.8.3 优化过（14.15 → 2.18 ms，
# 靠 `::3` 抽样 + 24 位打包），但 `placeholder_note` 只对**告警**去重 ——
# 喂给它的那个**判断**每帧都在跑：
#
#     if _is_fig0 and _looks_like_placeholder(img):    # <- 每帧
#         placeholder_note(clip, ...)                  # <- 这里才去重
#
# 本轮实测：真实立绘 3.69 ms/次、剪影卡 2.22 ms/次。
# 双人同框 = 7.38 ms/帧，占 205.31 ms 的 3.60%。
#
# ## 缓存什么
#
# 缓存「这个 clip 的图**已经被确认不是占位卡**」。
# 一旦确认过，后续同 clip 的帧直接跳过扫描 —— 正常立绘永远走这条。
#
# 为什么可以这样（不自欺）：
#   · 占位卡是「素材缺失时的回落图」，同一 clip 的素材是固定的
#   · 真立绘的颜色数远高于阈值（实测 3 万+ vs 阈值 50），
#     不会因为动作/表情变化掉到 50 以下
#   · 万一素材在导出中途被换（极端情况），`placeholder_reset()`
#     会清空这个集合（每次导出开始时都调）
#
# 反向不做缓存（「已确认是占位卡」不缓存）：一旦真的是占位卡，
# 每帧都记一条告警反而有助于诊断，而且那种情况本来就慢得不值得优化。
_PH_OK_CLIPS = set()


def placeholder_is_known_ok(clip):
    """这个 clip 的图是否已确认「不是占位卡」（真立绘）。"""
    try:
        cid = str((clip or {}).get("id") or "")
        if not cid:
            return False
        with _PH_LOCK:
            return cid in _PH_OK_CLIPS
    except Exception:
        return False


def placeholder_mark_ok(clip):
    """标记「这个 clip 的图已确认不是占位卡」，后续帧跳过全图扫描。"""
    try:
        cid = str((clip or {}).get("id") or "")
        if not cid:
            return
        with _PH_LOCK:
            if len(_PH_OK_CLIPS) < 512:
                _PH_OK_CLIPS.add(cid)
    except Exception:
        pass


def placeholder_warnings():
    """当前累计的疑似占位卡 clip 列表 [(clip_id, 素材名)]。"""
    with _PH_LOCK:
        return sorted(_PLACEHOLDER_WARN.items())


def placeholder_reset():
    with _PH_LOCK:
        _PLACEHOLDER_WARN.clear()
        # v3.10.3：连「已确认非占位卡」的缓存一起清 —— 每次导出开始时调，
        # 保证不会把上一次导出的判断带到这一次（素材可能被换）。
        _PH_OK_CLIPS.clear()


def placeholder_summary(limit=3):
    """给 done 消息用的摘要；没有疑似占位卡返回 ""。"""
    rows = placeholder_warnings()
    if not rows:
        return ""
    names = "、".join(r[1] for r in rows[:limit])
    more = "" if len(rows) <= limit else " 等 %d 个" % len(rows)
    return ("%d 个立绘疑似剪影占位卡（%s%s）—— 多见于渲染泵未启动或素材缺失"
            % (len(rows), names, more))


def _parse_effect_cmd(cmd):
    """`setTransform:{json} -target=xx -duration=N` → (target, params)；非法 None。"""
    key = str(cmd or "")
    hit = _FX_PARSE_CACHE.get(key)
    if hit is not None: return hit if hit != "bad" else None
    try:
        head, rest = key.split(":", 1)
        if head.strip() != "setTransform":
            _FX_PARSE_CACHE[key] = "bad"
            return None
        rest = rest.strip()
        end = rest.find(" -")
        js = rest[:end] if end >= 0 else rest.rstrip(";").strip()
        params = json.loads(js)
        target = "bg-main"
        m = re.search(r"-target=(\S+)", rest)
        if m: target = m.group(1).rstrip(";").strip()
        if not isinstance(params, dict): raise ValueError
        out = (target, dict(params))
    except Exception:
        _FX_PARSE_CACHE[key] = "bad"
        return None
    if len(_FX_PARSE_CACHE) > 512: _FX_PARSE_CACHE.clear()
    _FX_PARSE_CACHE[key] = out
    return out


def _active_fx(proj, t, aid):
    """t 时刻生效的滤镜状态 {target: params}（t 之前最后一条同 target 覆盖）。"""
    out = {}
    try:
        eff = proj.get("effects") or []
    except Exception:
        return out
    eps = 1e-6
    for ef in eff:
        if not isinstance(ef, dict): continue
        try:
            et = float(ef.get("t"))
        except Exception:
            continue
        if et > t + eps: continue
        parsed = _parse_effect_cmd(ef.get("cmd"))
        if parsed: out[parsed[0]] = parsed[1]
    return out


# ================= 立绘运镜（setTempAnimation）进视频导出 =================
#
# 背景：`camera_path.py` 早就能把多段路径拼成 `setTempAnimation:[关键帧]`
# 指令，`_apply_camera_path()` 也会把它写进 proj["effects"]。但导出链的
# `_parse_effect_cmd()` **只认 setTransform**，其余一律返回 None —— 于是
# 「预览里能动、导出的 mp4 里不动」（实测 t=0 与 t=1 平均像素差 0.000）。
# 206 个演出特效里 149 个是 animation 类，全都没被导出消费。
#
# 本轮先做**立绘层**（用户明确：不做背景，先做立绘）。
#
# 语义对照（照 webgal_preview._apply_camera / camera_path 的既有口径）：
#   · kf[0] 是起始态，duration 不计入总时长；之后 times[i] 逐段累加
#   · 结束后**保持末帧**，不回弹
#   · position 是**逻辑舞台像素**（1280×720 基准），随目标帧尺寸等比缩放
#   · rotation 是角度（度），scale 是倍率，alpha 0..1，blur 是半径
#   · 同一 target 的新指令**覆盖旧状态**（与引擎一致）
#
# 这些值最终**叠加进 layout dict**（x/y/scale/rot），再由现有的
# `_paste_rgba` 应用 —— 也就是复用已有的变换数学，不另开一条合成路径。

_CAM_PARSE_CACHE = {}

# 立绘层在引擎里的 target 前缀（fig-center / fig-left / fig-right）
_CAM_FIG_TARGETS = ("fig-center", "fig-left", "fig-right")
# ★ 2026-12-17：背景/整个舞台的 target。
# 引擎里 bg-main 表示「背景层（含整个舞台构图）」。
# 原来 `_camera_effects` 只收 fig-*，bg-main 在数据层就被丢掉，
# 导致背景运镜这个能力根本不存在（不是"渲染没做"，是"数据没进来"）。
_CAM_BG_TARGETS = ("bg-main",)
# 逻辑舞台尺寸（position 的量纲基准）
_CAM_STAGE_W, _CAM_STAGE_H = 1280.0, 720.0


def _parse_camera_cmd(cmd):
    """`setTempAnimation:[kf...] -target=xx [-duration=N]` -> (target, kfs)。

    非法返回 None。结果缓存（同一指令字符串逐帧调用只解析一次）。
    """
    key = str(cmd or "")
    hit = _CAM_PARSE_CACHE.get(key)
    if hit is not None:
        return hit if hit != "bad" else None
    try:
        head, rest = key.split(":", 1)
        if head.strip() != "setTempAnimation":
            _CAM_PARSE_CACHE[key] = "bad"
            return None
        rest = rest.strip()
        # 参数段是 JSON 数组，后面可能跟 " -target=..." 之类的修饰
        end = rest.find(" -")
        js = rest[:end] if end >= 0 else rest.rstrip(";").strip()
        kfs = json.loads(js)
        if not isinstance(kfs, list) or not kfs:
            raise ValueError
        target = "bg-main"
        m = re.search(r"-target=(\S+)", rest)
        if m: target = m.group(1).rstrip(";").strip()
        out = (target, kfs)
    except Exception:
        _CAM_PARSE_CACHE[key] = "bad"
        return None
    if len(_CAM_PARSE_CACHE) > 256: _CAM_PARSE_CACHE.clear()
    _CAM_PARSE_CACHE[key] = out
    return out


def _camera_effects(proj, aid):
    """该幕所有运镜指令 [(t, target, kfs)]，按 t 升序。

    ## ★ 2026-12-17：现在**也收背景层**（bg-main）

    原来这里写着「只收立绘层：背景层（bg-main）本轮不做」，于是
    `camera.apply {"target":"bg-main"}` 虽然写进了 `proj["effects"]`，
    在这一步就被 `if target not in _CAM_FIG_TARGETS: continue` 丢掉 ——
    导出的 `camera_at(slot="bg-main")` 永远返回 None，
    连背景运镜这条能力**在数据层就不存在**。

    用户报「实时预览的背景没有在运镜下放大」就是这个。影响面比
    看起来大：`camera.move` 的 target 默认 `both`，组合模板
    「推向人物」要让背景后退（1.10 -> 0.96），「摇臂上升」「斜向推近」
    都含 stage 部分 —— 背景不动的话这些镜头全废。

    ## v3.8.12 的历史（target 必须带出来）

    原来只 `if target not in _CAM_FIG_TARGETS: continue` 判一下就把
    target 丢了，下游 `camera_at()` 拿不到「这条运镜是给哪个槽位的」，
    于是合成时只能 `if is_fig and _cam:` —— 所有立绘轨共用同一个运镜。

    实测后果（projects\\3话）：t=253.8 同时有 `-target=fig-left` 和
    `-target=fig-right`，两条本该分别作用在左/右立绘上，实际两个都吃到
    「两条叠加」的合成状态 —— 既错位又放大。
    """
    out = []
    try:
        eff = proj.get("effects") or []
    except Exception:
        return out
    for ef in eff:
        if not isinstance(ef, dict): continue
        parsed = _parse_camera_cmd(ef.get("cmd"))
        if not parsed: continue
        target, kfs = parsed
        # ★ 接受立绘槽位 **和** 背景槽位（bg-main）
        if target not in _CAM_FIG_TARGETS and target not in _CAM_BG_TARGETS:
            continue
        try:
            et = float(ef.get("t"))
        except Exception:
            continue
        out.append((et, target, kfs))
    out.sort(key=lambda x: x[0])
    return out


def _fig_slot_of_track(tr, lay=None):
    """判断某条立绘轨属于哪个槽位 fig-left / fig-center / fig-right。

    怎么定槽位（按优先级，够用且可预期）：
      ① 轨道名里的提示：名字含“左/右/中”或 left/right/center
      ② **按 layout.x 水平位置**（最贴近事实：引擎的 fig-left/right
         本来就是按屏幕位置分的）：x<0.4 左、x>0.6 右、其余中间
      ③ 都没有 -> fig-center

    为什么以 x 为主而不是靠轨道名：用户建轨时名字随意（本项目就是
    「FIG-爱音」「FIG-灯」，名字里没有方向信息），而 x 是真实位置。
    但如果名字里明确写了方向，以名字为准（用户意图更直接）。

    返回 "fig-left" / "fig-center" / "fig-right"。
    """
    name = str((tr or {}).get("name") or "").lower()
    # ① 名字提示（中英文都认）
    if any(k in name for k in ("左", "left", "-l", "_l")):
        return "fig-left"
    if any(k in name for k in ("右", "right", "-r", "_r")):
        return "fig-right"
    if any(k in name for k in ("中", "center", "centre", "mid")):
        return "fig-center"
    # ② 按实际水平位置
    try:
        x = float((lay or {}).get("x"))
    except (TypeError, ValueError):
        x = 0.5
    if x < 0.40:
        return "fig-left"
    if x > 0.60:
        return "fig-right"
    return "fig-center"


# ================= 图层前置（setLayer）+ 槽位附加虚化（setBlur）=================
#
# 2026-12-25 新增（第十话高潮特写）：两条与 setFocus / setTempAnimation 同族的
# 演出指令，写进 proj["effects"]，预览 / 导出共用 compose_frame 同一条语义。
#
#   setLayer:{"z":1} -target=fig-left
#       图层前后：数值大的后画（盖在上面）。只对 FIG-* 轨生效，缺省 z=0
#       （= 原来的列表序：后建的轨在上）。同 target 后一条覆盖前一条。
#       用于「特写时把被特写的人提到最前」——不改轨道顺序、不拆 clip。
#
#   setBlur:{"blur":9.0} -target=fig-right
#       给某个立绘槽位叠加额外的离焦虚化（像素半径，0=关闭）。与 setFocus
#       的镜头景深**叠加**（合成半径 = hypot(景深模糊, 附加虚化)），只作用于
#       该槽位、不动 camera scale/position（不引入 depth 的视差副作用）。
#       用于「聚焦到特写对象、让同框的另一人退成虚化背景」。
#
# 两条都没有配置时零开销：_layer_z_at / _fig_blur_at 都先粗筛 "setLayer" /
# "setBlur" 子串，没有就返回 {}，绘制顺序与模糊量逐像素等于原行为。
_LAYER_PARSE_CACHE = {}
_BLUR_PARSE_CACHE = {}


def _parse_simple_target_cmd(cmd, head, num_keys, cache):
    """`head:{json} -target=xx` → (target, {num_keys: float}) 或 None。"""
    key = str(cmd or "")
    hit = cache.get(key)
    if hit is not None:
        return hit if hit != "bad" else None
    try:
        h, rest = key.split(":", 1)
        if h.strip() != head:
            cache[key] = "bad"
            return None
        i = rest.find(" -")
        js = rest[:i] if i >= 0 else rest.rstrip(";").strip()
        d = json.loads(js)
        if not isinstance(d, dict):
            raise ValueError
        target = ""
        m = re.search(r"-target=(\S+)", rest)
        if m:
            target = m.group(1).rstrip(";").strip()
        vals = {}
        for nk in num_keys:
            if nk in d and d[nk] is not None:
                try:
                    vals[nk] = float(d[nk])
                except (TypeError, ValueError):
                    pass
        out = (target, vals)
    except Exception:
        cache[key] = "bad"
        return None
    if len(cache) > 256:
        cache.clear()
    cache[key] = out
    return out


def _layer_z_at(proj, t, aid=None):
    """t 时刻生效的图层前后值 {槽位: z}（同 target 后一条覆盖前一条）。"""
    try:
        eff = proj.get("effects") or []
    except Exception:
        return {}
    if not any(isinstance(e, dict) and "setLayer" in str(e.get("cmd") or "")
               for e in eff):
        return {}
    out = {}
    for ef in eff:
        if not isinstance(ef, dict):
            continue
        c = ef.get("cmd")
        if not isinstance(c, str) or "setLayer" not in c:
            continue
        pr = _parse_simple_target_cmd(c, "setLayer",
                                      ("z", "order", "front", "auto"),
                                      _LAYER_PARSE_CACHE)
        if not pr or not pr[0]:
            continue
        try:
            et = float(ef.get("t"))
        except (TypeError, ValueError):
            continue
        if et > t + 1e-6:
            continue
        v = pr[1]
        # ★ 2026-12-25：setLayer:{"auto":1} -target=stage —— 自动图层：
        # 按「相机位置/运镜推近程度」自动决定谁在前（见 _tracks_draw_order）
        if "auto" in v and not ("z" in v or "order" in v or "front" in v):
            if v["auto"] >= 0.5:
                out["__auto__"] = 1.0
            else:
                out.pop("__auto__", None)
            continue
        if "z" in v:
            z = v["z"]
        elif "order" in v:
            z = v["order"]
        else:
            z = v.get("front", 1.0)
        out[pr[0]] = z
    return out


def _fig_blur_at(proj, t, aid=None):
    """t 时刻生效的槽位附加虚化 {槽位: px}；没有 setBlur 指令返回 {}。"""

    try:
        eff = proj.get("effects") or []
    except Exception:
        return {}
    if not any(isinstance(e, dict) and "setBlur" in str(e.get("cmd") or "")
               for e in eff):
        return {}
    out = {}
    for ef in eff:
        if not isinstance(ef, dict):
            continue
        c = ef.get("cmd")
        if not isinstance(c, str) or "setBlur" not in c:
            continue
        pr = _parse_simple_target_cmd(c, "setBlur", ("blur",), _BLUR_PARSE_CACHE)
        if not pr or not pr[0]:
            continue
        try:
            et = float(ef.get("t"))
        except (TypeError, ValueError):
            continue
        if et > t + 1e-6:
            continue
        out[pr[0]] = max(0.0, min(64.0, float(pr[1].get("blur", 0.0) or 0.0)))
    return out


def _tracks_draw_order(proj, t, aid, tracks, force_auto=False):
    """按 setLayer 排好的绘制顺序（底→顶）。无 setLayer / 全为 0 时原样返回。

    v2（2026-12-25）：支持 `setLayer:{"auto":1} -target=stage` 自动图层 ——
    没被显式 z 指定的 FIG 槽位，z 取「该槽位此刻的画面视在大小」
    （layout.scale × 当前运镜 scale，越大=离镜头越近=后画/压在上面）。
    这样推进/推近某个人的镜头不用逐条手写 setLayer，谁被推到镜头前谁就在前。
    注意：auto 只对「有活跃 fig 运镜」的帧起作用（没运镜时 z 取 layout 大小，
    可能与原来列表序不同），不需要它的工程别写 auto 指令 = 逐像素不变。
    """
    zmap = _layer_z_at(proj, t, aid)
    auto = ("__auto__" in zmap) or bool(force_auto)
    if (not zmap and not auto) or not tracks:
        return tracks
    zmap = {k: v for k, v in zmap.items() if k != "__auto__"}
    if auto:
        # 只有「至少一条 FIG 轨此刻有运镜」才启用自动（否则完全走原顺序）
        try:
            auto = bool(camera_at(proj, t, aid))
        except Exception:
            auto = False
    if not auto and not zmap:
        return tracks
    zs = [0.0] * len(tracks)
    any_nz = False
    acc = {}
    for i, tr in enumerate(tracks):
        if not isinstance(tr, dict) or tr.get("kind") != "video":
            continue
        if not str(tr.get("name") or "").startswith("FIG"):
            continue
        clip = _track_clip_at(tr, t)
        if clip is None:
            continue
        slot = _fig_slot_of_track(tr, clip.get("layout"))
        if slot in zmap:
            z = float(zmap[slot] or 0.0)
        elif auto:
            try:
                _lay, _, _ = V.layout_with_follow(tr, clip, t)
                _sc = float((_lay.get("scale") or {}).get("x") or 1.0)
            except Exception:
                _sc = 1.0
            try:
                _cam = camera_at(proj, t, aid, slot=slot) or {}
                _cs = float((_cam.get("scale") or {}).get("x") or 1.0)
            except Exception:
                _cs = 1.0
            z = round(_sc * _cs, 4)
        else:
            z = 0.0
        zs[i] = z
        if abs(z) > 1e-9:
            any_nz = True
    if not any_nz:
        return tracks
    order = sorted(range(len(tracks)), key=lambda i: (zs[i], i))
    return [tracks[i] for i in order]


_AUTO_SCAN_CACHE = {}


def _auto_cam_mode(proj, t, aid=None):
    """t 时刻是否处于「相机自动图层/自动景深」模式（粘滞开关）。

    开关由带 `"auto":1` 的 `setLayer` 或 `setFocus` 指令给出，
    `"auto":0` 关闭；没提 auto 的普通 setFocus 不改变状态。
    工程里一条带 auto 的都没有 -> 直接 False（零开销，老工程逐像素不变）。
    """
    try:
        eff = proj.get("effects") or []
    except Exception:
        return False
    sig = None
    try:
        sig = (id(proj), len(eff), round(float(t), 3),
               id(eff[0]) if eff else 0)
    except Exception:
        sig = None
    key = None
    try:
        key = (id(proj), len(eff), round(float(t), 3),
               tuple(e.get("t") for e in eff[:2] if isinstance(e, dict)))
    except Exception:
        key = None
    if key is not None:
        hit = _AUTO_SCAN_CACHE.get(key)
        if hit is not None and hit[0] is proj:
            return hit[1]
    if not any(isinstance(e, dict) and '"auto"' in str(e.get("cmd") or "")
               for e in eff):
        on = False
    else:
        on = False
        for e in eff:
            if not isinstance(e, dict):
                continue
            c = e.get("cmd")
            if not isinstance(c, str) or '"auto"' not in c:
                continue
            try:
                et = float(e.get("t"))
            except (TypeError, ValueError):
                continue
            if et > t + 1e-6:
                continue
            try:
                rest = c.split(":", 1)[1]
                i = rest.find(" -")
                js = rest[:i] if i >= 0 else rest.rstrip(";").strip()
                d = json.loads(js)
                if isinstance(d, dict) and "auto" in d:
                    on = float(d.get("auto") or 0.0) >= 0.5
            except Exception:
                pass
    if key is not None:
        if len(_AUTO_SCAN_CACHE) > 16:
            _AUTO_SCAN_CACHE.clear()
        _AUTO_SCAN_CACHE[key] = (proj, on)
    return on


def _apparent_scales(proj, t, aid, tracks):
    """各 FIG 槽位的「画面视在大小」= layout.scale.x × 该槽位当前运镜 scale.x。

    2D 伪 3D 里谁被推得越大 = 离镜头越近：_tracks_draw_order 用它自动排
    前后，自动景深用它算相对深度差（1 - s/Smax）。
    """
    out = {}
    for tr in (tracks or []):
        try:
            if not isinstance(tr, dict) or tr.get("kind") != "video":
                continue
            if not str(tr.get("name") or "").startswith("FIG"):
                continue
            clip = _track_clip_at(tr, t)
            if clip is None:
                continue
            slot = _fig_slot_of_track(tr, clip.get("layout"))
            sc = 1.0
            try:
                _lay, _, _ = V.layout_with_follow(tr, clip, t)
                sc = float((_lay.get("scale") or {}).get("x") or 1.0)
            except Exception:
                sc = 1.0
            cs = 1.0
            try:
                _cam = camera_at(proj, t, aid, slot=slot) or {}
                cs = float((_cam.get("scale") or {}).get("x") or 1.0)
            except Exception:
                cs = 1.0
            out[slot] = max(1e-3, abs(sc * cs))
        except Exception:
            continue
    return out


def _auto_depth_blur(focus_state, depth, slot, app):
    """相机自动景深：以「画面里最近（视在最大）的人」为焦点平面，
    其余人按相对深度差 (1 - s/Smax) 得到离焦模糊 = aperture × gap × 12px。
    """
    try:
        smax = max(app.values())
        s = float(app.get(slot, smax))
        gap = 1.0 - s / max(smax, 1e-6)
        gap = max(0.0, min(0.9, gap))
        return float(focus_state.get("aperture", 0.0)) * gap * 12.0
    except Exception:
        return 0.0


def _bg_cam_of(proj, t, aid):
    """t 时刻作用于**背景**（bg-main）的运镜；没有则 None。

    ## 为什么单独一个函数

    `camera_at(proj, t, aid, slot="bg-main")` 本身就能取 —— 只是调用方
    从没传过 `slot="bg-main"`（两条合成路径都只处理 `fig-*`）。

    ## 为什么不能复用 `_cam_any`

    `_cam_any = camera_at(proj, t, aid)` 不带 slot，语义是「取最后一条
    **fig-星号** 运镜」（见 `camera_at` docstring）。所以「只有 bg-main
    没有 fig-*」时它是 `None` —— 用它做短路会漏掉纯背景运镜。

    ## 与立绘运镜的区别

    立绘按槽位取（fig-center / fig-left / fig-right），一条运镜只作用
    一个槽位；背景只有一个槽位（bg-main），直接取它。
    `camera.move {"target":"both"}` 会同时写 bg-main 和 fig-*，
    这里照常按 bg-main 取即可。
    """
    try:
        return camera_at(proj, t, aid, slot="bg-main")
    except Exception:
        return None


def camera_at(proj, t, aid=None, slot=None):
    """t 时刻**某个立绘槽位**生效的运镜状态；没有则 None。

    返回 {"scale": {"x","y"}, "position": {"x","y"}, "rotation", "alpha",
          "blur"}，其中 position 仍是**逻辑舞台像素**（未换算到画布）。
    语义：取 t 之前**最后一条属于该槽位**的立绘运镜（引擎「新指令覆盖
    旧状态」），在它自己的关键帧时间轴上采样。

    v3.8.12：加了 slot 参数。slot=None 时保持旧行为（取最后一条 fig-*
    运镜，不区分槽位），供不关心槽位的调用方使用；传了 slot 就只认
    target 与该槽位一致的那些 —— 这是修「fig-center 作用到所有立绘」的
    关键。
    """
    lst = _camera_list_for(proj, aid)
    if not lst:
        return None
    picked = None
    for et, target, kfs in lst:
        if et > t + 1e-6:
            break
        # 指定槽位时只认该槽位的运镜（target 精确匹配）
        if slot is not None and target != slot:
            continue
        picked = (et, kfs)
    if picked is None:
        return None
    et, kfs = picked
    try:
        import camera_path as CP
        s = CP.sample_at(kfs, max(0.0, (t - et) * 1000.0))
    except Exception:
        return None
    if not isinstance(s, dict):
        return None
    # CP.sample_at 附带 _p/_seg 两个诊断键，剔除掉免得污染下游
    return {k: v for k, v in s.items() if not str(k).startswith("_")}


def _camera_cache_key(proj, aid):
    """运镜列表指纹：同一工程逐帧复用，避免每帧重扫 effects。

    ## ★ 2026-12-17 修：原来只用 `len(eff)` 做键，会命中过期缓存

    原实现：

        return (id(proj), id(aid), len(eff))

    `len(eff)` 只反映**条目数**。于是：

        camera.move(target="both") -> 追加 2 条 effects
        但缓存里可能还存着「只有 1 条」时的解析结果
        -> bg-main 那条永远解析不到

    实测：`effects` 里明明有 `-target=bg-main`，
    `_camera_list_for` 只返回 `fig-center` 一条，`camera_at(slot="bg-main")`
    永远 None。

    修法：把每条 effect 的 `(t, cmd)` 一起算进键。运镜条目通常个位数，
    拼起来很便宜；而它比 len 精确得多 —— 条目数相同但内容不同也算 miss。
    """
    try:
        eff = proj.get("effects") or []
        sig = tuple((round(float(ef.get("t") or 0.0), 4),
                     str(ef.get("cmd") or "")[:200])
                    for ef in eff if isinstance(ef, dict))
        return (id(proj), id(aid), sig)
    except Exception:
        return None


_CAM_LIST_CACHE = {}


def _camera_list_for(proj, aid):
    """_camera_effects 的逐帧缓存版。

    键用 (id(proj), aid, len(effects))：导出期间工程只读，这足以命中；
    长度变了（新增/删除特效）自然 miss 重算。
    """
    k = _camera_cache_key(proj, aid)
    if k is None:
        return _camera_effects(proj, aid)
    hit = _CAM_LIST_CACHE.get(k)
    if hit is not None and hit[0] is proj:
        return hit[1]
    v = _camera_effects(proj, aid)
    if len(_CAM_LIST_CACHE) > 8:
        _CAM_LIST_CACHE.clear()
    _CAM_LIST_CACHE[k] = (proj, v)
    return v


def _focus_state_at(proj, t, aid=None):
    """t 时刻的聚焦状态 {"focus", "aperture"}；没有聚焦指令返回 None。

    ## 为什么聚焦是独立指令，不塞进运镜

        运镜   setTempAnimation:[...] -target=bg-main
        聚焦   setFocus:{"focus":..,"aperture":..} -target=stage

    运镜有 5 个通道，其中 `blur` 在 `_camera_lift` 里明确写着「不在此处理」
    （模糊不在 layout 语义里）。把聚焦混进运镜，「运镜的 blur 到底生效
    没有」就永远说不清。分开之后两边语义各自明确。

    ## 语义

    取 t 之前**最后一条**聚焦指令（新指令覆盖旧状态）。
    带 `duration` 时按 `ease` 从上一状态过渡 —— 这就是**跟焦**
    （焦点从 A 移到 B）。

    ## 零开销

    工程里没有 setFocus 指令时直接返回 None，调用方完全不查询。
    """
    try:
        import focus as F
    except Exception:
        return None
    try:
        eff = proj.get("effects") or []
    except Exception:
        return None
    picked = None
    prev = None
    for ef in eff:
        if not isinstance(ef, dict):
            continue
        pr = F.parse_cmd(ef.get("cmd"))
        if not pr:
            continue
        try:
            et = float(ef.get("t") or 0.0)
        except (TypeError, ValueError):
            continue
        if et > t + 1e-6:
            if picked is not None:
                break
            continue
        if picked is not None:
            prev = picked[1]
        picked = (et, pr)
    if picked is None:
        return None
    et, pr = picked
    dur = int(pr.get("duration") or 0)
    if dur > 0 and prev is not None:
        ms = max(0.0, (t - et) * 1000.0)
        st = F.sample_at([
            {"t": 0, "focus": prev["focus"], "aperture": prev["aperture"]},
            {"t": dur, "focus": pr["focus"], "aperture": pr["aperture"],
             "ease": pr.get("ease")},
        ], ms)
        if st:
            return st
    return {"focus": pr["focus"], "aperture": pr["aperture"]}


def _camera_lift(cam, lay, W, H, depth=None):
    """把运镜状态**叠加**进 layout dict（返回新 dict，不改原对象）。

    · scale  ：与 layout.scale 相乘（运镜是相对当前构图的推进/拉远）
    · position：逻辑舞台像素 -> 画布像素（按 W/1280, H/720 等比），
                再加到 x/y 上（x/y 是 0~1 归一化，先换成像素位移）
    · rotation：与 layout.rot 相加（运镜在现有倾斜上再转）
    · alpha  ：写进 layout["opacity"]（_paste_rgba 的 alpha 通道会乘它）
    · blur   ：不在此处理（模糊不在 layout 语义里；保持原样不动）

    ## ★ 2026-12-17：`depth` 参数 = 3D 视差

    用户要求「给不同轨道添加 3d 效果属性（以远近程度确定在镜头下
    缩放的大小和移动的距离）」。

    `depth=None`（轨道没设深度）时系数恒为 1.0，**逐像素等于原行为**
    —— 老工程、老导出结果一个字节都不变。这是硬要求：本项目里
    「改了但老工程输出变了」比「功能没做完」严重得多。

    `depth` 给 0~1 时按 `focus.parallax_factor()` 缩放：

        depth=0.0（最远） 位移 ×0.35  缩放增量 ×0.55
        depth=1.0（最近） 位移 ×1.25  缩放增量 ×1.15

    推轨时背景慢、前景快 —— 纵深感就来自这个差。
    """
    if not cam:
        return lay
    # ★ 视差系数（depth=None -> 1.0，等价于不启用）
    _pf_pos, _pf_scale = 1.0, 1.0
    if depth is not None:
        try:
            import focus as _FOC
            _pf_pos = _FOC.parallax_factor(depth, "position")
            _pf_scale = _FOC.parallax_factor(depth, "scale")
        except Exception:
            _pf_pos, _pf_scale = 1.0, 1.0
    else:
        # ★ 2026-12-23：没设深度时按**中性深度**参与视差。
        #
        # 原来 depth=None -> 系数 1.0（全量位移）。于是没设深度的立绘
        # 比设了深度的近景还动得多 —— 「近的多、远的少」的关系反了。
        # 现在用 focus.NEUTRAL_DEPTH（0.55，中景）当默认，保证关系成立。
        #
        # 注意：这只影响**运镜带来的增量**，不改 layout 里存的 x/y/scale，
        # 所以没设深度的老工程在没有运镜时逐像素不变。
        try:
            import focus as _FOC
            _nd = _FOC.NEUTRAL_DEPTH
            _pf_pos = _FOC.parallax_factor(_nd, "position")
            _pf_scale = _FOC.parallax_factor(_nd, "scale")
        except Exception:
            pass
    out = dict(lay)
    sc = cam.get("scale") or {}
    sx = _fx_num(sc.get("x"), 1.0)
    sy = _fx_num(sc.get("y"), 1.0)
    if sx != 1.0 or sy != 1.0:
        # layout 只有一个标量 scale：取两轴几何平均，避免 x/y 不等时
        # 出现「只能选一个」的失真（引擎能分开，导出这条路径是标量）。
        base = _fx_num(lay.get("scale"), 1.0)
        if abs(sx - sy) < 1e-6:
            _s = sx
        else:
            _s = math.sqrt(max(1e-6, abs(sx * sy)))
        # ★ 视差：缩放**增量**按深度缩放（近处推得多、远处推得少）
        if _pf_scale != 1.0:
            _s = 1.0 + (_s - 1.0) * _pf_scale
        out["scale"] = base * _s
    po = cam.get("position") or {}
    px = _fx_num(po.get("x"), 0.0)
    py = _fx_num(po.get("y"), 0.0)
    if px or py:
        # 逻辑像素 -> 画布像素（W/H 随导出分辨率变，必须等比换算）
        # ★ 视差：位移按深度缩放
        dx = px * (W / _CAM_STAGE_W) * _pf_pos
        dy = py * (H / _CAM_STAGE_H) * _pf_pos
        out["x"] = _fx_num(lay.get("x"), 0.5) + (dx / float(W) if W else 0.0)
        out["y"] = _fx_num(lay.get("y"), 0.5) + (dy / float(H) if H else 0.0)
    rot = _fx_num(cam.get("rotation"), 0.0)
    if rot:
        out["rot"] = _fx_num(lay.get("rot"), 0.0) + rot
    al = cam.get("alpha")
    if al is not None:
        al = max(0.0, min(1.0, _fx_num(al, 1.0)))
        if al != 1.0:
            out["opacity"] = _fx_num(lay.get("opacity"), 1.0) * al
    return out


def _fx_num(v, d=0.0):
    if isinstance(v, bool): return d
    try:
        return float(v)
    except Exception:
        return d


def _fx_glitch(rgb, ctx):
    """glitchFilm：随机行块水平错位（按帧种子确定性）。"""
    # ★ v3.11.21：ctx 可能没有 seed（某些调用方只给 t）。
    # 缺了就退化成「每次不同」而不是抛 KeyError ——
    # 随机效果本来就不需要逐帧可复现，崩溃才是真问题。
    _sd = ctx.get("seed")
    rng = np.random.default_rng((int(_sd) if _sd is not None else 0) ^ 0x5EED)
    h = rgb.shape[0]
    for _ in range(6):
        y = int(rng.integers(0, max(1, h - 16)))
        hh = int(rng.integers(3, 16))
        dx = int(rng.integers(-24, 25))
        if dx: rgb[y:y + hh] = np.roll(rgb[y:y + hh], dx, axis=1)


def _fx_rgb_shift(rgb, ctx):
    """rgbFilm：R/B 通道水平分离（色差重影）。"""
    off = 2 + int(round(2 * math.sin(ctx["t"] * 9.0)))
    if off == 0: return
    rgb[..., 0] = np.roll(rgb[..., 0], off, axis=1)
    rgb[..., 2] = np.roll(rgb[..., 2], -off, axis=1)


def _fx_noise(rgb, ns, ctx):
    _sd = ctx.get("seed")
    rng = np.random.default_rng((int(_sd) if _sd is not None else 0) ^ 0xC0FFEE)
    rgb[:] += rng.normal(0.0, 30.0 * ns, rgb.shape).astype(np.float32)


def _fx_oldfilm(rgb, ctx):
    """oldFilm：亮度轻微闪烁（老电影颤动）。噪点由 noise 参数单独控制。"""
    rgb[:] *= 0.93 + 0.07 * math.sin(ctx["t"] * 12.0)


_VIGN_CACHE = {}


def _fx_vignette(rgb, va):
    key = (rgb.shape[0], rgb.shape[1], round(va, 3))
    fall = _VIGN_CACHE.get(key)
    if fall is None:
        h, w = rgb.shape[:2]
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        cx, cy = w / 2.0, h / 2.0
        r = np.sqrt(((xx - cx) / max(1.0, cx)) ** 2 +
                    ((yy - cy) / max(1.0, cy)) ** 2) / 1.4142
        fall = 1.0 - min(1.0, max(0.0, va)) * np.clip((r - 0.55) / 0.45, 0, 1)
        fall = fall.astype(np.float32)[..., None]
        if len(_VIGN_CACHE) > 16: _VIGN_CACHE.clear()
        _VIGN_CACHE[key] = fall
    rgb[:] *= fall


_GAMMA_LUTS = {}

# sepia 基础矩阵（pixi SepiaFilter 色调）。引擎只偏移一部分原色，
# 全强度混入会吃掉原有色相（对照实测），在 _fx_color 里折半混入。
_FX_SEPIA_M = np.array([[0.393, 0.769, 0.189],
                        [0.349, 0.686, 0.168],
                        [0.272, 0.534, 0.131]], np.float32)


def _gamma_lut(g):
    """gamma 256 级 LUT（缓存；255*(i/255)^g，替代全帧 np.power）。

    v3.5.8：同时缓存 uint8 型（cv2.LUT 用，SIMD 查表比 numpy 花式索引
    快 ~7ms/帧@1080p）。uint8 量化误差 ≤1 灰阶（实测 maxdiff 0.998），
    在 qa 等价性容差（fx_map_test 9 区段 tol 2）内。"""
    # v3.12：WebGAL PIXI 的 AdjustmentFilter 传的是 1.0/gamma（gamma=0.5
    # 时指数为 2.0，阴影大幅压暗），下限放宽到 0.05 并加 20.0 上限。
    g = max(0.05, min(20.0, g))
    ent = _GAMMA_LUTS.get(g)
    if ent is None:
        if len(_GAMMA_LUTS) > 32: _GAMMA_LUTS.clear()
        i = np.arange(256, dtype=np.float32)
        f = (255.0 * np.power(np.clip(i / 255.0, 0.0, 1.0), g)
             ).astype(np.float32)
        # 四舍五入而非截断，减小与 GPU 精确 pow 的量化差（PSNR > 50dB）
        u8 = np.clip(np.rint(f), 0.0, 255.0).astype(np.uint8)
        ent = (f, u8)
        _GAMMA_LUTS[g] = ent
    return ent


def _gamma_apply(rgb, lut_u8):
    """float 域 0..255（可越界）数组就地 gamma：clip→u8→cv2.LUT→写回。
    LUT 输出天然在 [0,255]，调用方无需再 clip。
    v3.5.8：clip+astype 合并为 cv2.multiply 饱和转换（10.7→5.3ms，
    舍入 vs 截断 ≤1 灰阶——本就在 256 级量化域内，qa 容差 2 通过）。"""
    import cv2
    # 四舍五入到 256 级再查表（cv2.multiply 是截断，gamma 指数 >1 时会放大
    # 输入截断误差；np.rint 使 CPU/GPU 差保持在 1 灰阶内）
    u8 = np.clip(np.rint(rgb), 0.0, 255.0).astype(np.uint8)
    rgb[:] = cv2.LUT(u8, lut_u8)


def _fx_color(rgb, p):
    """调色链，精确对齐 WebGAL PIXI `AdjustmentFilter` GLSL：

        vec3 rgb = pow(c.rgb, vec3(1. / gamma));
        rgb = mix(vec3(.5), mix(vec3(dot(vec3(.2125, .7154, .0721), rgb)), rgb, saturation), contrast);
        rgb.r *= red; rgb.g *= green; rgb.b *= blue;
        c.rgb = rgb * brightness;

    即顺序为 gamma(指数 1/gamma) -> sepia -> saturation(Rec.709) ->
    contrast -> colorRGB -> brightness，全部仿射合并成单个 3x3 矩阵 +
    偏移，一次 cv2.transform 完成，gamma 用 256 级 LUT 查表。

    v3.12：修复旧版 gamma 方向反了（原来是后置 pow(rgb, gamma)）以及
    算子顺序/亮度权重不对（原来 brightness 在前、saturation 用 BT.601）。
    brightness=0 时 RGB 精确归零且 alpha 不变（「背影」预设兼容）。
    """
    import cv2
    # ① gamma 必须在最前，且指数为 1.0 / gamma
    ga = _fx_num(p.get("gamma"), 1.0)
    if ga != 1.0:
        _gamma_apply(rgb, _gamma_lut(1.0 / max(0.05, ga))[1])
    sp = _fx_num(p.get("sepia"))
    br = _fx_num(p.get("brightness"), 1.0)
    ct = _fx_num(p.get("contrast"), 1.0)
    cr = _fx_num(p.get("colorRed"), 255.0) / 255.0
    cg = _fx_num(p.get("colorGreen"), 255.0) / 255.0
    cb = _fx_num(p.get("colorBlue"), 255.0) / 255.0
    sa = _fx_num(p.get("saturation"), 1.0)
    if sp <= 0 and br == 1.0 and ct == 1.0 \
            and (cr, cg, cb) == (1.0, 1.0, 1.0) and sa == 1.0:
        return
    M = np.eye(3, dtype=np.float32)
    c = np.zeros(3, np.float32)
    if sp > 0:                          # sepia：折半混入褐色调（引擎校准）
        k = min(1.0, sp) * 0.5
        M = M * (1.0 - k) + (_FX_SEPIA_M.T * 1.07) * k
        c += 8.0 * k
    if sa != 1.0:                       # saturation：Rec.709 权重（PIXI 原值）
        W = np.array([0.2125, 0.7154, 0.0721], np.float32)
        M = sa * M + (1.0 - sa) * np.outer(np.ones(3, np.float32), W @ M)
        c = sa * c + (1.0 - sa) * float(W @ c) * np.ones(3, np.float32)
    if ct != 1.0:                       # (x-127.5)*ct+127.5 = ct*x + (1-ct)*127.5
        M *= ct
        c = c * ct + (1.0 - ct) * 127.5
    M[0] *= cr                          # colorRGB：逐通道乘 → 行缩放
    M[1] *= cg
    M[2] *= cb
    c[0] *= cr                          # 偏移同受通道乘作用
    c[1] *= cg
    c[2] *= cb
    if br != 1.0:                       # brightness 最后整体乘（br=0 精确归零）
        M *= br
        c *= br
    rgb[:] = cv2.transform(rgb, M)
    if c.any(): rgb += c
    np.clip(rgb, 0, 255, out=rgb)


def _bloom_params(p):
    """解析 WebGAL `AdvancedBloomFilter` 参数；bloom<=0 返回 None。"""
    b = _fx_num(p.get("bloom"))
    if b <= 0:
        return None
    bb = max(0.0, _fx_num(p.get("bloomBlur"), 0.0))
    bt = max(0.0, _fx_num(p.get("bloomThreshold"), 0.0))
    bri = max(0.0, _fx_num(p.get("bloomBrightness"), 1.0))
    return b, bb, bt, bri


def _bloom_blur(src, bb):
    """Kawase 等效高斯模糊（CPU/GPU 共用同一套 sigma/降采样/核公式）。

    bb<3 用 ds=1 保住低模糊预设（bloomBlur=1,2）的锐度；
    3<=bb<8 用 ds=2；bb>=8 用 ds=4。
    """
    import cv2
    if bb <= 0:
        return src
    sigma = math.sqrt(1.56 * bb * bb + 2.0 * bb + 1.0)
    ds = 1 if bb < 3 else (2 if bb < 8 else 4)
    sig_s = sigma / float(ds)
    k = max(3, min(61, int(round(sig_s * 6.0)) | 1))
    h, w = src.shape[:2]
    if ds > 1:
        small = cv2.resize(src, (max(1, w // ds), max(1, h // ds)),
                           interpolation=cv2.INTER_AREA)
    else:
        small = src
    blurred = cv2.GaussianBlur(small, (k, k), sig_s)
    if ds > 1:
        return cv2.resize(blurred, (w, h), interpolation=cv2.INTER_LINEAR)
    return blurred


def _bloom_bright(src, bt, a_f32=None):
    """按 PIXI `AdvancedBloomFilter` 的 (max+min)*0.5 亮度定义提取亮区。"""
    if bt <= 1e-4:
        return src
    if bt >= 1.0:
        return np.zeros_like(src)
    mx = src.max(axis=-1)
    mn = src.min(axis=-1)
    lum = (mx + mn) * 0.5
    if a_f32 is None:
        thr = bt * 255.0
        den = max(1.0, 255.0 - thr)
    else:
        thr = bt * 255.0 * a_f32
        den = np.maximum(1.0, 255.0 * a_f32 - thr)
    w = np.clip((lum - thr) / den, 0.0, 1.0)
    return src * w[..., None]


def _fx_bloom(rgb, p):
    """背景层 bloom：亮区提取 → Kawase 等效高斯 → `rgb*bri + glow*b`。"""
    cfg = _bloom_params(p)
    if cfg is None:
        return
    b, bb, bt, bri = cfg
    bright = _bloom_bright(rgb, bt)
    glow = _bloom_blur(bright, bb)
    rgb[:] = np.clip(rgb * bri + glow * b, 0.0, 255.0)


def _fx_bloom_rgba(rgb, a_f32, p):
    """立绘层 bloom：预乘空间外发光（光晕可溢出轮廓外并抬高 alpha）。

    返回更新后的 alpha（0..1 float32），调用方需写回 frgba[..., 3]。
    """
    cfg = _bloom_params(p)
    if cfg is None:
        return a_f32
    b, bb, bt, bri = cfg
    premul = rgb * a_f32[..., None]
    bright = _bloom_bright(premul, bt, a_f32)
    glow_premul = _bloom_blur(bright, bb)
    gb = glow_premul * b
    out_premul = premul * bri + gb
    glow_a = np.clip(gb.max(axis=-1) / 255.0, 0.0, 1.0)
    out_a = np.clip(a_f32 + (1.0 - a_f32) * glow_a, 0.0, 1.0)
    rgb[:] = np.where(out_a[..., None] > 1e-4,
                      np.clip(out_premul / np.maximum(out_a[..., None], 1e-4),
                              0.0, 255.0), 0.0)
    return out_a


def _fx_dotfilm(rgb, p, ctx):
    """dotFilm：网点印刷 / 漫画网点。

    ★ v3.11.1 新增。这个键在白名单里躺了很久（`_FILTER_BOOL_KEYS` 含
    `dotFilm`），但**渲染侧一次都没实现过** —— 实测 `video_export.py`
    里 `dotFilm` 出现 0 次。用户传 `dotFilm: true` 的结果是「存进工程了、
    画面完全没变」，属于典型静默失效。

    实现（按「网点半调」的物理意义，不追求与引擎像素级一致）：
      · 亮度量化成网点大小：越亮点越小、越暗点越大
      · 网点间距取自 pixelSize（未给时用 4px，接近印刷网屏）
      · 网点色沿用原像素色调，只压亮度不改色相
    """
    h, w = rgb.shape[:2]
    spacing = max(2, int(_fx_num(p.get("pixelSize"), 4)))
    lum = rgb @ np.array([0.299, 0.587, 0.114], np.float32)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx = ((xx % spacing) - (spacing - 1) / 2.0) / max(1.0, spacing / 2.0)
    cy = ((yy % spacing) - (spacing - 1) / 2.0) / max(1.0, spacing / 2.0)
    dist = np.sqrt(cx * cx + cy * cy)          # 0=格中心 1=格边缘
    dark = np.clip(1.0 - lum / 255.0, 0.0, 1.0)
    radius = 0.15 + 0.85 * dark
    mask = (dist <= radius).astype(np.float32)[..., None]
    ink = rgb * 1.08
    paper = rgb * 0.35
    rgb[:] = ink * mask + paper * (1.0 - mask)
    np.clip(rgb, 0, 255, out=rgb)


def _fx_chain_pre_bevel(rgb, p, ctx):
    """bevel 之前的算子：pixelSize -> _fx_color（对齐 WebGAL 优先级）。"""
    import cv2
    px = _fx_num(p.get("pixelSize"))
    if px >= 2 and not p.get("dotFilm"):
        k = int(px)
        h, w = rgb.shape[:2]
        small = cv2.resize(rgb, (max(1, w // k), max(1, h // k)),
                           interpolation=cv2.INTER_LINEAR)
        rgb[:] = cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)
    _fx_color(rgb, p)


def _fx_chain_post_bloom(rgb, p, ctx):
    """bloom 之后的算子：noise/oldFilm/glitch/dot/rgb -> blur -> vignetting。"""
    import cv2
    ns = _fx_num(p.get("noise"))
    if ns > 0: _fx_noise(rgb, min(1.0, ns), ctx)
    if p.get("oldFilm"): _fx_oldfilm(rgb, ctx)
    if p.get("glitchFilm"): _fx_glitch(rgb, ctx)
    if p.get("dotFilm"): _fx_dotfilm(rgb, p, ctx)
    if p.get("rgbFilm"): _fx_rgb_shift(rgb, ctx)
    b = _fx_num(p.get("blur"))
    if b > 0:
        k = max(1, int(round(b))) * 2 + 1
        h, w = rgb.shape[:2]
        if k >= 9 and h >= 4 and w >= 4:
            kh = max(1, k // 2)
            if kh % 2 == 0: kh += 1
            small = cv2.resize(rgb, (w // 2, h // 2),
                               interpolation=cv2.INTER_AREA)
            rgb[:] = cv2.resize(cv2.GaussianBlur(small, (kh, kh), 0), (w, h),
                                interpolation=cv2.INTER_LINEAR)
        else: rgb[:] = cv2.GaussianBlur(rgb, (k, k), 0)
    if p.get("vignetting"):
        _va = p.get("vignette")
        if _va is None:
            _va = p.get("vignettingAlpha")
        _fx_vignette(rgb, _fx_num(_va, 0.5))


def _fx_chain(rgb, p, ctx, apply_bevel=None):
    """背景层滤镜链（rgb: float32 0..255，就地修改）。

    顺序对齐 WebGAL 优先级：
        pixelSize -> color -> bevel -> bloom -> noise/oldFilm/glitch/dot/rgb
        -> blur -> vignetting

    `apply_bevel`：None（默认，仅 3 通道 RGB 时执行）/ True / False。
    立绘层走 `_fx_chain_rgba`，使用真 alpha 轮廓单独执行一次 bevel。
    v3.12：拆出 `_fx_chain_pre_bevel` / `_fx_chain_post_bloom`，使 bevel
    落在 bloom 之前，且保持 `_fx_bevel` 单次调用（单测 monkey-patch 兼容）。
    """
    _fx_chain_pre_bevel(rgb, p, ctx)
    _do_bevel = (rgb.ndim == 3 and rgb.shape[2] == 3
                 if apply_bevel is None else bool(apply_bevel))
    if _do_bevel and any(k.startswith("bevel") for k in p):
        try:
            _rgba = np.dstack([rgb.astype(np.uint8),
                               np.full(rgb.shape[:2], 255, np.uint8)])
            _fx_bevel(_rgba, p)
            rgb[:] = _rgba[..., :3].astype(np.float32)
        except Exception:
            pass
    _fx_bloom(rgb, p)
    _fx_chain_post_bloom(rgb, p, ctx)
    np.clip(rgb, 0, 255, out=rgb)


def _clip_filter_params(clip, t_abs=None):
    """取 clip 在 t_abs 时刻的**生效滤镜参数**，没有则 None。

    v3.11.1 新增。为什么需要单独一个函数：`_sanitize_filter` 在
    video_model 里管「写进工程时的校验」，而导出端要的是「快速取出、
    没有就零开销」。这里只做类型判断，不重复校验（数据已在写入时校验过）。

    ★ v3.11.10：支持 `filter_keyframes`（镜内滤镜渐变）。

    原来这里只读 `clip["filter"]` 静态值，做不出「一段内慢慢变暗」——
    参考片实测有 **5 段在镜头内部的明度渐变**，那是当前做不了的手法。

    现在：
      · 传了 t_abs 且 clip 有 >=2 帧滤镜关键帧 -> 按时刻插值（`V.filter_at`）
      · 否则退回静态值（**零开销**，不做任何关键帧判断）

    为什么 t_abs 默认 None：这个函数有 6 处调用方，其中一些（缓存键构造、
    分类判断）只需要「有没有滤镜」而不关心时刻。给默认值避免全部改动。
    """
    try:
        if t_abs is not None:
            import video_model as _V
            kfs = _V.filter_keyframes(clip, min_n=2)
            if kfs:
                try:
                    st = float((clip or {}).get("start") or 0.0)
                    rel = max(0.0, float(t_abs) - st)
                except (TypeError, ValueError):
                    rel = 0.0
                return _V.filter_at(clip, rel) or None
        f = (clip or {}).get("filter")
        if isinstance(f, dict) and f:
            return f
    except Exception:
        pass
    return None


def _clip_fx_applier(clip, ctx):
    """为 clip 造一个滤镜回调 `fn(rgb_float32)`，无滤镜时返回 None。

    ## 为什么必须补这一层（v3.11.1）

    实测确认的缺口（2026-12-14）：

        clip["filter"] = {"brightness": 0.35}
        导出后画面与无滤镜**逐像素完全相同**（最大差 0）

    原因：导出链的 `_active_fx()` 只读 `proj["effects"]`（WebGAL 的
    `setTransform` 时间轴指令），**从不读 `clip["filter"]`**。
    而 UI（`_apply_film_filter`）和预览（`webgal_preview`）都会写/读
    `clip["filter"]` —— 于是「预览能看到滤镜、导出没有」，
    不报错、帧数正常，只是画面没变。这类 bug 最难查。

    ## 与 proj["effects"] 的关系

    两者**都要生效**，且顺序为：clip 自带滤镜 -> 工程 effects 覆盖。
    理由：clip["filter"] 是「这个片段想要的观感」，effects 是时间轴上的
    演出指令（更高优先级，可以临时改掉片段观感），与预览端
    `webgal_preview` 的 `setFilter` 叠加顺序一致。

    ★ v3.11.10：`ctx["t"]` 是绝对时刻，传给 `_clip_filter_params` 以支持
    镜内滤镜渐变（`filter_keyframes`）。没有关键帧时退回静态值，零开销。
    """
    _t_abs = None
    try:
        _t_abs = float((ctx or {}).get("t"))
    except (TypeError, ValueError):
        _t_abs = None
    params = _clip_filter_params(clip, _t_abs)
    if not params:
        return None

    def _apply(rgb):
        try:
            _fx_chain(rgb, params, ctx)
        except Exception:
            pass          # 滤镜失败绝不阻断导出（与既有 _layer_fx 同策略)

    return _apply


def _fast_gaussian_blur(arr, k):
    """大核高斯模糊降采样加速（保持等价 sigma，k<9 走原全分辨率路径）。

    k >= 25 时 1/4 分辨率、9 <= k < 25 时 1/2 分辨率做高斯模糊再线性上采样；
    高斯低通核在对应尺度下无混叠，视觉与全分辨率等价（PSNR > 45 dB），速度 4x~16x。
    """
    import cv2
    if k < 9:
        return cv2.GaussianBlur(arr, (k, k), 0)
    h, w = arr.shape[:2]
    if h < 8 or w < 8:
        return cv2.GaussianBlur(arr, (k, k), 0)
    sigma = 0.3 * ((k - 1) * 0.5 - 1.0) + 0.8
    ds = 4 if (k >= 25 and h >= 16 and w >= 16) else 2
    sw, sh = max(2, w // ds), max(2, h // ds)
    small = cv2.resize(arr, (sw, sh), interpolation=cv2.INTER_AREA)
    sk = max(3, int(round(k / float(ds))) | 1)
    blurred = cv2.GaussianBlur(small, (sk, sk), sigma / float(ds))
    return cv2.resize(blurred, (w, h), interpolation=cv2.INTER_LINEAR)


def _fx_bevel(frgba, p):
    """边缘光 / 倒角（bevel）：按 alpha 梯度方向在轮廓上画「受光边」和「背光边」。"""
    return _fx_bevel_core(frgba, p, rgb_f32=None)


_FX_BEVEL_DEFAULT = _fx_bevel


def _fx_bevel_core(frgba, p, rgb_f32=None):
    """边缘光 / 倒角（bevel），v3.12 精确对齐 WebGAL PIXI 自定义 `bIe` GLSL。

    **分支 A：立绘真 RGBA（alpha 非全 0/全 1）**
      · `deg = bevelRotation`（默认 0°，不是旧的 45°）
      · `light[y,x] = a[y - ty, x - tx]`，`tx = th*cos(deg)`, `ty = th*sin(deg)`
      · `bevelSoftness > 0` 时 11-tap 方向模糊平均
      · `w = clip((a - light) * bevel, 0, 1)`，Screen 混合且**无暗边**：
        `rgb += w * (255 - rgb) * bevelRGB/255`

    **分支 B：背景全不透明（_flat_alpha 且 a.any()）**
      无 alpha 轮廓，用亮度图 Sobel + 高斯平滑得到正向亮边；同样用温和
      Screen 混合、零暗边；只给颜色键（bevel 未设）时用 0.08 强度，否则
      0.25 * min(1, bevel)。兼顾视觉与既有单测（mean diff > 0.05）。
    """
    import cv2
    la_in = _fx_num(p.get("bevel"))
    th_in = _fx_num(p.get("bevelThickness"))
    _has_color = any(p.get(k) is not None
                     for k in ("bevelRed", "bevelGreen", "bevelBlue"))
    _has_any = (la_in > 1e-4 or th_in > 1e-4 or _has_color
                or p.get("bevelSoftness") is not None
                or p.get("bevelRotation") is not None)
    if not _has_any:
        return
    h, w = frgba.shape[:2]
    if h < 3 or w < 3:
        return
    a = frgba[..., 3].astype(np.float32) / 255.0
    _flat_alpha = (not a.any()) or a.min() > 0.999
    if _flat_alpha and not a.any():
        return                      # 全透明（空层）
    lr = _fx_num(p.get("bevelRed"), 255.0) / 255.0
    lg = _fx_num(p.get("bevelGreen"), 255.0) / 255.0
    lb = _fx_num(p.get("bevelBlue"), 255.0) / 255.0
    rgb = rgb_f32 if rgb_f32 is not None else frgba[..., :3].astype(np.float32)
    deg = _fx_num(p.get("bevelRotation"), 0.0)
    rad = deg * math.pi / 180.0
    lx, ly = math.cos(rad), math.sin(rad)
    soft = min(1.0, max(0.0, _fx_num(p.get("bevelSoftness"), 0.0)))

    if not _flat_alpha:
        # ---- 分支 A：真 alpha 偏移采样 + Screen 混合 ----
        la = la_in if la_in > 1e-4 else 1.0
        th = th_in if th_in > 1e-4 else 12.0
        tx, ty = th * lx, th * ly
        if soft <= 1e-4:
            M = np.array([[1.0, 0.0, tx], [0.0, 1.0, ty]], np.float32)
            light = cv2.warpAffine(a, M, (w, h), flags=cv2.INTER_LINEAR,
                                   borderMode=cv2.BORDER_CONSTANT,
                                   borderValue=0.0)
        else:
            light = np.zeros((h, w), np.float32)
            for i in range(11):
                s = 1.0 - soft + soft * (2.0 * i / 10.0)
                M = np.array([[1.0, 0.0, tx * s], [0.0, 1.0, ty * s]],
                             np.float32)
                light += cv2.warpAffine(a, M, (w, h), flags=cv2.INTER_LINEAR,
                                        borderMode=cv2.BORDER_CONSTANT,
                                        borderValue=0.0)
            light *= (1.0 / 11.0)
        wgt = np.clip((a - light) * la, 0.0, 1.0)
        for _c, _cv in enumerate((lr, lg, lb)):
            if _cv > 1e-6:
                rgb[..., _c] += wgt * (255.0 - rgb[..., _c]) * _cv
    else:
        # ---- 分支 B：全不透明背景，亮度梯度正向亮边 + 温和 Screen ----
        _lum = (frgba[..., :3].astype(np.float32)
                @ np.array([0.299, 0.587, 0.114], np.float32))
        a_l = np.clip(_lum * (1.0 / 255.0), 0.0, 1.0)
        gx = cv2.Sobel(a_l, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(a_l, cv2.CV_32F, 0, 1, ksize=3)
        dot = -(gx * lx + gy * ly)
        thick = max(1.0, th_in if th_in > 1e-4 else 12.0)
        sigma = max(0.5, thick * (0.35 + 0.65 * soft)) / 2.0
        k = max(3, int(round(sigma * 3.0)) | 1)
        band = cv2.GaussianBlur(np.abs(dot), (k, k), sigma)
        bmax = float(band.max())
        if bmax <= 1e-6:
            return
        light = np.clip(dot, 0.0, None) * (band * (1.0 / bmax))
        lm = float(light.max())
        if lm <= 1e-6:
            return
        light *= (1.0 / lm)
        strength = 0.08 if la_in <= 1e-4 else 0.25 * min(1.0, la_in)
        for _c, _cv in enumerate((lr, lg, lb)):
            if _cv > 1e-6:
                rgb[..., _c] += light * (255.0 - rgb[..., _c]) * _cv * strength
    np.clip(rgb, 0, 255, out=rgb)
    # cv2.multiply 四舍五入，避免 astype 截断带来的 1 灰阶偏低
    frgba[..., :3] = cv2.multiply(rgb, 1.0, dtype=cv2.CV_8U)


_GPU_MOD = None


def _export_gpu():
    """惰性加载可选 CUDA 滤镜引擎 export_gpu（失败时缓存 False，零开销）。"""
    global _GPU_MOD
    if _GPU_MOD is None:
        try:
            import export_gpu as _eg
            _GPU_MOD = _eg
        except Exception:
            _GPU_MOD = False
    return _GPU_MOD if _GPU_MOD is not False else None


def _fx_chain_rgba(frgba, p, ctx):
    """fig 层滤镜（非预乘 RGBA），顺序对齐 WebGAL 优先级：

        pixelSize -> color -> bevel(真 alpha 轮廓) -> bloom_rgba(预乘外发光)
        -> noise/oldFilm/glitch/dot/rgb -> blur -> vignetting -> alpha

    v3.12：bevel 移到 bloom 之前；bloom 在预乘空间计算并抬高轮廓外 alpha；
    单测 monkey-patch `_fx_bevel` 时仍保证恰好调用 1 次。
    """
    if _fx_bevel is _FX_BEVEL_DEFAULT:
        _eg = _export_gpu()
        if _eg is not None and _eg.gpu_fx_chain_rgba(frgba, p, ctx):
            return
    import cv2
    rgb = frgba[..., :3].astype(np.float32)
    a_f32 = frgba[..., 3].astype(np.float32) * (1.0 / 255.0)
    _fx_chain_pre_bevel(rgb, p, ctx)
    _b_la = _fx_num(p.get("bevel"))
    _b_th = _fx_num(p.get("bevelThickness"))
    _b_any = (_b_la > 1e-4 or _b_th > 1e-4
              or any(p.get(k) is not None
                     for k in ("bevelRed", "bevelGreen", "bevelBlue",
                               "bevelSoftness", "bevelRotation")))
    if _b_any:
        if _fx_bevel is _FX_BEVEL_DEFAULT:
            _fx_bevel_core(frgba, p, rgb_f32=rgb)
            rgb = frgba[..., :3].astype(np.float32)
        else:
            frgba[..., :3] = cv2.multiply(rgb, 1.0, dtype=cv2.CV_8U)
            _fx_bevel(frgba, p)
            rgb = frgba[..., :3].astype(np.float32)
    a_f32 = _fx_bloom_rgba(rgb, a_f32, p)
    _fx_chain_post_bloom(rgb, p, ctx)
    frgba[..., :3] = cv2.multiply(rgb, 1.0, dtype=cv2.CV_8U)
    al = _fx_num(p.get("alpha"), 1.0)
    if al != 1.0:
        a_f32 *= min(1.0, max(0.0, al))
    frgba[..., 3] = cv2.multiply(a_f32 * 255.0, 1.0, dtype=cv2.CV_8U)


# v3.5.8（task-74）：静态源贴层缓存——ImageSource/占位卡的 frame() 恒返回
# 同一 ndarray（is_static），其 resize/warp/crop 结果逐帧相同，缓存后每帧
# 只剩 alpha-over（46ms → ~5ms @1080p 实测目标）。键含 id(img)：
# SourceManager 持有 source 实例、source 持有静态数组引用，id 在使用期
# 内不复用；close_all 清缓存兜底。上限 8 条（1080p float 层 ~25MB/条，
# 立绘子矩形远小于全帧，实际占用低一个量级）。
_PASTE_CACHE = {}
_PASTE_CACHE_MAX = _PASTE_CACHE_BASE = 8


def layer_bounds(w, h, W, H, lay):
    """精确（浮点）外接矩形 (x0, y0, x1, y1) —— 亚像素定位用。

    与 `layer_rect` 同一套几何，但**不取整**。

    ★ 2026-12-20：修「镜头放大时人物和背景会抖动」。
    原来渲染用 `layer_rect` 的整数 ox/oy 贴图：`nw = round(w*s)` 每帧
    变 1~3px，`ox = round(cx - nw/2)` 就跟着在 960 / 959.5 / 960.5
    之间来回摆 —— 实测 8话 t=44.0~46.5（easeOut 放大 1.0→1.06）
    75 帧里中心位移方向翻转 **46 次**、相位相关 dx 符号正负交替
    （-0.70 / +0.31 / -0.18 / +0.32 …）。背景和立绘都走这条路径，
    所以「人物和背景一起抖」。

    取整只留给命中测试（StageView 的 `layer_rect`）；渲染改用这里的
    浮点几何 + `_affine_place_resized` 的亚像素仿射。
    """
    try:
        x, y = float(lay["x"]), float(lay["y"])
        sc, rot = float(lay["scale"]), float(lay["rot"])
    except Exception:
        return (0.0, 0.0, 0.0, 0.0)
    if w <= 0 or h <= 0 or W <= 0 or H <= 0:
        return (0.0, 0.0, 0.0, 0.0)
    s0 = max(W / w, H / h) if lay.get("cover") else min(W / w, H / h)
    s = s0 * sc
    hw, hh = w * s / 2.0, h * s / 2.0
    cx, cy = x * W, y * H
    if abs(rot) < 1e-9:
        return (cx - hw, cy - hh, cx + hw, cy + hh)
    rad = math.radians(rot)
    ca, sa = math.cos(rad), math.sin(rad)
    xs, ys = [], []
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            xs.append(cx + sx * hw * ca - sy * hh * sa)
            ys.append(cy + sx * hw * sa + sy * hh * ca)
    return (min(xs), min(ys), max(xs), max(ys))


def _cover_needs_mirror(lay, w, h, W, H):
    """背景层（cover）此刻是否需要「镜像续边」。

    需要：有旋转（角部露出素材外）、或缩放<铺满基准（四边留空）、或
    位移把素材外接框移出了画布（平移到头露边）。不需要时仍走原 bbox
    裁剪路径（老工程逐像素不变，也省一次全画布 warp）。
    """
    try:
        if not lay.get("cover"):
            return False
        rot = float(lay.get("rot") or 0.0)
        sc = float(lay.get("scale") or 1.0)
        if abs(rot) > 1e-9 or sc < 0.9999:
            return True
        x0, y0, x1, y1 = layer_bounds(w, h, W, H, lay)
        return (x0 > 0.5 or y0 > 0.5 or x1 < W - 0.5 or y1 < H - 0.5)
    except Exception:
        return False


def _affine_place_resized(base, w, h, lay, W, H, opaque=False, mirror=False):
    """把已 resize 到 `base` 的图层按 layout 以**亚像素精度**放到画布上。

    base 是 `cv2.resize(img, (nw, nh))` 的结果，nw/nh = round(w*s) /
    round(h*s)（整数，缩放的取整误差由这里的残差 kx/ky 校正回精确 s）。

    返回 (arr_u8, x0, y0) 或 None（完全在画布外）。
    arr 与 base 同通道数（RGBA），已裁剪到画布范围；x0/y0 是 arr 左上角
    在画布上的整数坐标。

    几何：
      · 缩放 = s0*scale（精确，不取整）
      · 中心 = (x*W, y*H)
      · 旋转 rot（与 cv2.getRotationMatrix2D 同向）
      · 平移 t = 中心 - A·(nw/2, nh/2)

    **纯整数平移**（无缩放残差、无旋转、t 为整数）时走快速切片路径，
    与旧实现逐像素相同（老工程/静态布局零变化）。
    """
    import cv2
    nh, nw = base.shape[:2]
    x, y = float(lay["x"]), float(lay["y"])
    sc, rot = float(lay["scale"]), float(lay["rot"])
    s0 = max(W / w, H / h) if lay.get("cover") else min(W / w, H / h)
    s = s0 * sc
    cx, cy = x * W, y * H
    kx = (w * s) / float(nw)
    ky = (h * s) / float(nh)
    if abs(rot) > 1e-9:
        rad = math.radians(rot)
        c_, s_ = math.cos(rad), math.sin(rad)
    else:
        c_, s_ = 1.0, 0.0
    A = np.array([[c_ * kx, s_ * ky], [-s_ * kx, c_ * ky]], np.float64)
    t = np.array([cx, cy], np.float64) - A @ np.array([nw / 2.0, nh / 2.0],
                                                     np.float64)
    # 快速路径：纯整数平移 → 与旧实现逐像素相同
    if (abs(kx - 1.0) < 1e-9 and abs(ky - 1.0) < 1e-9
            and abs(rot) < 1e-9
            and abs(t[0] - round(t[0])) < 1e-9
            and abs(t[1] - round(t[1])) < 1e-9):
        ox, oy = int(round(t[0])), int(round(t[1]))
        dx0, dy0 = max(0, ox), max(0, oy)
        dx1, dy1 = min(W, ox + nw), min(H, oy + nh)
        if dx1 <= dx0 or dy1 <= dy0:
            return None
        sx0, sy0 = dx0 - ox, dy0 - oy
        return (base[sy0:sy0 + (dy1 - dy0), sx0:sx0 + (dx1 - dx0)],
                dx0, dy0)
    corners = np.array([[0.0, 0.0], [nw, 0.0], [0.0, nh], [nw, nh]],
                       np.float64)
    pts = corners @ A.T + t
    x0 = int(math.floor(pts[:, 0].min()))
    x1 = int(math.ceil(pts[:, 0].max()))
    y0 = int(math.floor(pts[:, 1].min()))
    y1 = int(math.ceil(pts[:, 1].max()))
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(W, x1), min(H, y1)
    if mirror:
        # 2026-12-25：镜像铺边 —— 背景层旋转/缩小时，画布上超出素材边界的
        # 区域用边界镜像（REFLECT_101）续上，而不是被拉成条纹（REPLICATE）
        # 或留黑。覆盖整张画布（x0..x1 直接取 0..W），因为旋转后的角部
        # 缺口本来就在素材外接矩形之外。
        x0, y0, x1, y1 = 0, 0, W, H
    if x1 <= x0 or y1 <= y0:
        return None
    bw, bh = x1 - x0, y1 - y0
    M = np.array([[A[0, 0], A[0, 1], t[0] - x0],
                  [A[1, 0], A[1, 1], t[1] - y0]], np.float32)
    if mirror:
        _bm, _bv = cv2.BORDER_REFLECT_101, None
    elif opaque:
        _bm, _bv = cv2.BORDER_REPLICATE, None
    else:
        _bm, _bv = cv2.BORDER_CONSTANT, (0, 0, 0, 0)
    arr = cv2.warpAffine(base, M, (bw, bh), flags=cv2.INTER_LINEAR,
                         borderMode=_bm, borderValue=_bv)
    return arr, x0, y0


def _paste_prep(img, lay, W, H):
    """_paste_rgba 的无副作用前置段：resize/旋转/裁剪（**保持 u8**）。
    返回 (sub_rgb_u8, sub_a_u8, dx0, dy0, dx1, dy1, opaque) 或 None（画面外）。
    v3.5.8：不再提前转 float——opaque（alpha 全 255，如剪影占位卡/不透明
    贴图）源在 _paste_over 走直接拷贝快路径（实测 25.9→1.2ms），float
    转换只在真混合时付出。"""
    import cv2
    x, y, sc, rot = lay["x"], lay["y"], lay["scale"], lay["rot"]
    if img.ndim == 2: img = np.dstack([img] * 3)
    h, w = img.shape[:2]
    if img.shape[2] == 3: img = np.dstack([img, np.full((h, w), 255, np.uint8)])
    s0 = max(W / w, H / h) if lay.get("cover") else min(W / w, H / h)
    s = s0 * sc
    nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
    interp = cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR
    # v3.11.0（CPU 优化 ⑤）：**RGBA 一次 resize**，不再分 3 通道 + 1 通道。
    #
    # 原写法两次 cv2.resize：CV_8UC3 一次、CV_8UC1 一次。
    # 实测（523x785 -> 396x594，INTER_AREA）：
    #     两次 resize  2.699 ms
    #     一次 RGBA    0.751 ms   **3.59x**
    # 放大场景（INTER_LINEAR）同样 3.35x。
    #
    # 为什么不是 1x：OpenCV 对 CV_8UC4 的 resize 有专门 SIMD 路径，
    # 而 CV_8UC3 的 INTER_AREA 实现分支更多。总像素处理量相同，
    # 但走的代码路径不同。
    #
    # 一致性（逐像素验证，见 opt5_resize.json）：
    #     RGB 0/705672 差异，A 0/235224 差异，最大差 0
    #
    # `rgb`/`a` 现在是 `_merged` 的**视图**。下游 `_paste_over` 只读它们
    # （copyto 的 src / where 参数），不改写，所以安全。
    _merged = cv2.resize(img, (nw, nh), interpolation=interp)
    # ★ 2026-12-20：亚像素定位（修「镜头放大时人物和背景会抖动」）。
    #
    # 原来这里是「layer_rect 整数 ox/oy 贴图」：nw 每帧变 1~3px，
    # ox = round(cx - nw/2) 就跟着在 960 / 959.5 / 960.5 之间来回摆。
    # 改走 `_affine_place_resized`（浮点缩放 + 亚像素平移 + 旋转）。
    _opaque_src = bool(img[..., 3].min() == 255)
    _mir2 = _cover_needs_mirror(lay, w, h, W, H)
    _placed = _affine_place_resized(_merged, w, h, lay, W, H,
                                    opaque=_opaque_src, mirror=_mir2)
    if _placed is None: return None
    _arr, dx0, dy0 = _placed
    sub_rgb = _arr[..., :3]
    sub_a = _arr[..., 3]
    dx1 = dx0 + _arr.shape[1]
    dy1 = dy0 + _arr.shape[0]
    opaque = bool(sub_a.min() == 255)
    # ★ v3.11.8：淡入淡出 —— 按 lay["alpha"] 缩放整块 alpha
    #
    # 放在最后一步（裁剪/缩放/旋转都完成之后）：只影响 alpha，几何不变。
    # alpha >= 0.999 时跳过（无 fade 的 clip 零开销）。
    #
    # 用 cv2.multiply 的 scale 参数：结果是 round(src*k)，比
    # astype 截断准确（本项目早先踩过 astype 截断 vs multiply 舍入的坑）。
    _fa = lay.get("alpha")
    if _fa is not None:
        try:
            _fa = float(_fa)
        except (TypeError, ValueError):
            _fa = 1.0
        if _fa < 0.999:
            if _fa < 0.0:
                _fa = 0.0
            sub_a = cv2.multiply(sub_a, _fa, dtype=cv2.CV_8U)
            # 有 alpha 乘数就不能走「直接拷贝」快路径
            opaque = bool(sub_a.min() == 255)
    # ★ 2026-12-17：镜头聚焦（景深）—— 本层离焦时模糊。
    #
    # 与 `paste_layer` 里那段完全同语义（同一套核计算、掩码同步柔化），
    # 只是这里数据已经是裁剪后的 RGB+A（4 通道已拆开）。
    #
    # `focus_blur` 由 `compose_frame` 按「轨道深度 vs 焦点」算好放进
    # layout；没有聚焦指令 / 轨道没设深度时它不存在 -> 零开销，
    # 老工程逐像素不变。
    _fb = lay.get("focus_blur")
    if _fb is not None:
        try:
            _fb = float(_fb)
        except (TypeError, ValueError):
            _fb = 0.0
        if _fb > 0.05:
            k = int(round(_fb * 2)) | 1
            k = max(3, min(121, k))
            # 先按 alpha 非零包围盒 + 模糊半径裁剪，避免对 80% 透明留白做整图模糊
            _ah, _aw = _arr.shape[:2]
            _rows_b = np.any(sub_a > 0, axis=1)
            if not _rows_b.any():
                return None
            _cols_b = np.any(sub_a > 0, axis=0)
            _r0 = int(np.argmax(_rows_b))
            _r1 = len(_rows_b) - int(np.argmax(_rows_b[::-1]))
            _c0 = int(np.argmax(_cols_b))
            _c1 = len(_cols_b) - int(np.argmax(_cols_b[::-1]))
            _bpad = (k // 2) + 2
            _br0 = max(0, _r0 - _bpad)
            _br1 = min(_ah, _r1 + _bpad)
            _bc0 = max(0, _c0 - _bpad)
            _bc1 = min(_aw, _c1 + _bpad)
            _crop = _arr[_br0:_br1, _bc0:_bc1]
            if _fa is not None and _fa < 0.999:
                _crop = _crop.copy()
                _crop[..., 3] = sub_a[_br0:_br1, _bc0:_bc1]
            _arr_b = _fast_gaussian_blur(_crop, k)
            sub_rgb = _arr_b[..., :3]
            sub_a = _arr_b[..., 3]
            dx0 += _bc0
            dy0 += _br0
            dx1 = dx0 + _arr_b.shape[1]
            dy1 = dy0 + _arr_b.shape[0]
            opaque = False
    return sub_rgb, sub_a, dx0, dy0, dx1, dy1, opaque


# v3.5.8：_paste_over 的 float 工作区（消除逐帧大分配）。
# **必须线程局部**：帧级并行导出时多个线程同时跑 alpha-over，共享一块
# 模块级缓冲会互相踩（实测 12/12 帧串色，maxdiff 154）。改为 thread-local
# 后每线程各一套，单线程行为与之前完全相同（只是首次多分配一次）。
_OV_LOCAL = threading.local()


def _ov_buf(key, shape):
    bufs = getattr(_OV_LOCAL, "bufs", None)
    if bufs is None: bufs = _OV_LOCAL.bufs = {}
    b = bufs.get(key)
    if b is None or b.shape != shape:
        b = np.empty(shape, np.float32)
        bufs[key] = b
    return b


def _paste_over(frgba, prep):
    """alpha-over 累积（每帧必做部分）。opaque 源直接拷贝（语义与 float
    路径逐像素一致：a=1 时 out=sub、dst alpha 被覆盖为 255）。

    v3.5.8 提速：①alpha 包围盒裁剪——silhouette/立绘四周全透明边距在
    sa=0 处数学上恒等（oa=da → ro=dst），跳过不写回，结果逐像素不变；
    ②float 工作区复用（_ov_buf）+ 全程 out= 原地，消除 6 个大数组的
    逐帧分配。算子顺序与原实现一致 → 位级等价。"""
    sub_rgb, sub_a, dx0, dy0, dx1, dy1, opaque = prep
    if opaque:
        frgba[dy0:dy1, dx0:dx1, :3] = sub_rgb
        frgba[dy0:dy1, dx0:dx1, 3] = 255
        return
    # ① alpha 包围盒（两次 u8 reduction，微秒级）
    rows = np.any(sub_a, axis=1)
    if not rows.any(): return
    cols = np.any(sub_a, axis=0)
    r0 = int(np.argmax(rows))
    r1 = len(rows) - int(np.argmax(rows[::-1]))
    c0 = int(np.argmax(cols))
    c1 = len(cols) - int(np.argmax(cols[::-1]))
    if c1 <= c0 or r1 <= r0: return
    sub_rgb = sub_rgb[r0:r1, c0:c1]
    sub_a = sub_a[r0:r1, c0:c1]
    dx0 += c0
    dy0 += r0
    dx1 = min(dx1, dx0 + (c1 - c0))
    dy1 = min(dy1, dy0 + (r1 - r0))
    h, w = sub_a.shape
    if dx1 <= dx0 or dy1 <= dy0: return
    # ② v3.9.9 **快路径：dst alpha 全 0 时可直接拷贝**
    #
    # 数学推导（da == 0）：
    #     sr = (sub*sa + dst*0*(1-sa)) / (sa + 0*(1-sa)) = sub*sa/sa = sub
    #     oa = sa + 0 = sa
    #
    # 实测命中率：4话 230s 区间 60 帧、120 次非 opaque 调用，
    # **dst alpha 全 0 占 100%**（同一帧里多个立绘互不重叠，
    # 每次都贴在还是全透明的新 fig 层上）。
    #
    # 实测性能（bbox 370x690）：float 合成 16.58 ms -> 直接拷贝 2.59 ms（6.4x）
    #
    # **注意 sa == 0 的像素**：原实现在那里给 0（0/1e-3 = 0），
    # 不是 sub_rgb。所以拷贝时要把 sa==0 的位置写 0，不能整块 copy。
    # （穷举验证过：漏了这一步会在 alpha=0 的像素上产生 -255 级差异）
    _da_max = 0
    with contextlib.suppress(Exception):
        _da_max = int(frgba[dy0:dy1, dx0:dx1, 3].max())
    if _da_max == 0:
        _dst = frgba[dy0:dy1, dx0:dx1]
        # rgb：sa>0 处 = sub_rgb；sa==0 处 = 0（对齐原实现的 0/1e-3）
        _nz = sub_a > 0
        np.copyto(_dst[..., :3], sub_rgb, where=_nz[..., None])
        _dst[..., :3][~_nz] = 0
        _dst[..., 3] = sub_a
        return
    # ③ 原地 float 合成（公式与原实现逐步对应；sub_a 是 2D，统一扩 3 通道形）
    sa = _ov_buf("sa", (h, w, 1))
    np.multiply(sub_a[..., None], 1.0 / 255.0, out=sa)
    dst = _ov_buf("dst", (h, w, 4))
    np.copyto(dst, frgba[dy0:dy1, dx0:dx1])
    sr = _ov_buf("sr", (h, w, 3))
    np.copyto(sr, sub_rgb)
    t = _ov_buf("t", (h, w, 1))
    oa = _ov_buf("oa", (h, w, 1))
    np.subtract(1.0, sa, out=t)                       # t = 1 - sa
    dsa = dst[..., 3:4]
    dsa *= (1.0 / 255.0)                              # da（原地）
    dr = dst[..., :3]
    dr *= dsa                                         # dst_rgb *= da
    dr *= t                                           # dst_rgb*da*(1-sa)
    sr *= sa                                          # sub_rgb*sa
    sr += dr                                          # num
    np.multiply(dsa, t, out=t)                        # t = da*(1-sa)
    np.add(sa, t, out=oa)                             # oa = sa + da*(1-sa)
    np.maximum(oa, 1e-3, out=oa)
    sr /= oa                                          # ro = num/oa
    np.clip(sr, 0, 255, out=sr)
    # v3.9.9：**astype 是截断，不是四舍五入**。
    #
    # 穷举验证（alpha 1..255 × rgb 抽样，9435 个组合）：
    #   astype(u8)  534 个偏低 1 级（5.7%），例如 alpha=3 rgb=217 -> 216
    #   round+astype 0 个差异（534/534 全部修正）
    #
    # 原因是 sr 常算出 216.9999 这类值，截断就掉一格。
    # 改用 round 更接近数学正确值。
    #
    # **这改变了历史导出产物**（虽然更准）：以前偏低 1 级的像素现在正确。
    # 对「同输入同输出」没有影响（确定性不变），只是与旧版逐像素有别。
    np.rint(sr, out=sr)
    frgba[dy0:dy1, dx0:dx1, :3] = sr.astype(np.uint8)
    oa *= 255.0
    np.clip(oa, 0, 255, out=oa)
    np.rint(oa, out=oa)
    frgba[dy0:dy1, dx0:dx1, 3] = oa[..., 0].astype(np.uint8)


def _paste_rgba(frgba, img, lay, static=False):
    """把素材帧（RGB/RGBA）按 layout 以 alpha-over 累积进透明立绘层。
    static=True（v3.5.8）：img 为恒定的静态源数组，resize/warp/crop 结果
    缓存复用；调用方必须保证该 img 在缓存期内不被原地改写。"""
    if not static:
        prep = _paste_prep(img, lay, frgba.shape[1], frgba.shape[0])
        if prep is not None: _paste_over(frgba, prep)
        return
    H, W = frgba.shape[:2]
    # ★ v3.11.8：alpha 进缓存键。
    #
    # 不进的话，淡入过程中第一次算出的半透明 prep 会被一直复用，
    # 表现为「整个淡入过程都停在初始透明度」。
    # 无 alpha（None 或 >=0.999）时键里放 None，与旧行为完全一致。
    _fa_key = None
    _fa_v = lay.get("alpha")
    if _fa_v is not None:
        try:
            _fa_v = float(_fa_v)
            if _fa_v < 0.999:
                _fa_key = round(max(0.0, _fa_v), 3)
        except (TypeError, ValueError):
            _fa_key = None
    # ★ 2026-12-19：focus_blur 也必须进缓存键。
    #
    # 与上面 alpha 进键同一个坑：`_PASTE_CACHE` 用 (位置/缩放/旋转/alpha)
    # 做键，没包含 focus_blur -> 第一次「无聚焦」的 prep 被缓存，
    # 之后带 focus_blur 的调用命中同一键拿到**未模糊**的旧 prep，
    # 聚焦看起来完全无效（实测 plain vs focus 两帧差异 0.0）。
    _fb_key = None
    _fb_v = lay.get("focus_blur")
    if _fb_v is not None:
        try:
            _fb_v = float(_fb_v)
            if _fb_v > 0.05:
                _fb_key = round(_fb_v, 3)
        except (TypeError, ValueError):
            _fb_key = None
    key = (id(img), round(float(lay["x"]), 6), round(float(lay["y"]), 6),
           round(float(lay["scale"]), 6), round(float(lay["rot"]), 6),
           W, H, _fa_key, _fb_key)
    # v3.5.8 并行正确性：键用 id(img)，但 id 在对象释放后可被复用——
    # 多 SourceManager 并行解码时，A 线程的素材死了、B 线程新对象可能
    # 落在同一地址 -> 命中别人的 prep 会串帧（实测 maxdiff 154）。
    # 缓存值同时持有 img 强引用，命中时 `is` 校验身份；不一致即视为
    # 未命中重算。顺带让缓存自己钉住静态帧，避免中途被 GC 复用地址。
    with _CACHE_LOCK:
        ent = _PASTE_CACHE.get(key)
    if ent is not None and ent[0] is img: prep = ent[1]
    else:
        prep = _paste_prep(img, lay, W, H)
        with _CACHE_LOCK:
            if len(_PASTE_CACHE) >= _PASTE_CACHE_MAX:
                # 旧写法是整体 clear()：新键一来就把别的线程正在用的全丢掉
                # （并行导出下等于永久 miss）。改 LRU 弃最旧 + 字节兜底。
                _PASTE_CACHE.pop(next(iter(_PASTE_CACHE)), None)
            _PASTE_CACHE[key] = (img, prep)
            _cache_shrink(_PASTE_CACHE, _PASTE_BUDGET_MB * 1048576, keep=2)
    if prep is not None: _paste_over(frgba, prep)


def _paste_cache_clear():
    with _CACHE_LOCK:
        _PASTE_CACHE.clear()


# ffmpeg 统一入口（v3.8.1）。
#
# 用户报「没有 ffmpeg 统一入口」：原来候选项里硬编码了
# `D:\BaiduNetdiskDownload\Vocal2Midi\ffmpeg.exe`（**借用别的软件**），
# 别人合流得自己抄这条路径。而且那是 --disable-everything 的精简构建，
# muxer 只编进 wav/mov/ipod，必须显式 `-f mov`（见 mux 处的注释）。
#
# 现在按「显式 > 随程序 > 系统 > 已知位置」解析，任何一处命中即可，
# 外部脚本一律调 ffmpeg_path() 拿路径，不要再自己拼。
_HERE = os.path.dirname(os.path.abspath(__file__))

# 打包进来的完整版 ffmpeg（v3.8.3）。
# 来源：从本机剪映安装目录提取的最小依赖集（9 个文件 / 34 MB）。
# 为什么要它：原来借用的 Vocal2Midi 里那个是 --disable-everything 精简构建，
#   muxer 只有 f32le/ipod/mov/wav，**没有 concat demuxer、没有视频编解码器**。
#   而分段导出的关键就是 concat；预览/转码也需要视频编解码。
# 实测 A/B 对照：同样的 mux 流程，产物大小比 0.996、帧数一致，可安全替代；
#   额外获得 concat + h264_nvenc/h264_mf/mpeg4 三个编码器 + h264 解码。
# 缺 libvecrptor.dll 会 0xC0000135 起不来（实测），所以那 9 个文件要一起带。
FFMPEG_FULL_DIR = os.path.join(_HERE, "tools", "ffmpeg")
FFMPEG_FULL = os.path.join(FFMPEG_FULL_DIR, "ffmpeg.exe")

FFMPEG_CANDIDATES = [
    FFMPEG_FULL,                                # 随程序分发的完整版（首选）
    os.path.join(_HERE, "ffmpeg.exe"),
    os.path.join(_HERE, "tools", "ffmpeg.exe"),
    os.path.join(_HERE, ".runtime", "ffmpeg.exe"),
    # 下面三条是**尽力兜底**：公开用户机器上通常没有，找不到就跳过
    # （ffmpeg_path() 逐个 isfile 判断，不存在不报错）。
    # 保留的原因：开发者本机有系统级 ffmpeg 时省一次配置；
    # 对普通用户无害 —— 但**不要**靠它们，首选永远是随包分发的 FFMPEG_FULL。
    r"C:\ffmpeg\bin\ffmpeg.exe",
    r"D:\ffmpeg\bin\ffmpeg.exe",
    r"D:\BaiduNetdiskDownload\Vocal2Midi\ffmpeg.exe",   # 开发机遗留，保留兜底
]


def ffmpeg_has(capability):
    """探测某个 ffmpeg 是否具备某能力（供调用方决定走哪条路）。

    capability:
      "concat"   -> 有 concat demuxer（分段拼接必需）
      "encode"   -> 有任意视频编码器（重编码/转码必需）
    结果按 (路径) 缓存，避免反复起进程。
    """
    import shutil as _sh
    ff = ffmpeg_path()
    if not ff:
        return False
    key = (ff, capability)
    hit = _FF_CAP_CACHE.get(key)
    if hit is not None:
        return hit
    flag = "-demuxers" if capability == "concat" else "-encoders"
    needle = "concat" if capability == "concat" else None
    ok = False
    try:
        import subprocess as _sp
        p = _sp.run([ff, "-hide_banner", flag], capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=30,
                    creationflags=0x08000000)
        txt = (p.stdout or "") + (p.stderr or "")
        if capability == "concat":
            ok = "concat" in txt
        else:
            # 有任意「V.....」行且不是表头，就算有视频编码器
            for line in txt.splitlines():
                s = line.strip()
                if s.startswith("V") and "=" not in s[:3] \
                        and len(s.split()) >= 2:
                    ok = True
                    break
    except Exception:
        ok = False
    _FF_CAP_CACHE[key] = ok
    return ok


_FF_CAP_CACHE = {}


def _which(name):
    """在 PATH 里找可执行文件（不依赖 shutil 的额外行为）。"""
    import shutil as _sh
    return _sh.which(name)


def ffmpeg_path():
    """统一入口：返回可用的 ffmpeg 路径，找不到返回 None。

    解析顺序：
      ① 环境变量 `MUPPET_FFMPEG`（显式指定，供测试/特殊部署）
      ② 随程序分发的 ffmpeg.exe（_HERE 及其 tools/.runtime）
      ③ PATH 里的 ffmpeg
      ④ 常见安装位置（含遗留的借用路径）
    """
    env = os.environ.get("MUPPET_FFMPEG", "").strip()
    if env and os.path.isfile(env):
        return env
    for p in FFMPEG_CANDIDATES:
        if os.path.isfile(p):
            return p
    got = _which("ffmpeg")
    if got:
        return got
    return None


def ffmpeg_mux_args(output_base):
    """给 mux 用的输出格式参数。

    本机精简 ffmpeg 的 mov muxer **不注册 .mp4 扩展名映射**（完整版才会
    自动认），所以必须显式 -f mov。对外统一收在这里，调用方不必再记。
    """
    return ["-f", "mov"] if output_base.lower().endswith(
        (".mp4", ".m4v", ".mov")) else []


# ---------------- 视频编码器选型 ----------------
# v3.7.5 导出提速（实测 1080p 真实工程帧 120 帧换算全片 7171 帧）：
#   mp4v（MPEG-4 Part 2，现状） 43.2 s   1.72 MB   PSNR 37.43 dB
#   avc1 / H264（OpenH264）     25.2 s   6.55 MB   PSNR 35.32 dB
#   X264                         26.4 s   6.55 MB
# 编码是「定格导出」的最大头（animate=0 workers=4 全片 70.7 s，其中
# 合成 CPU 只占 ~20 s，编码 ~43 s -> 61%）。换 avc1 直接省 18 s（-42%）。
#
# **为什么不用本机 ffmpeg 走管道**：本机 ffmpeg 是 --disable-everything
# 精简构建，**没编进任何视频编码器**（实测 -encoders 只有 aac/pcm_*），
# mpeg4/libx264 一律 "Broken pipe"。cv2 自带的 FFmpeg 带 OpenH264，可用。
#
# **体积是硬伤**：avc1 产物 391MB vs mp4v 103MB（+280%）。两者 PSNR 只差
# 2.1 dB —— mp4v 是用**更狠的码率**换体积，画质实际更差。所以换 avc1
# 是「体积 +280% 换速度 -42%」，**不是**无代价的提速。
#
# **因此默认仍是 mp4v**：体积是用户能感知的硬指标（成片要塞进网盘/剪辑
# 工程），不能因为快就偷偷换。提速改为**用户可选**：导出对话框加「编码」
# 一项，默认「兼容（小体积）」= mp4v，选「快速（H.264）」= avc1。
#
# **兜底**：openh264 缺 DLL 时（实测某些环境报
# "Failed to load OpenH264 library: openh264-2.5.0-win64.dll"）
# cv2 会回落到 avc1 tag，仍失败则自动退回 mp4v —— 导出永不因此失败。
_VIDEO_CODECS = ("avc1", "H264", "X264", "mp4v")
_VIDEO_CODEC_CACHE = {}

# 导出对话框的可选编码档：值 = (fourcc, 说明)
VIDEO_ENCODERS = (
    ("mp4v", "兼容（小体积）"),
    ("avc1", "快速（H.264，体积较大）"),
)


def video_encoder_options():
    """本机**真能写**的编码档（逐个探测）。

    探测尺寸用 64x64：实测 16x16 时 OpenH264 直接开不起来（"tag avc1 is
    not supported" + openh264 DLL 缺失告警），但 64x64 起四个 fourcc
    全部可写 —— 用 16x16 会误判成「只有 mp4v 可用」。
    """
    import cv2
    import tempfile
    ok_list = []
    for cc in _VIDEO_CODECS:
        try:
            p = os.path.join(tempfile.gettempdir(), "_vc_probe64_%s.mp4" % cc)
            vw = cv2.VideoWriter(p, cv2.VideoWriter_fourcc(*cc), 5.0, (64, 64))
            ok = vw.isOpened()
            if ok:
                vw.write(np.zeros((64, 64, 3), np.uint8))
            vw.release()
            if ok and os.path.isfile(p) and os.path.getsize(p) > 0:
                ok_list.append(cc)
            with contextlib.suppress(OSError):
                os.remove(p)
        except Exception:
            continue
    return ok_list or ["mp4v"]


def _pick_video_codec(prefer=None):
    """选一个本机真能用的视频 fourcc（探测一次，缓存结果）。

    `prefer` = 用户选的档（"mp4v"/"avc1"）；不可用时自动退回 mp4v。
    探测走 video_encoder_options()（64x64 试写）。
    """
    key = (os.path.abspath(os.curdir), _HERE)
    hit = _VIDEO_CODEC_CACHE.get(key)
    if hit is None:
        hit = video_encoder_options()
        _VIDEO_CODEC_CACHE[key] = hit
    if prefer and prefer in hit:
        return prefer
    # ★ P2-9：默认优先 H.264（avc1）而不是 mp4v。
    #
    # 用户实测：导出出来是 **mpeg4 Simple Profile**，
    # 30 秒 30MB、10 Mbps，同画质 H.264 能省 50~60%。
    #
    # 本机实测（1920x1080 同一帧）：
    #     mp4v  23315 字节
    #     avc1   8948 字节   <- 省 62%
    #
    # 为什么以前默认 mp4v：早期探测用 16x16 时
    # OpenH264 开不起来（见上面 docstring），于是 avc1 被判不可用，
    # 默认就退到了 mp4v。现在探测用 64x64 且分辨率已验到 1080p，
    # avc1 完全可用 —— 默认应该选更省的那个。
    #
    # 保留降级：avc1 不可用（老机器 / 缺 DLL）时仍回到 mp4v。
    for _prefer in ("avc1", "H264", "mp4v"):
        if _prefer in hit:
            return _prefer
    return hit[0]


# ---------------- FFmpeg 硬件编码与透明通道管道（NVENC / PNG RGBA / ProRes 4444） ----------------
# 保留上面的 video_encoder_options() / _pick_video_codec() 为纯 OpenCV 4-char fourcc
# 以确保既有单测（tests/test_p29_codec.py）与老调用方 100% 兼容；
# 新管道编码器独立提供 ffmpeg_pipe_codecs() / all_video_encoder_options() / open_video_writer()。

EXPORT_QUALITY_PRESETS = (
    ("balanced", "均衡（推荐，CQ 22）", 22, 6.0),
    ("high",     "高画质（CQ 18）",     18, 11.0),
    ("max",      "极高画质（CQ 14）",   14, 20.0),
    ("small",    "紧凑（小体积，CQ 28）", 28, 3.0),
)

_QUALITY_CQ_MAP = {k: cq for k, _lbl, cq, _mbps in EXPORT_QUALITY_PRESETS}
_QUALITY_MBPS_MAP = {k: mbps for k, _lbl, _cq, mbps in EXPORT_QUALITY_PRESETS}

PIPE_VIDEO_ENCODERS = (
    ("h264_nvenc", "GPU 硬件加速（H.264 NVENC，最快推荐）"),
    ("hevc_nvenc", "GPU 硬件加速（HEVC H.265，小体积）"),
)

ALPHA_VIDEO_ENCODERS = (
    ("png_alpha",   "无损透明（MOV PNG RGBA，体积适中）"),
    ("prores_4444", "影视透明母版（MOV ProRes 4444，剪辑软件直读）"),
)

_FFMPEG_PIPE_CODEC_CACHE = {}


def _resolve_cq(quality):
    """把画质档位名或数字映射为 NVENC CQ 值（10..36，默认 22）。"""
    if quality is None:
        return 22
    if isinstance(quality, (int, float)):
        return max(10, min(36, int(round(float(quality)))))
    s = str(quality).strip().lower()
    if s in _QUALITY_CQ_MAP:
        return _QUALITY_CQ_MAP[s]
    try:
        return max(10, min(36, int(round(float(s)))))
    except Exception:
        return 22


def estimate_export_size_mb(duration_sec, width, height, fps,
                            codec="h264_nvenc", quality="balanced",
                            with_audio=True):
    """估算导出体积（MB，粗略参考值）。"""
    dur = max(0.0, float(duration_sec or 0.0))
    px_ratio = (max(2, int(width)) * max(2, int(height))) / float(1920 * 1080)
    fps_ratio = max(1.0, float(fps or 30.0)) / 30.0
    cc = str(codec or "h264_nvenc").lower()
    if cc == "png_alpha":
        # 透明立绘 PNG RGBA 序列（大部分透明背景可高压缩，约 45 Mbps @1080p30）
        v_mbps = 45.0 * px_ratio * fps_ratio
    elif cc == "prores_4444":
        # ProRes 4444 约 180 Mbps @1080p30
        v_mbps = 180.0 * px_ratio * fps_ratio
    else:
        base = _QUALITY_MBPS_MAP.get(str(quality or "balanced").lower(), 6.0)
        if cc == "hevc_nvenc":
            base *= 0.68
        elif cc == "mp4v":
            base = max(base * 1.4, 8.5)
        elif cc in ("avc1", "h264", "x264"):
            base = max(base * 1.15, 7.0)
        v_mbps = base * px_ratio * (fps_ratio ** 0.75)
    a_mbps = 0.192 if with_audio else 0.0
    return round((v_mbps + a_mbps) * dur / 8.0, 1)


class FFmpegPipeWriter(object):
    """通过 FFmpeg stdin 原始帧管道写视频（支持 NVENC 硬件编码与 RGBA 透明通道）。

    接口对齐 cv2.VideoWriter（isOpened / write / release），并声明：
      · accepts_rgb  = True（免一次 RGB->BGR 转换）
      · accepts_rgba = True/False（透明模式下直接吃 4 通道 RGBA）
    后台守护线程持续排空 stderr，避免长视频导出时因 stderr 64KB 缓冲满而死锁。
    """

    def __init__(self, path, codec, fps, size, quality="balanced", alpha=False):
        self.path = str(path)
        self.codec = str(codec or ("png_alpha" if alpha else "h264_nvenc")).lower()
        self.fps = float(fps or 30.0)
        self.width, self.height = int(size[0]), int(size[1])
        self.quality = quality
        self.alpha = bool(alpha or self.codec in ("png_alpha", "prores_4444"))
        self.accepts_rgb = True
        self.accepts_rgba = self.alpha
        self.frames_written = 0
        self.returncode = None
        self.last_error = ""
        self._proc = None
        self._stderr_lines = deque(maxlen=40)
        self._stderr_thread = None
        self._closed = False
        self._start()

    def _build_cmd(self, ff):
        W, H = self.width, self.height
        in_pix = "rgba" if self.alpha else "rgb24"
        cmd = [
            ff, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "rawvideo", "-vcodec", "rawvideo",
            "-pix_fmt", in_pix,
            "-s", "%dx%d" % (W, H),
            "-r", "%.6f" % self.fps,
            "-i", "pipe:0",
        ]
        cq = _resolve_cq(self.quality)
        ext = os.path.splitext(self.path)[1].lower()
        if self.codec == "h264_nvenc":
            cmd += [
                "-c:v", "h264_nvenc", "-preset", "p4",
                "-rc", "vbr", "-cq", str(cq), "-b:v", "0",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                "-f", "mov" if ext == ".mov" else "mp4",
                self.path,
            ]
        elif self.codec == "hevc_nvenc":
            cmd += [
                "-c:v", "hevc_nvenc", "-preset", "p4",
                "-rc", "vbr", "-cq", str(cq), "-b:v", "0",
                "-pix_fmt", "yuv420p", "-tag:v", "hvc1", "-movflags", "+faststart",
                "-f", "mov" if ext == ".mov" else "mp4",
                self.path,
            ]
        elif self.codec == "prores_4444":
            cmd += [
                "-c:v", "prores_ks", "-profile:v", "4444",
                "-pix_fmt", "yuva444p10le",
                "-f", "mov", self.path,
            ]
        elif self.codec == "png_alpha":
            cmd += [
                "-c:v", "png", "-pix_fmt", "rgba",
                "-f", "mov", self.path,
            ]
        else:
            raise ValueError("unsupported FFmpegPipeWriter codec: %r" % (self.codec,))
        return cmd

    def _start(self):
        ff = ffmpeg_path()
        if not ff:
            self.last_error = "未找到 ffmpeg"
            return
        try:
            cmd = self._build_cmd(ff)
            _flags = 0x08000000 if os.name == "nt" else 0
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                bufsize=1024 * 1024 * 4,
                creationflags=_flags,
            )

            def _drain():
                try:
                    for raw in iter(self._proc.stderr.readline, b""):
                        line = raw.decode("utf-8", "replace").strip()
                        if line:
                            self._stderr_lines.append(line)
                except Exception:
                    pass

            self._stderr_thread = threading.Thread(
                target=_drain, name="ffpipe-err", daemon=True)
            self._stderr_thread.start()
        except Exception as e:
            self.last_error = repr(e)
            self._proc = None

    def isOpened(self):
        return (self._proc is not None and not self._closed
                and self._proc.poll() is None)

    def write(self, frame):
        if not self.isOpened():
            return False
        try:
            arr = np.asarray(frame)
            if arr.dtype != np.uint8:
                arr = np.clip(arr, 0, 255).astype(np.uint8)
            if self.alpha:
                if arr.ndim == 3 and arr.shape[2] == 3:
                    a = np.full(arr.shape[:2] + (1,), 255, np.uint8)
                    arr = np.concatenate([arr, a], axis=2)
                elif arr.ndim != 3 or arr.shape[2] != 4:
                    self.last_error = "alpha 模式需要 4 通道 RGBA 帧"
                    return False
            else:
                if arr.ndim == 3 and arr.shape[2] == 4:
                    arr = arr[..., :3]
                elif arr.ndim != 3 or arr.shape[2] != 3:
                    self.last_error = "需要 3 通道 RGB 帧"
                    return False
            arr = np.ascontiguousarray(arr)
            self._proc.stdin.write(memoryview(arr))
            self.frames_written += 1
            return True
        except Exception as e:
            self.last_error = repr(e)
            return False

    def release(self):
        if self._closed:
            return
        self._closed = True
        p = self._proc
        if p is None:
            return
        with contextlib.suppress(Exception):
            if p.stdin:
                p.stdin.flush()
                p.stdin.close()
        try:
            p.wait(timeout=180)
        except Exception:
            with contextlib.suppress(Exception):
                p.kill()
                p.wait(timeout=5)
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=2.0)
        self.returncode = p.returncode
        if self._stderr_lines and (self.returncode not in (0, None)):
            self.last_error = self._stderr_lines[-1][:200]


def ffmpeg_pipe_codecs():
    """探测本机 ffmpeg 真正可用的管道编码器（结果缓存）。"""
    ff = ffmpeg_path()
    if not ff:
        return []
    hit = _FFMPEG_PIPE_CODEC_CACHE.get(ff)
    if hit is not None:
        return list(hit)
    avail = []
    try:
        _flags = 0x08000000 if os.name == "nt" else 0
        r = subprocess.run(
            [ff, "-hide_banner", "-encoders"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
            creationflags=_flags,
        )
        enc_txt = (r.stdout or "") + "\n" + (r.stderr or "")
    except Exception:
        enc_txt = ""

    # 1) 硬件编码器必须真实试写 1 帧 256x256（NVENC 硬件最小宽高限制 >=145px，
    #    64x64 会被驱动拒收；同时防止无 NVIDIA 显卡/驱动过旧误报）
    for cc in ("h264_nvenc", "hevc_nvenc"):
        if cc not in enc_txt:
            continue
        tmp_p = os.path.join(
            tempfile.gettempdir(), "_ffpipe_probe_%s.mp4" % cc)
        try:
            w = FFmpegPipeWriter(tmp_p, cc, 30.0, (256, 256), quality="balanced")
            ok = w.isOpened() and w.write(np.zeros((256, 256, 3), np.uint8))
            w.release()
            if (ok and w.returncode == 0
                    and os.path.isfile(tmp_p) and os.path.getsize(tmp_p) > 0):
                avail.append(cc)
        except Exception:
            pass
        finally:
            with contextlib.suppress(OSError):
                os.remove(tmp_p)

    # 2) 软件透明编码器（只要编进 ffmpeg 就稳定可用）
    if " png " in enc_txt:
        avail.append("png_alpha")
    if " prores_ks " in enc_txt:
        avail.append("prores_4444")

    _FFMPEG_PIPE_CODEC_CACHE[ff] = list(avail)
    return avail


def all_video_encoder_options():
    """导出对话框完整视频编码列表：[(code, label), ...]，优先 GPU NVENC，再列 CPU 档。"""
    out = []
    pipe_ok = set(ffmpeg_pipe_codecs())
    for cc, lbl in PIPE_VIDEO_ENCODERS:
        if cc in pipe_ok:
            out.append((cc, lbl))
    cv_ok = set(video_encoder_options())
    for cc, lbl in VIDEO_ENCODERS:
        if cc in cv_ok:
            out.append((cc, lbl))
    return out or [("mp4v", "兼容（小体积）")]


def open_video_writer(path, codec, fps, size, quality="balanced", alpha=False):
    """统一创建视频写入器：透明模式/NVENC 走 FFmpegPipeWriter，其余走 cv2.VideoWriter，失败自动兜底。"""
    import cv2
    W, H = int(size[0]), int(size[1])
    req = str(codec).lower() if codec else ""
    pipe_ok = set(ffmpeg_pipe_codecs())

    if alpha or req in ("png_alpha", "prores_4444"):
        cc = req if req in ("png_alpha", "prores_4444") else "png_alpha"
        if cc not in pipe_ok:
            cc = "png_alpha" if "png_alpha" in pipe_ok else (
                "prores_4444" if "prores_4444" in pipe_ok else "")
        if cc:
            w = FFmpegPipeWriter(path, cc, fps, (W, H), quality=quality, alpha=True)
            if w.isOpened():
                return w
        return None

    # 未指定 codec（自动）：本机有 h264_nvenc 优先用 GPU 硬件编码（免 OpenH264 缺 DLL 报错）
    if not req and "h264_nvenc" in pipe_ok:
        w = FFmpegPipeWriter(path, "h264_nvenc", fps, (W, H), quality=quality, alpha=False)
        if w.isOpened():
            return w

    if req in ("h264_nvenc", "hevc_nvenc") and req in pipe_ok:
        w = FFmpegPipeWriter(path, req, fps, (W, H), quality=quality, alpha=False)
        if w.isOpened():
            return w

    # 回退 OpenCV VideoWriter（保留原兼容与 mp4v 兜底链）
    cv_req = req if req in _VIDEO_CODECS else None
    vw = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*_pick_video_codec(cv_req)),
                         fps, (W, H))
    if not vw.isOpened():
        vw = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), fps, (W, H))
    return vw if vw.isOpened() else None




# ---------------- 单帧合成 ----------------
# v3.5.8 并行正确性：模块级缓存在多线程合成下共享（帧级并行 & bg∥fig
# 双线程），结构操作（LRU 淘汰 / clear / 写入）必须持锁——只在读写字典
# 结构时持锁，重计算与大数组运算都在锁外，不损失并行度。
_CACHE_LOCK = threading.RLock()

# v3.8.2（剧本创作实测：workers=4 概率性「爆脸」，workers=1 正常）：
# **取帧状态锁** —— 保护 FrameSource 上那批可变字段。
#
# 背景：SourceManager 按路径缓存，同一路径永远返回**同一个** source 对象
# （必须如此，否则每帧重建 L2D 视图）。而 PuppetSource 带可变状态：
#     set_preset(motion, expression)  -> 写 self._motion_id / _expression_id
#     src._lip_vals / _lip_gain       -> 写口型
#     frame(t)                        -> 读上述字段
# compose_frame 里的三步裸调用在多 worker 下是读改写竞态：
#     线程A set_preset("smile01") -> 线程B set_preset("idle01")
#     -> 线程A frame() 用 smile01 的 clip 参数渲染出 idle01 的动作
# 立绘本体与动作来自不同 clip，`_paste_prep` 拿到尺寸/内容错配的位图，
# `s0=min(W/w,H/h)` 算出异常缩放 -> 画面出现「一块矩形被放大糊住」。
#
# 锁只在「设状态 + 取一帧」这一小段持有，不含 resize/paste 等重活，
# 对并行度影响有限（实测待验）。

class _PerSourceLocks(object):
    """按 source 对象分派的取帧锁（v3.11.27）。

    ## 为什么要改

    原来只有一把全局 `_FRAME_STATE_LOCK`，所以**所有**素材的
    「set_preset + frame」都串行。预览一帧里有 3 个立绘，各自是不同
    模型（不同 Node 进程），实测：

        串行取帧   30.96 ms
        并行取帧   18.10 ms   （1.71x，像素逐帧一致 mean_diff=0）

    全局锁把这个收益完全吃掉了。

    ## 为什么可以按对象拆

    竞态的根源是「**同一个** source 对象被两个线程同时改状态」：
    SourceManager 按路径缓存，同一路径永远返回同一个对象，而
    PuppetSource 的 motion/expression/lip 是它的可变字段。

    所以真正的互斥粒度是**对象**，不是全局：
      · 同一个模型的两个 clip -> 必须串行（否则爆脸）
      · 不同模型 -> 各自独立，可并行

    ## 语义保持

    `with lock_for(src):` 与原来的 `with _FRAME_STATE_LOCK:` 等价 ——
    同一把锁保护同一个对象，跨对象互不阻塞。锁对象按 id 缓存，
    并持有强引用防 id 复用（否则 A 的锁被 B 拿到，反而互相踩）。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._map = {}          # id(src) -> (src, RLock)

    def lock_for(self, src):
        k = id(src)
        with self._lock:
            ent = self._map.get(k)
            if ent is not None and ent[0] is src:
                return ent[1]
            lk = threading.RLock()
            self._map[k] = (src, lk)
            # 兜底上限：极端情况下别让字典无限涨
            if len(self._map) > 256:
                for old_k in list(self._map)[:64]:
                    self._map.pop(old_k, None)
            return lk

    def clear(self):
        with self._lock:
            self._map.clear()


_SOURCE_LOCKS = _PerSourceLocks()
_FRAME_STATE_LOCK = threading.RLock()

_BG_CACHE = {}

# v3.5.8（task-74）：bg∥fig 双线程池（模块级复用，避免逐帧建线程；
# 导出进程生命周期内 2 worker 常驻，成本可忽略）
_FX_POOL = None


def _fx_pool():
    global _FX_POOL
    if _FX_POOL is None:
        from concurrent.futures import ThreadPoolExecutor
        _nw = max(8, min(16, (os.cpu_count() or 4)))
        _FX_POOL = ThreadPoolExecutor(max_workers=_nw,
                                      thread_name_prefix="mfx")
    return _FX_POOL


# v3.5.8（task-74）：层结果缓存——"静态输入 + 非时变滤镜"时整层滤镜
# 输出逐帧相同，缓存后 bg/fig pass 只剩一次 copy（10ms 级）。
# 拦截口径 = **时变算子黑名单**（读 ctx.t/seed 的四个）；其余键无论
# 导出链是否消费都不影响"同参数同输出"，放行并把参数值计入签名（值变即
# 键变，正确性自洽）。
# v3.8.0：bevel*（边缘光）已在导出链实现（见 _fx_bevel），它只依赖 alpha
# 轮廓与参数、不依赖时间，因此不必进黑名单——但前提是**同一 fig 层的
# alpha 轮廓稳定**（静态立绘成立；逐帧动画立绘本来就逐帧不同，签名里
# 有帧号兜底）。
_FX_TIMEVARYING_KEYS = frozenset({
    "glitchFilm", "rgbFilm", "noise", "oldFilm",
})
_BG_FX_CACHE = {}
_FIG_FX_CACHE = {}
# v3.5.8：上限 4 + LRU 淘汰（clear 全弃在多签名场景交替 thrash——
# 真实工程 4 个时刻 4 种背景+2 种 fig 滤镜签名，2 上限永远未命中）
_FX_CACHE_MAX = _FX_CACHE_BASE = 4
_CACHE_BUDGET_MB = 256        # bg+fig 两层缓存合计真实字节上限
_PASTE_BUDGET_MB = 192        # 贴层缓存（每条同时钉住源图 + prep）


def _entry_bytes(v):
    """缓存条目的实际占用：单层数组，或 (源图, prep) 两份。"""
    if isinstance(v, tuple): return sum(getattr(a, "nbytes", 0) for a in v)
    return getattr(v, "nbytes", 0)


def _cache_shrink(cache, budget_bytes, keep=1):
    """按**实际 nbytes**淘汰最旧条目（条数上限只是下限，内存才是硬账）。

    为什么必须按字节：1080p 一份 fig 层 W*H*4=8.3MB、bg 层 W*H*3=6.2MB，
    而贴层缓存一条是 (源图, prep) **两份**数组。实测 workers=8 时按条数
    兜底会放到 718MB 峰值，改按字节后压回预算内——宁可退回 miss 重算，
    也不让导出把机器压进交换分区（那样比 miss 慢得多）。"""
    if budget_bytes <= 0: return
    while len(cache) > keep:
        tot = sum(_entry_bytes(v) for v in cache.values())
        if tot <= budget_bytes: break
        cache.pop(next(iter(cache)), None)


def tune_cache_capacity(workers):
    """帧级并行导出前按线程数定层缓存容量，返回实际生效的 (fx, paste)。

    **为什么容量必须随线程数走**：立绘层缓存键含 `id(img)`、贴层缓存键同
    样（`id` 复用串帧的教训见 _paste_rgba 注释，值里持强引用 + `is` 校验是
    必须的，不能改成按内容去重）。而每个合成线程各有独立 SourceManager，同
    一素材在 N 个线程里就是 N 个不同对象 → **同时在用的键数随 N 线性增长**。
    固定 cap=4 是串行时代调的：workers=8 时任一线程刚写入就被别人逐出，
    立绘层 100% 未命中、每帧重算整层滤镜。60s 真实切片实测：
        w=4  94.3fps（fig 层 1544 命中 / 4 miss，4 线程刚好压线）
        w=8  18.7fps（fig 层 0 命中 / 1548 miss —— 全灭）
        w=8 把 cap 提到 20 → 106.7fps（5.7x，缺陷坐实在容量，不在 cv2）
    背景层缓存按 (路径+mtime+布局) 建键、能跨线程复用，所以不受影响——
    这正是「键里带对象地址的那些才需要扩容」的对照证据。

    扩容不是无限放大：条数下限取 2×线程数，**实际驻留由 _cache_shrink 按
    真实字节砍**（bg+fig 合计 _CACHE_BUDGET_MB、贴层 _PASTE_BUDGET_MB）。
    实测 1080p workers=8 按条数兜底放到 718MB 峰值，按字节兜底后压回
    预算内；4K 会先被字节砍到几条，宁可 miss 也不换页。"""
    try:
        nw = max(1, int(workers))
    except (TypeError, ValueError):
        return _FX_CACHE_MAX, _PASTE_CACHE_MAX
    cap_fx = max(_FX_CACHE_BASE, 2 * nw)
    cap_p = max(_PASTE_CACHE_BASE, 2 * nw)
    globals()["_FX_CACHE_MAX"] = cap_fx
    globals()["_PASTE_CACHE_MAX"] = cap_p
    return cap_fx, cap_p


def _fx_sig(p):
    """滤镜参数字典 -> 可哈希签名；None = 不可缓存（空/含时变算子）。"""
    if not p: return None
    ks = []
    for k, v in p.items():
        if k in _FX_TIMEVARYING_KEYS: return None
        try:
            ks.append((k, round(float(v), 6)))
        except (TypeError, ValueError):
            ks.append((k, str(v)))
    return tuple(sorted(ks))


def _fx_cache_put(cache, key, layer):
    # LRU：命中/新写入都移到队尾，超限弃最旧（不整体 clear）
    with _CACHE_LOCK:
        cache.pop(key, None)
        while len(cache) >= _FX_CACHE_MAX:
            cache.pop(next(iter(cache)), None)
        cache[key] = layer.copy()
        _fx_budget_shrink()


def _fx_budget_shrink():
    """bg+fig 两份层缓存**合计**不超 _CACHE_BUDGET_MB（调用方须持锁）。

    条数上限保证 N 个线程的键能同时驻留，字节上限保证不把机器压进换页——
    两者缺一不可：只给条数，workers=8 实测峰值 718MB；只给字节，8 线程
    互相逐出回到 18.7fps。逐出顺序取条目多的那边（并列取 fig，它单份更大，
    先弃它省得多）。"""
    budget = _CACHE_BUDGET_MB * 1048576
    while len(_BG_FX_CACHE) + len(_FIG_FX_CACHE) > 2:
        tot = (sum(_entry_bytes(v) for v in _BG_FX_CACHE.values())
               + sum(_entry_bytes(v) for v in _FIG_FX_CACHE.values()))
        if tot <= budget: break
        if len(_FIG_FX_CACHE) >= len(_BG_FX_CACHE) and _FIG_FX_CACHE:
            _FIG_FX_CACHE.pop(next(iter(_FIG_FX_CACHE)), None)
        elif _BG_FX_CACHE: _BG_FX_CACHE.pop(next(iter(_BG_FX_CACHE)), None)
        else: _FIG_FX_CACHE.pop(next(iter(_FIG_FX_CACHE)), None)


def _fx_cache_get(cache, key):
    """线程安全取缓存层（返回内部数组引用，调用方只读、需要写就 copy）。"""
    with _CACHE_LOCK:
        return cache.get(key)


def _fx_cache_clear():
    with _CACHE_LOCK:
        _BG_FX_CACHE.clear()
        _FIG_FX_CACHE.clear()


def _bg_cache_key(jobs, W, H, t=None):
    """静态背景缓存键（仅 image 源：路径+mtime+布局+alpha+滤镜+画布尺寸）。
    视频/puppet 源逐帧变化，一律不缓存。

    v3.11.14：**键里必须带 alpha**。背景淡入淡出时 lay["alpha"] 逐帧变化，
    不进键的话第一次算出的半透明层会被整段复用，表现为「淡入过程停在
    初始透明度上」（与 _paste_rgba 的 _fa_key 是同一类坑）。

    ★ v3.11.1：**键里必须带 filter**（同一类坑，第二个实例）。
    clip["filter"] 进导出后，同一张背景图配不同滤镜会得到不同画面；
    键里不带 filter 就会「第一个滤镜的结果被后面所有滤镜复用」，
    表现为「换滤镜没反应」。用参数的稳定 json 串做键。
    """
    ks = []
    for _job in jobs:
        # v3.11.1：bg_jobs 现在可能带第 4 位 clip（取 filter 用），
        # 用索引取前三位，兼容 3 元组与 4 元组。
        img, lay = _job[0], _job[1]
        srcd = _job[2] if len(_job) > 2 else None
        _clp = _job[3] if len(_job) > 3 else None
        if not isinstance(srcd, dict) or srcd.get("kind") != "image": return None
        pth = str(srcd.get("path") or "")
        try:
            mt = os.path.getmtime(pth)
        except OSError:
            return None
        _fa_key = None
        _fa_v = lay.get("alpha")
        if _fa_v is not None:
            try:
                _fa_v = float(_fa_v)
                if _fa_v < 0.999:
                    _fa_key = round(max(0.0, _fa_v), 3)
            except (TypeError, ValueError):
                _fa_key = None
        # 滤镜签名（无滤镜 -> None，保证老行为键完全不变）
        _fk = None
        _fp = _clip_filter_params(_clp, t)
        if _fp:
            try:
                import json as _js
                _fk = _js.dumps(_fp, sort_keys=True, ensure_ascii=False)
            except Exception:
                _fk = str(sorted(_fp.items()))
        # ★ 2026-12-19：focus_blur 也要进键（与 alpha/filter 同一类坑）。
        #
        # `_BG_CACHE` 按这个键缓存「背景层贴好但未滤镜」的快照；不带
        # focus_blur 时，第一次算出的「无聚焦」快照会被后续带聚焦的帧
        # 直接复用 → 背景聚焦（景深）看起来完全无效。
        _fb_key = None
        _fb_v = lay.get("focus_blur")
        if _fb_v is not None:
            try:
                _fb_v = float(_fb_v)
                if _fb_v > 0.05:
                    _fb_key = round(_fb_v, 3)
            except (TypeError, ValueError):
                _fb_key = None
        ks.append((os.path.normpath(pth), round(mt, 3),
                   round(float(lay["x"]), 4), round(float(lay["y"]), 4),
                   round(float(lay["scale"]), 5), round(float(lay["rot"]), 3),
                   bool(lay.get("cover")), img.shape[:2], _fa_key, _fk,
                   _fb_key))
    return (W, H, tuple(ks))


def _paste_bg_layer(bgc, jobs, W, H, t=None):
    """bg_jobs 贴满背景层（v3.5.7：image 源的贴底结果按键缓存，跳过
    每帧重复的 resize+blend；滤镜在 bgc 副本上就地改，不污染缓存）。"""
    if not jobs: return
    key = _bg_cache_key(jobs, W, H, t)
    if key is not None:
        with _CACHE_LOCK:
            cached = _BG_CACHE.get(key)
        if cached is not None:
            bgc[...] = cached
            return
    for _bj in jobs:
        # v3.11.1：bg_jobs 可能带第 4 位 clip（取 filter 用），
        # 用索引取前两位，兼容 3 元组 / 4 元组。
        paste_layer(bgc, _bj[0], _bj[1])
    if key is not None:
        # v3.5.8：LRU@4（原 clear@2——与 _BG_FX_CACHE 上限对齐，多背景
        # 工程不再互相踢废；fx_map 9-5/9-6 的 len==1/2 断言兼容）
        with _CACHE_LOCK:
            _BG_CACHE.pop(key, None)
            while len(_BG_CACHE) >= 4:
                _BG_CACHE.pop(next(iter(_BG_CACHE)), None)
            # paste_layer 写入的本就是 0..255 整数，缓存存 uint8（6.2MB vs float32 24.9MB）
            _BG_CACHE[key] = bgc.astype(np.uint8) if bgc.dtype != np.uint8 else bgc.copy()


def _frame_of_clip(clip, t, src_get, tr=None, proj=None, aid=None):
    """取某个 clip 在时刻 t 的素材帧（与合成主路径同一套取帧语义）。

    转场要同时取「旧片段 / 新片段」两帧，所以把主循环里那段取帧逻辑
    （set_preset / 口型序列 / src_in 兜底）抽出来复用，避免两处走样。
    失败返回 (None, None)（调用方跳过该层，转场降级为单层）。

    v3.8.2：**整段包在取帧锁里**（见 SourceManager.frame_of 的说明）。
    这里不能只调 frame_of —— 它还要设口型，而口型也是可变状态。
    """
    try:
        src = src_get(clip["source"])
        # ★ v3.11.27：锁按**源对象**分派（不同模型可并行取帧）。
        # 同一模型的两个 clip 仍然互斥 -> 爆脸防护不变。
        with _SOURCE_LOCKS.lock_for(src):
            setp = getattr(src, "set_preset", None)
            if callable(setp):
                setp(clip.get("motion", ""), clip.get("expression", ""))
            if hasattr(src, "_lip_vals"):
                # 口型序列需要 proj（按工程算包络）；没传就跳过（背景层本来
                # 也没有口型，这里只是保持与主路径同构，避免属性缺省报错）。
                if proj is not None:
                    _lip, _gain, _lipo = _lip_seq_for(proj, clip, aid, tr)
                    src._lip_vals = _lip
                    src._lip_gain = _gain
                    src._lip_tag = _lip_tag_of(clip)
            img = src.frame(max(0.0, t - float(clip["start"])
                                + float(clip.get("src_in") or 0.0)))
    except Exception as _e:
        # v3.8.3：转场取帧失败也留痕（原来是彻底静默的）
        _frame_error_note(clip, _e, where="_frame_of_clip")
        return None, None
    if img is None or getattr(img, "size", 0) == 0:
        return None, None
    return img, src


def _bg_layer(proj, clip, t, src_get, H, W, tr=None, aid=None):
    """把单个背景 clip 画成独立一层 RGB（黑底），供转场混合。

    为什么要独立层：交叉渐变需要「旧背景整帧」和「新背景整帧」两个**完整
    画面**再按权重相加，不能直接把新片段 over 到画布上（那样旧背景已经
    被覆盖，拿不回来）。
    """
    img, _src = _frame_of_clip(clip, t, src_get, tr, proj, aid)
    if img is None:
        return None
    # v3.11.1：传**绝对时刻**，让 layout 关键帧（x/y/scale/rot）真正生效。
    # 原来写 `V.layout_at(clip)` 不传 t -> 永远拿静态布局 ->
    # 大小/位置/旋转动画在成片里完全不生效（不报错，极难发现）。
    lay = V.layout_at_abs(clip, t)
    layc = dict(lay)
    layc["cover"] = True          # 背景层恒为铺满语义（与 BG 轨一致）
    layer = np.zeros((H, W, 3), np.uint8)
    try:
        paste_layer(layer, img, layc)
    except Exception:
        return None
    return layer


def _bg_layer_xform(proj, clip, t, src_get, H, W, tr, aid, dx=0.0, dy=0.0,
                    scale=1.0, blur=0.0):
    """把背景 clip 画成一层，可带位移/缩放/模糊（v3.7.2 五类转场用）。

    返回 (rgb, mask)：mask 是 uint8 0/255 的**有效区域**（位移/缩放后真正
    有画面的地方）。为什么要 mask：平移会在边缘露出黑底，若把黑底也当
    「不透明」去覆盖旧层，转场一开始整屏就是黑的（实测滑入起点均值 0.0）。
    合成端用 mask 决定「这里该不该让新层盖住旧层」。

    与 _bg_layer 的区别：那一版是「原样铺满」，这一版按转场需要额外做
    仿射（位移+缩放）与高斯模糊。全都在**层内**完成，不影响其它轨道。
    """
    img, _src = _frame_of_clip(clip, t, src_get, tr, proj, aid)
    if img is None:
        return None, None
    # v3.11.1：传绝对时刻（同 _bg_layer 的理由）
    lay = V.layout_at_abs(clip, t)
    layc = dict(lay)
    layc["cover"] = True
    base = np.zeros((H, W, 3), np.uint8)
    try:
        paste_layer(base, img, layc)
    except Exception:
        return None, None
    import cv2
    need = (abs(dx) > 0.5 or abs(dy) > 0.5 or abs(scale - 1.0) > 1e-3
            or blur > 0.05)
    if not need:
        valid = np.full((H, W), 255, np.uint8)
        return base, valid
    # 与 rgb 用**同一个**仿射矩阵，掩码才能严格对齐
    if abs(scale - 1.0) > 1e-3:
        M = cv2.getRotationMatrix2D((W / 2.0, H / 2.0), 0.0, float(scale))
        M[0, 2] += dx
        M[1, 2] += dy
    else:
        M = np.array([[1.0, 0.0, float(dx)], [0.0, 1.0, float(dy)]],
                     np.float32)
    out = cv2.warpAffine(base, M, (W, H), flags=cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_CONSTANT,
                         borderValue=(0, 0, 0))
    # 掩码：整幅白图按同一矩阵 warp，抗锯齿边缘 >=128 视为有效
    src_mask = np.full((H, W), 255, np.uint8)
    wrp = cv2.warpAffine(src_mask, M, (W, H), flags=cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    valid = np.where(wrp >= 128, 255, 0).astype(np.uint8)
    if blur > 0.05:
        k = int(round(float(blur) * 2)) | 1
        k = max(3, min(121, k))
        out = cv2.GaussianBlur(out, (k, k), 0)
        # 模糊会让边缘「渗」进透明区，掩码同步柔化，避免硬接缝
        valid = cv2.GaussianBlur(valid, (k, k), 0)
    return np.ascontiguousarray(out), valid


def _bg_layer_filtered(layer, layer_fx, layer_fx_alt=None, mix=1.0):
    """把一层（uint8 RGB）过滤镜链，返回 float32（已裁到 0..255）。

    v3.7.6：滤镜分层路径下的转场要用 —— 两层**各自**过滤镜链再混合，
    结果才等于「单层画面过滤镜」，转场期间色彩不会跳变。

    v3.7.13 `layer_fx_alt` + `mix`：给同一层算两套滤镜结果并像素级混合
    （mix=0 用 layer_fx，mix=1 用 layer_fx_alt）。为什么要两套结果混合
    而不是插值滤镜参数：工程滤镜是**串联管线**（color 矩阵/gamma/bloom），
    数值插值毫无意义，但对两套**结果**做像素级 lerp 是良定义的。

    用途：场景转场时 B 层从前场景滤镜渐变到自己的滤镜，避免滤镜在边界
    硬切造成「黑一下」（实测 t=54.05 亮度 108→57，新滤镜 brightness
    0.68 vs 旧 0.88 是主因之一）。
    """
    if layer is None:
        return None
    base = layer.astype(np.float32)
    if layer_fx is None and layer_fx_alt is None:
        return base
    if layer_fx_alt is None or mix >= 1.0:
        out = base.copy()
        if layer_fx_alt is not None and mix >= 1.0:
            layer_fx_alt(out)
        elif layer_fx is not None:
            layer_fx(out)
        np.clip(out, 0, 255, out=out)
        return out
    if mix <= 0.0:
        out = base.copy()
        if layer_fx is not None:
            layer_fx(out)
        np.clip(out, 0, 255, out=out)
        return out
    a = base.copy()
    b = base.copy()
    if layer_fx is not None:
        layer_fx(a)
    if layer_fx_alt is not None:
        layer_fx_alt(b)
    np.clip(a, 0, 255, out=a)
    np.clip(b, 0, 255, out=b)
    return a * (1.0 - mix) + b * mix


def _compose_bg_motion(canvas, proj, t, aid, tr, mo, src_get, H, W,
                       layer_fx=None, layer_fx_prev=None, layer_fx_next=None):
    """按 motion() 指令组装背景两层（v3.7.2）。

    支持：交叉渐变 / 左·右·底滑入 / 推拉 / 模糊 / 冲击波（黑场已下线）。
    两层各按自己的 alpha/位移/缩放/模糊画好，再按 alpha 叠起来。
    返回 True=已接管背景层，False=没做成（调用方回落原路径）。

    v3.7.6 `layer_fx`：可选的「单层滤镜回调」（接收 float32 RGB 数组就地
    修改）。滤镜分层路径（有 setTransform 时）传它进来，让这里的五种
    转场在滤镜路径下同样成立，且两层用的是同一条滤镜链。

    v3.7.12 `layer_fx_prev/next`：**每层用自己场景的滤镜**。
    用户要求「前场景不变、后场景 alpha 渐大盖住前场景」—— 前场景必须
    保持它自己的滤镜原样；后场景带着它自己的滤镜渐入。旧实现两层共用
    t 时刻的滤镜，而滤镜在场景边界突变（实测 0.68→0.88），导致转场前半
    新场景被旧暗滤镜压暗、中点突然变亮（闪一下）。传了 prev/next 时
    优先于 layer_fx。
    """
    import bg_transition as BT
    wins = BT.plan(proj, aid)
    pc = nc = None
    t0, t1 = mo["window"]
    for (a0, a1, a, b) in wins:
        if abs(a0 - t0) < 1e-9 and abs(a1 - t1) < 1e-9:
            pc, nc = a, b
            break
    if pc is None:
        return False
    A = None
    A_valid = None
    if mo["a_present"] and mo["a_alpha"] > 1e-4:
        A, A_valid = _bg_layer_xform(proj, pc, t, src_get, H, W, tr, aid,
                                     mo["a_dx"], mo["a_dy"], mo["a_scale"],
                                     mo["a_blur"])
    B = None
    B_valid = None
    if mo["b_present"] and mo["b_alpha"] > 1e-4:
        B, B_valid = _bg_layer_xform(proj, nc, t, src_get, H, W, tr, aid,
                                     mo["b_dx"], mo["b_dy"], mo["b_scale"],
                                     mo["b_blur"])
    if A is None and B is None:
        # v3.7.16：黑场已移除。两层同时为空 = 转场窗口起点（b_alpha=0）
        # 或取帧失败 —— 返回 False 让调用方回落原路径，**不要涂黑**
        # （涂黑会造成一闪，正是用户报的那个闪烁）。
        return False
    # v3.7.15（最终）：B 层滤镜**随 alpha 一起渐变**（前场景滤镜 → 自己的
    # 滤镜），窗口结束时 B 已是自己的滤镜，不会出现「窗口一结束就跳暗」。
    # 前层 A 始终保持自己的滤镜原样（用户要求「前场景不变」）。
    #
    # 教训：v3.7.14 试过「B 全程用前滤镜」，结果窗口结束 82.6→57.4 跳变
    # 25（新场景滤镜突然生效），比渐变版更糟。必须让滤镜在窗口内走完。
    _fx_a = layer_fx_prev if layer_fx_prev is not None else layer_fx
    _fx_b_to = layer_fx_next if layer_fx_next is not None else layer_fx
    # 滤镜渐变比 alpha **提前完成**（raw≈0.75 时就到新滤镜），这样转场
    # 窗口结束时 B 的滤镜早已稳定，不会在窗口边界出现「滤镜突然生效」
    # 的亮度跳变。剩余 25% 窗口里 A 已被 B 完全盖住，看不到差异。
    _mix = min(1.0, float(mo.get("raw", 1.0)) / 0.75)
    A = _bg_layer_filtered(A, _fx_a)
    B = _bg_layer_filtered(B, _fx_a, _fx_b_to, _mix)
    if A is None:
        # 只有新层：按 alpha 与「有效区域」压暗（外部保持黑）
        canvas[...] = (B.astype(np.float32) * mo["b_alpha"]).astype(np.uint8)
        return True
    if B is None:
        canvas[...] = (A.astype(np.float32) * mo["a_alpha"]).astype(np.uint8)
        return True
    # v3.7.2 两层合成（用 mask 决定覆盖范围）：
    #   滑入/推拉/冲击波这类几何转场，新层是「盖上去」的 —— 但平移后边缘
    #   露出的黑底**不能**当不透明去盖旧层，否则转场起点整屏全黑（实测
    #   slide 起点均值 0.0）。所以用 B_valid 做覆盖掩码：
    #       out = A*a_alpha*(1-ab) + B*ab        （B 有效处）
    #       out = A*a_alpha                       （B 无效处）
    aa = float(mo["a_alpha"])
    ab = float(mo["b_alpha"])
    if B_valid is None:
        B_valid = np.full((H, W), 255, np.uint8)
    m = (B_valid.astype(np.float32) / 255.0) * ab      # 实际覆盖强度 0..1
    m3 = m[..., None]
    out = (A.astype(np.float32) * aa * (1.0 - m3)
           + B.astype(np.float32) * m3)
    canvas[...] = np.clip(out, 0, 255).astype(np.uint8)
    return True


def _draw_bg_transition(canvas, proj, t, aid, tr, bg_tr, src_get, H, W):
    """在背景层上做转场：交叉渐变（v3.7.1）。

    bg_tr = (kind, w_prev, w_next)：
      · crossfade：out = A*w_prev + B*w_next（两者同时可见）
      · black：w_prev 与 w_next 不会同时非零 —— 前半段只有 A（从 1 淡到 0，
        B 权重 0，于是画面自然过渡到黑），后半段只有 B（从 0 淡起）——
        与「淡到黑、再从黑淡出」是同一个算式，不需要额外画黑幕。
    权重和为 1 时像素与单层直贴**完全一致**（w_prev=1,w_next=0 时 out=A），
    所以窗口外/窗口端点不会出现跳变。
    """
    import bg_transition as BT
    kind, wp, wn = bg_tr
    wins = BT.plan(proj, aid)
    pc = nc = None
    for (t0, t1, a, b) in wins:
        if t0 - 1e-9 <= t <= t1 + 1e-9:
            pc, nc = a, b
            break
    if pc is None:
        return False
    A = _bg_layer(proj, pc, t, src_get, H, W, tr, aid) if wp > 1e-6 else None
    B = _bg_layer(proj, nc, t, src_get, H, W, tr, aid) if wn > 1e-6 else None
    if A is None and B is None:
        # v3.7.16：黑场已移除，两层同时为空的唯一可能是「转场窗口起点」
        # （b_alpha=0 且 a 层取帧失败）——直接返回 False 让调用方回落原路径，
        # 不要涂黑（涂黑会造成一闪）。
        return False
    # v3.7.1 修：单层可用时**也要乘自己的权重**（原来直接返回该层，导致
    # 黑场淡出段/淡入段亮度恒定不变，只剩中点一帧全黑——实测 91.7~92.0
    # 一直是 104.71。交叉渐变同理：缺一层时权重必须照乘）。
    if A is None:
        out = (B.astype(np.float32) * wn).astype(np.uint8)
    elif B is None:
        out = (A.astype(np.float32) * wp).astype(np.uint8)
    else:
        out = (A.astype(np.float32) * wp + B.astype(np.float32) * wn
               ).astype(np.uint8)
    canvas[...] = out
    return True


def source_key(src):
    return (src.get("kind"), os.path.normpath(str(src.get("path") or "")))


# ---------------- v3.7.5 静态素材缩放缓存 ----------------
# **为什么**：cProfile 实测（1920x1080 真工程，60 帧）合成耗时里
# `cv2.resize` 占 0.335s / 1.008s = **33%**，147 次调用几乎全是
# **同一张背景图**被反复缩放（768x1024 -> 1920x1440，每次 2.28ms）。
# 背景是静态图片源（image），每帧的缩放结果**完全相同**——白算。
#
# **键怎么定**：resize 是**纯函数**（同样输入必得同样输出），所以键只用
# 「输入内容指纹 + 目标尺寸 + 插值方式」即可，命中与重算**逐像素相同**。
# 内容指纹用 (shape, 步长, 字节和) —— 纯 numpy 计算、无需复制内容，
# 静态图片每帧内容不变 -> 指纹稳定；内容变了 -> 指纹变 -> 自然失效。
# 不用 id(img)：id 在对象释放后会被复用，多线程下极易命中别人的结果。
#
# **正确性验证**：合成基线（124 帧 sha256 逐帧比对）实测完全一致。
_RESIZE_CACHE = {}
_RESIZE_LOCK = threading.RLock()
_RESIZE_BUDGET_MB = 64          # 缩放结果缓存上限（1920x1440x3 ≈ 8.3MB/份）


def _img_fingerprint(img):
    """内容指纹：形状 + 步长 + 字节和。静态图每帧不变 -> 指纹稳定。

    用字节和（而非哈希全量）是为了便宜：一次 np.sum 走连续内存，
    1080p 约 1ms；比 hashlib 全量哈希（要拷贝）便宜一个量级。
    碰撞风险：sum 相同但内容不同的两张图 -> 误命中 -> 画面错。
    为此**再加一项**：取首/中/尾各 64 字节做一次校验（几乎零成本）。
    """
    try:
        a = np.ascontiguousarray(img)
        flat = a.reshape(-1)
        n = flat.size
        if n == 0:
            return (int(a.shape[0]), int(a.shape[1]), int(a.shape[2]
                                                     if a.ndim > 2 else 1), 0, 0)
        step = max(1, n // 192)
        probe = flat[::step][:192]
        ps = int(probe.sum(dtype=np.int64))
        edge = int(flat[:64].sum(dtype=np.int64)) + \
            int(flat[-64:].sum(dtype=np.int64))
        return (int(a.shape[0]), int(a.shape[1]),
                int(a.shape[2]) if a.ndim > 2 else 1,
                int(flat.sum(dtype=np.int64)), ps ^ edge)
    except Exception:
        return None


def _resize_cached(img, nw, nh, interp):
    """cv2.resize + 内容指纹缓存（命中即 0 成本）。

    键 = (指纹, 目标宽, 目标高, 插值方式)。指纹相同即内容相同，
    resize 结果必然逐像素相同。
    """
    import cv2
    fp = _img_fingerprint(img)
    if fp is None:
        return cv2.resize(img, (nw, nh), interpolation=interp)
    key = (fp, int(nw), int(nh), int(interp))
    with _RESIZE_LOCK:
        hit = _RESIZE_CACHE.get(key)
    if hit is not None:
        return hit
    out = cv2.resize(img, (nw, nh), interpolation=interp)
    with _RESIZE_LOCK:
        _RESIZE_CACHE.pop(key, None)
        _RESIZE_CACHE[key] = out
        _cache_shrink(_RESIZE_CACHE, _RESIZE_BUDGET_MB * 1048576, keep=2)
    return out


def _resize_cache_clear():
    with _RESIZE_LOCK:
        _RESIZE_CACHE.clear()


def fit_paste(canvas, img):
    """等比缩放居中贴到画布（fit，黑边）——第一阶段唯一适配模式。"""
    H, W = canvas.shape[:2]
    h, w = img.shape[:2]
    if h == 0 or w == 0: return canvas
    s = min(W / w, H / h)
    nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
    import cv2
    # v3.7.5：同样走缩放缓存（静态背景图每帧重复缩放）
    r = _resize_cached(img, nw, nh,
                       cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    x, y = (W - nw) // 2, (H - nh) // 2
    canvas[y:y + nh, x:x + nw] = r
    # ★ 删掉了这里原来的 `_t_all0` 记录。
    #
    # 原来写的是：
    #     if _PROF_ON and _t_all0 is not None:
    #         _EPF_MOD.record("compose.TOTAL",
    #                         (time.perf_counter() - _t_all0) * 1000.0)
    # 但 `_t_all0` 是 `compose_frame()` 的**局部变量**，而 `fit_paste`
    # 是模块级独立函数，作用域里根本没有这个名字 —— 只要开启 profiling
    # （`_PROF_ON=True`）就会抛 `NameError: name '_t_all0' is not defined`，
    # 而这条路径平时不跑，所以一直没暴露。
    #
    # 「compose.TOTAL」的计时本来就在 compose_frame 里做（4395 行附近），
    # 这里再记一次是重复且口径错误（只包住 fit+resize，不是整帧），
    # 所以直接删掉，而不是补一个虚假的变量。
    return canvas


def _track_clip_at(tr, t):
    """该轨在 t 时刻生效的 clip（同轨不重叠 => 至多一个）。"""
    for c in tr["clips"]:
        if c["start"] - V.EPS <= t < c["start"] + c["dur"] - V.EPS: return c
    return None


def _over_rgba(dst3, rgb, a):
    """rgb(u8 HxWx3) 按 u8 alpha a(HxW) source-over 混合进 dst3（就地）。
    out = round(rgb*a/255 + dst*(255-a)/255)。

    v3.6.2 提速（实测驱动）：原 float32 逐像素路径（astype→乘加→回写）
    1080p 全帧 43ms，是普通预览卡顿的主因（探针 perf_probe_blend.py）；
    改 cv2 SIMD u8 饱和运算后 5.3ms，最大像素差 1、>1 占比 0%（视觉无感，
    且导出本就重编码）。入参常是画布的**不连续视图**，cv2 要求连续 Mat：
    先 ascontiguousarray 拷进工作区（纯 memcpy，比 float 数学便宜一个量级），
    算完一次拷回视图。alpha 由调用点直接给 u8（省掉原 float 归一的分配）。

    dst3 是 float32（FX 路径 _paste_bg_layer 的浮点背景层）时保留旧
    float32 公式：cv2 不接受混合类型输入，且该路径低频（有整层缓存），
    不值得为它再优化。"""
    if dst3.dtype == np.uint8:
        import cv2
        a3 = cv2.cvtColor(np.ascontiguousarray(a), cv2.COLOR_GRAY2BGR)
        fg = cv2.multiply(np.ascontiguousarray(rgb), a3,
                          dtype=cv2.CV_8U, scale=1.0 / 255.0)
        inv = cv2.subtract(255, a3)
        bg = cv2.multiply(np.ascontiguousarray(dst3), inv,
                          dtype=cv2.CV_8U, scale=1.0 / 255.0)
        cv2.add(fg, bg, dst=fg)
        dst3[...] = fg
        return
    a2f = np.asarray(a, np.float32)[..., None] * (1.0 / 255.0)
    fg = rgb.astype(np.float32)
    out = fg * a2f + dst3.astype(np.float32) * (1.0 - a2f)
    np.add(out, 0.5, out=out)
    dst3[...] = out.astype(np.uint8)


def layer_rect(w, h, W, H, lay):
    """按 layout 计算素材在画布上的外接矩形（StageView 命中/画框与
    paste_layer 共用同一数学，取整一致）。

    - **cover=True 基准 s0=max(W/w,H/h)（铺满并裁掉溢出），否则 min（fit
      留边）**；实际缩放 = s0*lay["scale"]
    - 中心放 (x*W, y*H)
    - rot==0：精确矩形；rot!=0：旋转后的外接矩形（与 paste_layer 同式）
    返回 (px, py, pw, ph) 画布像素坐标。

    这里**必须**认 cover：paste_layer/_paste_prep 先按 cover 把图放大到
    1920×1440，再拿本函数的矩形决定贴多大——早先本函数硬编码 min，
    于是 4:3 背景放大后只贴进 1365×1024 的 fit 框，左右各剩 277px 黑边
    （用户报「背景没有占满画面」）。旧 cover 用例没抓到是因为拿 16:9 图
    测的：cover 后尺寸恰好等于画布，两种口径结果相同。"""
    try:
        x, y = lay["x"], lay["y"]
        sc, rot = lay["scale"], lay["rot"]
    except Exception:
        return (0, 0, 0, 0)
    if w <= 0 or h <= 0 or W <= 0 or H <= 0: return (0, 0, 0, 0)
    s0 = max(W / w, H / h) if lay.get("cover") else min(W / w, H / h)
    s = s0 * sc
    nw = max(1, int(round(w * s)))
    nh = max(1, int(round(h * s)))
    cx, cy = x * W, y * H
    if rot == 0.0: return (int(round(cx - nw / 2.0)), int(round(cy - nh / 2.0)), nw, nh)
    rad = math.radians(rot)
    ca, sa = abs(math.cos(rad)), abs(math.sin(rad))
    rw = int(math.ceil(nw * ca + nh * sa))
    rh = int(math.ceil(nh * ca + nw * sa))
    return (int(round(cx - rw / 2.0)), int(round(cy - rh / 2.0)), rw, rh)


def paste_layer(canvas, img, lay):
    """按 layout（video_model.layout_at 产物）把素材帧 img 叠进 RGB canvas。

    - 素材 3ch=恒不透明，4ch=带 alpha（out=fg*a+dst*(1-a)）
    - fit 基准 s0=min(W/w,H/h)，实际缩放 = s0*lay["scale"]
    - **cover=True（v3.5.5，WebGAL changeBg 语义）：基准改 max(W/w,H/h)，
      铺满裁剪**——引擎里背景就是铺满的，视频里同语义才和游戏画面一致
    - 中心放 (x*W, y*H)，允许越界（裁剪）
    - rot==0 快路径：resize + 平移贴；rot!=0 才上 warpAffine
    - 默认布局(0.5,0.5,1.0,0.0)+无 alpha 走**旧代码原路径**
      （整幅直贴 / fit_paste），保证旧工程逐像素一致。"""
    import cv2
    H, W = canvas.shape[:2]
    x, y, sc, rot = lay["x"], lay["y"], lay["scale"], lay["rot"]
    cover = bool(lay.get("cover"))
    # ---- 旧行为精确保持 ----
    is_default = (x == 0.5 and y == 0.5 and sc == 1.0 and rot == 0.0
                  and not cover)
    if is_default and img.ndim == 2: img = np.dstack([img] * 3)
    if is_default and img.ndim == 3 and img.shape[2] == 3:
        if img.shape[0] == H and img.shape[1] == W: canvas[...] = img
        else: fit_paste(canvas, img)
        return canvas
    # ---- 通用路径 ----
    if img.ndim == 2: img = np.dstack([img] * 3)
    if img.shape[2] >= 4: rgb, alpha = img[:, :, :3], img[:, :, 3]
    else: rgb, alpha = img[:, :, :3], None
    h, w = rgb.shape[:2]
    if h == 0 or w == 0: return canvas
    # ★ v3.11.11：支持 lay["alpha"]（不透明度关键帧 / 淡入淡出）
    #
    # 预览路径（compose_frame fx=False）用的是本函数，而分层路径用
    # _paste_prep。原来只有后者支持 alpha -> 「预览看不出不透明度变化，
    # 导出却有」。两处必须同语义。
    #
    # alpha >= 0.999 时完全跳过（无 alpha 的 clip 一分钱开销都不加）。
    _la = lay.get("alpha")
    if _la is not None:
        try:
            _la = float(_la)
        except (TypeError, ValueError):
            _la = 1.0
        if _la < 0.999:
            if _la < 0.0:
                _la = 0.0
            if alpha is None:
                alpha = np.full((h, w), int(round(_la * 255)), np.uint8)
            else:
                # cv2.multiply 是 round(src*k)，比 astype 截断准确
                alpha = cv2.multiply(alpha, _la, dtype=cv2.CV_8U)
    s0 = max(W / w, H / h) if cover else min(W / w, H / h)
    s = s0 * sc
    nw = max(1, int(round(w * s)))
    nh = max(1, int(round(h * s)))
    interp = cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR
    # v3.7.5：缩放结果按内容指纹缓存（cProfile 实测 resize 占合成耗时 33%，
    # 且几乎全是同一张静态背景图反复缩放）。resize 是纯函数，命中与重算
    # 逐像素相同。
    rgb = _resize_cached(rgb, nw, nh, interp)
    alpha = _resize_cached(alpha, nw, nh, interp) \
        if alpha is not None else None
    # ★ 2026-12-17：镜头聚焦（景深）—— 本层离焦时做高斯模糊。
    #
    # 复用 paste_layer 已有的模糊语义（与 `_paste_prep` 里那套一致：
    # 半径 -> 奇数核，且掩码同步柔化避免硬边）。
    #
    # `focus_blur` 由 compose_frame 按「轨道深度 vs 焦点」算好后放进
    # layout；没有聚焦指令 / 轨道没设深度时它不存在 -> 零开销。
    _fb = lay.get("focus_blur")
    if _fb is not None:
        try:
            _fb = float(_fb)
        except (TypeError, ValueError):
            _fb = 0.0
        if _fb > 0.05:
            k = int(round(_fb * 2)) | 1
            k = max(3, min(121, k))
            rgb = _fast_gaussian_blur(rgb, k)
            if alpha is not None:
                # 模糊会让边缘渗进透明区，掩码同步柔化，避免硬接缝
                alpha = _fast_gaussian_blur(alpha, k)
    # ★ 2026-12-20：亚像素定位（修「镜头放大时人物和背景会抖动」）。
    #
    # 原来 rot==0 走「整数 ox/oy 贴图」、rot!=0 走 getRotationMatrix2D，
    # 两者都先 round 尺寸/位置 → 镜头放大时图层中心在 960/959.5/960.5
    # 之间来回摆（实测 75 帧方向翻转 46 次）。
    # 统一改走 `_affine_place_resized`（浮点缩放 + 亚像素平移 + 旋转）。
    _mir = _cover_needs_mirror(lay, w, h, W, H)
    if alpha is None:
        # 全不透明快路径：直接 3 通道仿射变换贴回 canvas，省掉 4 通道 np.dstack 与 alpha 扫描
        _placed = _affine_place_resized(rgb, w, h, lay, W, H,
                                        opaque=True, mirror=_mir)
        if _placed is None: return canvas
        _arr, dx0, dy0 = _placed
        _bh, _bw = _arr.shape[:2]
        canvas[dy0:dy0 + _bh, dx0:dx0 + _bw] = _arr
        return canvas
    _rgba = np.dstack([rgb, alpha])
    _placed = _affine_place_resized(_rgba, w, h, lay, W, H,
                                    opaque=False, mirror=_mir)
    if _placed is None: return canvas
    _arr, dx0, dy0 = _placed
    _bh, _bw = _arr.shape[:2]
    dst = canvas[dy0:dy0 + _bh, dx0:dx0 + _bw]
    if bool(_arr[..., 3].min() == 255):
        dst[...] = _arr[..., :3]                      # 全不透明：直贴
    else:
        _over_rgba(dst, _arr[..., :3], _arr[..., 3])
    return canvas


LIP_COVER_MIN = 0.20        # 语音窗口内「嘴动」帧占比低于此值 = 口型覆盖不足
_LIP_WARNED = set()         # 已报过 LIPWARN 的 clip id（同一 clip 只报一次）
# v3.7.3：渲染侧回读已校验过的 clip（每 clip 只抽查一次，避免每帧一次 JS 往返）
_LIP_RB_CHECKED = set()
_LIP_RB_TRIES = {}          # clip id -> 已尝试回读次数（判「表未落地」用）


def _lip_seq_for(proj, clip, aid=None, track=None):
    """figure clip 的口型开口度序列 -> (list[float] | None, gain, info)。

    返回的序列**按 clip 内相对时间**排列（第 k 个 = clip 第 k 帧），
    正好对上 PuppetSource.frame() 传的 `t - clip.start + src_in` 网格。

    v3.7.0「口型消失」修复（重叠语音逐帧取 max，不再只认一句）：
      旧实现只取 `clip["lip"]["voice"]` **一句**语音烘焙，且 `lip is None`
      时直接 return None —— 于是 100 秒的 c21 只有 2 秒在动，未绑定口型的
      c8/c16/c22/c23 整段不动，全片覆盖率 2.3%。
      现在：收集与本 clip 时间区间**重叠的全部语音**（video_model.
      overlap_voices，按角色优先/时间兜底），逐句按自己的 offset 烘焙包络
      后**逐帧 max 合并**；`lip=None` 也走同一套（纯时间重叠自动匹配）。

    缓存策略：按 (clip id, 模式, 起点, 时长, 增益, fps, src_in, 语音指纹)
    记一份。语音指纹含每句 id + offset + 素材路径，任何一句被拖动/换素材
    都会换 key，不会吃到旧包络。没语音/素材读不了 -> (None, 1.0, info)，
    调用方保持「不控嘴」。

    info: {"mode","voices","frames","nonzero","voice_frames","cover"}，
    供 compose_frame 的覆盖率自检与 DSH `lip.cover` 查询共用。
    """
    try:
        import video_model as VM
        import lip_sync as LS
    except Exception:
        return None, 1.0, {}
    lp = VM._sanitize_lip((clip or {}).get("lip"))
    gain = float(lp.get("gain") or 1.0) if lp else 1.0
    try:
        fps = float((proj or {}).get("fps") or 30.0)
    except (TypeError, ValueError):
        fps = 30.0
    if fps <= 0:
        fps = 30.0
    cid = str((clip or {}).get("id") or "")
    start = float((clip or {}).get("start") or 0.0)
    dur = float((clip or {}).get("dur") or 0.0)
    src_in = float((clip or {}).get("src_in") or 0.0)
    # v3.7.0：只有「有素材内部时间的源」（video/audio）才把 src_in 算进口型
    # 偏移。puppet（立绘）与 image 的动画按 clip 相对时间走，src_in 对该类
    # 源无意义 —— 旧数据里切段产生的 src_in=30.4 会把口型窗口整段推到音频
    # 之外（实测 c39/c41 覆盖率 0.0%），这里再兜一层，数据脏了也不哑。
    if str(((clip or {}).get("source") or {}).get("kind") or "") not in ("video", "audio"):
        src_in = 0.0
    mode = "bound" if lp else "auto"
    if dur <= 0:
        return None, 1.0, {"mode": mode, "voices": [], "frames": 0,
                           "nonzero": 0, "voice_frames": 0, "cover": None}

    voices, role_filtered = VM.overlap_voices(proj, clip, aid, track)
    if lp and not any(str(v.get("id") or "") == str(lp.get("voice"))
                      for v in voices):
        # 显式绑定的那句压根不落在这个片段里：仍按它算（保持旧语义，
        # 免得用户手绑的意图被静默丢掉），只是嘴基本不会动、覆盖率自检会报。
        _b = VM.voice_clip_by_id(proj, lp.get("voice"), aid)
        if _b is not None:
            voices = [_b]
    if not voices:
        return None, 1.0, {"mode": mode, "voices": [], "frames": 0,
                           "nonzero": 0, "voice_frames": 0, "cover": None}

    # offset = 「片段第 0 帧对应音频里的哪一刻」：
    #   立绘 0.5s 入场、语音 1.0s 才开始 -> 第 0 帧对应音频 -0.5s（前 0.5s 静音）
    #   立绘 0s 入场、语音已经在 0s 前说过一半（src_in>0）-> 从音频 src_in 处取
    items, sig = [], []
    for vc in voices:
        v_t = float(vc.get("t") or 0.0)
        offset = (start - v_t) + src_in
        # 2026-12-25（踩坑记录 1.7）：相对 voice.path 也要能读到音频
        # （旧代码直接把相对路径交给 lip_sync.envelope -> isfile False ->
        #  口型全无，和 mix_audio 同一类静默跳过）
        items.append((LS.envelope(VM.resolve_asset_path(vc.get("path")), ""),
                      offset, gain))
        sig.append((str(vc.get("id") or ""), round(offset, 3),
                    str(vc.get("path") or "")))

    # v3.7.7：key 里带幕标识。多幕工程的语音 id 是「本幕 dialogue 的序号」
    # （vc:0/vc:1…），两幕的 id 会撞；旧 key 不含 aid，同 id + 同 offset +
    # 同素材路径时可能吃到另一幕烘焙的包络（实测威胁很小但不该存在）。
    key = ((str(aid) if aid else ""), cid, mode, round(start, 3),
           round(dur, 3), round(gain, 3), round(fps, 3), round(src_in, 3),
           tuple(sig))
    cache = _LIP_SEQ_CACHE
    hit = cache.get(key)
    if hit is not None:
        return hit[0], hit[1], hit[2]
    vals = LS.bake_multi(items, fps, dur)
    vf = VM.voice_overlap_frames(proj, clip, aid, track, fps)
    ids = [str(v.get("id") or "") for v in voices]
    if not vals:
        info = {"mode": mode, "voices": ids, "role_filtered": role_filtered,
                "frames": 0, "nonzero": 0, "voice_frames": vf, "cover": None}
        cache[key] = (None, 1.0, info)
        return None, 1.0, info
    nz = int(sum(1 for v in vals if v > 1e-4))
    info = {"mode": mode, "voices": ids, "role_filtered": role_filtered,
            "frames": len(vals), "nonzero": nz, "voice_frames": vf,
            "cover": (float(nz) / vf) if vf > 0 else None}
    if len(cache) > 128:                # 简单防膨胀（导出整片也就几十条）
        cache.clear()
    cache[key] = (vals, gain, info)
    return vals, gain, info


def _lip_tag_of(clip):
    """口型表 tag = clip 标识 + 起止时间。

    v3.7.3：同一 model_path 在整条时间线上共用一个渲染 slot，相邻 clip 的
    ref/motion/expression 常常一字不变（projects.mp4 的 c21/c39/c41 就是），
    所以「换台词了」必须由调用方显式告知渲染层 —— 这个 tag 就是那句话。
    逐帧稳定（同一 clip 永远同一个值），换 clip 必变，且人可读（日志里能
    直接看出是哪一段）。
    """
    c = clip or {}
    return "%s|%.3f|%.3f" % (str(c.get("id") or ""),
                            float(c.get("start") or 0.0),
                            float(c.get("dur") or 0.0))


def _lip_rb_check(cid, clip, info):
    """渲染侧回读校验：页面到底有没有按我们下发的表画嘴（每 clip 一次）。

    覆盖率（_lip_seq_for 的 cover）只证明「表里有开口度」，看不到「页面手上
    是不是这张表」。同 ref 连续多 clip 的老故障正是后者：表算得没错、cover
    54%，但页面还挂着上一个 clip 的表，按本 clip 的偏移去取就越界、夹到末值，
    嘴从此定死。这里读渲染层落下的回读台账（每张表落地后采一次）：
      ① has=False          页面没有表（setLip 压根没到）
      ② skipped == "stale" 页面判越界跳过（相位与本表不匹配）
      ③ lipNow 与期望值不一致（表在、但写进去的不是它该有的值）
    三项任一成立即 LIPWARN —— 这是**静态覆盖率永远发现不了**的那一类失败。
    """
    if not cid or cid in _LIP_RB_CHECKED:
        return
    try:
        import l2d_renderer as R
        rb = R.lip_readback()
    except Exception:
        return
    rb = rb or {}                   # 台账为空也要走：空=表从未落地，是真故障
    tag = _lip_tag_of(clip)
    hit = None
    for _mid, e in rb.items():
        if str(e.get("tag") or "") == tag:
            hit = e
            break
    # v3.7.4：回读缺失也是一种失败。若这个 clip 已经连续渲染 90 帧（3s）
    # 还没见到自己的 tag 落地，说明表压根没到页面（或渲染层一直在出缓存帧），
    # 这正是「嘴定死」的前兆，必须报出来而不是继续等。
    tries = int(_LIP_RB_TRIES.get(cid) or 0) + 1
    _LIP_RB_TRIES[cid] = tries
    if hit is None:
        if tries >= 90:
            _LIP_RB_CHECKED.add(cid)
            print("LIPWARN clip=%s 渲染侧回读缺失：连续 %d 帧未见本 clip 的"
                  "口型表落地（tag=%s）" % (cid, tries, tag), flush=True)
        return                      # 本 clip 的表还没落地，下一帧再看
    if hit.get("pending"):
        # 表已下发，只是还在等第一个有开口度的帧被回读（静音前奏长的 clip
        # 可能等十几秒）。这不是失败，继续等，别计 _LIP_RB_CHECKED。
        return
    _LIP_RB_CHECKED.add(cid)
    bad = []
    if hit.get("has") is False:     # None=未采到，不当作失败
        bad.append("页面无表")
    if str(hit.get("skipped") or "") == "stale":
        bad.append("页面判越界跳过(stale)")
    now, exp, exp1 = hit.get("now"), hit.get("expect"), hit.get("expect1")
    if exp is not None and now is not None:
        try:
            n = float(now)
            ok = abs(n - float(exp)) <= 0.05 or (
                exp1 is not None and abs(n - float(exp1)) <= 0.05)
            if not ok:
                bad.append("lipNow=%.3f≠期望%.3f" % (n, float(exp)))
        except (TypeError, ValueError):
            pass
    if bad:
        print("LIPWARN clip=%s 渲染侧回读异常：%s（tag=%s k=%s len=%s）" % (
            cid, "；".join(bad), tag, hit.get("k"), hit.get("len")),
            flush=True)


def _lip_check_warn(clip, info):
    """口型覆盖率自检：语音窗口内嘴动帧 < 20% 打 LIPWARN（每 clip 一次）。

    为什么要这层：口型链路的失败是**静默**的 —— 包络读不到、绑定指向不存在
    的语音、语音被拖出片段范围，任何一处出问题画面都只是「嘴不动」，
    导出照样成功。没有断言就只能靠人眼在 561 秒成片里找。
    """
    cid = str((clip or {}).get("id") or "")
    if not cid or cid in _LIP_WARNED:
        return
    vf = int((info or {}).get("voice_frames") or 0)
    if vf <= 0:
        _LIP_WARNED.add(cid)            # 片段内没对白：不需要嘴，不算问题
        return
    cover = (info or {}).get("cover")
    # v3.7.3：不管覆盖率是否达标，都抽查一次渲染侧回读（每 clip 一次）。
    # 老故障恰是「覆盖率 53.5% 达标、页面却拿着上一个 clip 的表」——只盯
    # cover 永远发现不了，所以两路检查并列而不是二选一。
    _lip_rb_check(cid, clip, info)
    if cover is not None and cover >= LIP_COVER_MIN:
        return
    _LIP_WARNED.add(cid)
    print("LIPWARN clip=%s mode=%s voices=%s 语音窗口帧=%d 非零帧=%d "
          "cover=%s < %.0f%%" % (
              cid, (info or {}).get("mode"),
              ",".join((info or {}).get("voices") or []), vf,
              int((info or {}).get("nonzero") or 0),
              ("%.1f%%" % (cover * 100)) if cover is not None else "0.0%",
              LIP_COVER_MIN * 100), flush=True)


def lip_coverage(proj, clip, aid=None, track=None):
    """单个立绘 clip 的口型覆盖率（DSH `lip.cover` 用，不渲染只算包络）。"""
    vals, gain, info = _lip_seq_for(proj, clip, aid, track)
    out = dict(info or {})
    out["clip_id"] = str((clip or {}).get("id") or "")
    out["start"] = round(float((clip or {}).get("start") or 0.0), 3)
    out["dur"] = round(float((clip or {}).get("dur") or 0.0), 3)
    out["gain"] = gain
    out["ok"] = bool(vals)
    c = out.get("cover")
    out["cover_pct"] = (round(c * 100.0, 1) if c is not None else None)
    return out


_LIP_SEQ_CACHE = {}


def compose_frame(proj, t, src_get, canvas=None, aid=None, subtitle=True,
                  layer_mode="composite"):
    """t 时刻一帧 RGB uint8（v3.4.0 起：**自底向上逐可见视频轨 RGBA 叠加**，
    不再只取最上层 clip；上层无 alpha 素材自然覆盖=旧语义，
    带 alpha 素材按 out=fg*a+dst*(1-a) 混合）。
    src_get(source_dict)->FrameSource（外层做缓存）。
    某轨素材缺失/解码失败 -> 跳过该轨继续合成（不中断导出/预览）。

    F2-L5（v3.5）：加 aid —— 多幕工程里一幕一条独立时间轴，合成只看
    **当前幕**的轨道。aid=None 时行为与旧版完全一致（v1 顶层 tracks /
    v2 第一幕）。

    v3.5.4：subtitle=True（默认）在合成末尾**烧录当前幕的活跃台词**。
    工作台预览调用点显式传 subtitle=False（Qt paintEvent 自己画）。

    v3.5.6：滤镜映射——proj["effects"] 里有 t 时刻生效的 setTransform 时，
    走**分层合成**：背景层（cover/BG 轨）→ bg-main 滤镜 → 立绘层（FIG-*
    轨，透明底）→ fig-* 滤镜 → 其余轨按列表序叠上。与引擎 target 语义
    一致（bg-main=背景、fig-*=立绘，互不波及）。无活跃滤镜 = 旧逐轨叠加
    路径，逐像素零 diff。

    ★ 2026-12-18：**去掉了 `fx=False` 快路径**（用户要求）。

    原参数 `fx=False` 是「工作台普通预览快路径」：不解析不渲染滤镜，恒走
    旧逐轨叠加路径（当时理由：滤镜链 ~330ms/帧卡爆预览）。但那是早期未优化
    实现的数据；现在预览改走 `_render_preview_with_fx`（缩到 ≤800 宽，
    5.5ms/帧），不再需要「不渲染滤镜」这条旁路。

    去掉之后**全系统只有这一条合成语义**：有滤镜走分层、无滤镜走旧路径。
    预览 / 导出 / 验证图三者所见即所得，不再出现「预览和导出不一样」。
    另：image 源的背景贴层加了静态缓存（`_paste_bg_layer`），同工程逐帧
    导出只算一次 resize+blend。"""
    H, W = int(proj["height"]), int(proj["width"])
    _lmode = str(layer_mode or "composite").strip().lower()
    if _lmode == "sub_alpha":
        _sub_rgba = np.zeros((H, W, 4), np.uint8)
        _draw_dialogue_rgba(_sub_rgba, proj, t, aid, panel_alpha=1.0)
        return _sub_rgba
    # ★ 2026-12-25：景深模糊总开关（用户：「给景深模糊整个开关,不用一直开着模糊」）
    #
    # proj["dof_blur"]=False 时关掉**全部三类**景深模糊：
    #   ① setFocus 聚焦离焦模糊（blur_for）
    #   ② setBlur 槽位附加虚化（_fig_blur_at）
    #   ③ 相机自动景深（_auto_depth_blur）
    # 但**不动**景深视差（perspective_layout 近大远小）和运镜（_camera_lift）
    # —— 开关只管「糊不糊」，不管「近大远小/镜头动不动」。
    # 缺省 True：老工程不传字段 = 一切照旧，逐像素不变。
    _dof_on = bool(proj.get("dof_blur", True))
    # v3.10.5：总计时探针。实测发现 wait_both+sub = 87ms 而 compose 总 169ms，
    # 中间 82ms 没有任何埋点覆盖 —— 必须先定位它，否则优化方向全凭猜。
    _t_all0 = time.perf_counter() if _PROF_ON else None
    if canvas is None: canvas = np.zeros((H, W, 3), np.uint8)
    else: canvas[...] = 0
    # v3.7.1 背景转场：算出「背景层此刻该混哪两个片段、各自权重」。
    # 只作用于背景层（bg_transition.is_bg_track 判定），字幕/立绘不参与，
    # 所以转场期间台词依然可读（旧实现整帧压暗，字幕会一起闪）。
    bg_tr = None
    bg_mo = None
    try:
        import bg_transition as BT
        bg_mo = BT.motion(proj, t, aid)      # v3.7.2：五种转场的画面指令
        bg_tr = BT.weights(proj, t, aid)
    except Exception:
        bg_tr = None
        bg_mo = None
    fx_map = _active_fx(proj, t, aid)
    # ★ v3.11.1：**`clip["filter"]` 也要触发分层路径**。
    #
    # 原来这里只判 `if not fx_map:` —— 而 fx_map 只来自 proj["effects"]
    # （WebGAL 的 setTransform 时间轴）。于是：
    #   · 用户只在 UI 里给 clip 套电影感滤镜（写入 clip["filter"]）
    #   · proj["effects"] 是空的 -> fx_map = {} -> 走旧逐轨叠加路径
    #   · 那条路径**完全没有滤镜逻辑** -> 滤镜在导出里彻底无效
    # 实测确认：clip["filter"]={"brightness":0.35} 导出后逐像素差 0。
    #
    # 现在：只要本帧有任一可见 clip 带 filter，就走分层路径（它有完整的
    # 滤镜链）。没有 filter 且没有 effects 时仍走旧路径，逐像素不变。
    _clip_fx_any = False
    if not fx_map:
        try:
            for _tr0 in V._tracks_of(proj, aid):
                if _tr0.get("kind") != "video" or _tr0.get("hidden"):
                    continue
                _c0 = _track_clip_at(_tr0, t)
                if _c0 is not None and _clip_filter_params(_c0, t):
                    _clip_fx_any = True
                    break
        except Exception:
            _clip_fx_any = False
    if not fx_map and not _clip_fx_any and _lmode == "composite":
        # ---- 旧逐轨叠加路径（无滤镜：逐像素零 diff 保证）----
        # v3.8.3 立绘运镜：这条路径也要叠加，否则「无滤镜工程」的运镜
        # 在导出里仍然不可见（大多数工程走的就是这条）。
        # v3.8.12：同分层路径，**按槽位取运镜**（见下方分层分支的注释）。
        _cam_any0 = camera_at(proj, t, aid)
        # ★ 2026-12-17：本帧聚焦状态（工程里没有 setFocus 时为 None，零开销）
        _focus0 = _focus_state_at(proj, t, aid)
        _slot_blur0 = _fig_blur_at(proj, t, aid)   # setBlur：槽位附加虚化（无则 {}）
        _auto0 = _auto_cam_mode(proj, t, aid)      # 相机自动图层/自动景深（粘滞开关）
        _trs0 = V._tracks_of(proj, aid)
        _app0 = _apparent_scales(proj, t, aid, _trs0) if _auto0 else None
        for tr in _tracks_draw_order(proj, t, aid, _trs0, force_auto=_auto0):
            if tr.get("kind") != "video" or tr.get("hidden"): continue
            clip = _track_clip_at(tr, t)
            if clip is None: continue
            # v3.7.1/v3.7.2：背景层在转场窗口内要走「两层组装」，单独处理
            if bg_tr is not None or bg_mo is not None:
                try:
                    import bg_transition as BT
                    if BT.is_bg_track(tr, clip):
                        done = False
                        if bg_mo is not None:
                            done = _compose_bg_motion(
                                canvas, proj, t, aid, tr, bg_mo,
                                src_get, H, W)
                        if not done and bg_tr is not None:
                            done = _draw_bg_transition(
                                canvas, proj, t, aid, tr, bg_tr,
                                src_get, H, W)
                        if done:
                            continue
                except Exception:
                    pass

            try:
                # v3.8.2：**整段持取帧锁**（见 _FRAME_STATE_LOCK 的说明）。
                # 原来 set_preset 与 frame 之间没有保护，多 worker 下
                # 会读到别的线程设的 motion/expression -> 「爆脸」。
                src = src_get(clip["source"])
                # ★ v3.11.27：锁按**源对象**分派 —— 不同模型的立绘可以
                # 并行取帧（预览一帧 3 个立绘，实测 30.96 -> 18.10 ms），
                # 同一模型的两个 clip 仍然互斥 -> 爆脸防护不变。
                with _SOURCE_LOCKS.lock_for(src):
                    # v3.5.11：L2D 源必须先按 clip 灌 motion/expression，否则
                    # 查询预渲染缓存用的键是空的 -> miss -> 退回占位卡（剪影）。
                    # FX 分支同样处理，两条路径都要有。
                    setp = getattr(src, "set_preset", None)
                    if callable(setp):
                        setp(clip.get("motion", ""), clip.get("expression", ""))
                    # v3.6.9 口型：无滤镜分支也要挂开口度序列。
                    # 原来只有下面的「分层合成（带滤镜）」分支才赋 src._lip_vals，
                    # 无滤镜工程（大多数工程走这条）的导出根本没有嘴部动作。
                    # 计算与滤镜分支共用同一份 _lip_seq_for() 缓存，零额外开销。
                    if hasattr(src, "_lip_vals"):
                        _lip, _gain, _lipo = _lip_seq_for(proj, clip, aid, tr)
                        _lip_check_warn(clip, _lipo)  # v3.7.0 覆盖率自检
                        src._lip_vals = _lip
                        src._lip_gain = _gain
                        # v3.7.3：把「这张表属于哪个 clip」一起挂上。同 ref 连续
                        # 多 clip 时渲染层就是靠它判断换台词并强制重发 setLip。
                        src._lip_tag = _lip_tag_of(clip)
                    # **clip["src_in"] 可能不存在**（手写/外部构造的 clip 不带它，
                    # 只有 V.new_clip 会补）。原来直接下标取 -> KeyError -> 被
                    # 外层 except 吞掉 -> 整条轨静默跳过 -> 画面全黑。
                    # 这是既有健壮性缺口：测试用 compose_frame 造像素对照时
                    # 一路黑屏，排查了很久才发现是这里。
                    img = src.frame(max(0.0, t - clip["start"]
                                        + float(clip.get("src_in") or 0.0)))
            except Exception as _e:
                # v3.8.3：不再静默 —— 记下 clip / 异常 / 路径，导出结束报出来
                _frame_error_note(clip, _e, where="compose/plain")
                continue
            if img is None or img.size == 0: continue
            # v3.11.1：传绝对时刻，让 layout 关键帧生效
            #
            # ★ 2026-12-16：改用 `layout_with_follow` 统一入口。
            #
            # 用户定义了跟随语义：「使该 clip 第一帧的属性匹配上一个 clip
            # 的最后一帧，相当于默认给所有带跟随的 clip 的第一帧打上关键帧」。
            #
            # 旧实现是「自己有关键帧的通道 -> 整段用自己的」，导致
            # 8话 出现 7 个 high 跳变（实测：前段末帧 scale 0.92，
            # 本段 keyframes 全程 0.85 -> 边界跳变）。
            #
            # 新入口内部两步：align_first_frame（改数据）+ layout_at_abs
            # （采样）。两步必须一起做 —— 分开调用就会有人只做后一步，
            # 退化成旧语义。4 条渲染路径都调这一个入口。
            _lay0, _fol_a, _fol_info = V.layout_with_follow(tr, clip, t)
            _inh = None
            if _fol_info.get("follow"):
                with contextlib.suppress(Exception):
                    _inh = V.inherited_of(tr, clip)
            # ★ 2026-12-16：merge 已由 `layout_with_follow` 内部完成
            # （含"没有关键帧的通道整段用继承值"），这里**不再重复 merge**。
            #
            # 重复 merge 本身无害（幂等），但会让"语义在哪一层生效"变模糊 ——
            # 上一轮就是因为跟随逻辑分散在 4 处各写一遍，才漏了预览路径。
            #
            # 这里只保留 alpha 的兜底（align_first_frame 只处理
            # **有 alpha_keyframes** 的情况；纯静态 alpha 的继承走这里）。
            if _inh is not None:
                with contextlib.suppress(Exception):
                    if not V.alpha_enabled(clip) and _fol_a is not None:
                        _lay0["alpha"] = float(_fol_a)
            _is_fig0 = str(tr.get("name") or "").startswith("FIG")
            # ★ 2026-12-17：本轨深度（None = 未设 -> 视差/聚焦都不参与，
            # 老工程逐像素不变）
            try:
                import focus as _FOC0
                # ★ 2026-12-23：clip 级深度覆盖优先（同一角色可分段近/远景）
                _depth0 = _FOC0.depth_of_clip(tr, clip)
                # ★ 2026-12-23：景深近大远小（轨道开 depth_scale 时）
                _lay0 = _FOC0.perspective_layout(tr, _lay0)
            except Exception:
                _depth0 = None
            if _is_fig0 and not placeholder_is_known_ok(clip):
                # v3.8.3：无滤镜路径也要查占位卡（大多数工程走这条）
                # v3.10.3：先查「这个 clip 已确认是真立绘」的缓存，
                # 命中就跳过全图扫描（省 3.69 ms/次，双人 7.38 ms/帧）
                if _looks_like_placeholder(img):
                    placeholder_note(clip, (clip.get("source") or {}).get("path"))
                else:
                    placeholder_mark_ok(clip)
            if _cam_any0 and _is_fig0:
                # v3.8.12：**按本轨槽位取运镜**，不再一条治理所有立绘
                _slot0 = _fig_slot_of_track(tr, _lay0)
                _cam0 = camera_at(proj, t, aid, slot=_slot0)
                if _cam0:
                    # ★ depth：3D 视差（未设深度时不影响）
                    _lay0 = _camera_lift(_cam0, _lay0, W, H,
                                         depth=_depth0)
            # ★ 2026-12-17：**背景也要套运镜**（bg-main）。
            #
            # 原来这段只有 `if _cam_any0 and _is_fig0`，非立绘轨（背景）
            # 直接跳过。于是 `camera.apply {"target":"bg-main"}` 虽然写进
            # 了 proj["effects"]，导出和预览都不画 —— 用户报的
            # 「实时预览的背景没有在运镜下放大」就是这个。
            #
            # 影响面比看起来大：`camera.move` 的 target 默认是 `both`，
            # 组合模板「推向人物」明确要让背景后退（1.10 -> 0.96），
            # 「摇臂上升」「斜向推近」都含 stage 部分。背景不动=这些镜头半废。
            #
            # 注意 `_cam_any0` 是"有没有任何立绘运镜"的短路，不能用它 ——
            # 只有 bg-main 而没有任何 fig-* 时它为 None。所以单独取。
            elif not _is_fig0:
                _cam_bg0 = _bg_cam_of(proj, t, aid)
                if _cam_bg0:
                    _lay0 = _camera_lift(_cam_bg0, _lay0, W, H,
                                         depth=_depth0)
            # ★ v3.11.11：无滤镜路径也要处理不透明度
            #
            # 预览（fx=False）走这条，原来完全忽略 alpha ->
            # 「预览看不出变化，导出却有」。与分层路径同语义。
            if V.alpha_enabled(clip):
                _fa0 = V.alpha_at(
                    clip, max(0.0, t - float(clip.get("start") or 0.0)))
                if _fa0 < 0.999:
                    _lay0 = dict(_lay0)
                    _lay0["alpha"] = _fa0
            # ★ 2026-12-17：镜头聚焦 —— 按轨道深度算离焦模糊
            #
            # 用户要「给镜头弄一个聚焦的功能」。这里复用了 paste_layer
            # 早就支持的 blur 参数（它还带掩码柔化，边缘不会出硬缝）。
            #
            # `_focus0` 为 None（工程里没有 setFocus）时零开销；
            # 轨道没设 depth 时 blur_for 返回 0 —— 老工程逐像素不变。
            _fb0 = 0.0
            if _dof_on and _focus0 is not None and _depth0 is not None:
                try:
                    import focus as _FOC
                    _fb0 = _FOC.blur_for(_depth0, _focus0.get("focus", 0.0),
                                         _focus0.get("aperture", 0.0))
                except Exception:
                    _fb0 = 0.0
            if _dof_on and _is_fig0 and _slot_blur0:
                try:
                    _eb0 = float(_slot_blur0.get(
                        _fig_slot_of_track(tr, clip.get("layout")), 0.0) or 0.0)
                    if _eb0 > 0.05:
                        _fb0 = math.hypot(_fb0, _eb0)
                except Exception:
                    pass
            if _dof_on and _auto0 and _is_fig0 and _focus0 is not None and _app0:
                # 相机自动景深：焦点落到最近的人，其余按相对视在大小离焦
                try:
                    _focA = float(_focus0.get("focus", 0.0))
                    _wA = max(0.0, min(1.0, (_focA - 0.30) / 0.45))
                    _wA = _wA * _wA * (3.0 - 2.0 * _wA)
                    if _wA > 0.0:
                        _fbA = _auto_depth_blur(
                            _focus0, _depth0,
                            _fig_slot_of_track(tr, clip.get("layout")),
                            _app0)
                        _fb0 = (1.0 - _wA) * _fb0 + _wA * _fbA
                except Exception:
                    pass
            if _fb0 > 0.05:
                _lay0 = dict(_lay0)
                _lay0["focus_blur"] = _fb0
            paste_layer(canvas, img, _lay0)
    else:
        # ---- v3.5.6 分层合成（滤镜按 target 作用层）----
        ctx = {"t": t,
               "seed": int(t * max(1.0, float(proj.get("fps") or 30))) & 0x7FFFFFFF}
        fig = None                                # v3.5.9：惰性分配（命中直接 over）
        bg_jobs, fig_jobs, main_jobs = [], [], []
        # v3.8.3 立绘运镜：t 时刻的运镜状态（无运镜时为 None，零开销）。
        # 只作用立绘层；背景层本轮不做。
        #
        # v3.8.12（用户 + 剧本创作指出）：**必须按槽位取运镜**。
        # 原来这里只取一条 `camera_at(proj, t, aid)` 然后 `if is_fig and _cam`
        # 无差别套到所有 FIG 轨上 —— 一条 -target=fig-center 会让所有立绘
        # 一起动。实测 projects\3话：t=362 只有一条 fig-center（用户只想让
        # 爱音左移出屏），结果高松灯也跟着移出去了。
        #
        # 现在：先按每条轨自己的槽位算出该槽的运镜，再只作用给那条轨。
        # `_cam_any` 只是「本帧有没有任何立绘运镜」的快速短路（没有就完全
        # 不查槽位，零额外开销）。
        _cam_any = camera_at(proj, t, aid)
        # ★ 2026-12-17：背景运镜（bg-main）。分层路径同样原来完全没做。
        _cam_bg2 = _bg_cam_of(proj, t, aid)
        # ★ 聚焦状态（与无滤镜路径同一口径，两条路径必须一致）
        _focus2 = _focus_state_at(proj, t, aid)
        _slot_blur2 = _fig_blur_at(proj, t, aid)   # setBlur：槽位附加虚化（无则 {}）
        _auto2 = _auto_cam_mode(proj, t, aid)
        _trs2 = V._tracks_of(proj, aid)
        _app2 = _apparent_scales(proj, t, aid, _trs2) if _auto2 else None
        _track_items = []
        for tr in _tracks_draw_order(proj, t, aid, _trs2, force_auto=_auto2):
            if tr.get("kind") != "video" or tr.get("hidden"): continue
            clip = _track_clip_at(tr, t)
            if clip is None: continue
            # v3.11.1：传绝对时刻，让 layout 关键帧生效
            #
            # ★ 2026-12-16：滤镜分层路径也用统一入口（与无滤镜路径同口径）。
            # 跟随语义见 `V.layout_with_follow` 的 docstring。
            lay, _fol_a2, _fol_info2 = V.layout_with_follow(tr, clip, t)
            is_fig = str(tr.get("name") or "").startswith("FIG")
            # ★ 本轨深度（None = 未设 -> 视差/聚焦不参与）
            try:
                import focus as _FOC2
                # ★ 2026-12-23：clip 级深度覆盖优先（与无滤镜路径同口径）
                _depth2 = _FOC2.depth_of_clip(tr, clip)
                # ★ 2026-12-23：景深近大远小（与无滤镜路径同口径）
                lay = _FOC2.perspective_layout(tr, lay)
            except Exception:
                _depth2 = None
            if is_fig and _cam_any:
                # 本轨的槽位（按轨道名提示 / layout.x 推断）
                _slot = _fig_slot_of_track(tr, lay)
                _cam = camera_at(proj, t, aid, slot=_slot)
                if _cam:
                    # 运镜叠加进 layout（不改原对象），后续仍走既有 _paste_rgba
                    lay = _camera_lift(_cam, lay, W, H, depth=_depth2)
            elif (not is_fig) and _cam_bg2:
                # ★ 2026-12-17：背景套 bg-main 运镜（与无滤镜路径同口径）。
                # 两条路径必须一致，否则「预览有/导出没有」这类问题会重演。
                lay = _camera_lift(_cam_bg2, lay, W, H, depth=_depth2)
            # ★ 镜头聚焦：本层离焦时记下模糊半径，交给 _paste_prep
            _fb2 = 0.0
            if _dof_on and _focus2 is not None and _depth2 is not None:
                try:
                    import focus as _FOC3
                    _fb2 = _FOC3.blur_for(_depth2,
                                          _focus2.get("focus", 0.0),
                                          _focus2.get("aperture", 0.0))
                except Exception:
                    _fb2 = 0.0
            if _dof_on and is_fig and _slot_blur2:
                try:
                    _eb2 = float(_slot_blur2.get(
                        _fig_slot_of_track(tr, clip.get("layout")), 0.0) or 0.0)
                    if _eb2 > 0.05:
                        _fb2 = math.hypot(_fb2, _eb2)
                except Exception:
                    pass
            if _dof_on and _auto2 and is_fig and _focus2 is not None and _app2:
                try:
                    _focB = float(_focus2.get("focus", 0.0))
                    _wB = max(0.0, min(1.0, (_focB - 0.30) / 0.45))
                    _wB = _wB * _wB * (3.0 - 2.0 * _wB)
                    if _wB > 0.0:
                        _fbB = _auto_depth_blur(
                            _focus2, _depth2,
                            _fig_slot_of_track(tr, clip.get("layout")),
                            _app2)
                        _fb2 = (1.0 - _wB) * _fb2 + _wB * _fbB
                except Exception:
                    pass
            if _fb2 > 0.05:
                lay = dict(lay)
                lay["focus_blur"] = _fb2
            _track_items.append((tr, clip, lay, is_fig))

        if _lmode == "fig_alpha":
            _track_items = [it for it in _track_items if it[3]]
        elif _lmode == "bg_only":
            _track_items = [it for it in _track_items if not it[3]]

        def _fetch_one_track(item):
            _tr_i, _cl_i, _lay_i, _isf_i = item
            try:
                _src_i = src_get(_cl_i["source"])
                with _SOURCE_LOCKS.lock_for(_src_i):
                    _setp = getattr(_src_i, "set_preset", None)
                    if callable(_setp):
                        _setp(_cl_i.get("motion", ""), _cl_i.get("expression", ""))
                    if hasattr(_src_i, "_lip_vals"):
                        _lip, _gain, _lipo = _lip_seq_for(proj, _cl_i, aid, _tr_i)
                        _lip_check_warn(_cl_i, _lipo)
                        _src_i._lip_vals = _lip
                        _src_i._lip_gain = _gain
                        _src_i._lip_tag = _lip_tag_of(_cl_i)
                    _t_src = time.perf_counter() if _PROF_ON else None
                    _img_i = _src_i.frame(max(0.0, t - _cl_i["start"]
                                              + float(_cl_i.get("src_in") or 0.0)))
                    if _t_src is not None:
                        with contextlib.suppress(Exception):
                            _EPF_MOD.record(
                                "render.src_bg" if bool(_lay_i.get("cover"))
                                else ("render.src_fig" if _isf_i
                                      else "render.src_main"),
                                (time.perf_counter() - _t_src) * 1000.0)
                return _src_i, _img_i
            except Exception as _e:
                _frame_error_note(_cl_i, _e, where="compose/layered")
                return None, None

        # 多立绘同框时并行向各自 ModelPool Node 进程取帧（保序装配）
        _fig_idxs = [i for i, it in enumerate(_track_items) if it[3]]
        _fetched = [None] * len(_track_items)
        if len(_fig_idxs) >= 2:
            _fig_futs = {i: _fx_pool().submit(_fetch_one_track, _track_items[i])
                         for i in _fig_idxs[1:]}
            for i, it in enumerate(_track_items):
                if i not in _fig_futs:
                    _fetched[i] = _fetch_one_track(it)
            for i, fu in _fig_futs.items():
                _fetched[i] = fu.result()
        else:
            for i, it in enumerate(_track_items):
                _fetched[i] = _fetch_one_track(it)

        # ★ 2027-01-01：双背景穿插合成（BG < 室内立绘 < 前景墙/门 BG-DOOR < 室外立绘）
        # 当存在位于某个 FIG 轨之后的 cover（背景）轨，或同一帧有 ≥2 条活跃 cover 轨时，
        # 按精确轨道叠放顺序逐层合成，避免常规分层路径把多个背景混压在底层。
        # 单背景常规帧仍 100% 走原路径，零回归。
        _seen_fig_il = False
        _cover_cnt_il = 0
        _has_interleaved_bg = False
        for (_tr_chk, _cl_chk, _lay_chk, _isf_chk), (_s_chk, _im_chk) in zip(_track_items, _fetched):
            if _im_chk is None or _im_chk.size == 0:
                continue
            if _isf_chk:
                _seen_fig_il = True
            elif bool(_lay_chk.get("cover")):
                _cover_cnt_il += 1
                if _seen_fig_il or _cover_cnt_il >= 2:
                    _has_interleaved_bg = True
                    break

        if _has_interleaved_bg:
            _bg_fx_il = fx_map.get("bg-main") or fx_map.get("bg")
            _fig_fx_il = {k: v for k, v in fx_map.items() if k.startswith("fig")}
            for (tr, clip, lay, is_fig), (src, img) in zip(_track_items, _fetched):
                if img is None or img.size == 0:
                    continue
                _il_lay = dict(lay)
                # 注入不透明度（cover / fig / main 全支持）
                if V.alpha_enabled(clip):
                    with contextlib.suppress(Exception):
                        _fa_il = V.alpha_at(clip, max(0.0, t - float(clip.get("start") or 0.0)))
                        if _fa_il < 0.999:
                            _il_lay["alpha"] = _fa_il
                elif is_fig and V.follow_enabled(clip):
                    with contextlib.suppress(Exception):
                        _inh_il = V.inherited_of(tr, clip)
                        if _inh_il is not None:
                            _ia_il = _inh_il.get("alpha", 1.0)
                            if isinstance(_ia_il, (int, float)) and _ia_il < 0.999:
                                _il_lay["alpha"] = float(_ia_il)
                if float(_il_lay.get("alpha", 1.0)) <= 0.001:
                    continue

                _img_use = img
                if bool(_il_lay.get("cover")):
                    _cf_il = _clip_filter_params(clip, t)
                    if _cf_il and _bg_fx_il:
                        _mfx = dict(_cf_il)
                        _mfx.update(_bg_fx_il)
                    else:
                        _mfx = _bg_fx_il or _cf_il
                    if _mfx:
                        try:
                            _arr = np.asarray(_img_use)
                            if _arr.ndim == 3 and _arr.shape[2] == 4:
                                _rgb = _arr[..., :3].astype(np.float32)
                                _fx_chain(_rgb, _mfx, ctx)
                                np.clip(_rgb, 0, 255, out=_rgb)
                                _img_use = np.dstack([_rgb.astype(np.uint8), _arr[..., 3]])
                            else:
                                _f32 = _arr.astype(np.float32)
                                _fx_chain(_f32, _mfx, ctx)
                                np.clip(_f32, 0, 255, out=_f32)
                                _img_use = _f32.astype(np.uint8)
                        except Exception as _fxe:
                            _frame_error_note(clip, _fxe, where="interleaved.bg.filter")
                    paste_layer(canvas, _img_use, _il_lay)
                elif is_fig:
                    _sl_il = _fig_slot_of_track(tr, _il_lay)
                    _one_fx = _fig_fx_il.get(_sl_il)
                    _cf_il = _clip_filter_params(clip, t)
                    if _cf_il and _one_fx:
                        _mfx = dict(_cf_il)
                        _mfx.update(_one_fx)
                        _one_fx = _mfx
                    elif _cf_il:
                        _one_fx = _cf_il
                    if not _one_fx:
                        paste_layer(canvas, _img_use, _il_lay)
                    else:
                        try:
                            _prep = _paste_prep(_img_use, _il_lay, W, H)
                            if _prep is not None:
                                _srgb, _sa, _px0, _py0, _px1, _py1, _op = _prep
                                if _op:
                                    _r0, _r1, _c0, _c1 = 0, _sa.shape[0], 0, _sa.shape[1]
                                    _has_nz = True
                                else:
                                    _rows = np.any(_sa > 0, axis=1)
                                    _has_nz = bool(_rows.any())
                                    if _has_nz:
                                        _cols = np.any(_sa > 0, axis=0)
                                        _r0 = int(np.argmax(_rows))
                                        _r1 = len(_rows) - int(np.argmax(_rows[::-1]))
                                        _c0 = int(np.argmax(_cols))
                                        _c1 = len(_cols) - int(np.argmax(_cols[::-1]))
                                if _has_nz:
                                    # v3.12：bloom 外发光需要动态外扩，避免
                                    # bloomBlur=10 时在 bbox 边缘被裁出硬切线
                                    _PAD = (max(12, min(64, int(round(
                                        _fx_num(_one_fx.get("bloomBlur")) * 3.5)) + 12))
                                        if _fx_num(_one_fx.get("bloom")) > 0 else 12)
                                    _cy0 = max(0, _py0 + _r0 - _PAD)
                                    _cy1 = min(H, _py0 + _r1 + _PAD)
                                    _cx0 = max(0, _px0 + _c0 - _PAD)
                                    _cx1 = min(W, _px0 + _c1 + _PAD)
                                    if _cy1 > _cy0 and _cx1 > _cx0:
                                        _sub = np.zeros((_cy1 - _cy0, _cx1 - _cx0, 4), np.uint8)
                                        _oy = (_py0 + _r0) - _cy0
                                        _ox = (_px0 + _c0) - _cx0
                                        _ch, _cw = _r1 - _r0, _c1 - _c0
                                        _dst_sub = _sub[_oy:_oy + _ch, _ox:_ox + _cw]
                                        if _op:
                                            _dst_sub[..., :3] = _srgb[_r0:_r1, _c0:_c1]
                                            _dst_sub[..., 3] = 255
                                        else:
                                            _sub_a = _sa[_r0:_r1, _c0:_c1]
                                            _nz = _sub_a > 0
                                            np.copyto(_dst_sub[..., :3], _srgb[_r0:_r1, _c0:_c1], where=_nz[..., None])
                                            _dst_sub[..., 3] = _sub_a
                                        _fx_chain_rgba(_sub, _one_fx, ctx)
                                        _over_rgba(canvas[_cy0:_cy1, _cx0:_cx1], _sub[..., :3], _sub[..., 3])
                        except Exception as _fxe:
                            _frame_error_note(clip, _fxe, where="interleaved.fig.filter")
                            paste_layer(canvas, _img_use, _il_lay)
                else:
                    _cf_il = _clip_filter_params(clip, t)
                    if _cf_il:
                        try:
                            _arr = np.asarray(_img_use)
                            if _arr.ndim == 3 and _arr.shape[2] == 4:
                                _rgb = _arr[..., :3].astype(np.float32)
                                _fx_chain(_rgb, _cf_il, ctx)
                                np.clip(_rgb, 0, 255, out=_rgb)
                                _img_use = np.dstack([_rgb.astype(np.uint8), _arr[..., 3]])
                            else:
                                _f32 = _arr.astype(np.float32)
                                _fx_chain(_f32, _cf_il, ctx)
                                np.clip(_f32, 0, 255, out=_f32)
                                _img_use = _f32.astype(np.uint8)
                        except Exception as _fxe:
                            _frame_error_note(clip, _fxe, where="interleaved.main.filter")
                    paste_layer(canvas, _img_use, _il_lay)

            if subtitle:
                _draw_dialogue(canvas, proj, t, aid, panel_alpha=1.0)
            return canvas

        for (tr, clip, lay, is_fig), (src, img) in zip(_track_items, _fetched):
            if img is None or img.size == 0: continue
            # ★ v3.11.14：**背景轨也要支持 alpha**（修预览/导出不对称）
            #
            # 原来 alpha 只在 elif is_fig 分支里注入，cover（背景）轨完全没有
            # -> 给背景 clip 调不透明度时：预览（fx=False，无滤镜路径）看得见
            # 变化，导出（fx=True，分层路径）却完全丢失。两条路径必须同语义，
            # 否则用户会以为「关键帧没生效」。
            #
            # 注入点放在 cover/fig 分流**之前**，因为 bg_jobs 里存的是 lay
            # 快照；下游 _paste_bg_layer -> paste_layer 认 lay["alpha"]。
            # 缓存的背景层会把 alpha 烘焙进去，所以 _bg_cache_key 也必须
            # 带上 alpha（否则整个淡入过程复用第一帧的半透明层）。
            if bool(lay.get("cover")) and V.alpha_enabled(clip):
                with contextlib.suppress(Exception):
                    _fa_bg = V.alpha_at(
                        clip, max(0.0, t - float(clip.get("start") or 0.0)))
                    if _fa_bg < 0.999:
                        lay = dict(lay)
                        lay["alpha"] = _fa_bg
            if bool(lay.get("cover")):
                # ★ v3.11.1：第 4 位带 clip —— _bg_pass 要用它取 clip["filter"]
                bg_jobs.append((img, lay, clip.get("source"), clip))
            elif is_fig:
                # v3.7.12：立绘**不做任何过渡**（用户明确要求），帧直出。
                # 原来曾计划在写循环里做 clip 边界交叉淡入，已整体移除 ——
                # 整帧混合会把切点前的旧表情混进新帧（表情残留的根源）。
                # v3.8.3：顺手查一眼是不是剪影占位卡。
                # 占位卡**不是异常**（它正常返回一张图），所以取帧失败
                # 留痕抓不到；只能靠「颜色数少得离谱」识别。同 clip 只查
                # 一次（placeholder_note 内部去重），成本可忽略。
                #
                # v3.10.3：**先查逐 clip 缓存**。原来这里每帧都跑
                # `_looks_like_placeholder`（实测 3.69 ms/次），而
                # placeholder_note 只对告警去重，判断本身白跑。
                if not placeholder_is_known_ok(clip):
                    if _looks_like_placeholder(img):
                        placeholder_note(clip, (clip.get("source") or {}).get(
                            "path"))
                    else:
                        placeholder_mark_ok(clip)
                # v3.8.14：4 元组 —— 多带一个槽位 key（fig-center/left/right），
                # 让 _fig_pass 能给**每个立绘**用它自己的滤镜参数，
                # 而不是所有立绘共用最后一组。
                _fkey_slot = _fig_slot_of_track(tr, lay)
                # ★ v3.11.2：「跟随前一个 clip」—— 与无滤镜路径同一口径。
                # 这里**只处理滤镜继承** —— layout/alpha 的跟随已由
                # `V.layout_with_follow` 统一完成（2026-12-16）。
                with contextlib.suppress(Exception):
                    if V.follow_enabled(clip):
                        _inh2 = V.inherited_of(tr, clip)
                        if _inh2 is not None:
                            _fkey_slot = _fig_slot_of_track(tr, lay)
                            _if2 = _inh2.get("filter")
                            if (isinstance(_if2, dict) and _if2
                                    and not (clip.get("filter") or {})):
                                clip = dict(clip)
                                clip["filter"] = dict(_if2)
                # ★ v3.11.8：人物 clip 的淡入淡出
                #
                # 把 alpha 注入 lay，下游 _paste_prep 会按它缩放整块 alpha。
                # 无 fade 的 clip 不写这个键（_paste_prep 里 lay.get 返回 None
                # -> 完全走原路径，零开销）。
                with contextlib.suppress(Exception):
                    # ★ v3.11.10：改用 alpha_at —— 同时支持
                    #   静态 alpha / alpha_keyframes / fade_in_ms+fade_out_ms
                    if V.alpha_enabled(clip):
                        _fa = V.alpha_at(
                            clip, max(0.0, t - float(clip.get("start") or 0.0)))
                        if _fa < 0.999:
                            lay = dict(lay)
                            lay["alpha"] = _fa
                    elif V.follow_enabled(clip):
                        # 自己没有 alpha 动画 -> 用跟随继承来的末帧 alpha
                        _inh3 = V.inherited_of(tr, clip)
                        if _inh3 is not None:
                            _ia3 = _inh3.get("alpha", 1.0)
                            if isinstance(_ia3, (int, float)) and _ia3 < 0.999:
                                lay = dict(lay)
                                lay["alpha"] = float(_ia3)
                fig_jobs.append((img, lay,
                                 bool(getattr(src, "is_static", False)),
                                 _fkey_slot,
                                 clip))          # v3.11.1：带 clip 取 filter
            else:
                main_jobs.append((img, lay, clip))   # v3.11.1：带 clip 取 filter
        # v3.7.1 背景转场（滤镜分层路径）：窗口内背景层要混「旧+新」两层。
        # 做法与无滤镜路径一致，但两帧都要**各自过一遍 bg 滤镜链**再混合
        # ——否则旧画面没滤镜、新画面有滤镜，交叉期间会看到色彩跳变。
        # v3.7.6：改成**惰性**计算（原来在这里无条件算两层，与下面
        # _bg_pass 里的 motion 组装重复取帧）。tr 也不再沿用循环残留值。
        _lay = {}

        def _bg_tr_layers():
            if "v" in _lay:
                return _lay["v"]
            v = None
            if bg_tr is not None:
                try:
                    import bg_transition as BT
                    for (t0, t1, pc, nc) in BT.plan(proj, aid):
                        if t0 - 1e-9 <= t <= t1 + 1e-9:
                            v = (_bg_layer(proj, pc, t, src_get, H, W,
                                           None, aid)
                                 if bg_tr[1] > 1e-6 else None,
                                 _bg_layer(proj, nc, t, src_get, H, W,
                                           None, aid)
                                 if bg_tr[2] > 1e-6 else None)
                            break
                except Exception:
                    v = None
            _lay["v"] = v
            return v
        bg_fx = fx_map.get("bg-main") or fx_map.get("bg")
        # ★ v3.11.1：背景 clip 自带的 filter 也并入 bg_fx。
        #
        # 背景层同一时刻只会有一个 cover clip（_track_clip_at 只取一个），
        # 所以取第一个 bg_job 的 clip 即可。
        # 顺序：clip 滤镜先过、时间轴 effects 后覆盖（effects 是演出指令，
        # 优先级高；与预览端 webgal_preview 的 setFilter 叠加口径一致）。
        with contextlib.suppress(Exception):
            _bg_clip0 = (bg_jobs[0][3]
                         if bg_jobs and len(bg_jobs[0]) > 3 else None)
            _bg_cf = _clip_filter_params(_bg_clip0, t)
            if _bg_cf and bg_fx:
                _m = dict(_bg_cf)
                _m.update(bg_fx)
                bg_fx = _m
            elif _bg_cf:
                bg_fx = _bg_cf
        # v3.8.14（用户：「worker4 就是爆脸」）：**fig 滤镜也必须按槽位分开**。
        #
        # 原写法：
        #     fig_fx = None
        #     for k, v in fx_map.items():
        #         if k.startswith("fig"): fig_fx = v
        # 把 fig-center / fig-left / fig-right **三个槽位的滤镜压成一个**，
        # 且遍历顺序决定谁最后胜出（dict 序里后出现的覆盖前面）。
        # 于是「给灯单独调的滤镜」会被套到爱音身上，反之亦然。
        #
        # 实测 projects\3话：t=178~205 有 fig-center 的滤镜（bevel/bloom），
        # t=250 变成 fig-center + fig-left 两个，t=362 三个都有 ——
        # 谁最后遍历到就用谁的参数，与画面上是哪个立绘无关。
        #
        # 现在留成 dict，让 _fig_pass 按每个 job 自己的槽位取。
        fig_fx_by_slot = {}
        for k, v in fx_map.items():
            if k.startswith("fig"):
                fig_fx_by_slot[k] = v
        # 注意：**不要**再合成一个「统一的 fig_fx」—— 那正是本次修的缺陷
        # （所有立绘共用最后一组滤镜）。_fig_pass 按 job 的槽位自己取。

        def _bg_pass():
            # v3.7.6 真 bug 修复：有 motion 指令时优先走 _compose_bg_motion。
            # 旧实现只会按 (wp, wn) 做线性混合，于是**滑入/推拉/模糊/冲击波
            # 在滤镜分层路径里全被退化成交叉渐变**（实测 slide fx 与 nofx
            # 逐帧均差 28~53、差异像素 190 万+；blur 丢模糊、shockwave 丢
            # 放大压暗）。这里把单层滤镜回调传进去，两层各自过滤镜链再混，
            # 色彩与「单层画面过滤镜」一致，转场期间不跳变。
            if bg_mo is not None:
                def _layer_fx(arr):
                    if bg_fx:
                        _fx_chain(arr, bg_fx, ctx)
                # v3.7.12：前场景用它自己边界前的滤镜（保持不变），后场景
                # 用它自己边界后的滤镜渐入。滤镜在场景边界突变时，两层各用
                # 各的才不会「前半被旧暗滤镜压暗、中点突然变亮」。
                _win = bg_mo["window"]
                _mid = (_win[0] + _win[1]) / 2.0

                def _fx_at(tt):
                    m = _active_fx(proj, tt, aid)
                    return m.get("bg-main") or m.get("bg")

                _fx_prev = _fx_at(_win[0] - 0.05)
                _fx_next = _fx_at(_mid)

                def _layer_fx_prev(arr):
                    if _fx_prev:
                        _fx_chain(arr, _fx_prev, ctx)

                def _layer_fx_next(arr):
                    if _fx_next:
                        _fx_chain(arr, _fx_next, ctx)

                if _compose_bg_motion(canvas, proj, t, aid, None, bg_mo,
                                      src_get, H, W, layer_fx=_layer_fx,
                                      layer_fx_prev=_layer_fx_prev,
                                      layer_fx_next=_layer_fx_next):
                    return
            # v3.7.1 背景转场回落：窗口内不查缓存（两层混合结果逐帧不同，
            # 缓存键也表达不了），直接把两层各自过滤镜再按权重混。
            layers0 = _bg_tr_layers()
            if layers0 is not None:
                A, B = layers0
                kind, wp, wn = bg_tr
                # v3.7.12：回落分支同样每层用自己场景的滤镜（与 motion
                # 分支同口径），不再共用 t 时刻滤镜造成中点跳变。
                _wins = BT.plan(proj, aid)
                _fxp = _fxn = bg_fx
                for (w0, w1, _pc, _nc) in _wins:
                    if w0 - 1e-9 <= t <= w1 + 1e-9:
                        _mp = _active_fx(proj, w0 - 0.05, aid)
                        _mn = _active_fx(proj, (w0 + w1) / 2.0, aid)
                        _fxp = _mp.get("bg-main") or _mp.get("bg") or bg_fx
                        _fxn = _mn.get("bg-main") or _mn.get("bg") or bg_fx
                        break
                layers = []
                for L, fx_use in ((A, _fxp), (B, _fxn)):
                    if L is None:
                        layers.append(None)
                        continue
                    # 单层转 float32 走滤镜链（与 _paste_bg_layer 后的
                    # bgc 同类型），保证滤镜语义一致
                    bgc = L.astype(np.float32)
                    if fx_use: _fx_chain(bgc, fx_use, ctx)
                    np.clip(bgc, 0, 255, out=bgc)
                    layers.append(bgc)
                A2, B2 = layers
                if A2 is None and B2 is None:
                    pass
                elif A2 is None:
                    # 单层也要乘自身权重
                    canvas[...] = (B2 * wn).astype(np.uint8)
                elif B2 is None:
                    canvas[...] = (A2 * wp).astype(np.uint8)
                else:
                    canvas[...] = (A2 * wp + B2 * wn).astype(np.uint8)
                return
            # v3.5.8：静态背景 + 纯空间滤镜 -> 整层结果缓存（bgc 是
            # float32 全帧，copy ~8ms，替代 paste+chain 的 ~60ms）
            bg_key = _bg_cache_key(bg_jobs, W, H, t)
            fsig = _fx_sig(bg_fx) if bg_key is not None else None
            ck2 = (bg_key, fsig) if fsig is not None else None
            # 命中前提：底层 _BG_CACHE 条目仍在——测试/清缓存语义下
            # （_BG_CACHE.clear()）派生的 fx 缓存一并失效，不留孤儿命中。
            if ck2 is not None:
                with _CACHE_LOCK:
                    hit = _BG_FX_CACHE.get(ck2) if bg_key in _BG_CACHE else None
                if hit is not None:
                    # v3.5.9 冗余修复：命中的是 uint8 层，**直写 canvas**——
                    # 旧路 hit(uint8)→bgc(float32)→canvas(uint8) 是双重转换
                    # 还白分配 25MB float32，这里省掉全部中间环节。
                    canvas[...] = hit
                    return
            if not bg_fx:
                _bg_u8 = np.zeros((H, W, 3), np.uint8)
                _paste_bg_layer(_bg_u8, bg_jobs, W, H, t)
                canvas[...] = _bg_u8
                if ck2 is not None:
                    _fx_cache_put(_BG_FX_CACHE, ck2, canvas)
                return
            _eg = _export_gpu()
            if (_fx_bevel is _FX_BEVEL_DEFAULT
                    and _eg is not None and _eg.available()):
                _bg_u8 = np.zeros((H, W, 3), np.uint8)
                _paste_bg_layer(_bg_u8, bg_jobs, W, H, t)
                _gpu_bg = _eg.gpu_fx_chain_bg(_bg_u8, bg_fx, ctx)
                if _gpu_bg is not None:
                    canvas[...] = _gpu_bg
                    if ck2 is not None:
                        _fx_cache_put(_BG_FX_CACHE, ck2, canvas)
                    return
            # 非命中才分配 float32 bgc（命中路径零分配）
            bgc = np.zeros((H, W, 3), np.float32)
            _paste_bg_layer(bgc, bg_jobs, W, H, t)
            if bg_fx: _fx_chain(bgc, bg_fx, ctx)
            np.clip(bgc, 0, 255, out=bgc)
            canvas[...] = bgc
            if ck2 is not None:
                # canvas 已完成 float32->uint8 截断转换，直接复用省去二次 astype
                _fx_cache_put(_BG_FX_CACHE, ck2, canvas)

        def _fig_pass():
            nonlocal fig                        # v3.5.9：惰性分配需回写外层
            # v3.5.8：全部立绘为静态源（is_static）+ 纯空间 fig 滤镜 ->
            # 立绘层整层缓存（paste+chain ~80ms -> copy ~12ms）
            #
            # v3.8.14（用户：「worker4 就是爆脸」）：**fkey 必须含槽位**。
            #
            # 原来的键只有 (id(img), x, y, scale, rot) + (fsig, W, H)，
            # 而 fsig 是「所有 fig-* 压成一个」的签名。于是：
            #   · 某帧只有爱音在 center、某帧只有灯在 right
            #   · 两帧 fig_jobs 长度都是 1，id(img) 在多线程下可能被复用
            #   · fsig 因为共用一个 fig_fx 也可能相同
            # -> **命中另一槽位的整层缓存**，而缓存里是那张 1920x1080 的
            #    完整立绘层（位置/尺寸都是别人的），直接 over 进 canvas，
            #    表现就是「一块被放大的立绘糊在画面中央」= 爆脸。
            #
            # 现在：每个 job 带自己的槽位 key，fkey 里体现槽位，且滤镜
            # 按槽位分别取 —— 缓存不再可能跨槽位串。
            _job_slots = tuple(str(j[3]) if len(j) > 3 else "" for j in fig_jobs)
            _fx_sigs = []
            for _j in fig_jobs:
                _sl = str(_j[3]) if len(_j) > 3 else ""
                _f = fig_fx_by_slot.get(_sl)
                _fx_sigs.append(_fx_sig(_f))
            # 整层缓存只在「所有立绘都没有各自滤镜」或「全部签名稳定」时可用
            fsig = (tuple(_fx_sigs) if _fx_sigs and all(
                s is not None for s in _fx_sigs) else None)
            # ★ v3.11.3（评审 P2）：缓存键必须**同时**含 clip 自己的滤镜签名。
            #
            # 原来只有槽位滤镜 `fsig`，没有 `clip["filter"]`。于是当
            # 「立绘是静态图」+「槽位有可缓存的时间轴滤镜」+「clip 自己
            # 又用了不同滤镜」三者同时成立时，换 clip 滤镜会**命中旧缓存**，
            # 画出上一个滤镜的结果。
            #
            # 拿不到签名（含不可哈希值等）就整层禁用缓存，宁可慢也不要错。
            _clip_sigs = []
            for _j in fig_jobs:
                _c = _j[4] if len(_j) > 4 else None
                _cf = (_c or {}).get("filter") if isinstance(_c, dict) else None
                if _cf:
                    # clip 滤镜可能已被继承/合并，先与槽位滤镜合并再取签名
                    _sl = str(_j[3]) if len(_j) > 3 else ""
                    _merged = dict(fig_fx_by_slot.get(_sl) or {})
                    if isinstance(_cf, dict):
                        _merged.update(_cf)
                    _clip_sigs.append(_fx_sig(_merged))
                else:
                    _clip_sigs.append(_fx_sig(
                        fig_fx_by_slot.get(str(_j[3]) if len(_j) > 3 else "")))
            csig = (tuple(_clip_sigs) if _clip_sigs and all(
                s is not None for s in _clip_sigs) else None)
            fkey = None
            if csig is not None and fig_jobs and \
                    all(st for _i, _l, st, *_r in fig_jobs):
                # ★ 2026-12-19：**fkey 还要带 alpha 和 focus_blur**。
                #
                # 与 _PASTE_CACHE / _BG_CACHE 同一个坑（第三个实例）：
                # 原来 fkey 只有 id/img 位置旋转缩放 + 滤镜签名，不含
                # alpha —— 于是淡出过程中第一帧的（半透明）结果被整层缓存，
                # 后续 alpha 变化全部命中同一键，画面「停在初始透明度」。
                #
                # 实测（8话 c69_x2_n1_n2 fade_out_ms=1200）：t=366.4 的
                # alpha=0.4017 与 t=364 的 alpha=1.0 命中同一 fkey，
                # 两帧逐像素差 0.00 —— 淡出完全失效。
                #
                # 注意用 `is None` 判断，**不能 `alpha or 1.0`**
                # （alpha=0.0 是合法值，`0.0 or 1.0` 会变回 1.0）。
                def _fig_alpha_key(lay):
                    _a = lay.get("alpha")
                    try:
                        return 1.0 if _a is None else round(float(_a), 4)
                    except (TypeError, ValueError):
                        return 1.0

                def _fig_fb_key(lay):
                    _f = lay.get("focus_blur")
                    try:
                        return 0.0 if _f is None else round(float(_f), 3)
                    except (TypeError, ValueError):
                        return 0.0

                fkey = tuple(
                    (id(img), round(float(lay["x"]), 6),
                     round(float(lay["y"]), 6),
                     round(float(lay["scale"]), 6),
                     round(float(lay["rot"]), 6),
                     _fig_alpha_key(lay), _fig_fb_key(lay))
                    for img, lay, _st, *_r in fig_jobs) \
                    + (csig, _job_slots, W, H)
            if fkey is not None:
                hit = _fx_cache_get(_FIG_FX_CACHE, fkey)
                if hit is not None:
                    if _lmode in ("fig_alpha", "layers"):
                        fig = hit.copy()
                        return
                    # v3.5.9：跳过 fig 层分配与拷贝，直接随 bbox over 叠进
                    # canvas——命中帧消除 8.3MB 分配 + 全帧拷贝。
                    alpha = hit[..., 3]
                    rows_nz = np.any(alpha > 0, axis=1)
                    if rows_nz.any():
                        cols_nz = np.any(alpha > 0, axis=0)
                        ys = np.nonzero(rows_nz)[0]
                        xs = np.nonzero(cols_nz)[0]
                        by, bx = int(ys[0]), int(xs[0])
                        bh, bw = int(ys[-1]) - by + 1, int(xs[-1]) - bx + 1
                        sub_fig = hit[by:by + bh, bx:bx + bw]
                        sub = canvas[by:by + bh, bx:bx + bw]
                        # v3.10.4：float32 混合 -> _over_rgba（cv2 SIMD u8）。
                        # 实测 700x900 bbox：69.9ms -> 17.5ms（快 4.0x）。
                        # 代价：最大差 1 灰阶、14.8% 像素不同（用户已接受）。
                        # canvas 是三通道无 alpha，正好匹配 _over_rgba 的签名。
                        _over_rgba(sub, sub_fig[..., :3], sub_fig[..., 3])
                    return
            # v3.8.14：**每个立绘过自己的滤镜链**。
            #
            # 原写法是「全部贴完，最后整体 _fx_chain_rgba(fig, fig_fx)」——
            # 等于把最后一组 fig-* 滤镜套到所有立绘上（爱音会吃到灯的
            # bevel/bloom 参数）。现在逐 job 处理：贴一层，若该槽位有滤镜
            # 就只对**这一层**过的区域滤镜。
            #
            # 实现上仍然共用一张 fig 层（下游 _paste_over 需要整层），
            # 但每个 job 的滤镜只作用于它自己的 bbox 区域。
            def _prep_one_fig(_j):
                _img, _lay, _st = _j[0], _j[1], _j[2]
                _sl = str(_j[3]) if len(_j) > 3 else ""
                _one_fx = fig_fx_by_slot.get(_sl)
                _clip_obj = _j[4] if len(_j) > 4 else None
                _clip_filt = _clip_filter_params(_clip_obj, t)
                if _clip_filt and not _one_fx:
                    _one_fx = _clip_filt
                elif _clip_filt and _one_fx:
                    _merged = dict(_clip_filt)
                    _merged.update(_one_fx)
                    _one_fx = _merged
                if not _one_fx:
                    return ("plain", _img, _lay, _st)
                # 直接走 _paste_prep 拿到画布坐标的 (sub_rgb, sub_a)，
                # 省掉整外框 _tmp 分配、_lay_small 换算与 _paste_over 拷贝。
                _prep = _paste_prep(_img, _lay, W, H)
                if _prep is None:
                    return None
                _srgb, _sa, _px0, _py0, _px1, _py1, _op = _prep
                if _op:
                    _r0, _r1, _c0, _c1 = 0, _sa.shape[0], 0, _sa.shape[1]
                else:
                    _rows = np.any(_sa > 0, axis=1)
                    if not _rows.any():
                        return None
                    _cols = np.any(_sa > 0, axis=0)
                    _r0 = int(np.argmax(_rows))
                    _r1 = len(_rows) - int(np.argmax(_rows[::-1]))
                    _c0 = int(np.argmax(_cols))
                    _c1 = len(_cols) - int(np.argmax(_cols[::-1]))
                # v3.12：bloom 外发光动态外扩（同 interleaved 分支）
                _PAD = (max(12, min(64, int(round(
                    _fx_num(_one_fx.get("bloomBlur")) * 3.5)) + 12))
                    if _fx_num(_one_fx.get("bloom")) > 0 else 12)
                _cy0 = max(0, _py0 + _r0 - _PAD)
                _cy1 = min(H, _py0 + _r1 + _PAD)
                _cx0 = max(0, _px0 + _c0 - _PAD)
                _cx1 = min(W, _px0 + _c1 + _PAD)
                _sh, _sw = _cy1 - _cy0, _cx1 - _cx0
                if _sh <= 0 or _sw <= 0:
                    return None
                _sub = np.zeros((_sh, _sw, 4), np.uint8)
                _oy = (_py0 + _r0) - _cy0
                _ox = (_px0 + _c0) - _cx0
                _ch, _cw = _r1 - _r0, _c1 - _c0
                _sub_a = _sa[_r0:_r1, _c0:_c1]
                _sub_r = _srgb[_r0:_r1, _c0:_c1]
                _dst_sub = _sub[_oy:_oy + _ch, _ox:_ox + _cw]
                if _op:
                    _dst_sub[..., :3] = _sub_r
                    _dst_sub[..., 3] = 255
                else:
                    _nz = _sub_a > 0
                    np.copyto(_dst_sub[..., :3], _sub_r, where=_nz[..., None])
                    _dst_sub[..., 3] = _sub_a
                _fx_chain_rgba(_sub, _one_fx, ctx)
                return ("fx", _sub, _cy0, _cy1, _cx0, _cx1)

            if len(fig_jobs) >= 2:
                _f_futs = [_fx_pool().submit(_prep_one_fig, _j)
                           for _j in fig_jobs[1:]]
                _f_res = [_prep_one_fig(fig_jobs[0])] + [fu.result() for fu in _f_futs]
            else:
                _f_res = [_prep_one_fig(_j) for _j in fig_jobs]

            for _r in _f_res:
                if _r is None:
                    continue
                if fig is None: fig = np.zeros((H, W, 4), np.uint8)
                if _r[0] == "plain":
                    _paste_rgba(fig, _r[1], _r[2], static=_r[3])
                else:
                    _, _sub, _cy0, _cy1, _cx0, _cx1 = _r
                    _dst = fig[_cy0:_cy1, _cx0:_cx1]
                    if int(_dst[..., 3].max()) == 0:
                        _dst[...] = _sub
                    else:
                        _dst3 = _dst[..., :3]
                        _over_rgba(_dst3, _sub[..., :3], _sub[..., 3])
                        np.maximum(_dst[..., 3], _sub[..., 3],
                                   out=_dst[..., 3])
            if fkey is not None: _fx_cache_put(_FIG_FX_CACHE, fkey, fig)

        # v3.5.8（task-74）任务3：bg 层与 fig 层完全独立（各自数组、ctx
        # 只读、_BG_CACHE/_PASTE_CACHE 分别单线程访问），numpy/cv2 大
        # 操作释放 GIL——双线程并行；单层为空时保持串行省调度开销。
        if _PROF_ON and _t_all0 is not None:
            with contextlib.suppress(Exception):
                _EPF_MOD.record(
                    "compose.collect",
                    (time.perf_counter() - _t_all0) * 1000.0)
        if _lmode == "fig_alpha":
            bg_jobs = []
        elif _lmode == "bg_only":
            fig_jobs = []

        if bg_jobs and fig_jobs:
            # v3.9.3 计时口径修复（GPT 审查 `木偶-v3.9.2-P0埋点审查.md` 指出）：
            #
            # **原来的埋点是错的**：
            #     f1 = submit(_bg_pass); f2 = submit(_fig_pass)   # 两个同时开跑
            #     _t_bg0 = now; f1.result(); _bg_ms = ...          # 等 bg 完成
            #     _t_fig0 = now; f2.result(); _fig_ms = ...        # ← 这时 fig 可能已经跑完
            #
            # 所以 compose.fig 记录的是「bg 完成后 fig **还剩**多少时间」，
            # 不是 fig 的总执行时间。若 fig 比 bg 快，测出来接近 0。
            # 我据此算的「401 − 204 = 非 L2D 197ms」因此完全不成立。
            #
            # 修法（GPT 建议）：把计时包进**任务内部**，测任务真实执行墙钟。
            # 这样还顺带把「线程池排队时间」算进去（提交→真正开始跑之间），
            # 那正是要观察的 D 项。
            #
            # 额外补三个 GPT 要求区分的指标（用模块级字典按 Future 记时刻，
            # 不改并发结构）：
            #     compose.bg_exec / compose.fig_exec  任务体内执行耗时（含排队）
            #     compose.fig_wait                    调用方等 Future 的时间
            # 二者之差 = 调用方已经等掉的部分，能区分「任务慢」与「排队慢」。
            # v3.9.5：把 submit 时刻一起传进去，才能独立测排队
            _t_sub = time.perf_counter()
            f1 = _fx_pool().submit(_timed_pass, "compose.bg", _bg_pass, _t_sub)
            if _PROF_ON:
                _t_w0 = time.perf_counter()
                _timed_pass("compose.fig", _fig_pass, _t_sub)
                f1.result()               # 异常照常上抛（语义同串行）
                with contextlib.suppress(Exception):
                    _EPF_MOD.record("compose.wait_both",
                                    (time.perf_counter() - _t_w0) * 1000.0)
            else:
                _fig_pass()
                f1.result()               # 异常照常上抛（语义同串行）
        else:
            # 单层情况：也要测，且要区分是哪一层（原来完全没有埋点，
            # 导致「只有一层」的场景统计缺失 —— GPT 也指出了这点）
            _t_sub1 = time.perf_counter()
            if bg_jobs:
                _timed_pass("compose.bg", _bg_pass, _t_sub1)
            if fig_jobs:
                _timed_pass("compose.fig", _fig_pass, _t_sub1)
        if _lmode == "fig_alpha":
            return fig if fig is not None else np.zeros((H, W, 4), np.uint8)
        if _lmode == "bg_only":
            return canvas
        if _lmode == "layers":
            _sub_out = None
            if subtitle:
                _pa_l = 1.0
                if bg_tr is not None:
                    try:
                        import bg_transition as BT
                        _kind, _wp, _wn = bg_tr
                        _k = min(_wp, _wn) if _kind == BT.KIND_CROSSFADE else \
                            (1.0 - max(_wp, _wn))
                        _pa_l = 1.0 - 0.85 * max(0.0, min(1.0, _k))
                    except Exception:
                        _pa_l = 1.0
                _sub_out = np.zeros((H, W, 4), np.uint8)
                _draw_dialogue_rgba(_sub_out, proj, t, aid, panel_alpha=_pa_l)
            return {
                "bg": canvas,
                "fig": fig if fig is not None else np.zeros((H, W, 4), np.uint8),
                "sub": _sub_out,
            }
        # canvas 已由 _bg_pass 填好（命中=缓存直写、非命中=转换拷贝）
        # v3.5.9：fig 层 alpha-over 先裁剪到 alpha 非零包围盒——立绘通常
        # 只占画面一块，bbox 外的 fig 全透明（混合恒等，canvas 不变），
        # 全帧 numpy 复合运算只在有内容的区域做。实测 1080p 立绘占 40%
        # 画面时 71.7 → 31.7ms，**逐像素 maxdiff 0**（纯实现替换）。
        # fig 全透明/为 None（缓存命中已直接 over）时整个跳过。
        # bbox 用 numpy 行列 any（2.4ms）而非 cv2.findNonZero（7.0ms）。
        if fig is not None:
            alpha = fig[..., 3]
            rows_nz = np.any(alpha > 0, axis=1)
        else: rows_nz = np.zeros(0, bool)
        if rows_nz.any():
            cols_nz = np.any(alpha > 0, axis=0)
            ys = np.nonzero(rows_nz)[0]
            xs = np.nonzero(cols_nz)[0]
            by, bx = int(ys[0]), int(xs[0])
            bh, bw = int(ys[-1]) - by + 1, int(xs[-1]) - bx + 1
            sub_fig = fig[by:by + bh, bx:bx + bw]
            sub = canvas[by:by + bh, bx:bx + bw]
            # v3.10.4：float32 混合 -> _over_rgba（实测快 4.0x，最大差 1 灰阶）
            _over_rgba(sub, sub_fig[..., :3], sub_fig[..., 3])
        for _mj in main_jobs:                       # 其余轨仍在最上层
            # ★ v3.11.1：main_jobs 现在是 3 元组（img, lay, clip）。
            # 兼容老 2 元组，避免任何没改到的路径解包崩溃。
            img = _mj[0]
            lay = _mj[1]
            _mc = _mj[2] if len(_mj) > 2 else None
            _mcf = _clip_filter_params(_mc, t)
            if _mcf and img is not None:
                # 就地过滤镜：main 层是普通 RGB(A) uint8，转 float32 过滤镜链再转回。
                # 注意：**滤镜失败只记一次错，不能静默**（第一版用
                # contextlib.suppress 吞异常，结果「代码看着对、画面没变」，
                # 查了很久 —— 静默 except 是这类 bug 的温床）。
                try:
                    _arr = np.asarray(img)
                    # 源帧可能是 RGBA（立绘/图片源常见 4 通道），
                    # _fx_chain 只处理 RGB —— 直接喂 4 通道会因 matmul
                    # 形状不匹配而抛异常（被下方 except 记下，但画面不变）。
                    if _arr.ndim == 3 and _arr.shape[2] == 4:
                        _rgb = _arr[..., :3].astype(np.float32)
                        _alpha = _arr[..., 3]
                        _fx_chain(_rgb, _mcf, ctx)
                        np.clip(_rgb, 0, 255, out=_rgb)
                        img = np.dstack([_rgb.astype(np.uint8), _alpha])
                    else:
                        _f32 = _arr.astype(np.float32)
                        _fx_chain(_f32, _mcf, ctx)
                        np.clip(_f32, 0, 255, out=_f32)
                        img = _f32.astype(np.uint8)
                except Exception as _fxe:
                    _frame_error_note(_mc, _fxe, where="main.filter")
            paste_layer(canvas, img, lay)
    if subtitle:
        # v3.7.1：转场期间让底部面板跟着画面一起暗下去（文字不暗）。
        # 暗度取「背景转场进度」：黑场最黑处面板几乎全暗，交叉渐变只轻微压暗。
        _pa = 1.0
        if bg_tr is not None:
            try:
                import bg_transition as BT
                _kind, _wp, _wn = bg_tr
                _k = min(_wp, _wn) if _kind == BT.KIND_CROSSFADE else \
                    (1.0 - max(_wp, _wn))
                _pa = 1.0 - 0.85 * max(0.0, min(1.0, _k))   # 最低留 15%
            except Exception:
                _pa = 1.0
        # v3.9.0 P0 埋点：字幕单独计时（用户问过"字幕慢"，实测只占 0.5~3.8ms，
        # 这里持续记录，将来若变慢能立刻从画像里看出来）。
        if _PROF_ON:
            _t_sub0 = time.perf_counter()
            _draw_dialogue(canvas, proj, t, aid, panel_alpha=_pa)
            with contextlib.suppress(Exception):
                _EPF_MOD.record("compose.sub",
                                (time.perf_counter() - _t_sub0) * 1000.0)
        else:
            _draw_dialogue(canvas, proj, t, aid, panel_alpha=_pa)
    # v3.6.2：转场的视频侧近似——在背景轨（最底可见视频轨）的片段进出
    # 边界把整帧向黑场淡化（fade-through-black）。
    #
    # v3.7.16 **彻底停用**（用户报「闪烁撞上之前做到黑场转场的残留」）：
    # 旧保护写成 `if bg_tr is None:` —— 但 bg_tr = BT.weights() 只在**转场
    # 窗口内**非 None，窗口外一律 None。于是整片**除了转场窗口那一瞬**，
    # 都在走旧的黑场逻辑：每个背景片段的进出边界起 2 秒（transition.
    # duration_ms=2000）把**整帧**乘到 0.0~1.0（实测 55.0s 系数 0.473、
    # 93.0s 系数 0.450），字幕一起被压暗 —— 就是用户看到的闪烁。
    #
    # 现在：只要工程**配置了背景转场**（bg_transition 有合法 kind），就完全
    # 不走这条旧路径。旧路径只保留给「完全没配背景转场」的老工程，保证
    # 它们逐像素不变。
    if not BT_has_config(proj):
        f = _scene_fade(proj, t, aid)
        if f < 1.0: np.multiply(canvas, f, out=canvas, casting="unsafe")
    return canvas


def BT_has_config(proj):
    """工程是否配置了背景转场（有合法 kind -> 新路径接管，不再走旧黑场）。"""
    try:
        import bg_transition as BT
        return BT.config(proj) is not None
    except Exception:
        return False


def _scene_fade(proj, t, aid):
    """t 时刻整帧淡化系数 0..1（1=不淡）。见 compose_frame 调用点注释。"""
    tr = proj.get("transition") if isinstance(proj, dict) else None
    if not isinstance(tr, dict): return 1.0
    if not (tr.get("enter") or tr.get("exit")): return 1.0
    try:
        dur = float(tr.get("duration_ms") or 300) / 1000.0
    except (TypeError, ValueError):
        dur = 0.3
    dur = max(0.05, min(2.0, dur))
    tracks = V._tracks_of(proj, aid)
    bottom = None
    for trk in tracks:
        if isinstance(trk, dict) and trk.get("kind") == "video" \
                and not trk.get("hidden"):
            bottom = trk
            break
    if bottom is None: return 1.0
    f = 1.0
    eps = 1e-6
    for c in (bottom.get("clips") or []):
        s = float(c.get("start") or 0.0)
        e = s + float(c.get("dur") or 0.0)
        if s - eps <= t < e - eps:
            if t - s < dur: f = min(f, (t - s) / dur)
            if e - t < dur: f = min(f, (e - t) / dur)
            break
    return max(0.0, min(1.0, f))


class SourceManager:
    """source dict -> FrameSource 缓存池；close_all 释放。

    v3.8.2（剧本创作实测：workers=4 概率性「爆脸」，workers=1 正常）：
    **这个类原本既不是线程安全的，也没有考虑"同一对象被多线程共用"**。

    两个独立缺陷：

    ① `self._cache[k] not in -> open_source()` 没有锁。
       多 worker 并发首次取同一 source 时会各自 open 一次（后半句赋值会
       覆盖前一个，被覆盖的那个**永不 close** —— 泄漏 + WebEngine 视图堆积）。

    ② 更要紧的：`get()` 按路径缓存，**同一路径永远返回同一个对象**，
       而 `PuppetSource` 带可变状态：
           set_preset(motion, expression)  -> 改 self._motion_id/_expression_id
           frame(t)                        -> 读 self._motion_id/_expression_id
       compose_frame 里的顺序是：
           src = src_get(clip["source"])       # 拿对象
           src.set_preset(clip.motion, ...)    # 写状态
           img = src.frame(t)                  # 读状态
       多线程下这就是经典的读写竞态：
           线程A set_preset("smile01") -> 线程B set_preset("idle01")
           -> 线程A frame() 读到 idle01 的动作，但用 smile01 的 clip 参数
       立绘本体来自 A 的 clip、动作来自 B 的 —— 画面于是错乱，
       而 `_paste_prep` 拿到尺寸/内容对不上的位图，`s0=min(W/w,H/H)` 算出
       异常大的缩放 -> **正好是"一块矩形被放大糊住"的形态**。

    修法：
      · 加锁保护 open（①）
      · **加一把"取帧锁"**：把「set_preset + frame」这一对操作变成原子的。
        不改 PuppetSource 的接口（改动面太大，且图片/视频源也需要保护），
        在管理器层提供 `frame_of(source, motion, expression, t, lip...)`
        一次性做完三件事（②）。
    """

    def __init__(self):
        self._cache = {}
        self._lock = threading.RLock()      # 保护 _cache
        # 取帧锁：set_preset + frame 必须原子。
        # 用 RLock 是因为 frame_of 内部可能重入（同线程嵌套调用）。
        self._frame_lock = threading.RLock()

    def get(self, source):
        k = source_key(source)
        # ① 双重检查 + 锁，避免并发重复 open（泄漏）
        if k not in self._cache:
            with self._lock:
                if k not in self._cache:
                    import video_source as VS
                    self._cache[k] = VS.open_source(source)
        return self._cache[k]

    def frame_of(self, source, t, motion=None, expression=None,
                 lip=None, lip_gain=None, lip_tag=None):
        """**线程安全取帧**：set_preset + frame 合并成一个原子操作。

        替代原来「src_get -> set_preset -> frame」三步裸调用。
        参数与 PuppetSource 的那几个属性一一对应；非 PuppetSource
        （图片/视频）忽略这些参数，只做 frame。

        返回 ndarray 或 None（与 frame() 同语义）。
        """
        src = self.get(source)
        with self._frame_lock:
            setp = getattr(src, "set_preset", None)
            if callable(setp):
                setp(motion or "", expression or "")
            if hasattr(src, "_lip_vals"):
                src._lip_vals = lip
                src._lip_gain = lip_gain
                if hasattr(src, "_lip_tag"):
                    src._lip_tag = lip_tag
            return src.frame(t)

    def close_all(self):
        # v3.9.2 P0 埋点：GPT 点名要看 VideoSource 的
        # seek / seq_reads / cache_hits —— 判断「视频素材解码是否变慢」。
        #
        # VideoSource 早就维护了 self.stats（cache_hits/decodes/seeks/
        # seq_reads 四个计数器，见 video_source.py:408/415/421/423/444），
        # 只是一直没人读。这里在关闭前汇总一次灌进画像。
        #
        # 为什么在 close_all 里做：这是导出结束的**唯一必经点**
        # （finally 里对所有 _TLS_SMS 逐个调用），
        # 和 _emit_done 集中告警是同一个理由 —— 分散着写必然漏。
        if _PROF_ON:
            with contextlib.suppress(Exception):
                agg = {"cache_hits": 0, "decodes": 0,
                       "seeks": 0, "seq_reads": 0}
                n_src = 0
                with self._lock:
                    _vals = list(self._cache.values())
                for s in _vals:
                    st = getattr(s, "stats", None)
                    if not isinstance(st, dict):
                        continue
                    n_src += 1
                    for k in agg:
                        with contextlib.suppress(Exception):
                            agg[k] += int(st.get(k) or 0)
                if n_src:
                    _EPF_MOD.count("vsrc.n", n_src)
                    for k, v in agg.items():
                        _EPF_MOD.count("vsrc." + k, v)
        with self._lock:
            items = list(self._cache.values())
            self._cache.clear()
        for s in items:
            with contextlib.suppress(Exception):
                s.close()
        # v3.5.8：source 实例释放后其静态数组 id 可能被复用——贴层缓存
        # 必须随之清空（正确性兜底，见 _PASTE_CACHE 注释）。
        _paste_cache_clear()
        _fx_cache_clear()


# ══════════════════════════════════════════════════════════════════════
#  立绘渲染会话：**唯一一处**决定「立绘是逐帧动画还是剪影」的地方
# ══════════════════════════════════════════════════════════════════════
#
# ## 为什么需要这一层（P0-2：preview.frame 里人物全是灰剪影）
#
# `PuppetSource` 在**构造时**就定死了自己走哪条路（video_source.py
# 554~620 行）：
#
#     self._l2d_prefetch = l2d_prefetch.prefetch() 若 ready()
#     self._l2d_animate  = l2d_pump.pump().enabled
#     if 有预渲染 或 泵开着:  is_static=False（真立绘，逐帧问渲染器）
#     else:                  self._atlas = _silhouette_card(...)  # 灰剪影
#                            placeholder = "cubism2_atlas"
#
# 也就是说：**「备好预渲染/泵」必须发生在「取 source」之前**，顺序颠倒
# 就再也无法挽回（SourceManager 按路径缓存，缓存里躺着的就是剪影对象）。
#
# 导出侧（video_workbench._start_export）本来就做了这一步：先
# `LP.build_for_project`，再 `pm.configure/start`，最后才让
# VideoExportWorker 里的 SourceManager 去 open 素材。于是导出正常。
#
# 而 `preview.*` 从来没有这一步 —— 它直接 `wb._sources.get(...)`，
# 那是工作台启动时建的 SourceManager，里面的 PuppetSource 全是剪影。
# 结果就是背景正常、人物纯灰：画面里"有东西"（alpha 覆盖约 15~30%），
# **而且不报错**，所以看起来像"渲染成功但人物没画出来"。
#
# 现在把这段姿势收敛到 `l2d_begin / l2d_end / l2d_session` 三个函数：
#   · 导出：_start_export -> l2d_begin（照旧，附带 UI 提示）
#   · 预览：preview_vision.RenderSession -> l2d_session（新增）
# 两边同一个真相，不会再各自漂。


def l2d_begin(proj, fps=None, workers=1, animate=True, render_size=None):
    """按「导出同款姿势」备好立绘渲染条件（主线程调用）。

    三步，顺序不能变：
        ① 定格预渲染（`l2d_prefetch.build_for_project`）—— 泵的兜底帧
        ② 泵 configure + start（`l2d_pump`）—— 逐帧动画/口型
        ③ 记录 render_size（泵按输出尺寸渲染，省 2~4 倍像素）

    参数：
        proj         工程 dict（只读，用于收集立绘状态）
        fps          相位网格帧率，默认取 proj["fps"]
        workers      并行线程数（决定 ring 容量），默认 1
        animate      False = 显式定格（会把残留的 enabled 收回去）
        render_size  (W, H) 或 None（None = 不改，导出由 worker 自己设）

    返回证书 dict（供调用方提示/回包用）：
        animate   本次是否真的逐帧渲染（泵起着 = True）
        owned     泵是不是**本次调用起的**（True 才轮到本次收尾去停它）
        prefetch  预渲染可用的状态数
        want      工程里立绘状态总数（>0 却没有 prefetch = 渲染器没就绪）
        pump      start() 的原样返回
        reason    失败原因（成功为 ""）
    """
    cert = {"animate": False, "owned": False, "prefetch": 0, "want": 0,
            "pump": False, "reason": "", "render_size": render_size}
    # ---- ① 定格预渲染 ----
    # 必须在主线程：QWebEngine/渲染器不能跨线程（见 l2d_prefetch 模块注释）。
    # 这里**不因失败而中断** —— 拿不到定格图还有剪影兜底，绝不阻断调用方。
    try:
        import l2d_prefetch as LP
        cert["want"] = len(LP.L2DPrefetch.collect_states(proj or {}))
        # ★ v3.11.27：**预渲染按实际输出尺寸渲染**。
        #
        # 原来不带尺寸 -> 渲染器按默认 1920x1080 建，预渲染每张都出 1080p
        # （慢 4 倍），而泵按 800x450 请求时又会让渲染器**整个重建**
        # （预览第一帧额外卡一下，且要重建 Node 进程）。
        # 预览传了 render_size 时，预渲染与泵同尺寸，渲染器只建一次。
        cert["prefetch"] = int(LP.build_for_project(
            proj or {}, render_size=render_size) or 0)
    except Exception:
        pass
    # ---- ② 泵 ----
    if animate:
        try:
            import l2d_pump as LPM
            pm = LPM.pump()
            # ★ 归属判定：泵是全局单例。若它**已经在跑**（导出正在进行），
            # 这次调用只借用、绝不能 configure/stop —— 否则一次
            # preview.frame 就会把正在导出的片子打成定格废片。
            if bool(getattr(pm, "_active", False)):
                cert["pump"] = True
                cert["animate"] = True
                cert["owned"] = False
                return cert
            eff_fps = (float(fps) if fps
                       else float((proj or {}).get("fps") or 30.0))
            pm.configure(True, eff_fps, normalize_workers(workers))
            if render_size:
                with contextlib.suppress(Exception):
                    pm.set_render_size(int(render_size[0]),
                                       int(render_size[1]))
            cert["pump"] = bool(pm.start())
            cert["animate"] = cert["pump"]
            cert["owned"] = cert["pump"]
            if not cert["pump"]:
                cert["reason"] = pm.reason() or "泵启动失败"
                # start 失败要把全局 enabled 收回去：否则 PuppetSource 以为
                # 动画在跑，逐帧 request 全部撞超时（每帧白等 REQUEST_TIMEOUT）
                with contextlib.suppress(Exception):
                    pm.configure(False)
        except Exception as e:
            cert["reason"] = "泵异常: %s" % str(e)[:120]
            with contextlib.suppress(Exception):
                import l2d_pump as LPM
                LPM.pump().configure(False)
    else:
        # 显式定格：**不能依赖全局残留状态**（见 _start_export 里的长注释：
        # 否则「这次有没有立绘」取决于上一次谁把它设成了什么）。
        with contextlib.suppress(Exception):
            import l2d_pump as LPM
            LPM.pump().configure(False)
    return cert


def l2d_end(cert=None):
    """收尾：只停**自己起的**泵，别人的泵一概不碰。

    导出走 `_export_done` 自己收（它要拿 stats 报健康度），预览走这里。
    """
    cert = cert or {}
    out = {"stopped": False, "stats": {}}
    if not cert.get("owned"):
        return out                    # 借用别人的泵：不动它
    with contextlib.suppress(Exception):
        import l2d_pump as LPM
        pm = LPM.pump()
        out["stats"] = dict(getattr(pm, "stats", {}) or {})
        pm.stop()
        pm.configure(False)
        out["stopped"] = True
    return out


@contextlib.contextmanager
def l2d_session(proj, fps=None, workers=1, animate=True, render_size=None):
    """预览用的一次性会话：备好条件 + 一个干净的 SourceManager。

    yield dict:
        cert    l2d_begin 的证书（判断本次是 animated 还是 static）
        sm      **新的** SourceManager —— 必须新开，不能用 wb._sources：
                后者的 PuppetSource 是在"没有泵、没有预渲染"的时候构造的，
                已经固化成剪影对象了（见上方长注释）
        animate bool
    """
    cert = l2d_begin(proj, fps=fps, workers=workers, animate=animate,
                     render_size=render_size)
    sm = SourceManager()
    try:
        yield {"cert": cert, "sm": sm, "animate": bool(cert.get("animate"))}
    finally:
        # close_all 会连带清 _PASTE_CACHE / _FX_CACHE（见 SourceManager
        # 的注释：id 复用会让贴层缓存串帧）
        with contextlib.suppress(Exception):
            sm.close_all()
        with contextlib.suppress(Exception):
            l2d_end(cert)


# ---------------- 混音 ----------------
def _kf_curve_np(kfs, ms_array, default=0.0):
    """向量化关键帧插值：ms_array(浮点毫秒数组) -> float32 值曲线。

    v3.11.2。为什么单独写一个而不用 `V._kf_value_at` 逐点调：
    一首 4 分钟的歌在 44.1kHz 下有 1000 万样本，Python 逐点循环
    要几十秒；用 np.interp 是一次向量化调用（毫秒级）。

    `V._kf_value_at` 与这里语义必须一致（同一份关键帧、同一插值规则）：
      · 低于首帧 -> 首帧值
      · 高于末帧 -> 末帧值
      · 中间 -> 线性插值
    np.interp 的端点行为正好就是这个（左取首、右取末）。
    """
    if not kfs:
        return np.full(len(ms_array), float(default), np.float32)
    xs = np.array([float(k["t"]) for k in kfs], np.float64)
    ys = np.array([float(k["v"]) for k in kfs], np.float64)
    out = np.interp(np.asarray(ms_array, np.float64), xs, ys)
    return out.astype(np.float32)


def _place(buf, samples, at_sample):
    """把 samples 放到 buf[at_sample:]，饱和截断。"""
    n = len(samples)
    i0 = max(0, at_sample)
    if i0 >= len(buf): return
    take = min(n, len(buf) - i0)
    buf[i0:i0 + take] = np.clip(buf[i0:i0 + take].astype(np.int64)
                                + samples[:take].astype(np.int64),
                                -32768, 32767).astype(np.int16)


def _place_stereo(buf2d, samples2d, at_sample):
    """把 (N,2) 立体声放到 buf2d[at_sample:]，饱和截断。

    v3.11.2。与 `_place` 同语义，只是按 2 通道累加。
    用 int32 中间量（不是 int64）：样本数最多几百万，int32 够用且快一倍。
    """
    n = samples2d.shape[0]
    i0 = max(0, at_sample)
    if i0 >= buf2d.shape[0]: return
    take = min(n, buf2d.shape[0] - i0)
    if take <= 0: return
    cur = buf2d[i0:i0 + take].astype(np.int32)
    cur += samples2d[:take].astype(np.int32)
    np.clip(cur, -32768, 32767, out=cur)
    buf2d[i0:i0 + take] = cur.astype(np.int16)


def extract_audio(path):
    """任意媒体 -> (int16 mono, sr)。wav 直读；其余 ffmpeg 转；失败 (None, 0)。"""
    if not path or not os.path.isfile(path): return None, 0
    if path.lower().endswith(".wav"):
        try:
            with wave.open(path, "rb") as wf:
                sr = wf.getframerate()
                raw = wf.readframes(wf.getnframes())
            a = np.frombuffer(raw, dtype=np.int16)
            if a.size % max(1, wf.getnchannels()): a = a[:-(a.size % wf.getnchannels())]
            ch = max(1, wf.getnchannels())
            mono = a.reshape(-1, ch).mean(axis=1).astype(np.int16) if ch > 1 else a
            return mono, sr
        except Exception:
            return None, 0
    ff = ffmpeg_path()
    if not ff: return None, 0
    tmp = tempfile.mktemp(suffix=".wav")
    try:
        subprocess.run(
            [ff, "-y", "-i", path, "-vn", "-ac", "1", "-ar", "44100",
             "-sample_fmt", "s16", tmp],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=0x08000000, timeout=120)
        return extract_audio(tmp)
    except Exception:
        return None, 0
    finally:
        with contextlib.suppress(OSError): os.remove(tmp)


def _voice_dur_map(proj, aid=None):
    """{(归一化素材路径, 起点秒): 真实配音时长} —— 修「语音被截断」用。

    **为什么需要它**（v3.7.6，用户报「语音被截断了」）：
    同一个配音时长在工程里有**两份**记录，而且可能不一致：
      ① dialogue[i].voice.dur  —— 合成时按 wav 实测写入，**这是真值**
      ② 配音轨 clip.dur        —— 时间轴投影/历史导入时算出来的，可能偏短
    实测某工程 10 条配音，② 普遍是 ① 的 75%~91%（0.75/0.8 这类整数比），
    于是 mix_audio 按 ② 切片，尾巴 0.2~1.8 秒被整段丢掉 —— 听感就是
    「话没说完就没了」，而画面/字幕完全正常，极难定位。

    真值取 ①：它由合成后实测 wav 得到，与 lip_sync 取包络用的是同一份。
    """
    out = {}
    try:
        import video_model as _VM
        view = _VM.act_view(proj, aid)
        dl = view.get("dialogue") or []
    except Exception:
        return out
    for it in dl:
        if not isinstance(it, dict):
            continue
        v = it.get("voice") or {}
        p = v.get("path")
        if not p:
            continue
        try:
            vd = float(v.get("dur") or 0.0)
        except (TypeError, ValueError):
            continue
        if vd <= 0:
            continue
        try:
            st = float(it.get("t") or 0.0)
        except (TypeError, ValueError):
            st = 0.0
        # detach 时起点以 voice.t 为准（与 voice_clips 投影口径一致）
        if v.get("detach") is True:
            try:
                st = float(v.get("t") or st)
            except (TypeError, ValueError):
                pass
        key = (os.path.normcase(os.path.normpath(str(p))), round(st, 3))
        if vd > out.get(key, 0.0):
            out[key] = vd
    return out


def _num_or(v, d):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _fade_of(proj, tr, clip):
    """某 clip 的淡入/淡出秒数 -> (fade_in, fade_out)。

    **两头各自独立**（v3.7.16，用户要求把淡入/淡出拆开）：淡入只看
    fade_in、淡出只看 fade_out，互不影响。

    每一头的取值链（**越具体越优先**）：
      ① clip 自己的 "fade_in" / "fade_out"（毫秒）—— 只覆盖**那一头**
      ② 该轨道的 "fade_in" / "fade_out" —— 只覆盖**那一头**
      ③ 工程级 proj["bgm_fade"] 的同名键 —— 只作为**那一头**的默认值
         （只作用于 BGM/音乐轨；配音不受影响）
      ④ 都没有 -> 0（不淡）

    关键修正（v3.7.16）：旧实现是「clip 有任一 fade 键就整对覆盖轨道，
    轨道有就整对覆盖工程级」—— 一头被脏值（实测工程里有 clip 级
    fade_in=1/fade_out=1）锁死时，工程级的设置**完全不起作用**。
    现在每头独立求值，一头的脏值不会污染另一头。

    **同曲接缝不淡**（v3.7.16，用户报「曲子中间会突然变轻再变响」）：
    工程级 fade 默认是「整条 BGM 的首尾渐变」，但一首曲子被切成多段
    （实测 10_Kandou 切 4 段、21_Enjoy 切 2 段）时，每段都渐入渐出就会
    在曲子中间反复起伏。修法：工程级的淡入只加在**同曲第一段**的起点、
    淡出只加在**同曲最后一段**的收尾；中间接缝一律不淡。判定依据是
    素材路径（同一首歌 = 同一路径）。
    """
    def _one(obj, key):
        """从 obj 取某一头的毫秒值；没有该键返回 None（= 交给下一级）。"""
        if not isinstance(obj, dict):
            return None
        if key not in obj:
            return None
        v = _num_or(obj.get(key), 0.0)
        return max(0.0, v) / 1000.0

    is_bgm = ("BGM" in str(tr.get("name") or "").upper()
              or "音乐" in str(tr.get("name") or ""))
    proj_cfg = proj.get("bgm_fade") if isinstance(proj, dict) else None

    # 同曲接缝判定：工程级 fade 只作用于同曲的首段/末段
    first_of_song = last_of_song = True
    if is_bgm and isinstance(proj_cfg, dict):
        first_of_song, last_of_song = _song_edges(tr, clip)

    out = []
    for key in ("fade_in", "fade_out"):
        v = _one(clip, key)
        if v is None:
            v = _one(tr, key)
        if v is None and isinstance(proj_cfg, dict) and is_bgm:
            # 同曲接缝处不淡（首段的淡入 / 末段的淡出才生效）
            if key == "fade_in" and not first_of_song:
                v = 0.0
            elif key == "fade_out" and not last_of_song:
                v = 0.0
            else:
                v = _one(proj_cfg, key)
        out.append(0.0 if v is None else v)
    return (out[0], out[1])


def _song_key(clip):
    """BGM clip 的「曲子标识」= 素材路径（同一首歌被切成多段时路径相同）。"""
    src = clip.get("source") or {}
    p = str(src.get("path") or "")
    return os.path.normcase(os.path.normpath(p)) if p else ""


def _song_edges(tr, clip):
    """该 clip 在同曲序列里是不是首段/末段 -> (is_first, is_last)。

    依据：同轨内、同一素材路径的连续片段组。组内第一段 is_first=True，
    最后一 is_last=True；单段组两者都 True。
    """
    clips = [c for c in (tr.get("clips") or []) if isinstance(c, dict)]
    if not clips:
        return (True, True)
    try:
        clips.sort(key=lambda c: float(c.get("start") or 0))
    except (TypeError, ValueError):
        return (True, True)
    key = _song_key(clip)
    if not key:
        return (True, True)
    same = [c for c in clips if _song_key(c) == key]
    if len(same) <= 1:
        return (True, True)
    first = same[0]
    last = same[-1]
    try:
        is_first = first.get("id") == clip.get("id")
        is_last = last.get("id") == clip.get("id")
    except Exception:
        return (True, True)
    return (bool(is_first), bool(is_last))


def _fade_env(n, sr, fade_in, fade_out):
    """长度 n 的淡入淡出包络（float32，0..1），两端用 smoothstep。

    为什么 smoothstep 而不是线性：线性淡入在起点有明显「开始听到」的折点，
    smoothstep 两端导数为 0，听感上是平滑渐入。淡入淡出若重叠（片段很短、
    两头时长之和超过总长），按**比例压缩**到不重叠，不会互相抵消成 0。
    """
    env = np.ones(n, np.float32)
    if n <= 0:
        return env
    ni = int(round(max(0.0, fade_in) * sr))
    no = int(round(max(0.0, fade_out) * sr))
    ni = min(ni, n)
    no = min(no, n)
    if ni > 0 and no > 0 and ni + no > n:
        # 片段太短、两段淡入淡出放不下。等比压缩会让中点正好落在
        # 淡入结束=淡出开始的交点（=1.0），看似没问题；但若压到各占一半，
        # 中点恰是两段的接缝，浮点上取到 0（实测极短片段中点 1.19e-7）。
        # 这里改为各留 45%，中间保留 10% 的满音量平台，避免「哑掉」。
        cap = int(n * 0.45)
        ni = min(ni, cap)
        no = min(no, cap)
    if ni > 0:
        x = np.linspace(0.0, 1.0, ni, endpoint=False, dtype=np.float32)
        env[:ni] = x * x * (3.0 - 2.0 * x)
    if no > 0:
        # 淡出：区间内从 1 平滑降到 0。
        # 注意方向——`(1-s)` 才是递减，之前写成 `(1-s)[::-1]` 把曲线翻回去，
        # 结果结尾又升到 1.0（实测末段 RMS 4021 > 倒数第二段 1504）。
        x = np.linspace(0.0, 1.0, no, endpoint=True, dtype=np.float32)
        s = x * x * (3.0 - 2.0 * x)          # 0..1 递增
        env[n - no:] *= (1.0 - s)            # 1..0 递减
    return env


# v3.11.3：最近一次 mix_audio() 里混失败的配音 [(path, 错误), ...]。
# 导出结束后读它做汇总告警（见 export_check_summary）。
_LAST_VOICE_MIX_ERRORS = []


def voice_mix_errors():
    """最近一次混音里失败的配音列表（供导出后汇总告警）。"""
    return list(_LAST_VOICE_MIX_ERRORS)


def proj_uses_pan(proj, aid=None):
    """工程里是否有任何 clip 用了声道（静态 pan != 0 或 pan_keyframes >= 2）。

    v3.11.2。用途：决定混音输出要不要走立体声。

    为什么需要这个判断而不是无条件输出立体声：
      · 立体声文件体积是单声道 2 倍
      · 老工程（从没碰过声道）输出会变 —— 违反「零回归」
    所以只在真的用了声道时才走立体声。
    """
    if not isinstance(proj, dict):
        return False
    try:
        for tr in V._tracks_of(proj, aid):
            # ★ v3.11.3（评审 P2）：隐藏轨不参与混音，也不该让导出变立体声。
            # 原来没判隐藏 -> 一条被隐藏的音频轨用了声道，就会让整条导出
            # 变成双声道（体积翻倍），而那条轨的声音根本不进成品。
            if tr.get("hidden"):
                continue
            for c in (tr.get("clips") or []):
                if V.pan_enabled(c):
                    return True
    except Exception:
        return False
    return False


def mix_audio(proj, sr=44100, aid=None, channels=1, time_range=None,
              proj_dir=None):
    """整工程混音 -> int16 ndarray（时长=project_duration）。无音频返回 None。

    2026-12-25（踩坑记录 1.7）：新增 `proj_dir`。
    dialogue[].voice.path 允许写相对路径（真实工程里出现过
    `vocal/a1_010_素世.wav`，旧代码 `os.path.isfile(vpath)` 直接判 False
    并**静默跳过** -> 99 句配音全部没进成片、只剩 BGM）。
    现在相对路径按 `proj_dir`（缺省取 video_model 的工程目录上下文）解析，
    解析后仍不存在则记进 `voice_mix_errors()`（不再静默）。

    v3.11.2：`channels` 参数。
      · 1（默认）-> 一维 int16 单声道，**逐样本与旧版一致**（零回归）
      · 2        -> (N, 2) int16 立体声，支持 clip 的 pan / pan_keyframes

    **每个 clip 只取它自己那一段**（v3.6.1 修 BGM 串音）：
      · 起点 = 素材的 src_in（被 trim 掉的头不要）
      · 长度 = clip 的 dur（乘 speed 换算成素材时长）
    早先的实现直接把整条素材塞进 buf，导致「3 秒片段用了 4 分钟的歌 ->
    后面一直在响」，相邻/重叠片段也互相串音。

    v3.7.6：**配音**以 dialogue 里的真实 voice.dur 为准（见 _voice_dur_map）。
    配音轨的 clip.dur 可能比真实 wav 短（实测 75%~91%），照它切片会把
    每句话的尾巴切掉；而 voice.dur 是合成后实测的，与口型取包络同源。
    """
    dur = V.project_duration(proj, aid)
    if dur <= 0: return None
    # ★ 2026-12-24：按导出区间裁剪混音。
    #
    # 原来永远混**整片**（时长 = project_duration）。导出片段时
    # （from_sec/to_sec），视频只有几秒、音频却是整片（实测 9话：
    # 视频 1 秒 / 音频 16 分钟）—— ffmpeg 合流时 `-shortest` 在这种
    # 长度悬殊下会选错流，结果**音轨合流失败、输出无声视频**
    # （C++ 端到端自检实测抓到）。
    #
    # 做法：把区间外的样本裁掉，音频长度与视频一致。
    _seg = None
    if time_range is not None:
        try:
            a = float(time_range[0])
            b = float(time_range[1])
            if b > a and a >= 0.0:
                _seg = (a, min(b, dur))
        except (TypeError, ValueError, IndexError):
            _seg = None
    if _seg is not None:
        dur = _seg[1] - _seg[0]
        if dur <= 0:
            return None
    total = int(dur * sr) + sr // 2
    # ★ v3.11.2：立体声输出（声道关键帧需要独立 L/R）
    #
    # `channels=1`（默认）保持旧行为 —— 返回一维 int16，
    # 所有既有调用方（export_parallel / export_audio_only / workbench 预览）
    # 逐样本不变，零回归。
    #
    # `channels=2` 返回 (N, 2) int16。只在工程里**真的用了声道**时才需要，
    # 由调用方按 `proj_uses_pan(proj, aid)` 决定要不要走这条路。
    _stereo = int(channels) >= 2
    if _stereo:
        buf = np.zeros((total, 2), np.int16)
    else:
        buf = np.zeros(total, np.int16)
    any_a = False
    vdur_map = _voice_dur_map(proj, aid)
    # v3.8.2：记录「已从轨道混过的音频(路径,起点的秒)」，避免配音重复混。
    # 用户可能把同一段配音既挂在 dialogue[].voice、又手工放到音频轨上
    # （第一话就踩过：那时导出会 BGM+语音重复）。这里按 (规范路径, 起点)
    # 做去重键——同一文件在不同时间点摆放是合法的（同一句话复用两次）。
    _mixed_from_tracks = set()
    # v3.7.7 多幕修复：原来直接遍历 proj["tracks"]（v2 多幕工程顶层没有
    # tracks -> 空列表 -> 整条音轨静默丢失）。改为按当前幕取轨（aid=None
    # 时与旧版完全一致）。
    for tr in V._tracks_of(proj, aid):
        if tr.get("hidden"):          # 隐藏轨不参与混音（与画面一致）
            continue
        for c in (tr.get("clips") or []):
            src = c.get("source") or {}
            kind = src.get("kind")
            if kind in ("puppet", "image"): continue
            path = src.get("path")
            if not path or str(path).startswith("color:"): continue
            samples, s2 = extract_audio(path)
            if samples is None or not len(samples): continue          # 素材没声音轨，正常
            # 先统一采样率
            if s2 != sr and s2 > 0:
                k = sr / float(s2)
                idx = (np.arange(int(len(samples) * k)) / k).astype(np.int32)
                idx = np.clip(idx, 0, len(samples) - 1)
                samples = samples[idx]

            # ---- 关键：按 clip 语义切片 ----
            speed = float(c.get("speed") or 1.0)
            if speed <= 0: speed = 1.0
            clip_dur = float(c.get("dur") or 0.0)
            src_in = max(0.0, float(c.get("src_in") or 0.0))
            cstart = float(c.get("start") or 0.0)
            # v3.7.6 语音截断修复：该 clip 若对应一条配音，用**真实时长**兜底。
            # 只在「不是手工裁剪」的前提下放宽（src_in 为 0、1 倍速、且记录
            # 时长明显偏短），避免把用户刻意缩短的语音又拉长回去。
            try:
                _vk = (os.path.normcase(os.path.normpath(str(path))),
                       round(cstart, 3))
                _vd = vdur_map.get(_vk)
            except Exception:
                _vd = None
            if _vd and speed == 1.0 and src_in <= 1e-6 \
                    and clip_dur < _vd - 0.02:
                clip_dur = _vd
            # 素材内起点（秒）-> 采样索引
            s0 = int(round(src_in * sr))
            s0 = max(0, min(s0, len(samples)))
            # 该 clip 需要的素材长度（speed>1 则消耗更多素材）
            need = int(round(clip_dur * sr * speed))
            s1 = s0 + need
            # ===== v3.8.1 修「BGM 播完一遍就静音」=====
            # 原来直接 samples[s0:s1]，素材用完就没了：BGM 素材只有 46~87 秒，
            # 而 clip 常被拉成 100~400 秒，放完一遍后半段彻底无声（实测 17 分钟
            # 片子里 154-207s / 414-673s / 881-932s 三大段没声音，占全长近 40%）。
            #
            # 修法：素材不够长时**循环铺满**（听感等同单曲循环）。
            # 只对 BGM/音乐轨做 —— 语音/音效循环没有意义（同一句话重复播很怪），
            # 而且语音有 voice.dur 校正，本来就不该循环。
            # 判定口径与 _fade_of 的 is_bgm 一致（轨名 BGM / 音乐）。
            _trn = str(tr.get("name") or "").upper()
            _is_music = ("BGM" in _trn) or ("音乐" in str(tr.get("name") or ""))
            if need > 0 and len(samples) - s0 < need and _is_music:
                tail = samples[s0:] if s0 < len(samples) else samples
                if not len(tail):
                    tail = samples
                if len(tail):
                    reps = int(need / float(len(tail))) + 1
                    seg = np.tile(tail, reps)[:need]
                else:
                    continue
            else:
                seg = samples[s0:s1]
            if not len(seg): continue
            if speed != 1.0:
                # 变速：重采样到 clip_dur 的采样数
                want = int(round(clip_dur * sr))
                if want <= 0: continue
                idx2 = (np.arange(want) * (len(seg) / float(want))
                        ).astype(np.int32)
                idx2 = np.clip(idx2, 0, len(seg) - 1)
                seg = seg[idx2]

            # ---- 放到时间轴对应位置，越界安全截断 ----
            at = int(round(float(c.get("start") or 0.0) * sr))
            # ★ 2026-12-24：区间导出时音频要**整体前移**到区间起点。
            #
            # 上面 `at` 用的是 clip 的绝对时间，而缓冲区现在只覆盖
            # [区间起点, 区间终点]。不前移的话，区间之前的音频会被
            # 当成「越界」丢掉，区间内的音频位置也整体偏后
            # （导出 0~1s 却听到第 10 秒的声音）。
            if _seg is not None:
                at -= int(round(_seg[0] * sr))
            if at < 0:
                seg = seg[-at:]
                at = 0
            if at >= total or not len(seg): continue
            # 音量（v3.7.0）：clip 级线性增益。缺键 = 1.0，保持旧工程逐样本一致。
            try:
                _g = float(c.get("gain")) if c.get("gain") is not None else 1.0
            except (TypeError, ValueError):
                _g = 1.0
            # v3.7.2 BGM/音频淡入淡出：把包络乘进 seg。
            # 优先级：clip 自己的 fade_in/fade_out > 轨道的 > 工程级 BGM 默认。
            # 未配置 = 全 0（不淡），逐样本与旧版一致（零回归）。
            fi, fo = _fade_of(proj, tr, c)
            # ★ v3.11.2：音量/声道关键帧（逐样本包络）
            #
            # 关键帧必须**逐样本**算，不能按 clip 起点取一次常数 ——
            # 「平滑切换」正是靠时间上连续变化，取常数就退化成阶跃。
            #
            # 包络用线性插值（与 gain_at/pan_at 同一口径）。
            # 无关键帧且静态值为默认时完全不生成包络（零开销）。
            _has_gkf = len(V.gain_keyframes(c)) >= 2
            _has_pkf = len(V.pan_keyframes(c)) >= 2
            # ★ v3.11.3（评审 P0-1）：**静态 pan 也必须生成声像曲线**。
            #
            # 原来只有 `_has_pkf`（>=2 帧关键帧）时才构造 `_parr`，
            # 静态 `clip["pan"]` 完全没进混音。结果：
            #   · `proj_uses_pan()` 认得出静态 pan -> 输出变立体声
            #   · 但左右声道仍按居中分配
            #   · UI 滑块显示偏右，导出的声音仍然居中
            # 实测三种 pan（-0.9 / 0 / +0.9）L/R 全是 1.000，即完全没生效。
            _static_pan = V._sanitize_pan(c.get("pan"))
            _need_pan = _has_pkf or (_stereo and _static_pan is not None
                                     and abs(_static_pan) > 1e-6)
            if _has_gkf or _has_pkf or _need_pan:
                # clip 内相对秒序列（向量化插值，不做逐样本 Python 循环 ——
                # 一首 4 分钟的歌有 1000 万样本，循环会慢到不可用）
                _ms = (np.arange(len(seg), dtype=np.float64)
                       / float(sr) * 1000.0)
                if _has_gkf:
                    _garr = _kf_curve_np(V.gain_keyframes(c), _ms, _g)
                else:
                    _garr = None
                if _has_pkf:
                    _parr = _kf_curve_np(V.pan_keyframes(c), _ms, 0.0)
                elif _need_pan:
                    # 静态 pan -> 常数曲线（不生成也行，但统一成曲线可让
                    # 下游只有一条代码路径，避免再漏）
                    _parr = np.full(len(seg), float(_static_pan), np.float32)
                else:
                    _parr = None
            else:
                _garr = None
                _parr = None

            if _g != 1.0 or fi > 0 or fo > 0 or _garr is not None or _parr is not None:
                if _g <= 0.0 and _garr is None:
                    # 显式静音的音轨 clip 也要登记去重键，避免落回到 dialogue[].voice 误播
                    with contextlib.suppress(Exception):
                        _mixed_from_tracks.add(
                            (os.path.normcase(os.path.normpath(str(path))),
                             round(cstart, 2)))
                    any_a = True        # 显式静音也算"有音频"（用户可能就想留静默段）
                    continue
                f32 = seg.astype(np.float32)
                if _garr is not None:
                    f32 *= _garr
                elif _g != 1.0:
                    f32 *= _g
                if fi > 0 or fo > 0:
                    f32 *= _fade_env(len(f32), sr, fi, fo)
                if _stereo and _parr is not None:
                    # 等功率声像：pan=-1 全左 / 0 居中 / +1 全右
                    # 用 cos/sin 保证「居中时两边功率和不变」，避免
                    # 扫过中间时音量忽大忽小（线性声像的典型毛病）。
                    _ang = (_parr + 1.0) * (np.pi / 4.0)   # 0..pi/2
                    _lg = (np.cos(_ang) * 1.41421356).astype(np.float32)
                    _rg = (np.sin(_ang) * 1.41421356).astype(np.float32)
                    _lr = np.stack([f32 * _lg, f32 * _rg], axis=1)
                    seg = np.clip(_lr, -32768, 32767).astype(np.int16)
                else:
                    seg = np.clip(f32, -32768, 32767).astype(np.int16)
            # ★ v3.11.2：立体声模式下，**所有** clip 都必须走 _place_stereo。
            #
            # 第一版只在 `_parr is not None`（有声道关键帧）时才走立体声分支，
            # 结果「工程里有 A clip 用声道、B clip 不用」时，B 会拿单声道
            # seg 去写 (N,2) 的 buf -> `ValueError: operands could not be
            # broadcast together with shapes (132300,2) (132300,)`。
            #
            # 正确做法：只要输出是立体声，没设声道的 clip 就按居中（0）处理。
            if _stereo:
                if not isinstance(seg, np.ndarray) or seg.ndim != 2:
                    _cur_pan = (float(_parr[0]) if (_parr is not None
                                                    and len(_parr))
                                else 0.0)
                    _ang = (_cur_pan + 1.0) * (np.pi / 4.0)
                    _l = float(np.cos(_ang)) * 1.41421356
                    _r = float(np.sin(_ang)) * 1.41421356
                    seg2 = np.stack([seg.astype(np.float32) * _l,
                                     seg.astype(np.float32) * _r], axis=1)
                    seg2 = np.clip(seg2, -32768, 32767).astype(np.int16)
                else:
                    seg2 = seg
                take = min(len(seg2), total - at)
                _place_stereo(buf, seg2[:take], at)
                any_a = True
                with contextlib.suppress(Exception):
                    _mixed_from_tracks.add(
                        (os.path.normcase(os.path.normpath(str(path))),
                         round(cstart, 2)))
                continue
            take = min(len(seg), total - at)
            _place(buf, seg[:take], at)
            any_a = True
            # 登记「这条音频已被轨道混过」（供后面 voice 去重）
            with contextlib.suppress(Exception):
                _mixed_from_tracks.add(
                    (os.path.normcase(os.path.normpath(str(path))),
                     round(cstart, 2)))

    # ===== v3.8.2 修「配音永远没进成品」=====
    #
    # 用户实测：第一话 17 条、第二话 50 条配音，混音结果与「清空 voice」
    # **逐样本完全相同** —— 说明 dialogue[].voice 从头到尾没被读过。
    #
    # 根因：上面那个循环只遍历 tracks[].clips。而配音的真相在
    # **dialogue[].voice** 里（不是轨道 clip）。用户曾经建模时把配音也
    # 放上了「日语配音」轨，导出就 BGM+语音重复；他据此清空了那条轨
    # （理由是「语音真相在 dialogue，导出器会从那里取」）—— 这个假设
    # 是错的，导出器根本不读 dialogue。于是两话成品都只有 BGM。
    #
    # 现在：循环结束后补混 voice_clips()（它已经把 dialogue[].voice 投影成
    # 带 id/t/dur/path 的列表，只是从没人调用）。
    #
    # 去重：同一 (路径, 起点) 若已从轨道混过就跳过，避免用户两边都放时
    # 叠成双份（这正是用户当初踩的另一个坑）。
    try:
        _vcs = V.voice_clips(proj, aid)
    except Exception:
        _vcs = []
    _n_voice = 0
    # v3.11.3：记录混音失败的配音（不再静默丢弃）
    _voice_mix_errors = []
    for vc in _vcs:
        try:
            if vc.get("mute"):
                continue  # 静音口型：不出声，仍由 _lip_seq_for 读取包络驱动口型
            _vraw = str(vc.get("path") or "")
            vpath = V.resolve_asset_path(_vraw, proj_dir) if _vraw else ""
            if not vpath or not os.path.isfile(vpath):
                if _vraw:
                    _voice_mix_errors.append((
                        _vraw, "配音文件不存在：%s" % (vpath or _vraw)))
                continue
            vt = float(vc.get("t") or 0.0)
            vd = float(vc.get("dur") or 0.0)
            if vd <= 0:
                continue
            nkey = (os.path.normcase(os.path.normpath(vpath)), round(vt, 2))
            if nkey in _mixed_from_tracks:
                continue                      # 轨道上已经混过这份，别叠双份
            samples, s2 = extract_audio(vpath)
            if samples is None or not len(samples):
                continue
            if s2 != sr and s2 > 0:
                k = sr / float(s2)
                idx = (np.arange(int(len(samples) * k)) / k).astype(np.int32)
                idx = np.clip(idx, 0, len(samples) - 1)
                samples = samples[idx]
            at = int(round(max(0.0, vt) * sr))
            # ★ 2026-12-31：区间导出（time_range）时配音也要**整体前移**到
            #   区间起点。上面轨道 clip 分支（约 6305 行）有这个处理，
            #   dialogue[].voice 分支漏了。
            #
            # 后果（13话独奏段实测）：导 [141.57, 393.70) 区间时，
            #   t=141.06 的独奏人声被写进段内 141.06s 处 ——
            #   段前 141 秒只剩伴奏（电平正好等于伴奏单轨），
            #   且人声相对画面偏晚 0.5s、尾巴被截。
            if _seg is not None:
                at -= int(round(_seg[0] * sr))
            if at < 0:
                # 配音在区间之前已开始：丢掉已播部分（与轨道分支口径一致）
                samples = samples[min(-at, len(samples)):]
                at = 0
            if at >= total:
                continue
            # 时长以 voice.dur（合成后实测）为准；文件比它短就按文件长度
            need = int(round(vd * sr))
            seg = samples[:need] if need > 0 else samples
            if not len(seg):
                continue
            take = min(len(seg), total - at)
            # ★ v3.11.3（评审 P0-2）：立体声模式下必须按 2 通道写入。
            #
            # 原来这里是**手写的单声道加法**：
            #     buf[at:at+take] = np.clip(buf[at:at+take].astype(int32)
            #                                + seg[:take].astype(int32), ...)
            # 立体声时 buf 是 (N,2)、seg 是 (N,) -> 广播失败抛 ValueError，
            # 而这个异常被外层 `except Exception: continue` **静默吞掉**。
            # 后果：工程里只要有一条音频轨用了声道，**所有 dialogue 配音
            # 从成品里消失**，且不报错、不告警。
            #
            # 实测：立体声 + 有配音 的输出与「只有 BGM 无配音」逐字节相同。
            if _stereo:
                # 配音是单声道素材，默认居中（等功率 cos/sin 各 0.707*√2=1.0）
                _seg2 = np.stack([seg.astype(np.float32),
                                  seg.astype(np.float32)], axis=1)
                _seg2 = np.clip(_seg2, -32768, 32767).astype(np.int16)
                _place_stereo(buf, _seg2[:take], at)
            else:
                buf[at:at + take] = np.clip(
                    buf[at:at + take].astype(np.int32)
                    + seg[:take].astype(np.int32),
                    -32768, 32767).astype(np.int16)
            any_a = True
            _n_voice += 1
        except Exception as _ve:
            # ★ v3.11.3：不再静默。混音是成片音频的唯一来源，
            # 「某个配音混失败」必须让人知道，否则成片少了台词却无人察觉。
            _voice_mix_errors.append((str(vc.get("path") or "?"),
                                      "%s: %s" % (type(_ve).__name__, _ve)))
            continue
    # v3.11.3：把本次混音的失败记录暴露到模块级，供导出结束汇总告警。
    #
    # 为什么不改返回值：`mix_audio` 有 6 处调用方（export_parallel /
    # export_audio_only / workbench 预览 / 视频导出 2 处），改签名会牵连
    # 全部；而「混音失败」是诊断信息，不是控制流。
    global _LAST_VOICE_MIX_ERRORS
    _LAST_VOICE_MIX_ERRORS = list(_voice_mix_errors)
    return buf if any_a and np.any(buf) else None


def write_wav(path, samples, sr=44100):
    """写 wav。`samples` 是一维（单声道）或 (N,2)（立体声）。

    v3.11.2：支持二维 —— 声道功能需要真正的双声道 wav，
    否则 ffmpeg 封装出来的 mp4 还是单声道，声像没有意义。
    """
    s = np.asarray(samples)
    nch = 2 if (s.ndim == 2 and s.shape[1] >= 2) else 1
    with wave.open(path, "wb") as wf:
        wf.setnchannels(nch)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        if nch == 1:
            wf.writeframes(s.astype(np.int16).tobytes())
        else:
            wf.writeframes(s[:, :2].astype(np.int16).tobytes())


# ---------------- 仅音轨导出 / SRT 字幕导出（v3.6.2） ----------------
def export_audio_only(proj, path, sr=44100, fmt=None, aid=None,
                      proj_dir=None):
    """只导出整工程混音，不做任何视频合成。

    复用 mix_audio()（已按 clip 语义切片、修过 BGM 串音），所以产物与
    「导出视频」里的音轨**逐样本一致**——不是另写一套混音。

    fmt=None 时按扩展名推断：.wav 直写；其余（.m4a/.aac/.mp3…）先落临时
    wav 再交 ffmpeg 编码。本机 ffmpeg 是纯音频裁剪版（只有 aac/pcm，
    无视频编码器），正好够用；找不到 ffmpeg 就降级为同名 .wav 并如实告知。

    返回 (ok, msg, real_path)。无音频轨时 ok=False，不产出空文件。
    """
    # v3.11.2：工程里用了声道 -> 立体声混音；否则保持单声道（零回归）
    _ch = 2 if proj_uses_pan(proj, aid) else 1
    samples = mix_audio(proj, sr=sr, aid=aid, channels=_ch,
                        proj_dir=proj_dir)
    if samples is None or not len(samples): return False, "工程里没有可用的音频轨（或全部静音）", path
    ext = os.path.splitext(str(path))[1].lower()
    want = (fmt or ext.lstrip(".") or "wav").lower()
    if want in ("wav", ""):
        try:
            write_wav(path, samples, sr=sr)
        except Exception as e:
            return False, "写入失败：%s" % e, path
        return True, "已导出音轨（%d 采样 / %.1f 秒）" % (
            len(samples), len(samples) / float(sr)), path

    ff = ffmpeg_path()
    if not ff:
        alt = os.path.splitext(str(path))[0] + ".wav"
        try:
            write_wav(alt, samples, sr=sr)
        except Exception as e:
            return False, "写入失败：%s" % e, alt
        return True, "未找到 ffmpeg，已改存 WAV：%s" % os.path.basename(alt), alt
    tmp = tempfile.mktemp(suffix=".wav")
    try:
        write_wav(tmp, samples, sr=sr)
        codec = {"m4a": "aac", "aac": "aac", "mp3": "libmp3lame",
                 "ogg": "libvorbis", "flac": "flac"}.get(want, "aac")
        r = subprocess.run([ff, "-y", "-i", tmp, "-c:a", codec, str(path)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if r.returncode != 0 or not os.path.isfile(path) \
                or os.path.getsize(path) <= 0:
            # 编码器不支持（本机裁剪版常见）→ 回落 WAV，绝不产 0 字节假成功
            alt = os.path.splitext(str(path))[0] + ".wav"
            write_wav(alt, samples, sr=sr)
            return True, ("%s 编码不可用，已改存 WAV：%s"
                          % (codec, os.path.basename(alt))), alt
        return True, "已导出音轨（%s）" % want, path
    except Exception as e:
        return False, "导出失败：%s" % e, path
    finally:
        with contextlib.suppress(OSError): os.remove(tmp)


def _srt_time(sec):
    """秒 -> SRT 时间戳 HH:MM:SS,mmm（毫秒逗号分隔，SRT 规范）。"""
    ms = int(round(max(0.0, float(sec)) * 1000.0))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def dialogue_events(proj, aid=None):
    """把台词表折成「不重叠的字幕事件」列表 [(t0, t1, who, text)]。

    **口径必须与画面烧录一致**（_draw_dialogue）：
      · 活跃判定 t0 - eps <= t < t0 + dur - eps
      · 多条同时活跃取**最后一条**（后写覆盖）
    所以这里不能简单按每条台词的 [t, t+dur] 直接输出——那样重叠段会
    出现两条字幕并存，而画面上只显示后一条。做法：收集所有边界时刻，
    在每个小区间里问一次「此刻画面显示哪条」，再把相邻同内容的区间合并。
    """
    try:
        dlg = V.act_view(proj, aid).get("dialogue") or []
    except Exception:
        dlg = []
    eps = 1e-6
    items = []
    for d in dlg:
        if not isinstance(d, dict): continue
        try:
            t0 = float(d.get("t"))
            dur = float(d.get("dur"))
        except (TypeError, ValueError):
            continue
        text = str(d.get("text") or "")
        if dur <= 0 or not text.strip(): continue
        items.append((t0, t0 + dur, str(d.get("who") or ""), text))
    if not items: return []
    # 所有边界（含工程末尾），去重排序
    bounds = sorted({round(x, 6) for it in items for x in (it[0], it[1])})
    events = []
    for i in range(len(bounds) - 1):
        a, b = bounds[i], bounds[i + 1]
        if b - a <= eps: continue
        mid = (a + b) / 2.0
        active = None
        for t0, t1, who, text in items:      # 顺序遍历 → 后者覆盖前者
            if t0 - eps <= mid < t1 - eps: active = (who, text)
        if active is None: continue
        who, text = active
        if events and events[-1][2] == who and events[-1][3] == text \
                and abs(events[-1][1] - a) <= eps:
            events[-1] = (events[-1][0], b, who, text)   # 合并同内容相邻段
        else: events.append((a, b, who, text))
    return events


def export_srt(proj, path, aid=None, with_name=True):
    """导出 SRT 字幕（UTF-8 with BOM，兼容主流播放器/剪辑软件）。

    with_name=True 时把角色名作为前缀「名字：正文」，与画面上的名字牌对应；
    旁白（who 为空）不加前缀。返回 (ok, msg, n_events)。
    """
    evs = dialogue_events(proj, aid=aid)
    if not evs: return False, "工程里没有台词，未生成字幕", 0
    lines = []
    for i, (t0, t1, who, text) in enumerate(evs, 1):
        body = text.replace("\r\n", "\n").replace("\r", "\n")
        if with_name and who.strip(): body = "%s：%s" % (who.strip(), body)
        lines.append(str(i))
        lines.append("%s --> %s" % (_srt_time(t0), _srt_time(t1)))
        lines.append(body)
        lines.append("")
    try:
        with open(path, "w", encoding="utf-8-sig", newline="\n") as f:
            f.write("\n".join(lines))
    except Exception as e:
        return False, "写入失败：%s" % e, 0
    return True, "已导出 %d 条字幕" % len(evs), len(evs)


# ---------------- 导出前资产完整性预检（防跑完才发现占位卡/缺音） ----------------
def _resolve_asset_path(raw_path, proj_dir=None):
    if not raw_path:
        return ""
    p = str(raw_path).strip()
    if not p or p.startswith("color:"):
        return ""
    if os.path.isabs(p):
        return p
    if proj_dir:
        cand = os.path.join(proj_dir, p)
        if os.path.exists(cand):
            return cand
    return os.path.abspath(p)


def _check_l2d_model_files(model_path):
    """检查 Live2D 目录或 model.json/model3.json 的核心模型与贴图文件。返回缺失路径列表。"""
    missing = []
    if not model_path or not os.path.exists(model_path):
        return [str(model_path or "(空路径)")]
    mjson = None
    if os.path.isfile(model_path):
        mjson = model_path
    elif os.path.isdir(model_path):
        for fn in ("model.json", "model3.json"):
            cand = os.path.join(model_path, fn)
            if os.path.isfile(cand):
                mjson = cand
                break
        if mjson is None:
            for fn in os.listdir(model_path):
                low = fn.lower()
                if low.endswith(".model.json") or low.endswith(".model3.json") or low == "model.json":
                    mjson = os.path.join(model_path, fn)
                    break
        if mjson is None:
            return [os.path.join(model_path, "model.json")]
    try:
        with open(mjson, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
    except Exception:
        return [mjson + "（JSON 解析失败）"]
    base = os.path.dirname(os.path.abspath(mjson))
    # Cubism 2: model + textures
    if isinstance(data.get("model"), str):
        mp = os.path.join(base, data["model"])
        if not os.path.isfile(mp):
            missing.append(mp)
    if isinstance(data.get("textures"), list):
        for tx in data["textures"]:
            if isinstance(tx, str) and tx.strip():
                tp = os.path.join(base, tx)
                if not os.path.isfile(tp):
                    missing.append(tp)
    # Cubism 3/4: FileReferences.Moc + FileReferences.Textures
    fref = data.get("FileReferences")
    if isinstance(fref, dict):
        moc = fref.get("Moc")
        if isinstance(moc, str) and moc.strip():
            mp = os.path.join(base, moc)
            if not os.path.isfile(mp):
                missing.append(mp)
        txs = fref.get("Textures")
        if isinstance(txs, list):
            for tx in txs:
                if isinstance(tx, str) and tx.strip():
                    tp = os.path.join(base, tx)
                    if not os.path.isfile(tp):
                        missing.append(tp)
    return missing


def preflight_check_project(proj, aid=None, time_range=None,
                            with_audio=True, proj_dir=None):
    """导出前资产完整性预检。

    检查本区间（或全片）内所有可见视频轨素材、Live2D 模型(.moc/.moc3 + textures)、
    音轨与台词配音文件是否存在，提前暴露缺图/缺模/缺音，避免导出跑完才发现占位卡废片。
    返回: {"ok": bool, "missing": [...], "warnings": [...], "checked": {...}}
    """
    t0, t1 = (None, None)
    if time_range is not None and len(time_range) == 2:
        with contextlib.suppress(Exception):
            a, b = float(time_range[0]), float(time_range[1])
            if b > a >= 0:
                t0, t1 = a, b

    def _in_range(start, dur):
        if t0 is None:
            return True
        s = float(start or 0.0)
        e = s + max(0.0, float(dur or 0.0))
        return not (e <= t0 + 1e-6 or s >= t1 - 1e-6)

    missing = []
    warnings = []
    seen_miss = set()
    checked = {"video": 0, "l2d": 0, "audio": 0}
    l2d_checked = {}

    def _add_miss(kind, track, path, detail=""):
        key = (kind, str(path))
        if key in seen_miss:
            return
        seen_miss.add(key)
        missing.append({
            "kind": kind,
            "track": str(track or ""),
            "path": str(path or ""),
            "detail": str(detail or "文件不存在"),
        })

    tracks = []
    with contextlib.suppress(Exception):
        tracks = V._tracks_of(proj, aid)

    for tr in tracks:
        tkind = tr.get("kind")
        tname = tr.get("name") or ""
        if tr.get("hidden"):
            continue
        if tkind == "audio" and (not with_audio or tr.get("muted")):
            continue
        for cl in (tr.get("clips") or []):
            if not _in_range(cl.get("start"), cl.get("dur")):
                continue
            src = cl.get("source") or {}
            skind = str(src.get("kind") or "").lower()
            raw = str(src.get("path") or "").strip()
            if not raw or raw.startswith("color:"):
                continue
            resolved = _resolve_asset_path(raw, proj_dir=proj_dir)
            if tkind == "video":
                if skind in ("puppet", "l2d", "live2d") or raw.lower().endswith(
                        (".model.json", ".model3.json")):
                    checked["l2d"] += 1
                    if resolved not in l2d_checked:
                        l2d_checked[resolved] = _check_l2d_model_files(resolved)
                    for mp in l2d_checked[resolved]:
                        _add_miss("l2d", tname, mp, "Live2D 模型或贴图缺失")
                else:
                    checked["video"] += 1
                    if not os.path.exists(resolved):
                        _add_miss("video", tname, resolved, "画面素材缺失")
            elif tkind == "audio" and with_audio:
                checked["audio"] += 1
                if not os.path.isfile(resolved):
                    _add_miss("audio", tname, resolved, "音频文件缺失")

    if with_audio:
        dlg = []
        with contextlib.suppress(Exception):
            dlg = V.act_view(proj, aid).get("dialogue") or []
        for d in dlg:
            if not isinstance(d, dict):
                continue
            if not _in_range(d.get("t"), d.get("dur")):
                continue
            vc = d.get("voice")
            vp = vc.get("path") if isinstance(vc, dict) else (vc if isinstance(vc, str) else "")
            if not vp:
                continue
            resolved = _resolve_asset_path(vp, proj_dir=proj_dir)
            checked["audio"] += 1
            if not os.path.isfile(resolved):
                _add_miss("voice", d.get("who") or "台词配音", resolved, "配音文件缺失")

    if checked["l2d"] > 0 and not ffmpeg_path():
        warnings.append("未检测到 ffmpeg，无法使用 GPU 硬件编码或透明 MOV 导出")

    return {
        "ok": len(missing) == 0,
        "missing": missing,
        "warnings": warnings,
        "checked": checked,
    }


# ---------------- 一键分层导出（单遍合成同时输出 BG + 透明立绘 + 透明字幕 + 音轨） ----------------
def export_layered(proj, out_dir, preview_scale=1.0, fps=None, quality="balanced",
                   workers=None, l2d_animate=None, codec=None,
                   alpha_codec="png_alpha", aid=None, time_range=None,
                   with_audio=True, include_sub=True, zip_output=False,
                   proj_dir=None, on_progress=None, cancel_check=None):
    """单遍渲染同时导出分层素材包：
      · bg.mp4         — 纯背景（含背景转场/运镜/景深/滤镜）
      · fig_alpha.mov  — 透明底立绘（RGBA Alpha，含运镜/景深/滤镜/口型）
      · sub_alpha.mov  — 透明底字幕（RGBA Alpha，存在台词且 include_sub=True 时）
      · audio.wav      — 工程混音（with_audio=True 且存在音轨时）
      · subtitle.srt   — 配套 SRT 字幕（存在台词时）
    相比分别导 3 遍，Live2D 只渲染 1 遍，速度近 3 倍。
    zip_output=True 时额外打包为 <out_dir>.zip（若 out_dir 本身以 .zip 结尾则直接写该路径）。
    返回 (ok, msg, outputs_dict)。
    """
    import cv2
    import zipfile
    from concurrent.futures import ThreadPoolExecutor

    zip_path = None
    work_dir = os.path.abspath(str(out_dir))
    if work_dir.lower().endswith(".zip"):
        zip_output = True
        zip_path = work_dir
        work_dir = os.path.splitext(work_dir)[0] + "_layers"
    elif zip_output:
        zip_path = work_dir.rstrip("\\/") + ".zip"
    os.makedirs(work_dir, exist_ok=True)

    _eg0 = _export_gpu()
    if _eg0 is not None:
        with contextlib.suppress(Exception):
            _eg0.available()

    W = max(2, int(round(proj["width"] * float(preview_scale))) & ~1)
    H = max(2, int(round(proj["height"] * float(preview_scale))) & ~1)
    if l2d_animate:
        with contextlib.suppress(Exception):
            import l2d_pump as _LPM2
            _LPM2.pump().set_render_size(W, H)
    fps_val = float(fps) if fps else float(proj.get("fps") or 30.0)
    t0 = float(time_range[0]) if (time_range and len(time_range) == 2) else 0.0
    if time_range and len(time_range) == 2:
        span = max(0.01, float(time_range[1]) - t0)
        n = max(1, int(round(span * fps_val)))
    else:
        n = max(1, int(round(V.project_duration(proj, aid) * fps_val)))

    has_dlg = False
    if include_sub:
        with contextlib.suppress(Exception):
            has_dlg = bool(dialogue_events(proj, aid=aid))

    bg_path = os.path.join(work_dir, "bg.mp4")
    fig_path = os.path.join(work_dir, "fig_alpha.mov")
    sub_path = os.path.join(work_dir, "sub_alpha.mov") if has_dlg else None

    vw_bg = open_video_writer(bg_path, codec, fps_val, (W, H),
                              quality=quality or "balanced", alpha=False)
    vw_fig = open_video_writer(fig_path, alpha_codec or "png_alpha",
                               fps_val, (W, H), quality=quality, alpha=True)
    vw_sub = (open_video_writer(sub_path, alpha_codec or "png_alpha",
                                fps_val, (W, H), quality=quality, alpha=True)
              if sub_path else None)
    if vw_bg is None or not vw_bg.isOpened() or vw_fig is None or not vw_fig.isOpened():
        for _w in (vw_bg, vw_fig, vw_sub):
            if _w is not None:
                with contextlib.suppress(Exception):
                    _w.release()
        return False, "无法创建分层编码器（需 ffmpeg 支持 PNG RGBA / ProRes 4444）", {}

    nw = normalize_workers(workers)
    tune_cache_capacity(nw)
    cv2.setNumThreads(1)
    tls = threading.local()
    sms = []
    sms_lock = threading.Lock()

    def _render_one(tt):
        sm = getattr(tls, "sm", None)
        if sm is None:
            sm = tls.sm = SourceManager()
            with sms_lock:
                sms.append(sm)
        return compose_frame(proj, tt, sm.get, aid=aid,
                             subtitle=bool(has_dlg), layer_mode="layers")

    def _resize_if(arr):
        if arr is None:
            return None
        if arr.shape[0] != H or arr.shape[1] != W:
            return cv2.resize(arr, (W, H), interpolation=cv2.INTER_AREA)
        return arr

    cancelled = False
    try:
        pool = ThreadPoolExecutor(max_workers=nw)
        window = deque()
        nxt = 0
        written = 0
        while written < n:
            if callable(cancel_check) and cancel_check():
                cancelled = True
                pool.shutdown(wait=False, cancel_futures=True)
                break
            while nxt < n and len(window) < nw * 2:
                window.append(pool.submit(_render_one, t0 + nxt / fps_val))
                nxt += 1
            res = window.popleft().result()
            bg_f = _resize_if(res["bg"])
            fig_f = _resize_if(res["fig"])
            sub_f = _resize_if(res.get("sub")) if vw_sub is not None else None
            vw_bg.write(bg_f if getattr(vw_bg, "accepts_rgb", False)
                        else cv2.cvtColor(bg_f, cv2.COLOR_RGB2BGR))
            vw_fig.write(fig_f)
            if vw_sub is not None and sub_f is not None:
                vw_sub.write(sub_f)
            written += 1
            if callable(on_progress) and (written % max(1, min(n // 20, 60)) == 0 or written == n):
                with contextlib.suppress(Exception):
                    on_progress(int(written / float(n) * 85))
        pool.shutdown(wait=False)
    finally:
        for _w in (vw_bg, vw_fig, vw_sub):
            if _w is not None:
                with contextlib.suppress(Exception):
                    _w.release()
        cv2.setNumThreads(0)
        with sms_lock:
            for sm in sms:
                with contextlib.suppress(Exception):
                    sm.close_all()

    if cancelled:
        return False, "已取消分层导出", {}

    outputs = {"bg": bg_path, "fig_alpha": fig_path}
    if sub_path and os.path.isfile(sub_path):
        outputs["sub_alpha"] = sub_path
    if has_dlg:
        srt_p = os.path.join(work_dir, "subtitle.srt")
        ok_s, _, _ = export_srt(proj, srt_p, aid=aid)
        if ok_s:
            outputs["srt"] = srt_p
    if with_audio:
        try:
            _ach = 2 if proj_uses_pan(proj, aid) else 1
            aud = mix_audio(proj, 44100, aid, channels=_ach,
                            time_range=time_range, proj_dir=proj_dir)
            if aud is not None and np.any(aud):
                wav_p = os.path.join(work_dir, "audio.wav")
                write_wav(wav_p, aud)
                outputs["audio"] = wav_p
        except Exception:
            pass
    if callable(on_progress):
        with contextlib.suppress(Exception):
            on_progress(95)

    if zip_output and zip_path:
        try:
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
                for _k, fp in outputs.items():
                    if fp and os.path.isfile(fp):
                        zf.write(fp, arcname=os.path.basename(fp))
            outputs["zip"] = zip_path
        except Exception as e:
            return False, "分层打包 ZIP 失败：%s" % e, outputs

    if callable(on_progress):
        with contextlib.suppress(Exception):
            on_progress(100)
    names = "、".join(os.path.basename(v) for k, v in outputs.items() if k != "zip")
    msg = ("已分层导出至 %s（%s）" % (zip_path or work_dir, names))
    return True, msg, outputs


# ---------------- 分镜长图导出（按台词/镜头自动抽帧拼图） ----------------
def export_storyboard(proj, out_path, aid=None, time_range=None, cols=1,
                      frame_width=960, max_frames=120, subtitle=True,
                      proj_dir=None, on_progress=None):
    """按台词中点（无台词时按镜头切换/等间隔）抽取关键帧并拼接为分镜长图 PNG/JPG。
    返回 (ok, msg, n_frames)。
    """
    import cv2
    mod = _pil()
    if mod is None:
        return False, "缺少 Pillow，无法生成分镜长图", 0
    Image, ImageDraw, _ = mod

    dur = float(V.project_duration(proj, aid) or 0.0)
    t0, t1 = 0.0, max(0.1, dur)
    if time_range and len(time_range) == 2:
        with contextlib.suppress(Exception):
            a, b = float(time_range[0]), float(time_range[1])
            if b > a >= 0:
                t0, t1 = a, min(b, max(b, dur))

    # 1) 收集抽帧时刻 + 标题
    samples = []  # [(t, who, text)]
    try:
        dlg = V.act_view(proj, aid).get("dialogue") or []
    except Exception:
        dlg = []
    for d in dlg:
        if not isinstance(d, dict):
            continue
        try:
            ds = float(d.get("t"))
            dd = max(0.1, float(d.get("dur") or 2.0))
        except Exception:
            continue
        tm = ds + min(dd * 0.6, max(0.15, dd - 0.1))
        if t0 - 1e-6 <= tm <= t1 + 1e-6:
            samples.append((tm, str(d.get("who") or ""), str(d.get("text") or "")))
    if not samples:
        # 无台词：按等间隔抽 12 帧（至少 1 帧）
        step = max(1.0, (t1 - t0) / 12.0)
        cur = t0 + min(0.5, (t1 - t0) * 0.5)
        while cur <= t1 + 1e-6 and len(samples) < max_frames:
            samples.append((cur, "", ""))
            cur += step
    if not samples:
        samples = [(t0, "", "")]
    if len(samples) > int(max_frames):
        idxs = np.linspace(0, len(samples) - 1, int(max_frames)).round().astype(int)
        samples = [samples[int(i)] for i in idxs]

    pw = int(proj.get("width") or 1920)
    ph = int(proj.get("height") or 1080)
    tw = max(320, int(frame_width))
    th = max(180, int(round(tw * ph / float(max(1, pw)))))
    bar_h = 56
    pad = 16
    cell_w = tw
    cell_h = th + bar_h
    cols = max(1, min(4, int(cols or 1)))
    rows = (len(samples) + cols - 1) // cols

    sheet_w = pad + cols * (cell_w + pad)
    sheet_h = pad + rows * (cell_h + pad)
    sheet = Image.new("RGB", (sheet_w, sheet_h), (20, 22, 28))
    draw = ImageDraw.Draw(sheet)
    font_meta = _get_font(22, bold=True) or _get_font(20, bold=False)
    font_txt = _get_font(18, bold=False)

    sm = SourceManager()
    try:
        for idx, (tm, who, txt) in enumerate(samples):
            frame = compose_frame(proj, tm, sm.get, aid=aid, subtitle=bool(subtitle))
            if frame.shape[1] != tw or frame.shape[0] != th:
                frame = cv2.resize(frame, (tw, th), interpolation=cv2.INTER_AREA)
            r = idx // cols
            c = idx % cols
            x0 = pad + c * (cell_w + pad)
            y0 = pad + r * (cell_h + pad)
            sheet.paste(Image.fromarray(frame), (x0, y0))
            draw.rectangle([x0, y0 + th, x0 + cell_w, y0 + cell_h], fill=(32, 35, 44))
            mm = int(tm // 60)
            ss = tm - mm * 60
            header = "#%02d  %02d:%04.1f%s" % (
                idx + 1, mm, ss, ("  ·  " + who if who.strip() else ""))
            if font_meta:
                draw.text((x0 + 12, y0 + th + 6), header, fill=(240, 244, 255), font=font_meta)
            else:
                draw.text((x0 + 12, y0 + th + 6), header, fill=(240, 244, 255))
            snippet = txt.replace("\r", " ").replace("\n", " ").strip()
            if len(snippet) > 48:
                snippet = snippet[:47] + "…"
            if snippet:
                if font_txt:
                    draw.text((x0 + 12, y0 + th + 32), snippet, fill=(195, 202, 218), font=font_txt)
                else:
                    draw.text((x0 + 12, y0 + th + 32), snippet, fill=(195, 202, 218))
            if callable(on_progress):
                with contextlib.suppress(Exception):
                    on_progress(int((idx + 1) / float(len(samples)) * 95))
    finally:
        sm.close_all()

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    ext = os.path.splitext(out_path)[1].lower()
    if ext in (".jpg", ".jpeg"):
        sheet.save(out_path, format="JPEG", quality=92)
    else:
        sheet.save(out_path, format="PNG", optimize=True)
    if callable(on_progress):
        with contextlib.suppress(Exception):
            on_progress(100)
    return True, "已导出分镜长图（%d 格，%d×%d）" % (len(samples), sheet_w, sheet_h), len(samples)


# ---------------- 导出并行度（v3.5.8） ----------------
def export_worker_limits():
    """帧级并行线程的 (默认值, 上限)。UI 下拉与 Worker 归一化共用同一口径。

    **实测数据说了算**（1080p 真实工程 60s 切片 1800 帧端到端，含写盘混音）：
        层缓存容量修好前：1 线程 ~86fps / 4 线程 94 / **8 线程 18.7（塌方）**
        修好后（tune_cache_capacity）：4 线程 76-110 / 8 线程 83-104，
        产物 sha256 与单线程逐位一致。
    8 线程当年的塌方**不是核数不够**，是共享 LRU 容量按串行时代调的 cap=4：
    立绘层缓存键含 id(img)，每线程一套独立 SourceManager → 8 线程 8 个键
    装进 4 格缓存，互相逐出、每帧重算整层滤镜。这条已在
    tune_cache_capacity 修掉，别再按「8 档必然更慢」的老结论收上限。

    现在两档的真实差别是内存：8 线程峰值 ~748MB（4 线程 ~400MB），
    主因同样是每线程各自解码一套素材，不是缓存预算（实测把预算从 256MB
    压到 96MB 峰值仍是 ~700MB，fps 反而掉 6%）。所以：
      - 默认 = clamp(核数//4, 2, 4)：稳妥档，内存不翻倍
      - 上限 = clamp(核数//2, 4, 8)：给内存充裕的机器手动加速
    再往上（12/23 档）实测无增益（受内存带宽与 GIL 限制），不放出。"""
    try:
        cores = os.cpu_count() or 4
    except Exception:
        cores = 4
    cores = max(1, int(cores))
    default = max(2, min(4, cores // 4))
    upper = max(default, min(8, cores // 2))
    return default, upper


def normalize_workers(workers=None):
    """用户选择 -> 合法线程数；None/非法/越界一律回落到默认值。"""
    default, upper = export_worker_limits()
    if workers is None: return default
    try:
        w = int(workers)
    except (TypeError, ValueError):
        return default
    if w < 1: return default
    return max(1, min(upper, w))


# ---------------- 导出 Worker ----------------
try:
    from PySide6.QtCore import QThread, Signal
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor
    import ctypes

    # 帧级并行合成的 thread-local 状态（每合成线程独立 SourceManager）。
    # 建过的 sm 登记进 _TLS_SMS，导出结束统一 close（thread-local 无法
    # 从外部枚举，靠登记表防解码句柄泄漏）。
    _TLS = threading.local()
    _TLS_LOCK = threading.Lock()
    _TLS_SMS = []

    class VideoExportWorker(QThread):
        """按轨道时间线导出 mp4。progress(pct)，done(ok, msg)。"""
        progress = Signal(int)
        done = Signal(bool, str)

        def __init__(self, proj, out_path, preview_scale=1.0, fps=None,
                     quality=None, workers=None, l2d_animate=None, parent=None,
                     codec=None, aid=None, segment_sec=None,
                     time_range=None, with_audio=True, burn_subtitle=True,
                     proj_dir=None, layer_mode="composite"):
            super().__init__(parent)
            self.proj = proj
            self.path = out_path
            # layer_mode: "composite"（默认全合成）| "fig_alpha"（透明立绘 RGBA）
            #             | "bg_only"（仅背景）| "sub_alpha"（透明字幕 RGBA）
            self.layer_mode = str(layer_mode or "composite").strip().lower()
            if self.layer_mode not in ("composite", "fig_alpha", "bg_only", "sub_alpha"):
                self.layer_mode = "composite"
            # 2026-12-25（踩坑记录 1.7）：工程目录 —— 相对 voice.path 解析用
            self.proj_dir = str(proj_dir or "") or None
            # v3.8.3 分段导出：>0 时按 N 秒一段切片写到
            # <out_dir>/_segments/，再合并。None/0 = 老行为（单文件直出）。
            # 为什么加这个：剧本创作会话实测——17:55 的片子导 100 分钟，
            # 导到 90% 出错只能从头再来（它上午已经因此废了 3 次）。
            # 分段后失败只重跑坏段，降的是失败成本。
            self.segment_sec = 0.0
            with contextlib.suppress((TypeError, ValueError)):
                s = float(segment_sec or 0.0)
                if 10.0 <= s <= 3600.0:      # 少于 10 秒没意义
                    self.segment_sec = s
            # v3.7.7 多幕：导出**当前幕**（与预览一致）。vid=None/单幕工程
            # 与旧版逐位一致；多幕工程原来恒按第一幕导出（时长、画面、
            # 混音全部取第一幕，且在第二幕点导出还是第一幕的画面）。
            self.aid = aid
            self.scale = float(preview_scale)
            # v3.5.8 导出参数（剪映式）：fps=None 跟工程帧率；否则按新帧率
            # 采样（帧数=时长×fps，t=i/fps 照常取时间线时刻，快放/慢放感
            # 由素材自身在 t 时刻的画面决定，与播放速度无关）。
            self.fps_override = None
            if fps is not None:
                with contextlib.suppress((TypeError, ValueError)):
                    f = float(fps)
                    if 1.0 <= f <= 120.0: self.fps_override = f
            # quality 保留占位：cv2 mp4v 后端实测不支持 QUALITY（set 后
            # 输出字节不变，H264 四元组假成功 0 字节），恒用默认质量。
            self.quality = quality
            # v3.7.5 编码档：None=默认（mp4v，小体积）；"avc1"=H.264
            # （实测快 42%，但体积 +280%）。见 _pick_video_codec 的取舍说明。
            self.codec = codec
            # workers：帧级并行线程数。None/非法 -> 自动（核数//4，2..4）。
            # 用户可在导出对话框选；上限由 export_worker_limits() 给（UI 用
            # 同一个函数算下拉上限，避免两边口径不一致）。
            self.workers = normalize_workers(workers)
            # l2d_animate：立绘逐帧动画。**泵本身由主线程起停**
            # （l2d_pump.pump().start/stop 只能活在有事件循环的主线程），
            # worker 只拿这个标志做两件事：① False 时显式关掉全局开关，
            # 防上一次导出残留的 enabled 泄漏进来；② cancel 时叫醒阻塞在
            # 泵上的合成线程。None（脚本/测试直接 run()）= 不动全局状态。
            self.l2d_animate = None if l2d_animate is None else bool(l2d_animate)
            # v3.8.7：导出时间段（用户需求「长片子改一小段不用重导全片」）。
            # time_range=None/非法 -> 全片（老行为不变）。
            # 合法 = (start_sec, end_sec)，两者都 >=0 且 end > start。
            self.time_range = None
            with contextlib.suppress((TypeError, ValueError)):
                if time_range is not None and len(time_range) == 2:
                    a = float(time_range[0])
                    b = float(time_range[1])
                    if a >= 0 and b > a:
                        self.time_range = (a, b)
            # v3.8.7：是否带音轨（用户需求「只要画面」）。
            # False 时跳过混音 + ffmpeg 合流，省几秒到几十秒，
            # 且不受「无 ffmpeg 就没声音」影响（本来就没有）。
            self.with_audio = bool(with_audio)
            # v3.9.1 字幕分离（用户需求）：
            #   「字幕可以走另一套，毕竟字幕可以后面再烧上去」
            #
            # True（默认，老行为）= 把台词烧进画面；
            # False = 出**干净画面**，字幕另存 SRT，后期用剪辑软件烧录。
            #
            # 为什么加这个：
            #   · 预览用 HTML/CSS 画字幕、导出用 Pillow 画，两者字体/字号/
            #     行高/字距/换行算法全不同，永远不可能完全一致。
            #     不烧录就彻底绕开这个一致性问题。
            #   · 烧录是不可逆的。改一句台词要重导整段；不烧录只要重出 SRT。
            #   · SRT 可在任意播放器/剪辑软件里换字体换位置，比烧录灵活。
            self.burn_subtitle = bool(burn_subtitle)
            self._cancel = False
            # v3.8.6：泵故障自动停止时给用户的说明（None = 不是泵故障）
            self._l2d_fatal_msg = ""

        def cancel(self):
            self._cancel = True
            # 叫醒可能卡在泵上的合成线程：泵在主线程被卡住的请求会占着
            # 窗口，不 abort 的话取消按钮要等到 REQUEST_TIMEOUT 才生效。
            with contextlib.suppress(Exception):
                import l2d_pump as LPM
                LPM.pump().abort()

        def _emit_done(self, ok, msg):
            """统一的完成出口（v3.8.3）：先收进度快照，再发 done 信号。

            为什么包一层：run() 里有 8 个出口（编码器失败/取消/丢帧/
            无 ffmpeg/正常/异常…），每个都要顺手更新进度快照。
            分散着写必然漏，一漏就是「跑完了但 export.progress 永远
            active」的僵尸态。集中到这一个函数，新出口只要走它就不会漏。

            v3.8.3 补充：**告警拼接也放这里**。
            原先我在「正常带音轨」那条路径末尾拼 frame_error / placeholder
            摘要，结果无音频工程走的是上面的提前 return（`audio is None`
            -> `_emit_done(True, self.path)` 直接返回），那段拼接压根
            执行不到 —— 实测占位卡告警一条都没出来。放这里就不会漏。
            """
            if ok:
                with contextlib.suppress(Exception):
                    _fe = frame_error_summary()
                    if _fe:
                        msg = "%s｜⚠ %s" % (msg, _fe)
                with contextlib.suppress(Exception):
                    _ph = placeholder_summary()
                    if _ph:
                        msg = "%s｜⚠ %s" % (msg, _ph)
                # v3.9.1：字幕分离时出配套 SRT。
                #
                # **必须放这里**：run() 有 3 条成功出口
                #   · with_audio=False -> 5122 行提前 return
                #   · 无 ffmpeg        -> 5126 行提前 return
                #   · 正常合流          -> 走到末尾
                # 前两条都不经过末尾那段，只有 _emit_done 是共同必经点
                # （与上面告警拼接同一个理由：集中才不会漏）。
                if not self.burn_subtitle:
                    with contextlib.suppress(Exception):
                        _srt = os.path.splitext(self.path)[0] + ".srt"
                        _ok_s, _msg_s, _n_s = export_srt(
                            self.proj, _srt, aid=self.aid)
                        if _ok_s:
                            msg = "%s｜字幕另存 %s（%d 条）" % (
                                msg, os.path.basename(_srt), _n_s)
                        else:
                            # 出不来 SRT 不算失败（画面是好的），
                            # 但必须说清楚，否则用户以为「字幕丢了」。
                            msg = "%s｜⚠ 字幕未生成：%s" % (msg, _msg_s)
            with contextlib.suppress(Exception):
                export_progress_done(ok, msg)
            # v3.9.0 P0 埋点：把剩余统计刷盘并打印汇总（幂等，未开启时无操作）。
            # 放这里而不是 run() 的各出口，理由同上面的进度快照：
            # run() 有 8 个出口，集中到这里才不会漏。
            if _PROF_ON:
                with contextlib.suppress(Exception):
                    _EPF_MOD.finalize()
            # v3.8.6：**完成哨兵文件**（剧本创作会话提的需求）。
            #
            # 它原来只能靠「文件不涨了 + CPU 还在烧」猜导出结束没有，
            # 而那几个信号在收尾期同时失效（实测误判过三次）。
            # 写一个与输出同名的 .done / .failed 文件后，调用方
            # **完全不碰 bridge** 就能知道结果 —— 不用担心抢占主线程。
            #
            # 内容含帧数/大小/耗时/泵健康度，一次读到全部关键信息。
            with contextlib.suppress(Exception):
                _write_done_sentinel(self, ok, msg)
            self.done.emit(ok, msg)

        def _is_alpha_mode(self):
            return (self.layer_mode in ("fig_alpha", "sub_alpha")
                    or str(self.codec or "").lower() in ("png_alpha", "prores_4444"))

        def _compose_parallel(self, t):
            """帧级并行合成（v3.5.8）：每线程独立 SourceManager。

            v3.5.8 定稿：**不降优先级**。线程数已由用户在导出对话框选定
            （上限按核数探测），选多少就满速用多少——不再为「移鼠标不卡」
            做 BELOW_NORMAL 妥协（用户明确：既然可选就不考虑鼠标卡顿）。"""
            sm = getattr(_TLS, "sm", None)
            if sm is None:
                sm = _TLS.sm = SourceManager()
                with _TLS_LOCK:
                    _TLS_SMS.append(sm)
            # v3.9.1：字幕分离。burn_subtitle=False 时出干净画面（字幕另存 SRT）。
            return compose_frame(self.proj, t, sm.get, aid=self.aid,
                                 subtitle=bool(self.burn_subtitle),
                                 layer_mode=self.layer_mode)

        def run(self):
            import cv2
            # v3.8.3：清掉上一次导出的取帧失败记录（每次导出独立统计）
            frame_error_reset()
            placeholder_reset()
            # 封住 cv2 内部线程池：帧级并行时嵌套多线程互相争用（实测 6/8
            # 线程退化），单帧限 1 内部线程 + N 合成线程 = 甜点。
            cv2.setNumThreads(1)
            if self.l2d_animate is False:
                # 显式关：别让上一次导出残留的 enabled=True 泄漏进这次定格导出
                with contextlib.suppress(Exception):
                    import l2d_pump as LPM
                    LPM.pump().configure(False)
            try:
                W = max(2, int(round(self.proj["width"] * self.scale)) & ~1)
                H = max(2, int(round(self.proj["height"] * self.scale)) & ~1)
                # v3.11.2：**告诉 L2D 泵实际输出尺寸**，别按 1920x1080 白渲染。
                # 实测 renderFrame 10.88（1920x1080）-> 4.30（960x540）= 2.5x。
                if self.l2d_animate:
                    with contextlib.suppress(Exception):
                        import l2d_pump as _LPM2
                        _LPM2.pump().set_render_size(W, H)
                fps = self.fps_override or float(self.proj["fps"])
                n = max(1, int(round(
                    V.project_duration(self.proj, self.aid) * fps)))
                # v3.8.7：时间段支持。_t0 是所选区间起点（秒），
                # 帧号 i 对应时间 = _t0 + i/fps。全片时 _t0=0，行为不变。
                _t0 = float(self.time_range[0]) if self.time_range else 0.0
                if self.time_range:
                    _span = float(self.time_range[1]) - _t0
                    n = max(1, int(round(_span * fps)))
                # 预热 GPU 滤镜引擎（避免工作线程并发首次 import torch）
                _eg0 = _export_gpu()
                if _eg0 is not None:
                    with contextlib.suppress(Exception):
                        _eg0.available()
                # v3.8.3：开跑就把进度快照初始化好（export.progress 据此算 ETA）
                export_progress_reset(self.path, fps=fps, frames_total=n)
                _alpha_out = self._is_alpha_mode()
                vw = open_video_writer(
                    self.path, self.codec, fps, (W, H),
                    quality=self.quality or "balanced", alpha=_alpha_out)
                if vw is None or not vw.isOpened():
                    self._emit_done(
                        False,
                        "无法创建视频编码器（%s）" % (self.codec or "auto"))
                    return
                # ---- v3.5.8 帧级流水：NW 线程乱序合成、按序写编码器 ----
                # 滑动窗口（NW*2）防止 n 帧 futures 全量积压内存。
                # NW 由用户选（对话框），归一化时已按核数封顶。
                nw = self.workers
                # 层缓存容量随线程数定档（否则 8 线程互相逐出 → 每帧重算滤镜，
                # 实测 94fps→18.7fps；依据见 tune_cache_capacity 注释）
                tune_cache_capacity(nw)
                pool = ThreadPoolExecutor(max_workers=nw)
                window = deque()
                nxt = 0
                written = 0
                _prog_last_t = time.time()      # 上次进度刷新的时刻（见下方节流）
                # v3.7.12：**立绘不做任何过渡动画**（用户明确要求）。
                # 原来的「方案 A 立绘边界交叉淡入」（fig_blend_plan +
                # blend_frame 整帧混合）已整体移除 —— 整帧混合会把切点前
                # 那一帧（带旧表情/旧姿态）混进新帧，正是「表情残留」的
                # 根源之一；而且人物切换就是要利落的硬切。
                # 场景（背景）过渡不受影响，仍由 bg_transition 负责。
                prev_out = None
                # ---- v3.7.5 编码与合成**重叠** ----
                # 原来编码（vw.write）在写循环里**同步**做，编码耗时
                # （实测 mp4v 1080p 约 4-7ms/帧）期间合成线程全在空等
                # —— 编码是串行的，合成是并行的，两者叠不到一起。
                # 改成：编码丢给一个**单独线程**，写循环只负责按序取帧、
                # 混合、交给编码线程。合成(NW 线程) ∥ 编码(1 线程) 并行。
                # 帧序仍由写循环保证（先混合再入队），产物逐位不变。
                enc_pool = ThreadPoolExecutor(max_workers=1,
                                              thread_name_prefix="venc")
                pending = deque()          # 已交给编码线程、尚未写完的帧数
                # v3.8.1 修「长片导出截断在 ~397 秒」：
                #   原来 pending **无上限堆积**——每帧 append 一个 future，
                #   12660 帧就是 12660 个 BGR 数组钉在内存里（1080p 约 6MB/帧
                #   → 峰值可达数十 GB 交换）。实测 1036 秒工程连续三次都停在
                #   397~399s / 11910~11920 帧且**不报错**，正是写循环跑飞、
                #   编码线程跟不上后 cv2.VideoWriter 内部状态损坏/丢帧的表现。
                # 这里加**背压**：pending 超过 nw*4 就先等最老的写完，
                # 内存恒定，编码器也不会被超长队列压垮。
                _PEND_MAX = max(8, nw * 4)
                # 编码失败时记录原因（write 返回 False 或抛异常都算）
                enc_err = []

                def _wait_one():
                    """等最老的编码任务完成，并检查它是否失败。

                    v3.9.0 P0 埋点：enc.wait 统计「编码线程是否跟不上」。
                    只有它持续增长，才说明背压（_PEND_MAX）在拖慢写循环。
                    """
                    if not pending:
                        return
                    try:
                        fu = pending.popleft()
                        _t_enc = time.perf_counter() if _PROF_ON else None
                        okw = fu.result()
                        if _t_enc is not None:
                            try:
                                import export_profiler as _EP3
                                _EP3.record("enc.wait",
                                            (time.perf_counter() - _t_enc)
                                            * 1000.0)
                            except Exception:
                                pass
                    except Exception as e:      # write 抛异常
                        enc_err.append(repr(e))
                        return
                    # cv2.VideoWriter.write 无返回值（None）；返回 False 才异常
                    if okw is False:
                        enc_err.append("VideoWriter.write 返回 False")

                def _flush_encoder():
                    """等编码线程把已入队的帧全部写完。"""
                    while pending:
                        _wait_one()

                # ---- v3.8.3 分段导出的段切换器 ----
                # 设计：**不重写主循环**，只在段边界处换一个 VideoWriter。
                # 主循环原本 100+ 行（窗口/背压/编码线程/cancel），
                # 为了分段去重写它风险太大；而「换 writer」是纯局部操作：
                #   1) 先把残留编码任务写完（否则旧段会缺尾帧）
                #   2) release 旧 writer
                #   3) 新 writer 指向 partNNNN.mp4
                #   4) 在 manifest 里标记上一段完成（崩溃也只丢当前段）
                _seg_manifest = None
                _seg_dir = None
                _seg_idx = 0
                _seg_written = 0          # 当前段已写帧数
                _seg_target = 0           # 每段目标帧数

                def _open_segment(idx):
                    """开第 idx 段（1 基）。返回新的 VideoWriter 或 None。"""
                    _sext = ".mov" if _alpha_out else ".mp4"
                    path = os.path.join(_seg_dir, "part%04d%s" % (idx, _sext))
                    return open_video_writer(
                        path, self.codec, fps, (W, H),
                        quality=self.quality or "balanced", alpha=_alpha_out)

                if self.segment_sec > 0:
                    try:
                        import export_segments as _SEG
                        _seg_dir = os.path.join(
                            os.path.dirname(os.path.abspath(self.path))
                            or ".", "_segments")
                        os.makedirs(_seg_dir, exist_ok=True)
                        _seg_target = max(15, int(round(self.segment_sec * fps)))
                        # 段数上限：防止用户设「1 秒一段」写出几十个文件
                        if n // max(1, _seg_target) > _SEG.MAX_SEGMENTS:
                            _seg_target = max(15, n // _SEG.MAX_SEGMENTS + 1)
                        _seg_sig = _SEG.proj_hash(self.proj, self.aid)
                        # v3.10.2：区间指纹（修复 P1-1：不同区间复用错误分段）
                        #
                        # 全片总帧数要现算 —— 上面那个 `n` 在有 time_range 时
                        # 已经被改成**区间帧数**了（4849 行），不能当全片用。
                        _seg_full = max(1, int(round(
                            V.project_duration(self.proj, self.aid) * fps)))
                        _seg_rsig = _SEG.range_sig(
                            self.time_range, fps, _seg_full)
                        _seg_manifest = _SEG.SegmentManifest(
                            _seg_dir, total_frames=n, fps=fps,
                            segment_frames=_seg_target, out_path=self.path,
                            proj_sig=_seg_sig,
                            range_sig=_seg_rsig)
                        # 断点续传：读旧 manifest，校验各段，跳过已完成的
                        _seg_manifest.load()
                        # v3.8.3：**先校验工程指纹，再决定能不能复用旧段**。
                        # 这一步必须在下面覆盖字段之前做 —— 否则旧指纹被
                        # 新的盖掉，就永远比不出来了（等于没防）。
                        # v3.10.2：连区间一起校验（修复 P1-1）
                        _sig_ok, _sig_why = _seg_manifest.check_project(
                            _seg_sig, _seg_rsig)
                        if not _sig_ok:
                            # 工程变了：旧段不能用于合并（会音画错乱），
                            # 但**不要直接删**——v3.8.5 改为移到备份目录。
                            #
                            # 为什么不删（2026-12-02 深夜教训）：
                            #   直接 os.remove 会让「已导 2 小时的段」
                            #   在一瞬间消失。万一指纹判断本身有 bug
                            #   （proj_hash 之前就有：同一工程重新 load
                            #   也算出不同指纹），用户就白干且无法挽回。
                            #   移到 .stale 备份目录后，至少还能手工捞回来，
                            #   也方便事后比对到底哪里不一样。
                            print("[分段] %s" % _sig_why)
                            _bak = os.path.join(
                                _seg_dir,
                                "_stale_%s" % time.strftime("%Y%m%d_%H%M%S"))
                            _moved = 0
                            with contextlib.suppress(Exception):
                                os.makedirs(_bak, exist_ok=True)
                                for _f in os.listdir(_seg_dir):
                                    if _f.startswith("part") and \
                                            _f.endswith(".mp4"):
                                        try:
                                            os.replace(
                                                os.path.join(_seg_dir, _f),
                                                os.path.join(_bak, _f))
                                            _moved += 1
                                        except OSError:
                                            pass
                                if _moved:
                                    print("[分段] 旧段已移到 %s（%d 个），"
                                          "确认不需要可手工删" % (_bak, _moved))
                                else:
                                    # 一个都没移成 -> 删掉空备份目录
                                    with contextlib.suppress(OSError):
                                        os.rmdir(_bak)
                            with contextlib.suppress(OSError):
                                os.remove(_seg_manifest.path)
                            _seg_manifest = _SEG.SegmentManifest(
                                _seg_dir, total_frames=n, fps=fps,
                                segment_frames=_seg_target,
                                out_path=self.path, proj_sig=_seg_sig,
                                range_sig=_seg_rsig)
                        _seg_manifest.data["total_frames"] = n
                        _seg_manifest.data["fps"] = fps
                        _seg_manifest.data["segment_frames"] = _seg_target
                        _seg_manifest.data["proj_hash"] = _seg_sig
                        _seg_manifest.plan()
                        _done_n, _all_n = _seg_manifest.verify()
                        if _done_n:
                            print("[分段] 已有 %d/%d 段完成，跳过这些段"
                                  % (_done_n, _all_n))
                    except Exception as _e:
                        # 分段初始化失败 -> 退回单文件直出，不阻断导出
                        print("[分段] 初始化失败（%r），本次单文件直出" % (_e,))
                        _seg_manifest = None

                if _seg_manifest is not None:
                    # 从「第一个未完成段」开始
                    _pend = _seg_manifest.pending()
                    if not _pend:
                        # 全部段都已完成（上次导完但中断在合并前）
                        # -> 直接把 written 推到末尾，跳过整个合成循环
                        _seg_idx = 0
                        _seg_target = 0
                        _skip_to_frame = n
                        with contextlib.suppress(OSError):
                            if os.path.isfile(self.path):
                                os.remove(self.path)
                    else:
                        _seg_idx = _pend[0][0]
                        _seg_written = 0
                        # 该段在整条时间轴上的起始帧号
                        _part = (_seg_manifest.data.get("parts")
                                 or {}).get(str(_seg_idx)) or {}
                        _skip_to_frame = int(_part.get("start") or 0)
                        with contextlib.suppress(OSError):
                            if os.path.isfile(self.path):
                                os.remove(self.path)
                        vw = _open_segment(_seg_idx)
                        if vw is None:
                            self._emit_done(False, "无法创建分段编码器")
                            return
                else:
                    _skip_to_frame = 0

                # v3.8.3 断点续传：把已完成的帧「合成但不写」
                # 为什么不直接 written = _skip_to_frame 就开工：
                #   · written 同时是「已写帧数」，直接跳会让最终帧数统计错
                #   · 而且后面的进度/背压都以 written 为准
                # 所以这里单独用 _skip_left 计数，前 N 帧照常合成（泵的状态
                # 需要连续推进，跳过会让动作/口型对不上），只是不写编码器。
                _skip_left = int(_skip_to_frame or 0)
                if _skip_left:
                    print("[分段] 续传：跳过前 %d 帧（已完成的段），"
                          "从第 %d 段继续" % (_skip_left, _seg_idx))

                while written < n:
                    if self._cancel:
                        pool.shutdown(wait=False, cancel_futures=True)
                        enc_pool.shutdown(wait=False, cancel_futures=True)
                        vw.release()
                        if _seg_manifest is not None:
                            with contextlib.suppress(Exception):
                                _seg_manifest.save()
                        # v3.8.6：区分「用户取消」与「泵故障自动停止」。
                        # 两者都走这条安全收尾路径（release writer + 存 manifest），
                        # 但给调用方的 msg 必须不同 —— 否则用户以为是自己点的取消。
                        _stopmsg = (getattr(self, "_l2d_fatal_msg", "")
                                    or "已取消")
                        self._emit_done(
                            False,
                            _stopmsg
                            + ("" if not _seg_manifest else
                               "（已完成的分段已保存，重跑可就地续传）"))
                        return
                    while nxt < n and len(window) < nw * 2:
                        # v3.8.7：加时间段偏移（全片时 _t0=0，行为不变）
                        window.append(pool.submit(self._compose_parallel,
                                                  _t0 + nxt / fps))
                        nxt += 1
                    # v3.9.0 P0 埋点：`window.popleft().result()` 是队头阻塞点。
                    # GPT 指出：帧 0 用 300ms、帧 1~7 已完成，写循环仍要等帧 0。
                    # 只有量出这个等待，才知道外层并行到底有没有被队头拖住。
                    # （popleft 本身是 O(1)，真正的等待在 .result()）
                    _fu = window.popleft()
                    _t_wait0 = time.perf_counter() if _PROF_ON else None
                    frame = _fu.result()
                    if _t_wait0 is not None:
                        try:
                            import export_profiler as _EP2
                            _EP2.record("frame.wait",
                                        (time.perf_counter() - _t_wait0) * 1000.0)
                        except Exception:
                            pass
                    if frame.shape[0] != H or frame.shape[1] != W:
                        frame = cv2.resize(frame, (W, H),
                                           interpolation=cv2.INTER_AREA)
                    # v3.7.12：立绘帧直出，不做任何混合（见上方注释）
                    prev_out = frame
                    # v3.8.3 断点续传：已完成的段不重写，只推进合成
                    # （合成照常做，是为了让泵/L2D 相位连续，否则动作会
                    #   从错误的状态开始，接缝处姿态跳变）
                    if _skip_left > 0:
                        _skip_left -= 1
                        written += 1
                        if written % max(1, min(n // 20, 200)) == 0:
                            export_progress_update(written)
                        continue
                    # 编码线程写盘；写循环不阻塞在上面
                    # FFmpegPipeWriter 直接吃 RGB/RGBA，省去一次全帧 RGB2BGR 拷贝
                    _enc_frame = (frame if getattr(vw, "accepts_rgb", False)
                                  else cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))
                    pending.append(enc_pool.submit(vw.write, _enc_frame))
                    # 背压：队列太长就先消化最老的
                    while len(pending) >= _PEND_MAX:
                        _wait_one()
                    written += 1
                    # v3.9.0 P0 埋点：每帧记一次（满 300 帧自动 flush 一行）。
                    # tick_frame 内部先判 enabled()，关闭时就是一次 bool 判断。
                    if _PROF_ON:
                        with contextlib.suppress(Exception):
                            _EPF_MOD.tick_frame()
                    # v3.8.3 分段：当前段写满 -> 收尾本段、开下一段
                    if _seg_manifest is not None and _seg_target > 0:
                        _seg_written += 1
                        if _seg_written >= _seg_target and written < n:
                            # 必须先把本段的编码任务写完，否则段尾缺帧
                            _flush_encoder()
                            vw.release()
                            with contextlib.suppress(Exception):
                                _seg_manifest.mark_done(_seg_idx, _seg_written)
                            _seg_idx += 1
                            _seg_written = 0
                            # v3.9.2（分段拼接一致性）：单进程切段时**故意不做**
                            # reset_for_segment。
                            #
                            # 理由：单进程内 pump 状态本来就是连续的（同一
                            # 页面、s.k 连续推进），第 2 段的第 0 帧等于整片
                            # 的那个时刻，与「整片一次跑完」逐位一致。
                            # 若在这里也复位，反而会**制造**跳变（清模型重载
                            # 后物理状态回零，与整片不同）。
                            #
                            # 只有**子进程**（export_parallel）才需要复位 ——
                            # 那是新进程，页面 s.k 从 0 起，物理历史断了。
                            vw = _open_segment(_seg_idx)
                            if vw is None:
                                pool.shutdown(wait=False, cancel_futures=True)
                                enc_pool.shutdown(wait=False,
                                                  cancel_futures=True)
                                self._emit_done(
                                    False, "第 %d 段无法创建编码器"
                                    % _seg_idx)
                                return
                    # v3.8.3：进度更新阈值。
                    # 原来只有 `written % max(1, n//50) == 0`：
                    #   · n<50 时 n//50=0 -> max(1,0)=1 -> 每帧都发（浪费）
                    #   · n=60 时 -> 每 1 帧发，但只在**帧数整除**处更新，
                    #     短工程可能只有末尾一次，导致 speed/eta 一直是 0
                    # 改成「按帧数节流 + 保证至少每 10% 更新一次」，
                    # 短工程也能采到中间值（剧本创作会话要看 ETA）。
                    _step = max(1, min(n // 20, 200))     # 至多 200 帧一次
                    # v3.8.3：**节流不能只按帧数**。
                    # 纯按帧数在某些情况下会造成「假死」观感：
                    #   32270 帧 -> step=200 帧，慢速时 4.8 fps 要 **42 秒**
                    #   才更新一次。而剧本创作会话每 10 分钟轮询一次，
                    #   若恰好落在两次更新之间，会连续读到同一个
                    #   frames_done，误判成「卡死了」。
                    #   （实测踩到：我 5 秒采样 6 次全是 13600，
                    #    但文件其实一直在长、CPU 也在满负荷。）
                    # 所以加时间维度：距上次更新超过 3 秒就强制刷新一次。
                    _now = time.time()
                    if (written % _step == 0 or written == n
                            or (_now - _prog_last_t) >= 3.0):
                        _prog_last_t = _now
                        self.progress.emit(int(written / n * 80))
                        export_progress_update(written)
                        # v3.8.6：**泵健康检查**（剧本创作会话实测）。
                        #
                        # 原来泵饿死后每帧静默返回 None，调用方回落静态图，
                        # 导出照常"成功"。实测有人拿到 473 秒的定格废片，
                        # 导完 20 分钟验收才发现 —— 定格比失败更糟，
                        # 因为它看起来一切正常。
                        #
                        # 这里做分级处置（阈值留给后续调）：
                        #   轻微（<1% 帧被跳过）  -> 只记警告，照常完成
                        #   中度（1%~20%）        -> 完成但在 msg 里显著告警
                        #   严重（>20%）          -> **立即安全停止**，保留已完成段
                        with contextlib.suppress(Exception):
                            import l2d_pump as _LPMH
                            _pm = _LPMH.pump()
                            _st = dict(getattr(_pm, "stats", {}) or {})
                            _skip = int(_st.get("skipped", 0))
                            _starved_n = int(_st.get("starved", 0))
                            # v3.8.9：**failed 必须计入**。
                            # 原来只看 skipped/starved，而这两个只在「request
                            # 开头直接返回 None」时才涨。渲染出来但几乎全透明
                            # 的残废帧走的是 `_bump("failed")` 那条路 ——
                            # 剧本创作实测 885/1290 帧（68.6%）缺立绘，
                            # 而哨兵里 skipped/starved 全 0，health check
                            # 一次都没报警，导出「成功」交了个废片。
                            _failed_n = int(_st.get("failed", 0))
                            _bad = max(_skip, _starved_n) + _failed_n
                            _ratio = (_bad / float(written)) if written else 0.0
                            # 把泵状态写进进度快照，调用方实时可见
                            _PROG_PUMP.update({
                                "requests": int(_st.get("requests", 0)),
                                "served": int(_st.get("served", 0)),
                                "skipped": _skip,
                                "starved": _starved_n,
                                "timeouts": int(_st.get("timeouts", 0)),
                                "failed": int(_st.get("failed", 0)),
                                "fatal": bool(getattr(_pm, "_fatal", False)),
                                "ratio": round(_ratio, 4),
                            })
                            if _ratio > 0.20 and written > 30:
                                # 严重：立刻停。走和「用户取消」同一条收尾路径，
                                # 所以已完成的分段会保存、writer 会 release、
                                # 不会留下 moov 缺失的废文件。
                                print("[导出] L2D 泵故障，%.1f%% 的帧被跳过，"
                                      "安全停止以保留已完成部分"
                                      % (_ratio * 100.0))
                                self._cancel = True
                                self._l2d_fatal_msg = (
                                    "L2D 渲染泵故障：%d/%d 帧（%.1f%%）未能取到"
                                    "动画，继续导出只会得到定格废片。已安全停止。"
                                    "已完成的分段已保存，重启后可续传。"
                                    "建议：先释放内存（关掉大程序）再重导。"
                                    % (_bad, written, _ratio * 100.0))
                _flush_encoder()
                pool.shutdown(wait=False)
                enc_pool.shutdown(wait=True)
                written_real = written
                vw.release()

                # ---- v3.8.3 分段：收尾最后一段 + 合并 ----
                # 注意条件不能是 `_seg_idx > 0`：全部段都已完成（上次导完
                # 但中断在合并前）时 _seg_idx 被判为 0，那样会跳过合并，
                # 用户拿到的是「段都在、成品没生成」的半截状态（实测踩到）。
                if _seg_manifest is not None:
                    if _seg_idx > 0:
                        with contextlib.suppress(Exception):
                            _seg_manifest.mark_done(_seg_idx, _seg_written)
                    # 编码到这里已完成；合并 + 加音轨交给 merge_parts
                    # （音频**整条混一次**，不参与分段 —— 这样配音永远不会
                    #   在句子中间被切断，且断点续传时音频不用重算）
                    export_progress_set_stage("merging")
                    try:
                        # v3.8.7：用户勾了「不含音轨」就跳过混音
                        # v3.11.2：用了声道就走立体声
                        _ach = 2 if proj_uses_pan(self.proj, self.aid) else 1
                        _audio = (mix_audio(self.proj, 44100, self.aid,
                                            channels=_ach,
                                            time_range=self.time_range,
                                            proj_dir=self.proj_dir)
                                  if self.with_audio else None)
                        _wavp = None
                        if _audio is not None and np.any(_audio):
                            _wavp = tempfile.mktemp(suffix=".wav")
                            write_wav(_wavp, _audio)
                        import export_segments as _SEG2
                        _okm, _msgm, _infom = _SEG2.merge_parts(
                            _seg_dir, self.path, fps, (W, H),
                            manifest=_seg_manifest, audio_path=_wavp,
                            on_progress=lambda d, t: export_progress_update(
                                min(d, n)))
                        if _wavp:
                            with contextlib.suppress(OSError):
                                os.remove(_wavp)
                        if not _okm:
                            self._emit_done(False, "分段合并失败：%s" % _msgm)
                            return
                        _seg_manifest.set_merged(True)
                        self._emit_done(
                            True, "%s %s（分 %d 段合并）"
                            % (self.path, _msgm,
                               len(_seg_manifest.data.get("parts") or {})))
                        return
                    except Exception as _e:
                        self._emit_done(False, "分段合并异常：%r" % (_e,))
                        return
                # v3.8.1：编码失败必须**明确报出来**，不能静默出半截片。
                # 原来这里什么都不查，用户拿到 397 秒的成片还以为导出成功了。
                if enc_err:
                    self._emit_done(
                        False,
                        "视频编码中断（已写 %d/%d 帧）：%s\n"
                        "常见原因：内存/句柄耗尽或编码器状态损坏。"
                        "建议降低分辨率/线程数后重试。"
                        % (written_real, n, enc_err[0]))
                    return
                # 帧数核对：FFmpegPipeWriter 校验退出码与落盘大小；cv2 校验帧数
                if isinstance(vw, FFmpegPipeWriter):
                    if vw.returncode not in (0, None):
                        self._emit_done(
                            False,
                            "FFmpeg 编码失败（exit=%s）：%s"
                            % (vw.returncode, vw.last_error or "未知错误"))
                        return
                    if not (os.path.isfile(self.path)
                            and os.path.getsize(self.path) > 0):
                        self._emit_done(False, "FFmpeg 编码产物为空")
                        return
                else:
                    try:
                        _cap = cv2.VideoCapture(self.path)
                        _got = int(_cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                        _cap.release()
                    except Exception:
                        _got = -1
                    if _got > 0 and abs(_got - n) > max(2, n * 0.01):
                        self._emit_done(
                            False,
                            "视频帧数不符：应写 %d 帧，实际落盘 %d 帧"
                            "（编码器丢帧，建议降低分辨率/线程数重试）"
                            % (n, _got))
                        return
                self.progress.emit(80)
                # v3.8.3：画面写完，进入合流阶段（进度查询据 stage 区分）
                export_progress_set_stage("muxing")
                # 混音合流。**必须无条件混音**：早先这里写成
                # `mix_audio(...) if self.scale >= 1.0 else None`，导致所有
                # 非「跟工程」档位（720p/540p/480p）导出**静默无声**——
                # 混音与画面缩放毫无关系，缩放只影响编码分辨率。
                # v3.8.7：不含音轨时直接跳过混音 + 合流
                # ★ 2026-12-24：区间导出时混音也按区间裁剪（否则视频 1 秒
                # + 音频 16 分钟 -> ffmpeg `-shortest` 选错流 -> 合流失败、
                # 输出无声视频）。
                audio = (mix_audio(self.proj, 44100, self.aid,
                                   time_range=self.time_range,
                                   proj_dir=getattr(self, "proj_dir", None))
                         if self.with_audio else None)
                if audio is None or not np.any(audio):
                    self._emit_done(True, self.path)
                    return
                ff = ffmpeg_path()
                if not ff:
                    self._emit_done(True, self.path + "（未找到 ffmpeg，导出为无声）")
                    return
                wavp = tempfile.mktemp(suffix=".wav")
                write_wav(wavp, audio)
                # 临时输出放到目标文件同目录：同盘 rename 才快且不跨盘
                # （系统临时目录在 C:，用户输出常在 D:/E:，os.replace 会
                #  抛 OSError(18)「无法移到不同的磁盘驱动器」）。
                _odir = os.path.dirname(os.path.abspath(self.path)) or "."
                finalp = os.path.join(
                    _odir, ".mux_%d.mp4" % int(time.time() * 1000 % 10 ** 9))
                # **必须显式 -f mov**：本机 ffmpeg 是 --disable-everything 精简
                # 构建，muxer 只编进了 wav/mov/ipod/f32le，其中 mov muxer
                # **不注册 .mp4 扩展名映射**（不是完整的 ffmpeg 那个会自动
                # 认 .mp4）。靠扩展名推断会直接报
                #   "Unable to choose an output format for '....mp4'"
                # -> returncode 非 0 -> 「音轨合流失败，输出无声视频」。
                # 这就是「导出没有声音」的真因（与分辨率档位无关）。
                r = subprocess.run(
                    [ff, "-y", "-i", self.path, "-i", wavp,
                     "-c:v", "copy", "-c:a", "aac", "-shortest"]
                    + ffmpeg_mux_args(finalp) + [finalp],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE, creationflags=0x08000000, timeout=600)
                self.progress.emit(98)
                # v3.8.6：**finalizing 阶段**（剧本创作会话实测反馈）。
                #
                # 原来从「画面写完」到「真正可用」之间只有 muxing 一个 stage，
                # 而这中间要做两件慢事：
                #   ① ffmpeg 混音，timeout 上限 600 秒
                #   ② 把 .mux_xxx.mp4 替换成目标文件（跨盘时是整文件复制）
                # 期间 frames_done == frames_total 但 stage 停在 muxing，
                # 调用方看到「帧数满了、文件不涨、CPU 还在烧」，
                # 合理判成死锁 —— 剧本创作会话就这么误判过，白排查了半天。
                #
                # 加了 finalizing 之后：帧数满 + stage=finalizing
                # 就能明确区分「正在收尾」和「卡死了」。
                export_progress_set_stage("finalizing")
                if r.returncode == 0 and os.path.isfile(finalp):
                    # **不能直接 os.replace 跨盘**：finalp 在系统临时目录
                    # （通常 C:），用户输出可能在 D:/E:，os.replace 会抛
                    # OSError(18)「系统无法将文件移到不同的磁盘驱动器」。
                    # 先尝试 rename，跨盘失败就整文件复制再删源。
                    try:
                        os.replace(finalp, self.path)
                    except OSError:
                        import shutil as _sh
                        _sh.copyfile(finalp, self.path)
                        with contextlib.suppress(OSError):
                            os.remove(finalp)
                    msg = "已导出（含音轨）"
                else:
                    # 失败原因别吞：ffmpeg 的 stderr 尾行是唯一线索
                    # （以前只写「音轨合流失败」，用户和排查的人都看不到为什么）
                    _tail = ""
                    with contextlib.suppress(Exception):
                        _tail = (r.stderr or b"").decode(
                            "utf-8", "replace").strip().splitlines()[-1][:160]
                    msg = ("音轨合流失败，输出无声视频" +
                           ("（%s）" % _tail if _tail else ""))
                for p in (wavp, finalp):
                    with contextlib.suppress(OSError): os.remove(p)
                # 告警拼接统一在 _emit_done 里做（见其 docstring）——
                # 这里不能再拼一次，否则正常路径会重复两条
                # v3.9.1：字幕分离时自动出配套 SRT（字幕不再烧进画面）。
                # 放在 _emit_done **之前**，这样 msg 里能带上 SRT 结果。
                #
                # 注意：这里**不再是唯一出口**。run() 有 3 条成功路径
                # （无音轨 / 无 ffmpeg / 正常合流），前两条会提前 return，
                # 走不到这里 —— 所以真正的 SRT 生成挂在 _emit_done 里，
                # 与告警拼接同一个理由（集中才不会漏）。这段保留只为
                # 「正常合流」路径能提前拿到 SRT 摘要。
                self._emit_done(True, "%s %s" % (self.path, msg))
            except Exception as e:
                self._emit_done(False, "导出异常: %r" % e)
            finally:
                # v3.8.3：进度快照收尾兜底。
                # 主路径在 _emit_done() 里已经收尾了；这里只处理
                # 「异常/提前 return 导致没走到」的情况（否则
                # export.progress 会永远显示 active 的僵尸态）。
                with contextlib.suppress(Exception):
                    if export_progress().get("active"):
                        export_progress_done(False, "导出中断（未正常结束）")
                # v3.8.6：**兜底释放 VideoWriter**（剧本创作会话实测反馈）。
                #
                # 原来 finally 里只有进度/cv2/SourceManager 的清理，没有 vw。
                # 而 vw.release() 只在主路径写（分段切换处 + 全部写完后），
                # 一旦中途抛异常跳到 except：
                #   · writer 带着未 flush 的缓冲区被丢下
                #   · **moov atom 永远不写** -> 文件是不可读的残片
                #   · 大小看起来正常（211 MB），但 ffmpeg 报
                #     "moov atom not found"
                #   · 调用方只看到「文件不涨了」，分不清是写完还是坏了
                #
                # 实测就是这样丢了一次 211 MB / 473 秒的导出。
                #
                # v3.8.7 修正：原来这里无条件 release + 打印「异常路径」，
                # 但 finally 与 try 同作用域，locals() 里**永远**有 vw
                # —— 于是每次正常运行也会打印那条误导性日志。
                #
                # 判定「是否异常退出」用进度快照：正常路径都走 _emit_done()
                # -> export_progress_done() 把 active 置 False；
                # 若此刻 active 还是 True，说明异常/提前 return 没走 _emit_done。
                try:
                    _abnormal = bool(export_progress().get("active"))
                    _vw_local = locals().get("vw")
                    if _abnormal and _vw_local is not None:
                        with contextlib.suppress(Exception):
                            _vw_local.release()
                            print("[导出] finally 兜底释放了 VideoWriter"
                                  "（异常退出，已尽量固化文件）")
                except Exception:
                    pass
                cv2.setNumThreads(0)     # 恢复 cv2 全局默认（预览还要用）
                with _TLS_LOCK:
                    for sm in _TLS_SMS:
                        sm.close_all()
                    _TLS_SMS.clear()

    class LayeredExportWorker(QThread):
        """异步单遍分层导出（背景 MP4 + 透明立绘 MOV + 透明字幕 MOV + 音轨 + SRT）。"""
        progress = Signal(int)
        done = Signal(bool, str)

        def __init__(self, proj, out_dir, preview_scale=1.0, fps=None,
                     quality="balanced", workers=None, l2d_animate=None,
                     codec=None, alpha_codec="png_alpha", aid=None,
                     time_range=None, with_audio=True, include_sub=True,
                     zip_output=False, proj_dir=None, parent=None):
            super().__init__(parent)
            self.proj = proj
            self.out_dir = out_dir
            self.preview_scale = preview_scale
            self.fps = fps
            self.quality = quality
            self.workers = workers
            self.l2d_animate = l2d_animate
            self.codec = codec
            self.alpha_codec = alpha_codec
            self.aid = aid
            self.time_range = time_range
            self.with_audio = bool(with_audio)
            self.include_sub = bool(include_sub)
            self.zip_output = bool(zip_output)
            self.proj_dir = proj_dir
            self._cancel = False

        def cancel(self):
            self._cancel = True
            with contextlib.suppress(Exception):
                import l2d_pump as LPM
                LPM.pump().abort()

        def run(self):
            try:
                ok, msg, _outs = export_layered(
                    self.proj, self.out_dir,
                    preview_scale=self.preview_scale,
                    fps=self.fps, quality=self.quality,
                    workers=self.workers, l2d_animate=self.l2d_animate,
                    codec=self.codec, alpha_codec=self.alpha_codec,
                    aid=self.aid, time_range=self.time_range,
                    with_audio=self.with_audio, include_sub=self.include_sub,
                    zip_output=self.zip_output, proj_dir=self.proj_dir,
                    on_progress=lambda p: self.progress.emit(int(p)),
                    cancel_check=lambda: self._cancel,
                )
                self.done.emit(bool(ok), str(msg))
            except Exception as e:
                self.done.emit(False, "分层导出异常：%r" % (e,))
except ImportError:      # 无 Qt 环境（纯单测）也能 import 本模块
    VideoExportWorker = None
    LayeredExportWorker = None
