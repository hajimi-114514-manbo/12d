# -*- coding: utf-8 -*-
"""背景转场（导出视频用）：渐变交叉 + 渐变黑场。

**为什么要单独一个模块**：背景转场是「两层背景之间」的运算，必须能
**同时取到前后两个背景 clip 的画面**。合成函数 compose_frame 本身是
无状态纯函数（多线程逐帧并行），只能看 t 这一瞬间 —— 所以「取哪两帧、
各自权重多少」必须由这里算好，再交给合成端按权重混合。

两种转场（都在**背景层**上做，不整帧压暗）：

  ① 渐变（crossfade / 交叉渐变）
     旧背景 A 淡出、新背景 B 淡入，两者同时可见按权重叠加。
     这是场景切换最常见的做法，观感连续，不会闪黑。

  ② 渐变黑场（fade through black）
     旧背景先淡到全黑，再从黑淡出新背景。用于「时间跳跃 / 换场景 /
     转场停顿」—— 黑场本身就是叙事语言。

**关键设计：只作用于背景层，不碰字幕和立绘**
旧实现（v3.6.2 的 _scene_fade）是整帧乘系数，于是**字幕会跟着一起变暗**
—— 台词在转场期间忽明忽暗，而且黑场时字幕完全消失，观众读不到字。
现在把变暗限制在背景层（`bg_main`），字幕/立绘/前景轨保持原亮度。

工程配置（proj 级，可选；缺省=不转场，与历史行为完全一致）：

    proj["bg_transition"] = {
        "kind": "crossfade" | "black" | "none",
        "duration_ms": 600,          # 转场时长，默认 600ms
        "at": "clip",                # clip=每个背景片段边界都做；
                                     # all=同上（当前实现只支持片段边界）
    }

也可以直接写 proj["transition"] 的 video_kind（老字段的兼容读法）。
"""
import contextlib

KIND_CROSSFADE = "crossfade"
KIND_BLACK = "black"
KIND_NONE = "none"

DEFAULT_MS = 600
_MS_MIN, _MS_MAX = 50, 5000


def _num(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def config(proj):
    """读工程里的背景转场配置 -> (kind, duration_sec) 或 None（不转场）。

    两种写法都认：
      · proj["bg_transition"]（新，推荐）
      · proj["transition"]["video_kind"]（老字段兼容：fade->crossfade）
    未配置 / kind=none / 时长<=0 -> None（调用方据此完全不介入，零改动）。
    """
    if not isinstance(proj, dict):
        return None
    cfg = proj.get("bg_transition")
    kind = None
    ms = None
    if isinstance(cfg, dict):
        kind = str(cfg.get("kind") or "").strip().lower()
        ms = _num(cfg.get("duration_ms"), DEFAULT_MS)
    else:
        # 老字段兼容：transition.video_kind
        tr = proj.get("transition")
        if isinstance(tr, dict):
            vk = str(tr.get("video_kind") or "").strip().lower()
            if vk in ("fade", "slide", "zoom", "blur", "engine_only"):
                kind = KIND_CROSSFADE      # 视频侧统一近似成交叉渐变
                ms = _num(tr.get("duration_ms"), DEFAULT_MS)
    if kind in ("", "none", "off", "关闭", "无"):
        return None
    # v3.7.2：五种引擎转场都算合法（原来只认 crossfade/black，导致
    # 滑入/推拉/模糊/冲击波被静默丢弃、退化成「没设置转场」）
    if kind not in (KIND_CROSSFADE, KIND_BLACK, "slide", "zoom", "blur",
                    "shockwave"):
        return None
    if ms is None or ms <= 0:
        return None
    ms = max(_MS_MIN, min(_MS_MAX, ms))
    return (kind, ms / 1000.0)


def is_bg_track(tr, clip=None):
    """这条轨是不是「背景层」（转场作用的层）。

    判定与合成端一致（两处必须同口径，否则转场作用在错误的层上）：
      · 轨名以 BG 开头（BG / BG-main / BG2 …）
      · 或该轨 clip 的 layout.cover == True（铺满语义 = 背景）
    """
    if not isinstance(tr, dict):
        return False
    if str(tr.get("name") or "").upper().startswith("BG"):
        return True
    if clip is not None:
        try:
            return bool((clip.get("layout") or {}).get("cover"))
        except Exception:
            return False
    for c in (tr.get("clips") or [])[:1]:
        with contextlib.suppress(Exception):
            if (c.get("layout") or {}).get("cover"):
                return True
    return False


def _clips_sorted(tr):
    """该轨的 clip 按起点排序（只要有效的）。"""
    out = []
    for c in (tr.get("clips") or []):
        if not isinstance(c, dict):
            continue
        s = _num(c.get("start"), None)
        d = _num(c.get("dur"), 0.0)
        if s is None or d <= 0:
            continue
        out.append((s, s + d, c))
    out.sort(key=lambda x: x[0])
    return out


def plan(proj, aid=None):
    """算出背景转场的时间窗 -> [(t0, t1, kind, prev_clip, next_clip), ...]。

    只列**背景轨上相邻两段之间**的转场窗口；首段入场不做（前面没画面，
    黑场入场由 _scene_fade 的老逻辑负责，两者不重叠）。
    """
    cfg = config(proj)
    if cfg is None:
        return []
    kind, dur = cfg
    try:
        import video_model as V
        tracks = V._tracks_of(proj, aid)
    except Exception:
        return []
    out = []
    for tr in tracks:
        if not isinstance(tr, dict) or tr.get("kind") != "video":
            continue
        if tr.get("hidden"):
            continue
        clips = _clips_sorted(tr)
        if len(clips) < 2:
            continue
        if not is_bg_track(tr, clips[0][2]):
            continue
        for i in range(1, len(clips)):
            ps, pe, pc = clips[i - 1]
            ns, ne, nc = clips[i]
            if not is_bg_track(tr, pc) or not is_bg_track(tr, nc):
                continue
            # 转场窗口以**新片段起点**为中心偏前：让 A 多留一会儿，
            # 整段窗口不越过新片段开头太多，避免「旧画面盖住新画面太久」
            half = dur / 2.0
            t0 = ns - half
            t1 = ns + half
            # 窗口不能早于旧片段开始、不能晚于新片段结束
            t0 = max(t0, ps)
            t1 = min(t1, ne)
            if t1 - t0 < 1e-3:
                continue
            out.append((t0, t1, pc, nc))
    out.sort(key=lambda x: x[0])
    return out


def weights(proj, t, aid=None):
    """t 时刻背景转场的混合权重 -> (kind, w_prev, w_next) 或 None。

    w_prev / w_next 是「旧背景 / 新背景」的可见权重（两者和=1）：
      · crossfade：线性交叉（w_prev 从 1 -> 0，w_next 从 0 -> 1）
      · black：前半段 w_prev 从 1->0 且 w_next=0（黑场），
               后半段 w_prev=0 且 w_next 从 0->1
    不在任何窗口内 -> None（调用方保持原逻辑，零改动）。
    """
    windows = plan(proj, aid)
    if not windows:
        return None
    cfg = config(proj)
    if cfg is None:
        return None
    kind = cfg[0]
    for (t0, t1, pc, nc) in windows:
        if t0 - 1e-9 <= t <= t1 + 1e-9:
            span = max(1e-6, t1 - t0)
            x = min(1.0, max(0.0, (t - t0) / span))     # 0..1 进度
            if kind == KIND_BLACK:
                # 前半段淡到黑，后半段从黑淡出；黑场点在 x=0.5
                if x < 0.5:
                    return (kind, 1.0 - x * 2.0, 0.0)
                return (kind, 0.0, (x - 0.5) * 2.0)
            return (kind, 1.0 - x, x)
    return None


def active_at(proj, t, aid=None):
    """t 时刻是否处于背景转场窗口内（UI/诊断用）。"""
    return weights(proj, t, aid) is not None


# ======================================================================
# v3.7.2：五类引擎转场在视频侧的**真实还原**（不再统一退化成交叉渐变）
# ======================================================================
# 用户要求「这些转场效果也做一下」。原来 video_kind 一律近似成 crossfade，
# 等于只有淡入淡出 —— 现在按引擎语义分别实现：
#
#   slide  左侧/右侧/底部滑入：新画面从某方向推入，旧画面被推出/留在原地
#   zoom   推拉：放大进场（新画面 scale 由小到大 + 淡入）
#   blur   模糊过渡：进出都带高斯模糊
#   shockwave 冲击波：扩散波纹（引擎里是 shader，视频侧用径向扩散+淡入近似）
#
# 统一的求解入口是 motion()：返回一份「怎么画这一帧」的指令 dict，
# 合成端据此组装两层。没在窗口内返回 None（调用方零介入）。
_DIR_VEC = {
    "left": (-1.0, 0.0),     # 新画面从**左**推入 -> 起点在左边
    "right": (1.0, 0.0),
    "bottom": (0.0, 1.0),    # 从下方升起
    "top": (0.0, -1.0),
}


def _ease(x):
    """smoothstep：两端速度为 0，转场起步/收尾不会「顶」一下。"""
    x = 0.0 if x < 0.0 else (1.0 if x > 1.0 else float(x))
    return x * x * (3.0 - 2.0 * x)


def _cfg_motion(proj):
    """读配置 -> {kind, ms, slide_dir, name} 或 None。

    在 config() 基础上多带出 slide_dir / 预设名 —— 滑入方向、推拉强度
    都从引擎预设派生（见 transitions.catalog）。
    """
    if not isinstance(proj, dict):
        return None
    cfg = proj.get("bg_transition")
    if isinstance(cfg, dict):
        kind = str(cfg.get("kind") or "").strip().lower()
        ms = _num(cfg.get("duration_ms"), DEFAULT_MS)
        sdir = str(cfg.get("slide_dir") or "").strip().lower()
        name = str(cfg.get("name") or "")
        vkind = str(cfg.get("video_kind") or "").strip().lower()
    else:
        tr = proj.get("transition")
        if not isinstance(tr, dict):
            return None
        vkind = str(tr.get("video_kind") or "fade").strip().lower()
        kind = KIND_CROSSFADE
        ms = _num(tr.get("duration_ms"), DEFAULT_MS)
        sdir = str(tr.get("slide_dir") or "").strip().lower()
        name = str(tr.get("name") or "")
    # v3.7.2：kind 已经是具体的视频侧类型（slide/zoom/blur/shockwave/
    # crossfade/black），**优先用它**；只有在 kind 是笼统值时才回退看
    # video_kind。原来无条件用 video_kind 覆盖，导致 engine_only -> 查不到
    # 合法类型 -> 整个转场被丢弃（实测冲击波 motion() 返回 None）。
    if kind in ("slide", "zoom", "blur", "shockwave", KIND_CROSSFADE,
                KIND_BLACK):
        eff = kind
    elif vkind == "engine_only":
        eff = "shockwave"
    elif vkind in ("slide", "zoom", "blur"):
        eff = vkind
    else:
        eff = KIND_CROSSFADE
    if eff in ("", "none", "off"):
        return None
    if eff not in (KIND_CROSSFADE, KIND_BLACK, "slide", "zoom", "blur",
                   "shockwave"):
        return None
    if ms is None or ms <= 0:
        return None
    return {"kind": eff, "ms": max(_MS_MIN, min(_MS_MAX, ms)) / 1000.0,
            "slide_dir": sdir or "left", "name": name,
            "video_kind": vkind}


def motion(proj, t, aid=None):
    """t 时刻背景转场的**画面指令**（比 weights 更富，供合成端组装）。

    返回 dict 或 None（不在窗口内 -> 调用方完全不介入）：
      window    (t0, t1)                      窗口
      x         0..1 进度（已缓动）
      kind      crossfade/black/slide/zoom/blur/shockwave
      a_alpha   旧层不透明度（0..1）
      b_alpha   新层不透明度
      a_dx,a_dy,a_scale  旧层位移/缩放（像素/倍率，1.0=原样）
      b_dx,b_dy,b_scale  新层同上
      a_blur,b_blur      高斯模糊半径（像素，0=不模糊）
      a_present,b_present 该层是否参与合成
    """
    cm = _cfg_motion(proj)
    if cm is None:
        return None
    kind, dur = cm["kind"], cm["ms"]
    wins = plan(proj, aid)
    if not wins:
        return None
    try:
        H = int(proj.get("height") or 1080)
        W = int(proj.get("width") or 1920)
    except Exception:
        H, W = 1080, 1920
    for (t0, t1, pc, nc) in wins:
        if not (t0 - 1e-9 <= t <= t1 + 1e-9):
            continue
        span = max(1e-6, t1 - t0)
        raw = min(1.0, max(0.0, (t - t0) / span))
        x = _ease(raw)
        m = {"window": (t0, t1), "raw": raw, "x": x, "kind": kind,
             "a_alpha": 1.0, "b_alpha": 1.0,
             "a_dx": 0.0, "a_dy": 0.0, "a_scale": 1.0,
             "b_dx": 0.0, "b_dy": 0.0, "b_scale": 1.0,
             "a_blur": 0.0, "b_blur": 0.0,
             "a_present": True, "b_present": True}
        if kind == KIND_BLACK:
            if raw < 0.5:
                m.update(a_alpha=1.0 - raw * 2.0, b_alpha=0.0,
                         b_present=False)
            else:
                m.update(a_alpha=0.0, a_present=False,
                         b_alpha=(raw - 0.5) * 2.0)
        elif kind == "slide":
            # 新画面从指定方向推入；旧画面**留在原位**（引擎的 slide 是
            # 「新场景推入覆盖」，旧场景不跟着滑走）。a_alpha 必须保持 1，
            # 否则会与「被覆盖」的那份衰减叠乘、整屏变暗。
            vx, vy = _DIR_VEC.get(cm["slide_dir"], (-1.0, 0.0))
            m["b_dx"] = -vx * W * (1.0 - x)
            m["b_dy"] = -vy * H * (1.0 - x)
            m["a_alpha"] = 1.0
        elif kind == "zoom":
            # 推拉：新画面从 0.72 倍放大到 1.0；旧画面微放大。
            # a_alpha 保持 1 —— 旧画面是被新画面「盖住」的，不是自己变淡。
            m["b_scale"] = 0.72 + 0.28 * x
            m["b_alpha"] = x
            m["a_scale"] = 1.0 + 0.10 * x
            m["a_alpha"] = 1.0
        elif kind == "blur":
            # 模糊过渡：两端都糊，中点互换。旧层糊到最大后被新层盖住。
            r = max(1.0, min(W, H) / 90.0)
            m["a_blur"] = r * x
            m["a_alpha"] = 1.0
            m["b_blur"] = r * (1.0 - x)
            m["b_alpha"] = x
        elif kind == "shockwave":
            # 冲击波：旧画面放大压暗，新画面从中心扩散放大盖上来。
            m["a_scale"] = 1.0 + 0.30 * x
            m["a_alpha"] = 1.0 - min(1.0, x) * 0.85   # 只轻微压暗，不做全淡
            m["b_scale"] = 0.55 + 0.45 * x
            m["b_alpha"] = x
        else:                                   # crossfade
            # **关键**：A 的 a_alpha 保持 1.0，只让 B 的 b_alpha 从 0->1
            # 去覆盖。原来给 A 也赋 1-x，合成时又与「被 B 覆盖的比例」
            # 相乘，等于 (1-x)² —— 转场中段整屏偏暗（实测中间亮度 89.8
            # 低于两端 104.7/132.99），观感就是**闪一下**。
            m["a_alpha"] = 1.0
            m["b_alpha"] = x
        return m
    return None
