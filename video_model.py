# -*- coding: utf-8 -*-
"""视频工程数据模型（v3.0.0 第一阶段）。

纯 Python、无 Qt/cv2 依赖，可直接单测；所有编辑操作**原地修改**
（与工作台约定一致：先改数据、后 push history）。

结构（全部 JSON 可序列化）：
    proj = {
      "type": "video_edit", "version": 1,
      "width": 1920, "height": 1080, "fps": 30,
      "tracks": [
        {"id": "v1", "kind": "video"|"audio", "name": "视频轨 1",
         "hidden": False, "locked": False,
         "clips": [clip, ...]},
      ]
    }
    clip = {
      "id": "c1",
      "source": {"kind": "image"|"video"|"puppet"|"audio",
                 "path": "...", "w": int, "h": int,
                 "fps": float, "src_dur": float},
      "start": 0.0,     # 时间轴起点（秒）
      "src_in": 0.0,    # 素材内部偏移（秒）；image 恒 0
      "dur":  3.2,      # 时间轴时长（秒）
      "speed": 1.0,     # 第一阶段恒 1.0（字段预留）
      # v3.4.0 A1：舞台布局（WebGAL/DSH 适配）。所有消费方一律经 layout_at()
      #   取"合并默认后"的完整 dict，禁止直接读 clip["layout"] 原始值——
      #   C 方案的关键帧动画将来只改 layout_at 内部，不动数据结构。
      "layout": {"x":0.5, "y":0.5, "scale":1.0, "rot":0.0},
      #   x/y：素材中心点在舞台上的归一化坐标（0..1，允许越界±，做画面外进出）
      #   scale：对 fit 基准（等比缩放铺满画布）的倍率，0.1..10
      #   rot：绕素材中心旋转角度（度，逆时针），rot==0 走纯缩放平移快路径
      #   未识别的键（opacity/anchor/crop/blend/keyframes…）sanitize 时**原样透传**
      #   保留，供后续方案使用，不校验不改动。
      #   C2：motion / expression（可选，仅 puppet/立绘片段有意义）
      #   "motion": "idle",        # 预置动作 id，来自 motion_table（C1）
      #   "motion": "taki/idle01", # 或 Cubism 键名形态（G5：素材库 meta.motions）
      #   "expression": "smile",   # 预置表情 id，来自 motion_table（C1）
      #   sanitize 时：str 且在 motion_table 的 id 集合内，**或**形如 Cubism
      #   键名（含 "/"、长度≤64、无空白/分号/引号/冒号，见 _motion_value_ok）
      #   才保留；空/缺失/脏值一律**丢键不丢 clip**（表不可用时宽松透传
      #   非空字符串）。
    }

    dialogue = [{"t": float, "dur": float, "who": str, "text": str,
                 # H2a：台词级动作/表情（可选；motion_table id 或 Cubism 键名，
                 # 脏值丢字段不丢台词。导出在该台词行前 emit changeFigure 切换行）
                 "motion": str, "expression": str}, ...]

    comments = [{"t": float, "text": str}, ...]
                 # I3（task-67）：脚本注释行载体（导入端 `//xxx` 与 `;xxx;`
                 # 都收进来；导出端经 _comment() 转引擎合法 `;xxx;`）。缺省 []
       # A4：台词表。WebGAL 导出与舞台字幕共用；t 为出现时刻（秒），dur 时长。

规则（第一阶段拍板）：
  - 同一轨内 clip **不允许重叠**：移动/trim 撞邻接直接拒绝（返回错误），
    不做 ripple——可预测比花哨重要。
  - image 是无限长素材：src_in 恒 0，trim 两端只动 start/dur。
  - video/puppet/audio 受 src_dur 上限约束：src_in + dur <= src_dur + EPS。
  - 时间吸附精度 0.01s；重叠判定容差 EPS=0.005s。
"""
import copy
import io
import os
import re
import contextlib

# C2：预置动作/表情表（C1 纯数据模块）。表缺失时整体宽松，不硬依赖。
try:
    import motion_table as _MT
except Exception:                              # pragma: no cover
    _MT = None

EPS = 0.005            # 重叠/边界判定容差（秒）
MIN_DUR = 0.05         # clip 最短时长（秒）
SNAP_STEP = 0.01       # 吸附/对齐精度（秒）

# ══════════════════════════════════════════════════════════════════
# 2026-12-25（踩坑记录 1.7）：相对素材路径的解析上下文
# ══════════════════════════════════════════════════════════════════
# 事故：dialogue[].voice.path 写成相对路径（vocal/a1_010_素世.wav）时，
# video_export.mix_audio() 直接 os.path.isfile(vpath) 判 False 并**静默跳过**
# → 成片只剩 BGM、一句人声都没有，也不报错（第 9 话 99 句全被跳过）。
#
# 现在：按路径读素材的出口（配音混音 / 口型包络 / 仅音轨导出 / 子进程）
# 统一走 resolve_asset_path()：
#   ① 原样存在（绝对路径 / 相对 cwd）→ 原样返回
#   ② 相对路径 → 拼 proj_dir 或「当前工程目录上下文」
#   ③ 都不存在 → 原样返回（调用方照旧走「找不到」分支 —— 但要记录，不再静默）
# 上下文由工作台 load_dir / project.load / 导出参数 / 并行子进程写入。
_PROJ_DIR_CTX = None


def set_proj_context(proj_dir):
    """设置「当前工程目录」（相对素材路径解析用）。传空 = 清除。"""
    global _PROJ_DIR_CTX
    _PROJ_DIR_CTX = str(proj_dir or "").strip() or None
    return _PROJ_DIR_CTX


def get_proj_context():
    """取当前工程目录上下文（没设置过返回 None）。"""
    return _PROJ_DIR_CTX


def resolve_asset_path(path, proj_dir=None):
    """相对素材路径解析：原样能读到就用原样，否则拼工程目录。

    返回「应该拿来读」的路径（可能仍不存在 —— 由调用方处理/记录）。绝不抛。
    """
    p = str(path or "")
    if not p:
        return ""
    with contextlib.suppress(OSError, ValueError):
        if os.path.isfile(p):
            return p
    if not os.path.isabs(p):
        base = str(proj_dir or _PROJ_DIR_CTX or "")
        if base:
            with contextlib.suppress(OSError, ValueError):
                cand = os.path.normpath(os.path.join(base, p))
                if os.path.isfile(cand):
                    return cand
    return p

PROJECT_TYPE = "video_edit"
# F2-L1（task-39 / v3.5）：工程版本 2 = 多幕（acts）。
# 读入时 version<=1 自动迁移为单幕 v2 形态；内存里永远是 v2。
PROJECT_VERSION = 2
# 分支规模上限（防导出文件爆炸，设计 §2.2）
MAX_CHOICES_PER_ACT = 8
MAX_OPTIONS_PER_CHOICE = 6

# v3.4.0 A1 舞台布局默认值（契约见模块 docstring）。scale 合法区间钳位用。
LAYOUT_DEFAULT = {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0}
_SCALE_MIN, _SCALE_MAX = 0.1, 10.0

# v3.8.3（用户：「建议立绘添加默认 0.85 大小」）：
# **立绘**新 clip 的默认缩放。为什么不改 LAYOUT_DEFAULT：
# 那个是图片/视频/背景共用的，改成 0.85 会让所有素材都缩小 15%，
# 属于误伤。立绘单独给 0.85 是合理的 —— 实测现有片子里立绘全是
# scale=0.85（3话/4话的全部 FIG clip 都是），说明这是实际使用值。
#
# v3.8.4（2026-12-06）：曾试过 1.30 + y=0.609 做半身特写，用户要求先
# 回调到 0.85 —— **恢复原值**，y 也恢复默认（不设 FIG_LAYOUT_Y）。
# 半身特写的事以后再说，改动已记录在 CHANGELOG 的讨论里。
FIG_LAYOUT_SCALE = 0.85


def default_layout(figure=False):
    """新 clip 用的默认 layout（每次新 dict，防共享可变）。

    v3.8.3：新增 `figure` 参数 —— 立绘用 0.85，其余（图片/视频/背景）保持 1.0。
    立绘的 y 仍用 LAYOUT_DEFAULT 的 0.5，不单独设（0.74 那套是旧工程的历史值）。
    """
    d = dict(LAYOUT_DEFAULT)
    if figure:
        d["scale"] = FIG_LAYOUT_SCALE
    return d


def _sanitize_layout(raw):
    """逐字段校验补默认；未识别键**原样保留透传**（C 方案余量）。
    - x/y：有限浮点保留（可越界±），脏值回默认 0.5
    - scale：有限且 >0，钳到 [0.1,10]；脏值回 1.0
    - rot：有限浮点（度），脏值回 0.0
    非 dict / None -> 纯默认。绝不抛。"""
    out = dict(LAYOUT_DEFAULT)
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k == "x" or k == "y":
                n = _num(v, LAYOUT_DEFAULT[k])
                out[k] = n
            elif k == "scale":
                n = _num(v, 1.0)
                out[k] = min(_SCALE_MAX, max(_SCALE_MIN, n))
            elif k == "rot": out[k] = _num(v, 0.0)
            else:                       # opacity/anchor/crop/blend/keyframes/...
                out[k] = v              # 不校验不改写，原样带走
    # ★ v3.11.16：keyframes 里每帧的 `ease`（速度曲线）要做**规范化校验**，
    # 不能只靠上面的"原样带走" —— 非法缓动名会让 layout_at 退化成线性
    # （静默无效），而用户以为设上了。这里统一 normalize：
    #   认识的别名 -> 标准名；不认识 -> 删掉该字段（= 线性，且不留垃圾）
    _kf = out.get("keyframes")
    if isinstance(_kf, list):
        try:
            import easing as _EZ
        except Exception:
            _EZ = None
        if _EZ is not None:
            for _k in _kf:
                if not isinstance(_k, dict):
                    continue
                if "ease" not in _k:
                    continue
                _raw = _k.get("ease")
                if _EZ.is_valid(_raw) and _raw:
                    _k["ease"] = _EZ.norm(_raw)
                else:
                    # 非法/空 -> 删字段（回到线性），不写假数据
                    _k.pop("ease", None)
    return out


# v3.11.0（C 方案落地 · 立绘平移/缩放/旋转的关键帧动画）：
# layout["keyframes"] 的结构与 camera_path 一致：
#
#     "keyframes": [
#         {"duration": 0,    "x": 0.32, "y": 0.70, "scale": 0.85},
#         {"duration": 2000, "x": 0.50, "y": 0.70, "scale": 0.85},
#         {"duration": 1500, "x": 0.50, "y": 0.60, "scale": 1.10}
#     ]
#
# 语义（照 camera_path.keyframe_times / sample_at）：
#   · kf[0] 是起点，它的 duration **不参与**（引擎忽略，与预览端一致）
#   · kf[i].duration = 从 kf[i-1] 过渡到 kf[i] 的毫秒数
#   · 段内线性插值；超出总时长保持末帧（不回弹）
#   · 只覆盖 keyframes 里出现过的通道，其余通道沿用静态值
#
# 为什么插值放在布局层而不是渲染层：
#   布局是所有消费方（导出/预览/DSH 命令）的唯一入口，
#   在这里做，三处自动一致，且老工程（无 keyframes）逐像素不变。
_LAYOUT_ANIM_CHANNELS = ("x", "y", "scale", "rot")


def _layout_anim_enabled():
    """开关：`MUPPET_LAYOUT_ANIM=0` 可全局关掉（排查用，默认开）。"""
    import os as _os
    v = str(_os.environ.get("MUPPET_LAYOUT_ANIM", "") or "").strip().lower()
    return v not in ("0", "off", "false", "no")


def _layout_kf_times(kfs):
    """按引擎语义算每个关键帧的相对毫秒时刻。"""
    times = [0.0]
    for i in range(1, len(kfs)):
        d = kfs[i].get("duration")
        try:
            d = float(d) if d is not None else 0.0
        except (TypeError, ValueError):
            d = 0.0
        times.append(times[-1] + max(0.0, d))
    return times


def _layout_sample(clip, t):
    """采样 layout 关键帧；没有 keyframes 或 t 非法时返回 None。

    返回 dict（只含被 keyframes 覆盖的通道），或 None。
    **绝不抛异常**：任何异常都退化成「静态布局」。
    """
    try:
        if not isinstance(clip, dict):
            return None
        lay = clip.get("layout")
        if not isinstance(lay, dict):
            return None
        kfs = lay.get("keyframes")
        if not isinstance(kfs, list) or len(kfs) < 2:
            return None
        if t is None:
            return None
        try:
            t = float(t)
        except (TypeError, ValueError):
            return None
        # 只要 keyframes 里出现过数值通道，就认为有动画
        chans = set()
        for kf in kfs:
            if not isinstance(kf, dict):
                continue
            for ch in _LAYOUT_ANIM_CHANNELS:
                v = kf.get(ch)
                if isinstance(v, (int, float)):
                    chans.add(ch)
        if not chans:
            return None
        kfs = [kf for kf in kfs if isinstance(kf, dict)]
        if len(kfs) < 2:
            return None

        times = _layout_kf_times(kfs)
        total = times[-1]
        # ★ t 是 clip 内相对**秒**，而 keyframes 的 duration 是**毫秒**
        #   （与 camera_path 的 keyframe_times 口径一致）。
        #   漏了 *1000 会让动画慢 1000 倍 —— 实测 t=10s 时 x 才走到 0.3209。
        ms = max(0.0, min(t * 1000.0, total)) if total > 0 else 0.0

        idx = 0
        for i in range(len(times) - 1):
            if ms >= times[i] - 1e-6:
                idx = i
        seg_start = times[idx]
        seg_end = times[idx + 1] if idx + 1 < len(times) else total
        seg_dur = seg_end - seg_start
        p = 1.0 if seg_dur <= 1e-9 else max(
            0.0, min(1.0, (ms - seg_start) / seg_dur))

        # 取某通道在某帧的值；没有则向前回溯，再没有就沿用静态 layout
        def _val_at(i, ch):
            for j in range(min(i, len(kfs) - 1), -1, -1):
                v = kfs[j].get(ch)
                if isinstance(v, (int, float)):
                    return float(v)
            v = lay.get(ch)
            return float(v) if isinstance(v, (int, float)) else None

        nxt = min(idx + 1, len(kfs) - 1)
        # ★ v3.11.16：缓动（速度曲线）。
        #
        # `ease` 挂在**起点帧**（kfs[idx]）上，描述"从这一帧到下一帧"的曲线。
        # 缺省 = linear = 现有行为逐像素不变（老工程没有这个字段）。
        #
        # ⚠ 过冲类（backOut/elasticOut/...）故意返回值 >1，
        #   所以**不能**把这里的结果夹到 [0,1] —— 夹了就没了"惯性"。
        _ease = kfs[idx].get("ease") if idx < len(kfs) else None
        if _ease:
            try:
                import easing as _EZ
                # ★ v3.11.17：用 evaluate 而不是 apply —— 前者支持
                # `bezier(x1,y1,x2,y2)` 这种自定义曲线（CSS cubic-bezier）。
                # 14 条固定曲线不够用：真实剪辑常要「先快后慢但结尾
                # 不完全停」这种中间态，那是参数化曲线才能表达的。
                _pe = _EZ.evaluate(_ease, p)
            except Exception:
                _pe = p
        else:
            _pe = p

        out = {}
        for ch in chans:
            a = _val_at(idx, ch)
            b = _val_at(nxt, ch)
            if a is None and b is None:
                continue
            if a is None:
                a = b
            if b is None:
                b = a
            out[ch] = a * (1.0 - _pe) + b * _pe
        # ★ 2026-12-17 修：**scale 关键帧动画从来没生效过**。
        #
        # 上面那个 `chans` 是这么收集的：
        #     v = kf.get(ch)
        #     if isinstance(v, (int, float)):  chans.add(ch)
        #
        # 而 layout 关键帧里的 `scale` 是 **dict**（{"x":1.2,"y":1.2}），
        # 于是 `isinstance(dict, (int,float))` 为假 -> scale 永远进不了
        # chans -> 永远不插值 -> `layout_at` 最后用静态 layout 的 scale。
        #
        # 实测（kfs 里写 scale 1.0 / 1.2 / 1.5）：
        #     t=0.0 -> scale=1.0
        #     t=0.5 -> scale=1.0     <- 应该是 1.2
        #     t=1.0 -> scale=1.0     <- 应该是 1.5
        #
        # 这跟 `layout_at_abs` docstring 里记的那次是同一类问题
        # （"大小/位置/旋转的关键帧动画在成片里完全不生效"）——
        # 当时修了调用点没传 t，但 scale 因为类型判断被静默跳过，
        # 至今没生效。**缩放动画是运镜之外最常用的动效**，这条必须修。
        #
        # 处理方式：scale 单独走一遍。
        #
        # ⚠ 两个必须注意的点：
        #
        # **① 不能复用 `_val_at`** —— 它只返回 `isinstance(v,(int,float))`
        # 的值，dict 会被过滤成 None（这正是原 bug 的根源）。
        # 所以这里自己向前回溯，专门取 scale。
        #
        # **② 返回的 scale 必须是 float，不是 dict**。
        # 渲染侧（video_export.paste_layer）是这么用的：
        #     x, y, sc, rot = lay["x"], lay["y"], lay["scale"], lay["rot"]
        #     s = s0 * sc                      # <- sc 必须是数
        # 我第一版返回 {"x":..,"y":..} 让 9 个测试崩在
        # `TypeError: unsupported operand type(s) for *: 'float' and 'dict'`。
        #
        # 关键帧里 scale 可以写成 dict（{"x":1.2,"y":1.2}）或单值（1.2），
        # 但**采样结果**必须摊平成单值。取 x（等比缩放时 x==y）。
        def _scale_at(i):
            for j in range(min(i, len(kfs) - 1), -1, -1):
                v = kfs[j].get("scale")
                if isinstance(v, dict):
                    try:
                        return float(v.get("x", 1.0))
                    except (TypeError, ValueError):
                        return 1.0
                if isinstance(v, (int, float)):
                    return float(v)
            return None

        _sa = _scale_at(idx)
        _sb = _scale_at(nxt)
        if _sa is not None or _sb is not None:
            if _sa is None:
                _sa = _sb
            if _sb is None:
                _sb = _sa
            out["scale"] = _sa * (1.0 - _pe) + _sb * _pe
        return out or None
    except Exception:
        return None


def layout_at(clip, t=None):
    """clip 在 t 时刻的完整布局 dict（合并默认后）。**消费方唯一入口**。

    v3.11.0：**C 方案落地** —— t 不再被忽略。

    签名与返回结构完全不变，调用方零改动：
      · clip 没有 layout.keyframes  -> 走原路径（纯静态），老工程逐像素不变
      · clip 有 keyframes 且传了 t  -> 采样插值，覆盖 keyframes 涉及的通道
      · t=None                      -> 纯静态（预览/查询场景的默认行为）

    t 的口径：**clip 内相对秒**（从 clip.start 起算）。
    调用方若持有绝对时刻，请用 `layout_at_abs(clip, t_abs)`，
    或自己传 `t_abs - clip["start"]`。
    """
    if not isinstance(clip, dict): return dict(LAYOUT_DEFAULT)
    base = _sanitize_layout(clip.get("layout"))
    if not _layout_anim_enabled():
        return base
    anim = _layout_sample(clip, t)
    if anim:
        # 只覆盖 keyframes 涉及的通道；auto_x 之类的标记键保持原样
        for ch, v in anim.items():
            base[ch] = v
    return base


def layout_at_abs(clip, t_abs):
    """clip 在**绝对时刻** t_abs（时间轴秒）的布局。导出/预览的推荐入口。

    ## 为什么需要这个 wrapper（v3.11.1）

    v3.11.0 把 layout 关键帧的插值做进了 `layout_at(clip, t)`，但**所有
    导出/预览的调用点都写成 `layout_at(clip)` —— 不传 t**。于是：

        · 机制正确（实测 layout_at(clip, 2.5) 能采样出 scale=1.25）
        · 但导出走 `layout_at(clip)`，永远拿到静态 layout
        · 结果：**大小/位置/旋转的关键帧动画在成片里完全不生效**

    这类 bug 极隐蔽：工程里能看到关键帧、预览属性面板也能改，导出不报错、
    帧数正确、画面里也有东西，只是那个动画没动。

    为了不再让每个调用点各自写 `t - clip["start"]`（漏一次就静默失效），
    这里提供唯一入口：**传绝对时刻，内部减 start**。
    取不到 start 时按 0 处理（不抛异常，退化为静态）。

    t_abs 可以是 float，也可以是 None（返回静态，与 layout_at(clip) 一致）。
    """
    if not isinstance(clip, dict):
        return dict(LAYOUT_DEFAULT)
    if t_abs is None:
        return layout_at(clip)
    try:
        st = float(clip.get("start") or 0.0)
        tt = float(t_abs) - st
    except (TypeError, ValueError):
        return layout_at(clip)
    # clip 内时刻夹到 [0, dur]：t 落在 clip 外时取端点值，不返回 None
    try:
        dur = float(clip.get("dur") or 0.0)
        if dur > 0:
            tt = max(0.0, min(tt, dur))
        else:
            tt = max(0.0, tt)
    except (TypeError, ValueError):
        tt = max(0.0, tt)
    return layout_at(clip, tt)


# ══════════════════════════════════════════════════════════════════
#  「跟随」：继承同轨前一个 clip 末帧的属性（v3.11.2）
# ══════════════════════════════════════════════════════════════════
#
# ## 用户需求（原话）
#
#   「给人物 clip 添加一个'跟随'的开关，放在片段属性中，默认开启，
#     开启时该 clip 自动应用前面一个 clip 最后一帧时的位置和大小和
#     alpha 和滤镜属性。若该 clip 前面没有 clip，则默认属性」
#
# ## 为什么需要
#
# 人物换表情/换动作时会被切成多个 clip。用户手工把这些 clip 的
# layout 调成一致很麻烦，而且**前一个 clip 若有关键帧动画**，它的末帧
# 位置往往不是静态 layout —— 复制静态值仍然是错的。所以必须取
# 「前一个 clip 在**它自己的结束时刻**的采样值」。
#
# ## 语义
#
#   跟随 = 用 prev 在 `prev.start + prev.dur` 时刻的：
#     · layout（x / y / scale / rot）—— 含关键帧采样
#     · alpha（含 alpha_keyframes / fade 采样）
#     · filter（静态参数，滤镜没有关键帧）
#
#   若同轨前面没有 clip -> 全部用默认值（LAYOUT_DEFAULT / alpha 1.0 / 无滤镜）。
#
# ## 字段
#
#   clip["follow_prev"] = True / False
#   **缺键 = True**（用户要求「默认开启」）
#   显式 False 才关。
#
#   为什么不写成缺键 = False：那样老工程读回来全是关，而用户期望
#   新建人物 clip 默认跟随。用缺键 = True 也保证了「已手工调过的 clip」
#   不会被莫名改掉 —— 因为跟随是**渲染时**计算的，不写进 clip 本身。

FOLLOW_KEY = "follow_prev"


def follow_enabled(clip):
    """该 clip 是否开启「跟随前一个 clip」。

    缺键 = True（默认开启）。显式 False 才关。
    """
    if not isinstance(clip, dict):
        return False
    v = clip.get(FOLLOW_KEY)
    if v is None:
        return True
    return bool(v)


def _track_clips_sorted(track):
    """同轨 clip 按 start 升序（同 start 按 id 稳定）。"""
    if not isinstance(track, dict):
        return []
    cs = [c for c in (track.get("clips") or []) if isinstance(c, dict)]
    cs.sort(key=lambda c: (float(c.get("start") or 0.0),
                           str(c.get("id") or "")))
    return cs


def prev_clip_of(track, clip):
    """同轨中**紧邻在 clip 之前**的那个 clip（按 start 排序）；没有返回 None。

    「紧邻」的定义：start 小于本 clip 的最大那个。若多个同 start，
    取排序后位于本 clip 前一位的那个（稳定）。
    """
    if not isinstance(clip, dict):
        return None
    cs = _track_clips_sorted(track)
    try:
        me = float(clip.get("start") or 0.0)
    except (TypeError, ValueError):
        return None
    # ① 先按**对象身份**找（同一份内存里的工程走这条，最快也最准）
    #
    # 修过一个 bug：第一版写成
    #     prev = None
    #     for c in cs:
    #         if c is clip: return prev
    # 循环里**从未给 prev 赋值**，所以永远返回 None —— 跟随功能等于没开。
    for i, c in enumerate(cs):
        if c is clip:
            return cs[i - 1] if i > 0 else None
    # ② 不是同一对象（例如从磁盘读回来的副本）-> 按 id 找
    cid = str(clip.get("id") or "")
    if cid:
        idx = None
        for i, c in enumerate(cs):
            if str(c.get("id") or "") == cid:
                idx = i
                break
        if idx is not None:
            return cs[idx - 1] if idx > 0 else None
    # ③ 兜底：按 start 找最近的前一个
    prev = None
    for c in cs:
        try:
            st = float(c.get("start") or 0.0)
        except (TypeError, ValueError):
            continue
        if st < me - 1e-9:
            if prev is None or st > float(prev.get("start") or 0.0):
                prev = c
    return prev


# ══════════════════════════════════════════════════════════════════
#  布局关键帧的通道感知（v3.11.4）
# ══════════════════════════════════════════════════════════════════
#
# ## 为什么需要
#
# 「跟随」原来是**整体替换** layout：
#     _lay0 = dict(_inh["layout"])      # 本 clip 自己的采样被丢掉
# 而 `_inh["layout"]` 来自链首、已 pop 掉 keyframes，于是本 clip 自己
# 写的位置动画被彻底吞掉。
#
# 实测（合成工程，c2 有 x: 0.30→0.90 的 4 秒位移）：
#     跟随开启 -> c2 位移 0.0 px（卡在前驱的 0.10 一动不动）
#     跟随关闭 -> c2 位移 333 px
#
# ## 修法：按通道合并
#
# 「跟随」的语义是「没自己指定时沿用前一段」，所以判定粒度应该是
# **通道**而不是整个 layout：
#   · x 有关键帧 -> x 用自己算的
#   · y 没关键帧 -> y 用继承的
# 这样「跟随 + 只动 x」能正常工作，而不是二选一。

_LAYOUT_CHANNELS = ("x", "y", "scale", "rot")


def _clip_has_kf_channel(clip, ch):
    """clip 的 layout.keyframes 是否影响通道 ch。

    关键帧的形状是 `[{"duration": ms, "x": .., "y": ..}, ...]`：
    **只有出现过的键才算该通道有动画**；没出现的通道沿用静态值。
    """
    if not isinstance(clip, dict):
        return False
    lay = clip.get("layout") or {}
    kfs = lay.get("keyframes")
    if not isinstance(kfs, list) or len(kfs) < 2:
        return False
    for kf in kfs:
        if isinstance(kf, dict) and ch in kf:
            return True
    return False


def _clip_first_kf_ms(clip):
    """clip 的 layout 关键帧里，第一段对应的绝对时刻（毫秒）。"""
    lay = (clip or {}).get("layout") if isinstance(clip, dict) else None
    kfs = lay.get("keyframes") if isinstance(lay, dict) else None
    if not isinstance(kfs, list) or not kfs:
        return None
    with contextlib.suppress(Exception):
        return float(kfs[0].get("duration") or 0.0)
    return None


def layout_with_follow(track, clip, t_abs):
    """**统一入口**：算某 clip 在某时刻的 layout，含跟随。

    ## 为什么要这个函数

    跟随的正确语义（用户 2026-12-16）是：

    > 使该 clip 第一帧的属性匹配上一个 clip 的最后一帧，
    > 相当于默认给所有带跟随的 clip 的第一帧打上了关键帧。

    实现上分两步：
        ① `align_first_frame()` 把继承值写进首帧关键帧（改数据）
        ② `layout_at_abs()` 按既有插值采样（不改插值）

    这两步必须**一起**做。分开调用的话，有人只做 ② 就得到旧语义
    （整段用自己的关键帧 -> 跳变），正是 8话 那 7 个断点的成因。

    所以封装成一个入口，4 条渲染路径（导出 2 处 / 预览 / 语义命令）
    都调它 —— 少一处就是漏一处。

    ## 返回

        (layout, alpha_or_None, info)
        layout  已含跟随的 layout（dict）
        alpha   若跟随影响 alpha 则给出，否则 None
        info    {"follow": bool, "aligned": [...], "prev_id": ...}
    """
    info = {"follow": False, "aligned": [], "prev_id": None}
    if not isinstance(clip, dict):
        return dict(LAYOUT_DEFAULT), None, info

    lay = layout_at_abs(clip, t_abs)

    # ★ alpha 的兜底：即便不走跟随，也给出该时刻的 alpha
    #
    # 第一版只在「跟随影响 alpha」时返回非 None，导致
    # `layout_with_follow(a)` 对**自己有 alpha_keyframes** 的 clip
    # 返回 None —— 调用方会以为"没有 alpha"，退回默认 1.0。
    #
    # 实测（tests/test_follow_semantics ⑧）：a 末帧 alpha 本该是 0.4，
    # 却返回 None，边界连续性检查无法进行。
    #
    # 现在：只要该 clip 有 alpha 相关设置，就返回真实值。
    def _alpha_now(c=clip):
        try:
            if not alpha_enabled(c):
                return None
            dur = float(c.get("dur") or 0.0)
            st = float(c.get("start") or 0.0)
            tt = max(0.0, min(float(t_abs) - st, dur if dur > 0 else 1e9))
            return float(alpha_at(c, tt))
        except (TypeError, ValueError):
            return None

    if not follow_enabled(clip):
        return lay, _alpha_now(), info

    prev = prev_clip_of(track, clip)
    if prev is None:
        # 无前驱 -> 跟随无事可做，用自己
        return lay, _alpha_now(), info

    inh = inherited_of(track, clip)
    if not isinstance(inh, dict):
        return lay, _alpha_now(), info

    info["follow"] = True
    info["prev_id"] = inh.get("prev_id")

    # ① 对齐首帧（改数据）
    aligned_clip, changed = align_first_frame(
        clip, inh.get("layout") or {}, inh.get("alpha"))
    info["aligned"] = list(changed)

    # ② 用对齐后的数据重新采样
    if aligned_clip is not None and changed:
        base_ch = set(c for c in _LAYOUT_CHANNELS)
        if base_ch & set(changed):
            lay = layout_at_abs(aligned_clip, t_abs)

    # ③ 没有关键帧的通道 -> 整段用继承值
    lay = merge_layout_with_inherited(lay, inh.get("layout") or {}, clip)

    # ④ alpha
    a_out = _alpha_now()
    if "alpha" in changed:
        # 对齐过 -> 用对齐后的序列采样
        try:
            dur = float(clip.get("dur") or 0.0)
            st = float(clip.get("start") or 0.0)
            tt = max(0.0, min(float(t_abs) - st, dur if dur > 0 else 1e9))
            a_out = float(alpha_at(aligned_clip or clip, tt))
        except (TypeError, ValueError):
            a_out = inh.get("alpha")
    elif a_out is None:
        ia = inh.get("alpha")
        if isinstance(ia, (int, float)) and ia < 0.999:
            a_out = float(ia)
    return lay, a_out, info


def align_first_frame(clip, inh_lay, inh_alpha=None):
    """按「跟随 = 给首帧打关键帧」的语义，算出对齐后的 clip。

    ## 用户定义（2026-12-16）

    > 跟随应当是使该 clip 第一帧的属性匹配上一个 clip 的最后一帧，
    > 也可以说是默认给所有带跟随的 clip 的第一帧打上了关键帧。

    ## 为什么改数据而不是改插值

    `_layout_sample` 的 `_val_at(i, ch)` 会**向前回溯**找最近的已定义帧。
    所以只要把继承值写进首帧，既有插值就自动算出
    「从继承值过渡到自己曲线」，不需要第二套算法。

    ## 返回

        (new_clip, changed)
        new_clip  浅拷贝 + 新的 layout/alpha_keyframes（**不修改入参**）
        changed   被对齐的通道名列表

    未开启跟随 / 无前驱 / 无关键帧时返回 (None, [])，调用方走原路径。
    """
    if not isinstance(clip, dict) or not follow_enabled(clip):
        return None, []
    if not isinstance(inh_lay, dict) or not inh_lay:
        return None, []

    changed = []
    out = None

    # ---- layout 关键帧 ----
    lay = clip.get("layout")
    kfs = lay.get("keyframes") if isinstance(lay, dict) else None
    if isinstance(kfs, list) and len(kfs) >= 2:
        kfs2 = [dict(k) if isinstance(k, dict) else {} for k in kfs]
        first_ms = 0.0
        with contextlib.suppress(Exception):
            first_ms = float(kfs2[0].get("duration") or 0.0)

        # 哪些通道要参与对齐：keyframes 里出现过的布局通道
        chans = set()
        for k in kfs2:
            for ch in _LAYOUT_CHANNELS:
                if isinstance(k.get(ch), (int, float)):
                    chans.add(ch)
        want = [(ch, float(inh_lay[ch])) for ch in _LAYOUT_CHANNELS
                if ch in chans and isinstance(inh_lay.get(ch),
                                              (int, float))]

        if want:
            if first_ms <= 1e-6:
                # 情况 B：首帧就在 0 处 -> 改值
                for ch, v in want:
                    with contextlib.suppress(Exception):
                        if abs(float(kfs2[0].get(ch, 0.0)) - v) > 1e-9:
                            kfs2[0][ch] = v
                            changed.append(ch)
            else:
                # 情况 C：0~first_ms 是空档 -> 插入继承值帧
                ins = {"duration": round(first_ms, 1)}
                for ch, v in want:
                    ins[ch] = v
                kfs2[0]["duration"] = 0.0
                kfs2.insert(0, ins)
                changed.extend([ch for ch, _v in want])

        if changed:
            out = dict(clip)
            new_lay = dict(lay)
            new_lay["keyframes"] = kfs2
            out["layout"] = new_lay

    # ---- alpha 关键帧 ----
    aks = clip.get("alpha_keyframes")
    if (isinstance(aks, list) and len(aks) >= 2
            and isinstance(inh_alpha, (int, float))):
        a2 = [dict(k) if isinstance(k, dict) else {} for k in aks]
        try:
            f_ms = float(a2[0].get("t") or 0.0)
        except (TypeError, ValueError):
            f_ms = 0.0
        target = float(inh_alpha)
        did = False
        if f_ms <= 1e-6:
            with contextlib.suppress(Exception):
                if abs(float(a2[0].get("v") or 0.0) - target) > 1e-9:
                    a2[0]["v"] = target
                    did = True
        else:
            a2.insert(0, {"t": 0.0, "v": target})
            with contextlib.suppress(Exception):
                a2[1]["t"] = 0.0
            did = True
        if did:
            if out is None:
                out = dict(clip)
            out["alpha_keyframes"] = a2
            changed.append("alpha")

    return (out, changed) if out is not None else (None, [])


def merge_layout_with_inherited(own_lay, inh_lay, clip):
    """把「自己算的 layout」与「继承来的 layout」合并。

    ## ★ 语义变更（2026-12-16，用户定义）

    旧：`自己有关键帧的通道 -> **整段**用自己的`

        实测后果（8话）：前段末帧 scale=0.92，本段 keyframes scale 全程
        0.85 -> 本段整段 0.85 -> 边界处跳变。7 个 high 断点里 6 个是这个。

    新：`跟随 = 给首帧打关键帧`（首帧值 = 前一段末帧）

        **但本函数不做这件事** —— 它由 `align_first_frame()` 在采样前
        改数据完成。到了这里，`own_lay` 已经是"对齐后"的采样值，
        所以直接用它就是对的。

    ## 那本函数还剩什么职责

    只处理**没有关键帧**的通道：整段用继承值。

    这是必要的：`clip` 没有 keyframes 时，`own_lay` 是静态 layout
    （比如 0.85），而用户开跟随的意图是"整段沿用前一段"。

    返回新 dict（不改入参）。
    """
    out = dict(inh_lay or {})
    if not isinstance(own_lay, dict):
        return out
    for ch in _LAYOUT_CHANNELS:
        if ch not in own_lay:
            continue
        if _clip_has_kf_channel(clip, ch):
            # ★ 有该通道的关键帧 -> 用采样值（它已被 align_first_frame 对齐过）
            out[ch] = own_lay[ch]
        # 没有关键帧 -> out[ch] 保持继承值（来自 dict(inh_lay)）
    return out


def _effective_state_of(track, clip, _guard=None):
    """解析 clip 在**它自己结束时刻**的最终有效状态（含跟随链）。

    ★ v3.11.3（评审 P1）：修「连续跟随断链」。

    原实现直接读前驱的**原始**属性：
        lay = layout_at_abs(prev, t_end)
        a   = alpha_at(prev, ...)
        f   = prev.get("filter")

    但前驱自己也可能是「跟随」的 —— 它**实际显示**的值是派生的，
    而不是它自己存的 layout。于是三段以上连排时链在第二段就断了：

        c1 自己 x=0.2  实际 0.2
        c2 自己 x=0.8  跟随 c1 -> 实际 0.2
        c3 自己 x=0.9  跟随 c2 -> 读到 c2 的**原始** 0.8  ← 错！

    正确语义是「继承前驱最终显示的末帧值」，所以要**递归解析**前驱的
    有效状态。c3 -> 解析 c2 -> c2 跟随 c1 -> 解析 c1 -> c1 用自己的 0.2。

    `_guard` 是防环用的已访问集合（理论上 follow 不可能成环，因为前驱
    一定更靠前，但数据被手工改坏时可能自引用，必须挡住）。

    返回 (layout, alpha, filter) —— 均为该 clip 在自身末帧的真实值。
    """
    if not isinstance(clip, dict):
        return dict(LAYOUT_DEFAULT), 1.0, None
    _guard = _guard or set()
    _key = id(clip)
    if _key in _guard:
        # 环（数据异常）-> 断开，退化为用自己的原始值
        return _own_state_of(clip)
    _guard.add(_key)
    try:
        # 本 clip 自己的静态/关键帧状态（作为「不跟随时的值」）
        own_lay, own_a, own_f = _own_state_of(clip)
        if not follow_enabled(clip):
            return own_lay, own_a, own_f
        prev = prev_clip_of(track, clip)
        if prev is None:
            # 无前驱 -> 保持自己的属性（用户确认的语义）
            return own_lay, own_a, own_f
        inh_lay, inh_a, inh_f = _effective_state_of(track, prev, _guard)

        # ★ v3.11.24 修：**按通道合并**，不能整块丢弃自己的关键帧
        #
        # 原实现直接 `return _effective_state_of(track, prev, _guard)`，
        # 一旦开了跟随就把自己 keyframes 的末帧扔了。实测（7话）：
        #
        #   前驱 c4_m2  layout.scale=0.85 但有 9 帧 kf -> 末帧实际 1.00
        #   后续 c7     开了跟随 -> inherited 拿到 0.85（错），
        #               于是切点处 scale 从 1.00 跳到 0.85，画面缩 15%。
        #
        # 而**渲染时**走的是 `merge_layout_with_inherited`（自己有关键帧的
        # 通道优先），所以 c4_m2 显示的是 1.00 —— 两处口径不一致。
        #
        # 现在这里也走同一个合并函数，保证「跟随拿到的值」== 「前驱实际
        # 显示的值」。这是同一个不变量的第四处体现（前三处是缓存键漏
        # alpha / 漏 filter / 漏 t）。
        lay = merge_layout_with_inherited(own_lay, inh_lay, clip)

        # alpha：自己的 alpha 设置（关键帧/淡入淡出/静态<1）优先，否则跟随
        a = own_a if alpha_enabled(clip) else inh_a

        # filter：自己有非空 filter 优先，否则跟随（与渲染同口径）
        f = own_f if (isinstance(own_f, dict) and own_f) else inh_f
        return lay, a, f
    finally:
        _guard.discard(_key)


def _own_state_of(clip):
    """clip **不跟随**时的末帧状态：(layout, alpha, filter)。"""
    try:
        t_end = float(clip.get("start") or 0.0) + float(clip.get("dur") or 0.0)
    except (TypeError, ValueError):
        t_end = float(clip.get("start") or 0.0)
    lay = dict(layout_at_abs(clip, t_end))
    lay.pop("keyframes", None)      # 继承的是末帧静态值，不是动画本身
    try:
        a = float(alpha_at(clip, max(0.0, t_end - float(
            clip.get("start") or 0.0))))
    except Exception:
        a = 1.0
    f = clip.get("filter")
    return lay, a, (dict(f) if isinstance(f, dict) and f else None)


def inherited_of(track, clip):
    """「跟随」的继承结果：{layout, alpha, filter} 或 None（未开启/无前驱）。

    返回 None 表示「不需要继承」，调用方走原路径（零开销）。

    ★ v3.11.2：**无前驱时也返回 None**（而不是套默认值）。

    用户确认的语义（2026-12-14）：「若该 clip 前面没有 clip，则默认属性」
    指的是「跟随这件事没东西可跟，所以片段保持自己的属性」——
    **不是**「把属性强制改成居中/100%」。

    ★ v3.11.3：改为走 `_effective_state_of`，支持**连续跟随**
    （c3 跟随 c2、c2 跟随 c1 时，c3 得到 c1 的值，而不是 c2 的原始值）。
    """
    if not follow_enabled(clip):
        return None
    prev = prev_clip_of(track, clip)
    if prev is None:
        # 没有前驱 -> 跟随无事可做，保持本 clip 自己的属性
        return None
    # 递归解析前驱的**最终有效状态**（它的跟随链也要解开）
    lay, a, f = _effective_state_of(track, prev)
    try:
        t_end = float(prev.get("start") or 0.0) + float(prev.get("dur") or 0.0)
    except (TypeError, ValueError):
        t_end = float(prev.get("start") or 0.0)
    return {
        "no_prev": False,
        "layout": dict(lay),
        "alpha": a,
        "filter": dict(f) if isinstance(f, dict) and f else None,
        "prev_id": prev.get("id"),
        "prev_end": t_end,
    }


# ---------------- 构造 ----------------
def new_project(width=1920, height=1080, fps=30):
    """默认一条视频轨 + 一条音频轨。

    F2-L1 兼容策略（**懒升级**）：新建工程仍是**单幕 v1 形状**
    （tracks/dialogue 在顶层、无 acts），这样 564+ 项既有回归与全部消费
    方零改动；只有真正用到多幕（add_act 等）时才升级为 v2。读入 v2 文件
    也保持 v2（见 sanitize_project）。两形状都由 act_view 统一投影。"""
    return {
        "type": PROJECT_TYPE, "version": 1,
        "width": int(width), "height": int(height), "fps": float(fps),
        "dialogue": [],
        "tracks": [
            {"id": "v1", "kind": "video", "name": "视频轨 1",
             "hidden": False, "locked": False, "clips": []},
            {"id": "a1", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ],
    }


def new_act(aid="a1", name=None):
    """一幕（F2-L1 §2.2）：自带完整单时间轴 + 分支节点。

    默认一条视频轨 + 一条音频轨（与单幕工程默认双轨一致）。"""
    return {
        "aid": str(aid), "name": str(name or aid),
        "tracks": [
            {"id": "v1", "kind": "video", "name": "视频轨 1",
             "hidden": False, "locked": False, "clips": []},
            {"id": "a1", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ],
        "dialogue": [],
        "choices": [],       # [{cid, t|null, prompt, options:[{text,target,set,when}]}]
        "jumps": [],         # [{jid, t, when, target}]
        "next": None,        # 无分支续幕（导出 changeScene 衔接）
        "effects": [],       # v3.5：[{t,cmd}] setTransform 等画面特效（按时刻）
    }


def act_view(proj, aid=None):
    """F2-L1 §2.3：把某幕投影成**单时间轴形状**（消费方唯一入口）。

    返回 {type,width,height,fps,tracks,dialogue,comments}。
    `video_export.compose_frame`、快照、时长计算、StageView、时间轴面板
    **全部只吃本函数**，签名零改动（多幕改造不炸既有代码的关键机制）。

    **两种形状都支持**：
    - v1 单幕（无 acts）：直接投影顶层 tracks/dialogue —— 与旧行为全等
    - v2 多幕：按 aid 取幕（None=第一幕），取不到回第一幕

    返回的 tracks/dialogue 是**原对象引用**（面板编辑直接生效）；
    需要隔离时调用方 deepcopy。绝不抛。"""
    src = proj if isinstance(proj, dict) else {}
    view = {"type": PROJECT_TYPE, "width": src.get("width", 1920),
            "height": src.get("height", 1080), "fps": src.get("fps", 30.0),
            "tracks": [], "dialogue": [], "comments": src.get("comments", []),
            "effects": src.get("effects", [])}
    acts = src.get("acts")
    if not isinstance(acts, list) or not acts:
        # v1 单幕：顶层即幕
        # 注意：不能用 `x or []` —— 空 list 是 falsy，会换成新对象破坏
        # 「返回原引用」契约（面板直接改 view 必须落到工程上）。
        t = src.get("tracks")
        view["tracks"] = t if isinstance(t, list) else []
        d = src.get("dialogue")
        view["dialogue"] = d if isinstance(d, list) else []
        e = src.get("effects")
        view["effects"] = e if isinstance(e, list) else []
        return view
    act = None
    if aid is not None:
        for a in acts:
            if isinstance(a, dict) and a.get("aid") == aid:
                act = a
                break
    if act is None and acts and isinstance(acts[0], dict): act = acts[0]
    if act:
        t = act.get("tracks")
        view["tracks"] = t if isinstance(t, list) else []
        d = act.get("dialogue")
        view["dialogue"] = d if isinstance(d, list) else []
        if "comments" in act:
            c = act.get("comments")
            view["comments"] = c if isinstance(c, list) else []
        if "effects" in act:
            e = act.get("effects")
            view["effects"] = e if isinstance(e, list) else []
    return view


def is_multi_act(proj):
    """是否已是 v2 多幕形状。"""
    return isinstance(proj, dict) and isinstance(proj.get("acts"), list) \
        and bool(proj.get("acts"))


def _upgrade_to_v2(proj):
    """懒升级：v1 单幕 -> v2 多幕（原地改 proj 并返回它）。

    只在**真正需要多幕**时调用（add_act / 读入 v2 文件）。迁移语义见
    §2.3：顶层 tracks/dialogue 收进 acts[0]，顶层不再保留镜像。"""
    if is_multi_act(proj): return proj
    act = new_act("a1", "幕一")
    act["tracks"] = proj.get("tracks") or act["tracks"]
    act["dialogue"] = proj.get("dialogue") or []
    if "comments" in proj: act["comments"] = proj.get("comments") or []
    if "effects" in proj: act["effects"] = proj.get("effects") or []
    proj.pop("tracks", None)
    proj.pop("dialogue", None)
    proj.pop("comments", None)
    proj.pop("effects", None)
    proj["version"] = PROJECT_VERSION
    proj["vars"] = proj.get("vars") if isinstance(proj.get("vars"), list) else []
    proj["acts"] = [act]
    return proj


def find_act(proj, aid):
    """-> 幕 dict 或 None（v1 单幕形状返回 None：它没有 acts）。"""
    if not isinstance(proj, dict): return None
    for a in proj.get("acts") or []:
        if isinstance(a, dict) and a.get("aid") == aid: return a
    return None


# ---- 语音轨（需求「时间轴语音轨」）-------------------------------------
# 设计：语音 clip **不存进 tracks**，而是由 dialogue[i].voice 实时投影出来。
#
# 为什么不存进 tracks：
#   · 存了就有两份真相（dialogue 里的 t 和 clip 的 start），必然不一致
#   · 默认要「跟台词走」，存下来就得每次改台词都同步更新 clip，容易漏
#   · 删除台词时还要记得删 clip，多一处能出错的地方
#
# 代价：语音轨是**只读投影**，用户的编辑动作要翻译成对 dialogue 的修改
#（移动 -> 改 dialogue[i].t 或 voice["t"]）。这是有意的：
# 语音的真相永远在 dialogue 里，只有一处。

VOICE_TRACK_ID = "vc1"


def voice_clips(proj, aid=None):
    """把 dialogue 里的 voice 投影成时间轴 clip 列表（按起点排序）。

    返回 [{"id","t","dur","path","role","text","detach","src_index"}]：
      id        稳定的 clip 标识（"vc:<台词索引>"），拖动/选中都靠它
      t         起始时刻（detach=False 时 = 台词 t；True 时 = voice["t"]）
      src_index 对应 dialogue 里的下标（回写用）
    """
    out = []
    try:
        view = act_view(proj, aid)
    except Exception:
        view = proj if isinstance(proj, dict) else {}
    dl = view.get("dialogue")
    if not isinstance(dl, list):
        return out
    for i, it in enumerate(dl):
        if not isinstance(it, dict):
            continue
        v = it.get("voice")
        if not isinstance(v, dict) or not v.get("path"):
            continue
        dur = _num(v.get("dur"), 0.0)
        if dur <= 0:
            # 没有时长就画不出长度；退一步用 1 秒占位（比不显示好）
            dur = 1.0
        detach = v.get("detach") is True
        if detach:
            t = _num(v.get("t"), _num(it.get("t"), 0.0))
        else:
            t = _num(it.get("t"), 0.0)
        out.append({
            "id": "vc:%d" % i,
            "t": round(max(0.0, t), 3),
            "dur": round(dur, 3),
            "path": v.get("path", ""),
            "role": str(it.get("who") or ""),
            "text": str(v.get("text") or it.get("text") or ""),
            "detach": detach,
            "mute": bool(v.get("mute") is True),
            "src_index": i,
        })
    out.sort(key=lambda c: (c["t"], c["src_index"]))
    return out


def voice_track(proj, aid=None):
    """语音轨的轨道描述（时间轴渲染用）。没有语音时返回 None。"""
    clips = voice_clips(proj, aid)
    if not clips:
        return None
    n_det = sum(1 for c in clips if c["detach"])
    name = "语音轨"
    if n_det:
        name += "（%d 段已脱离台词）" % n_det
    return {"id": VOICE_TRACK_ID, "kind": "voice", "name": name,
            "clips": clips, "voice_projection": True}


def voice_set_detach(proj, index, detach, t=None, aid=None):
    """把第 index 条台词的语音「脱离/绑回」台词。

    detach=True  时 t 必须给（否则用台词当前 t 当起点）
    detach=False 时清掉 t（回到跟台词走）
    """
    view = act_view(proj, aid)
    dl = view.get("dialogue")
    if not isinstance(dl, list) or not (0 <= index < len(dl)):
        return False, "台词下标越界", None
    it = dl[index]
    v = it.get("voice")
    if not isinstance(v, dict) or not v.get("path"):
        return False, "该台词没有语音", None
    if detach:
        start = _num(t, _num(it.get("t"), 0.0))
        v["detach"] = True
        v["t"] = round(max(0.0, start), 3)
        return True, "已脱离台词（起点 %.2fs）" % v["t"], {
            "index": index, "detach": True, "t": v["t"]}
    v.pop("detach", None)
    v.pop("t", None)
    return True, "已绑回台词（跟随台词 %.2fs）" % _num(it.get("t"), 0.0), {
        "index": index, "detach": False, "t": _num(it.get("t"), 0.0)}


def voice_move(proj, index, new_t, aid=None):
    """移动一段语音到 new_t。

    detach=False -> 改成挪台词本身（改 dialogue[index].t），保持对齐
    detach=True  -> 只改语音的 t（台词不动）
    """
    view = act_view(proj, aid)
    dl = view.get("dialogue")
    if not isinstance(dl, list) or not (0 <= index < len(dl)):
        return False, "台词下标越界", None
    it = dl[index]
    v = it.get("voice")
    if not isinstance(v, dict) or not v.get("path"):
        return False, "该台词没有语音", None
    nt = round(max(0.0, _num(new_t, 0.0)), 3)
    if v.get("detach") is True:
        v["t"] = nt
        return True, "语音移到 %.2fs（台词未动）" % nt, {
            "index": index, "detach": True, "t": nt}
    it["t"] = nt
    return True, "台词移到 %.2fs（语音跟随）" % nt, {
        "index": index, "detach": False, "t": nt}


def voice_remove(proj, index, aid=None):
    """删除第 index 条台词的语音（**台词本身保留**，只摘掉配音）。

    时间轴 Del 键删语音轨选中段走这里：语音是 dialogue 的投影，
    不在 tracks 里，remove_clip 摸不到它。
    """
    view = act_view(proj, aid)
    dl = view.get("dialogue")
    if not isinstance(dl, list) or not (0 <= index < len(dl)):
        return False, "台词下标越界"
    it = dl[index]
    if not isinstance(it, dict) or not isinstance(it.get("voice"), dict):
        return False, "该台词没有语音"
    it.pop("voice", None)
    return True, "已删除该段语音（台词保留）"


def voice_set_mute(proj, index, mute, aid=None):
    """开关第 index 条台词的静音口型（mute=True 时不出声但仍驱动口型）。"""
    view = act_view(proj, aid)
    dl = view.get("dialogue")
    if not isinstance(dl, list) or not (0 <= index < len(dl)):
        return False, "台词下标越界"
    it = dl[index]
    v = it.get("voice") if isinstance(it, dict) else None
    if not isinstance(v, dict) or not v.get("path"):
        return False, "该台词没有语音"
    if mute:
        v["mute"] = True
        return True, "已设为静音口型（仅动嘴不出声）"
    v.pop("mute", None)
    return True, "已取消静音口型（恢复出声）"


def move_track(proj, track_id, delta=None, to_index=None, aid=None):
    """调整轨道在当前幕 tracks 中的叠放顺序（靠前=底层，靠后=顶层）。

    delta: -1 上移（靠底层）/ +1 下移（靠顶层）
    to_index: 直接指定目标索引（优先于 delta）
    返回 (ok, msg, new_index)。
    """
    if track_id == VOICE_TRACK_ID:
        return False, "语音轨是台词的投影，不能调整顺序", -1
    tr = find_track(proj, track_id, aid)
    if tr is None:
        return False, "轨道不存在: %s" % track_id, -1
    tracks = _tracks_of(proj, aid)
    try:
        cur_i = tracks.index(tr)
    except ValueError:
        return False, "轨道不在当前幕", -1
    if to_index is not None:
        try:
            tgt = int(to_index)
        except (TypeError, ValueError):
            return False, "to_index 必须是整数", cur_i
    elif delta is not None:
        try:
            tgt = cur_i + int(delta)
        except (TypeError, ValueError):
            return False, "delta 必须是整数", cur_i
    else:
        return False, "需要传 delta 或 to_index", cur_i
    tgt = max(0, min(len(tracks) - 1, tgt))
    if tgt == cur_i:
        return True, "轨道已在目标位置（%d）" % cur_i, cur_i
    tracks.pop(cur_i)
    tracks.insert(tgt, tr)
    return True, "已移动轨道「%s」: %d -> %d" % (
        tr.get("name") or track_id, cur_i, tgt), tgt


def clear_clip_fades(proj, clip_id, aid=None):
    """清除片段上全部淡入淡出与透明度设置（alpha_keyframes/fade_in_ms/fade_out_ms/alpha）。"""
    tr, c = find_clip(proj, clip_id, aid)
    if tr is None or c is None:
        return False, "片段不存在: %s" % clip_id
    removed = []
    for k in ("alpha_keyframes", "fade_in_ms", "fade_out_ms", "alpha"):
        if k in c:
            c.pop(k, None)
            removed.append(k)
    if not removed:
        return True, "该片段没有淡入淡出设置"
    return True, "已清除淡入淡出（%s）" % ", ".join(removed)


def act_ids(proj):
    """已声明的幕 id 列表（v1 单幕 -> ['a1'] 虚拟幕，便于 UI 统一展示）。"""
    if not isinstance(proj, dict): return []
    if not is_multi_act(proj): return ["a1"]
    return [a.get("aid") for a in proj["acts"]
            if isinstance(a, dict) and a.get("aid")]


def act_list(proj):
    """UI 用幕摘要列表：[{aid,name,clips,duration,choices}]。"""
    out = []
    if not isinstance(proj, dict): return out
    if not is_multi_act(proj):
        view = act_view(proj)
        clips = sum(len(t.get("clips") or []) for t in view["tracks"]
                    if isinstance(t, dict))
        return [{"aid": "a1", "name": "幕一", "clips": clips,
                 "duration": act_duration(view), "choices": 0}]
    for a in proj["acts"]:
        if isinstance(a, dict) and a.get("aid"):
            out.append({
                "aid": a["aid"], "name": a.get("name") or a["aid"],
                "clips": sum(len(t.get("clips") or [])
                             for t in (a.get("tracks") or [])
                             if isinstance(t, dict)),
                "duration": act_duration(a),
                "choices": len(a.get("choices") or [])})
    return out


def next_act_id(proj):
    return next_id("a", act_ids(proj))


def unreachable_acts(proj, entry=None):
    """从入口幕出发**沿着分支边**能到达不到的幕 id 列表（按声明顺序）。

    边的来源与导出器一致：choice.options[].target、jumps[].target、next。
    单幕工程 -> []（没有分支可言）。entry 缺省取第一幕（= a1，导出入口）。
    """
    if not isinstance(proj, dict) or not is_multi_act(proj): return []
    ids = act_ids(proj)
    if not ids: return []
    start = entry or ids[0]
    seen = {start}
    stack = [start]
    while stack:
        cur = stack.pop()
        a = find_act(proj, cur)
        if not a: continue
        outs = []
        with contextlib.suppress(Exception):
            for ch in (a.get("choices") or []):
                if isinstance(ch, dict):
                    for o in (ch.get("options") or []):
                        if isinstance(o, dict) and o.get("target"):
                            outs.append(str(o["target"]))
        with contextlib.suppress(Exception):
            for j in (a.get("jumps") or []):
                if isinstance(j, dict) and j.get("target"):
                    outs.append(str(j["target"]))
        if a.get("next"): outs.append(str(a["next"]))
        for t in outs:
            if t in ids and t not in seen:
                seen.add(t)
                stack.append(t)
    return [i for i in ids if i not in seen]


def act_duration(act):
    """幕内时长（该幕 tracks 的最大 clip 结束时刻）。"""
    if not isinstance(act, dict): return 0.0
    end = 0.0
    for t in (act.get("tracks") or []):
        if isinstance(t, dict):
            for c in (t.get("clips") or []):
                with contextlib.suppress(Exception):
                    end = max(end, float(c["start"]) + float(c["dur"]))
    return round(end, 3)


def add_act(proj, name=None, after_aid=None):
    """新增一幕后返回 (ok, msg, aid)。首次调用会把 v1 懒升级成 v2。

    新幕复制画布参数（在 proj 顶层，天然共享）+ 空双轨；不复制 tracks/
    dialogue（那是 duplicate_act 的语义）。"""
    if not isinstance(proj, dict): return False, "工程不是 dict", None
    _upgrade_to_v2(proj)
    aid = next_act_id(proj)
    act = new_act(aid, name or ("幕%d" % (len(proj["acts"]) + 1)))
    if after_aid:
        idx = next((i for i, a in enumerate(proj["acts"])
                    if a.get("aid") == after_aid), None)
        if idx is not None: proj["acts"].insert(idx + 1, act)
        else: proj["acts"].append(act)
    else: proj["acts"].append(act)
    return True, "", aid


def rename_act(proj, aid, name):
    """改幕显示名（aid 不变，引用不受影响）。返回 (ok, msg)。"""
    a = find_act(proj, aid)
    if a is None: return False, "幕不存在: %s" % aid
    a["name"] = str(name or aid)
    return True, ""


def duplicate_act(proj, aid):
    """复制一幕（含 tracks/dialogue/choices/jumps，引用按原样带走）。"""
    src = find_act(proj, aid)
    if src is None: return False, "幕不存在: %s" % aid, None
    new_aid = next_act_id(proj)
    dup = copy.deepcopy(src)
    dup["aid"] = new_aid
    dup["name"] = "%s（副本）" % (src.get("name") or aid)
    idx = proj["acts"].index(src)
    proj["acts"].insert(idx + 1, dup)
    return True, "", new_aid


def remove_act(proj, aid):
    """删一幕。级联：把 choices 选项/jumps/next 里指向它的引用清空。

    至少保留一幕（删最后一个 -> 拒绝）。返回 (ok, msg, cleared_refs)。
    cleared_refs 供 UI 提示"已清理 N 处引用"。"""
    a = find_act(proj, aid)
    if a is None: return False, "幕不存在: %s" % aid, 0
    if len(proj.get("acts") or []) <= 1: return False, "至少要保留一幕", 0
    proj["acts"].remove(a)
    cleared = 0
    for other in proj["acts"]:
        if not isinstance(other, dict): continue
        if other.get("next") == aid:
            other["next"] = None
            cleared += 1
        for ch in (other.get("choices") or []):
            for opt in (ch.get("options") or []):
                if opt.get("target") == aid:
                    opt["target"] = None
                    cleared += 1
        for j in (other.get("jumps") or []):
            if j.get("target") == aid:
                j["target"] = None
                cleared += 1
    return True, "", cleared


def new_source(kind, path, w=0, h=0, fps=0.0, src_dur=0.0):
    return {"kind": kind, "path": str(path), "w": int(w), "h": int(h),
            "fps": float(fps), "src_dur": float(src_dur)}


def new_clip(source, start, dur, src_in=0.0, clip_id=None):
    """新 clip。v3.8.3：**立绘源默认 scale=0.85**（用户要求），
    图片/视频/背景仍 1.0（满幅）。"""
    try:
        kind = str((source or {}).get("kind") or "")
    except Exception:
        kind = ""
    return {"id": clip_id or "c1", "source": dict(source),
            "start": round(float(start), 3), "src_in": round(float(src_in), 3),
            "dur": round(float(dur), 3), "speed": 1.0,
            "layout": default_layout(figure=(kind == "puppet"))}


def next_id(prefix, existing):
    """'c' + 现有最大编号+1，保证不与 existing 冲突。"""
    n = 1
    used = set(str(x) for x in existing)
    while ("%s%d" % (prefix, n)) in used:
        n += 1
    return "%s%d" % (prefix, n)


def next_clip_id(proj):
    """下一 clip id。**全工程唯一**（跨幕也不重名）：导出/remote 用
    clip id 全局定位，跨幕撞 id 会串幕，故扫描全部幕。"""
    ids = []
    if is_multi_act(proj):
        for a in proj.get("acts") or []:
            for t in (a.get("tracks") or []):
                for c in (t.get("clips") or []):
                    ids.append(c.get("id"))
    else:
        for t in _tracks_of(proj):
            for c in t["clips"]:
                ids.append(c["id"])
    return next_id("c", ids)


def next_track_id(proj, kind, aid=None):
    """下一轨道 id。**幕内唯一**（每幕自带 v1/a1 起点，与轨道是幕内
    局部容器一致）；跨幕可同名，所有按轨定位都必须带 aid（见 _tracks_of）。"""
    tracks = _tracks_of(proj, aid) if aid is not None else _tracks_of(proj)
    p = "v" if kind == "video" else "a"
    return next_id(p, [t["id"] for t in tracks if t["kind"] == kind])


def add_track(proj, kind, name=None, aid=None):
    """追加轨道；kind 只允许 video/audio。返回 (ok, msg, track_id)。

    aid（F2-L1 可选）：指定加到哪一幕（缺省当前幕/第一幕）。
    轨道 id 幕内唯一——多幕同名合法，调用方需带 aid 定位。"""
    if kind not in ("video", "audio"): return False, "轨道类型必须是 video/audio", None
    tid = next_track_id(proj, kind, aid)
    tracks = _tracks_of(proj, aid)
    cnt = sum(1 for t in tracks if t["kind"] == kind) + 1
    label = name or ("%s轨 %d" % ("视频" if kind == "video" else "音频", cnt))
    tracks.append({"id": tid, "kind": kind, "name": label,
                   "hidden": False, "locked": False, "clips": []})
    return True, "", tid


def remove_track(proj, track_id, aid=None):
    """删除整条轨道（连同轨上全部 clip）。返回 (ok, msg)。

    语音轨是投影（不在 tracks 里），没有可删的实体——返回明确错误
    而不是静默失败。
    """
    if track_id == VOICE_TRACK_ID:
        return False, "语音轨是台词的投影，请选中语音段后删除"
    tr = find_track(proj, track_id, aid)
    if tr is None: return False, "轨道不存在: %s" % track_id
    tracks = _tracks_of(proj, aid)
    try:
        tracks.remove(tr)
    except ValueError:
        return False, "删除失败（不在当前幕）"
    return True, "已删除轨道「%s」（含 %d 个片段）" % (
        tr.get("name") or track_id, len(tr.get("clips") or []))


def duplicate_track(proj, track_id, aid=None):
    """复制整条轨道：clips 深拷贝 + 新轨 id + 新 clip id（全工程唯一）。

    新轨名 = 原名 +「副本」；同轨重叠不可能（一比一拷贝），插入到
    原轨后面（保持相邻，与剪映一致）。返回 (ok, msg, new_track_id)。
    """
    tr = find_track(proj, track_id, aid)
    if tr is None: return False, "轨道不存在: %s" % track_id, None
    tracks = _tracks_of(proj, aid)
    kind = tr["kind"]
    tid = next_track_id(proj, kind, aid)
    cnt = sum(1 for t in tracks if t["kind"] == kind) + 1
    label = "%s 副本" % (tr.get("name") or tid)
    nt = {"id": tid, "kind": kind, "name": label,
          "hidden": bool(tr.get("hidden", False)),
          "locked": False,               # 复制出来的轨解锁（原轨锁着不该连坐）
          "clips": []}
    for c in tr.get("clips") or []:
        cc = copy.deepcopy(c)
        cc["id"] = next_clip_id(proj)
        nt["clips"].append(cc)
    i = tracks.index(tr)
    tracks.insert(i + 1, nt)
    return True, "已复制轨道「%s」 -> %s" % (tr.get("name") or track_id, tid), tid


# ---------------- 查询 ----------------
def clip_end(clip):
    return clip["start"] + clip["dur"]


def find_clip(proj, clip_id, obj=None):
    """-> (track, clip) 或 (None, None)

    v3.11.13：可选 `obj` = 该 clip 的**对象本身**。给了就先按身份找，
    找不到再退回按 id 找。

    为什么需要：clip id 是可能重复的（手改工程 / 旧版本写入 / 任何绕过
    add_clip 直接 append 的路径；实测 `VM.new_clip()` 的默认 id 都是
    "c1"）。只按 id 定位时，同名会命中**第一个**，于是「拖 A 却移动了
    B」「删除错了 clip」这类错乱。时间轴拖拽手上有对象，就该按身份定位。
    """
    if obj is not None:
        for t in _tracks_of(proj):
            for c in (t.get("clips") or []):
                if c is obj:
                    return t, c
    for t in _tracks_of(proj):
        for c in t["clips"]:
            if c["id"] == clip_id: return t, c
    return None, None


def find_track(proj, track_id, aid=None):
    """按 id 找轨道。多幕工程必须带 aid 才能定位当前幕的轨（aid=None
    只搜第一幕，当前幕非第一幕时找不到新轨）。"""
    for t in _tracks_of(proj, aid):
        if t["id"] == track_id: return t
    return None


def project_duration(proj, aid=None):
    """工程时长（秒）。

    F2-L5（v3.5）：加 aid 参数取**指定幕**的时长（多幕工程里一幕一条
    独立时间轴，总时长是各幕之和，但时间轴面板只显示当前幕）。
    aid=None 时行为与旧版完全一致（v1 顶层 tracks / v2 第一幕）。"""
    end = 0.0
    for t in _tracks_of(proj, aid):
        for c in t["clips"]:
            end = max(end, clip_end(c))
    return round(end, 3)


def _tracks_of(proj, aid=None):
    """F2-L1：取"当前幕"的 tracks（消费方零改动接入点）。

    v1 单幕 -> 顶层 tracks 原引用（行为与旧版全等）；
    v2 多幕 -> act_view(proj, aid)["tracks"]，aid=None 取第一幕。
    修改型函数（add_track/add_clip…）拿到的是该幕真实 list，写入即生效。"""
    if not isinstance(proj, dict): return []
    if is_multi_act(proj): return act_view(proj, aid)["tracks"]
    t = proj.get("tracks")
    return t if isinstance(t, list) else []


def _dialogue_of(proj, aid=None):
    """F2-L1：取"当前幕"的 dialogue list（同 _tracks_of 口径）。"""
    if not isinstance(proj, dict): return []
    if is_multi_act(proj): return act_view(proj, aid)["dialogue"]
    d = proj.get("dialogue")
    return d if isinstance(d, list) else []


def clips_at(proj, t, kind=None):
    out = []
    for tr in _tracks_of(proj):
        if kind and tr["kind"] != kind: continue
        for c in tr["clips"]:
            if c["start"] - EPS <= t < clip_end(c) - EPS: out.append(c)
    return out


def top_video_clip_at(proj, t):
    """最上层可见视频轨在 t 时刻的 clip（后加的轨在上）。"""
    for tr in reversed(_tracks_of(proj)):
        if tr["kind"] != "video" or tr.get("hidden"): continue
        for c in tr["clips"]:
            if c["start"] - EPS <= t < clip_end(c) - EPS: return c
    return None


def snap_points(proj, exclude_id=None):
    """所有 clip 边界 + 0，供吸附。"""
    pts = {0.0}
    for t in _tracks_of(proj):
        for c in t["clips"]:
            if c["id"] == exclude_id: continue
            pts.add(round(c["start"], 3))
            pts.add(round(clip_end(c), 3))
    return sorted(pts)


def snap_time(points, t, eps=SNAP_STEP * 3):
    """把 t 吸到最近的边界点（eps 留浮点余量：3.02-3.0=0.02000000000000046）。"""
    best, bd = t, eps
    for p in points:
        d = abs(p - t)
        if d <= bd: best, bd = p, d
    return round(best, 3)


def snap_points_multi(proj, exclude_ids=None):
    """snap_points 的多 id 版（成组移动时整组互不吸附）。"""
    ex = set(exclude_ids or ())
    pts = {0.0}
    for t in _tracks_of(proj):
        for c in t["clips"]:
            if c["id"] in ex: continue
            pts.add(round(c["start"], 3))
            pts.add(round(clip_end(c), 3))
    return sorted(pts)


def _overlap(a0, a1, b0, b1):
    return a0 + EPS < b1 - EPS and b0 + EPS < a1 - EPS


def _clash(proj, track, start, dur, exclude_id=None, exclude_obj=None):
    """同轨重叠检查 -> 冲突 clip 或 None。

    v3.11.13：`exclude_obj` = 被拖 clip 的对象本身。给了就以身份为准，
    **不再用 exclude_id**——重名 id 时 exclude_id 会把别的 clip 一起排除，
    重叠检查恒通过（磁吸钳制会因此静默失效）。"""
    for c in track["clips"]:
        if exclude_obj is not None:
            if c is exclude_obj: continue
        elif c["id"] == exclude_id: continue
        if _overlap(start, start + dur, c["start"], clip_end(c)): return c
    return None


def src_dur_of(clip):
    return float(clip["source"].get("src_dur") or 0.0)


def _src_limit_ok(clip, src_in, dur):
    """素材时长约束：image 无限长恒 OK；其余 src_in+dur <= src_dur+EPS。"""
    if clip["source"]["kind"] == "image": return True
    sd = src_dur_of(clip)
    if sd <= 0:          # 未知长度素材（探测失败）：不拦
        return True
    return src_in + dur <= sd + EPS


# ---------------- 编辑（原地改，返回 (ok, msg)） ----------------
def add_clip(proj, track_id, clip, aid=None):
    """加 clip 到指定轨。aid（F2-L1 可选）=目标幕，缺省当前幕/第一幕。"""
    tr = find_track(proj, track_id, aid)
    if tr is None and aid is not None:
        # aid 指定幕里没有 -> 不再回退第一幕（旧行为会把片段塞错幕）
        return False, "轨道不存在: %s" % track_id
    if tr is None: return False, "轨道不存在: %s" % track_id
    if tr.get("locked"): return False, "轨道已锁定"
    if clip["dur"] < MIN_DUR - EPS: return False, "clip 太短（<%.2fs）" % MIN_DUR
    if _clash(proj, tr, clip["start"], clip["dur"]): return False, "与同轨 clip 重叠"
    clip = dict(clip)
    clip["id"] = next_clip_id(proj)
    tr["clips"].append(clip)
    return True, clip["id"]


def remove_clip(proj, clip_id):
    tr, c = find_clip(proj, clip_id)
    if c is None: return False, "clip 不存在"
    if tr.get("locked"): return False, "轨道已锁定"
    tr["clips"].remove(c)
    return True, ""


def move_clip(proj, clip_id, new_start, new_track_id=None, obj=None):
    """同轨/跨轨移动。跨轨换轨时校验目标轨类型不限、重叠不撞。

    v3.11.13：`obj` 可选，按对象身份定位（见 find_clip 说明），
    用于 id 重复时避免移动错 clip。"""
    tr, c = find_clip(proj, clip_id, obj=obj)
    if c is None: return False, "clip 不存在"
    if tr.get("locked"): return False, "轨道已锁定"
    dst = find_track(proj, new_track_id) if new_track_id else tr
    if dst is None: return False, "目标轨道不存在"
    if dst.get("locked"): return False, "目标轨道已锁定"
    new_start = round(max(0.0, float(new_start)), 3)
    if _clash(proj, dst, new_start, c["dur"],
              exclude_id=clip_id, exclude_obj=c):
        return False, "与目标轨 clip 重叠"
    if dst is not tr:
        tr["clips"].remove(c)
        dst["clips"].append(c)
    c["start"] = new_start
    return True, ""


def _clash_any(proj, track, start, dur, exclude_ids):
    """同轨重叠检查，排除**一组** id（成组移动用：组内互不判撞）。"""
    ex = set(exclude_ids or ())
    for c in track["clips"]:
        if c["id"] in ex: continue
        if _overlap(start, start + dur, c["start"], clip_end(c)): return c
    return None


def move_clips(proj, clip_ids, delta):
    """成组平移（框选后拖动）：整组同位移，全部合法才落数据（原子）。

    与 move_clip 的三点区别：
    - 排除集是**整组**（组内互不判重叠，否则一起动就自己撞自己）；
    - 整组一起顶到 0 之前时按最左者整体右推，**保持相对间距**
      （逐条钳 0 会改变组内相对位置，等于把用户摆好的错位打乱）；
    - 锁定轨的 clip 留在原地（与「锁定轨可选中但不可拖」的单选语义一致），
      但**只有全部成员都锁着**才算失败回弹。
    任一可动成员撞组外片段 -> 整组不动（部分成功会把成组移动变成撕裂）。"""
    ids = [str(i) for i in (clip_ids or ())]
    if not ids: return False, "未选中片段"
    try:
        delta = float(delta)
    except (TypeError, ValueError):
        return False, "位移非法"
    moving = []
    for cid in ids:
        tr, c = find_clip(proj, cid)
        if c is None: return False, "clip 不存在"
        if tr.get("locked"): continue
        moving.append((tr, c))
    if not moving: return False, "轨道已锁定"
    if abs(delta) < EPS: return True, ""
    moved_ids = {c["id"] for _t, c in moving}
    lo = min(float(c["start"]) + delta for _t, c in moving)
    shift = -lo if lo < 0 else 0.0
    for tr, c in moving:
        ns = round(float(c["start"]) + delta + shift, 3)
        if _clash_any(proj, tr, ns, float(c["dur"]), moved_ids): return False, "与组外片段重叠"
    for tr, c in moving:
        c["start"] = round(float(c["start"]) + delta + shift, 3)
    return True, ""


def remove_clips(proj, clip_ids):
    """成组删除：逐个走 remove_clip（锁定轨静默跳过）。ok = 至少删掉一个。"""
    n = 0
    last_msg = ""
    for cid in list(clip_ids or ()):
        ok, msg = remove_clip(proj, cid)
        if ok: n += 1
        else: last_msg = msg
    if not n: return False, last_msg or "clip 不存在"
    return True, ""


def trim_clip(proj, clip_id, side, new_value, obj=None):
    """side='start'：改起点（联动 src_in）；side='end'：改终点。
    new_value 是**时间轴坐标**（秒）。两端都保持素材偏移合法。

    v3.11.13：`obj` 可选，按对象身份定位（id 重复时避免 trim 错 clip）。"""
    tr, c = find_clip(proj, clip_id, obj=obj)
    if c is None: return False, "clip 不存在"
    if tr.get("locked"): return False, "轨道已锁定"
    v = round(max(0.0, float(new_value)), 3)
    if side == "start":
        d = v - c["start"]                      # >0 左端右移，<0 左扩
        new_in = c["src_in"] + d                # image 恒回 0
        if c["source"]["kind"] == "image": new_in = 0.0
        if new_in < -EPS: return False, "不能拖到 0 之前"
        new_dur = c["dur"] - d
        if new_dur < MIN_DUR - EPS: return False, "trim 后太短"
        if not _src_limit_ok(c, max(0.0, new_in), new_dur): return False, "超出素材长度"
        if _clash(proj, tr, v, new_dur, exclude_id=clip_id,
                  exclude_obj=c): return False, "与邻接 clip 重叠"
        c["start"], c["src_in"], c["dur"] = v, round(max(0.0, new_in), 3), new_dur
        return True, ""
    elif side == "end":
        new_dur = v - c["start"]
        if new_dur < MIN_DUR - EPS: return False, "trim 后太短"
        if not _src_limit_ok(c, c["src_in"], new_dur): return False, "超出素材长度"
        if _clash(proj, tr, c["start"], new_dur, exclude_id=clip_id,
                  exclude_obj=c):
            return False, "与邻接 clip 重叠"
        c["dur"] = round(new_dur, 3)
        return True, ""
    return False, "side 必须是 start/end"


def split_clip(proj, clip_id, t):
    """在时间轴 t 处切成两段。t 必须严格在 clip 内部。返回 (ok, msg, 右段id)。"""
    tr, c = find_clip(proj, clip_id)
    if c is None: return False, "clip 不存在", None
    if tr.get("locked"): return False, "轨道已锁定", None
    left = t - c["start"]
    right = clip_end(c) - t
    if left < MIN_DUR - EPS or right < MIN_DUR - EPS: return False, "切分后片段太短", None
    # v3.7.0：puppet（立绘）与 image 一样没有「素材内部时间」——立绘动画
    # 按 clip 相对时间走，src_in 对该类源无意义。原来只放过 image，切立绘
    # clip 时右段被塞进 src_in = 左段时长（实测 c21 切段后 30.4/44.4），
    # 渲染取 t-src_in 时把 L2D 相位推歪，口型网格整段错位（覆盖率 0%）。
    static_src = c["source"]["kind"] in ("image", "puppet")
    if not static_src and not _src_limit_ok(c, c["src_in"] + left, right):
        return False, "超出素材长度", None
    right_clip = new_clip(c["source"], t, right,
                          src_in=(0.0 if static_src else c["src_in"] + left),
                          clip_id=next_clip_id(proj))
    right_clip["layout"] = copy.deepcopy(c["layout"]) if "layout" in c \
        else default_layout()          # 切分两半是同一画面区域：布局继承
    c["dur"] = round(left, 3)
    i = tr["clips"].index(c)
    tr["clips"].insert(i + 1, right_clip)
    return True, "", right_clip["id"]


def delete_range(proj, t0, t1):
    """剪映「删除选中」简化版：把 [t0,t1) 覆盖部分从 clip 上抠掉
    （两侧留头尾则一分为二）。第一阶段供工具栏删除按钮用。"""
    if t1 - t0 < MIN_DUR - EPS: return 0
    n = 0
    for tr in _tracks_of(proj):
        if tr.get("locked"): continue
        out = []
        for c in list(tr["clips"]):
            if not _overlap(c["start"], clip_end(c), t0, t1):
                out.append(c)
                continue
            n += 1
            pre = t0 - c["start"]
            post = clip_end(c) - t1
            if pre >= MIN_DUR - EPS:
                c["dur"] = round(pre, 3)
                out.append(c)
            if post >= MIN_DUR - EPS:
                # 右段：起点 t1，素材偏移 = 原 src_in + 被抠掉的左段时长
                # （puppet/image 无素材内部时间，见 split_clip 同款说明）
                rc = new_clip(c["source"], t1, post,
                              src_in=(0.0 if c["source"]["kind"] in ("image", "puppet")
                                      else max(0.0, c["src_in"] + (t1 - c["start"]))),
                              clip_id=next_clip_id(proj))
                if "layout" in c:               # 布局同 split：继承
                    rc["layout"] = copy.deepcopy(c["layout"])
                out.append(rc)
        tr["clips"] = out
    return n


def clone_project(proj):
    return copy.deepcopy(proj)


# ---------------- 序列化 / 校验 ----------------
_KINDS = ("image", "video", "puppet", "audio")

# v3.8.3：sanitize 期间收集的「puppet 路径形态错误」告警。
# 为什么用模块级列表而不是返回值：sanitize_project 的签名与返回结构被
# 几百处调用方依赖，动它会牵连全身。这个表只增不改，调用方**可选**去读，
# 不读也不影响既有行为（零回归）。
_puppet_path_warnings = []


def puppet_path_warnings(clear=False):
    """取 puppet 路径形态告警（见 puppet_path_problem）。

    每次 sanitize_project / _sanitize_clip 会把新发现的记进来；
    clear=True 取走后清空（调用方通常在开始一次载入/保存前清）。
    """
    global _puppet_path_warnings
    rows = list(_puppet_path_warnings)
    if clear:
        _puppet_path_warnings = []
    return rows


def clear_puppet_path_warnings():
    global _puppet_path_warnings
    _puppet_path_warnings = []


# v3.8.3：被 sanitize 丢弃的 motion/expression 值（见 _sanitize_preset）。
# 同样是「只增不改、调用方可选去读」，不读也零影响。
_preset_warnings = []


def preset_warnings(clear=False):
    """取「无效 motion/expression 键」告警，按出现次数降序。

    clear=True 取走后清空。每条 {"value": 键名, "n": 出现次数}。
    """
    global _preset_warnings
    agg = {}
    for r in _preset_warnings:
        v = str(r.get("value") or "")
        if not v: continue
        agg[v] = agg.get(v, 0) + int(r.get("n") or 1)
    if clear:
        _preset_warnings = []
    rows = [{"value": k, "n": v} for k, v in agg.items()]
    rows.sort(key=lambda x: -x["n"])
    return rows


def clear_preset_warnings():
    global _preset_warnings
    _preset_warnings = []


# ---------------- v3.8.3：motion/expression 存在性体检 ----------------
#
# 为什么不能靠 sanitize 拦：`_cubism_key_ok` **故意放行**「含 / 的前缀式键」
# （`anon/nf01`）—— 因为素材库里确有大批模型用这种形态，而表里查不到时
# 宁可放过也不能误杀真实动作（误杀的后果是「人物全都不动」，更糟）。
# 所以 `anon/nf01` 能顺利通过 sanitize、存进工程，然后**渲染时静默无效**。
#
# 剧本创作会话实测：它把动作名当表情名用（anon/nf01 是动作不是表情），
# 20 处无效键，保存不报错、渲染不报错，直到导出发现表情不对才回头查。
#
# 这里加一个**只读、不阻断**的体检：拿工程里实际用到的键去 catalog 比对，
# 不在里面的列出来给用户看。不改数据、不改 sanitize 行为（零回归）。


def audit_presets(proj, aid=None):
    """体检工程里 motion/expression 键是否真的存在于 catalog。

    返回 {"ok": bool, "bad_motion": [...], "bad_expression": [...],
          "checked": int, "skipped": bool}
    每条形如 {"clip": "c1", "value": "anon/nf01", "track": "FIG-anon"}。

    **纯只读**：不改 proj、不抛异常。catalog 拿不到时 skipped=True。
    这是给 UI「保存时提示」和联动命令用的，不参与渲染决策。
    """
    out = {"ok": True, "bad_motion": [], "bad_expression": [],
           "checked": 0, "skipped": False}
    try:
        if _MT is None:
            out["skipped"] = True
            return out
        mot = set(_MT.motion_ids())
        expr = set(_MT.expression_ids())
        if not mot and not expr:
            out["skipped"] = True
            return out
        view = act_view(proj, aid) if aid is not None else proj
        tracks = view.get("tracks") or []
    except Exception:
        out["skipped"] = True
        return out

    for tr in tracks:
        if not isinstance(tr, dict): continue
        tname = str(tr.get("name") or "")
        for c in (tr.get("clips") or []):
            if not isinstance(c, dict): continue
            out["checked"] += 1
            mv = str(c.get("motion") or "")
            ex = str(c.get("expression") or "")
            # 只在 catalog 非空的那一类上比对，避免半截表误伤
            if mv and mot and mv not in mot:
                out["bad_motion"].append(
                    {"clip": str(c.get("id") or ""), "value": mv,
                     "track": tname})
            if ex and expr and ex not in expr:
                out["bad_expression"].append(
                    {"clip": str(c.get("id") or ""), "value": ex,
                     "track": tname})
    out["ok"] = not (out["bad_motion"] or out["bad_expression"])
    return out


def audit_presets_text(proj, aid=None, limit=5):
    """体检结果的一句话摘要（给 toast / 联动回包用）；没问题返回 ""。"""
    r = audit_presets(proj, aid)
    if r.get("skipped") or r.get("ok"):
        return ""
    parts = []
    bm, be = r["bad_motion"], r["bad_expression"]
    if bm:
        head = "、".join(x["value"] for x in bm[:limit])
        more = "" if len(bm) <= limit else " 等 %d 个" % len(bm)
        parts.append("%d 个动作键无效（%s%s）" % (len(bm), head, more))
    if be:
        head = "、".join(x["value"] for x in be[:limit])
        more = "" if len(be) <= limit else " 等 %d 个" % len(be)
        parts.append("%d 个表情键无效（%s%s）" % (len(be), head, more))
    return "；".join(parts)


def puppet_path_problem(path):
    """检查 puppet 源路径是否可用；有问题返回人话说明，正常返回 ""。

    v3.8.3（剧本创作会话实测报告驱动）：立绘 clip 的 `source.path` 必须是
    **模型目录**，不能是 `model.json` 文件。传文件名时 `PuppetSource` 会拼出
        .../school_winter-2023/model.json/layers_meta.json
    这种永远不存在的路径，然后抛 ValueError；而取帧处原本 `except: continue`
    把它吞掉了 —— 结果就是**数据全对、画面全空、零报错**。

    实测代价：报告方花了 1 个多小时才定位（110 条立绘 clip 全是错的）。

    这里把「不可能成功的形态」提前判出来，让错误第一时间暴露。
    判定故意保守 —— 只拦**确定没用**的形态，不猜别的：
      · 以 .json 结尾           -> PuppetSource 的每条分支都拼不出来
      · 以 model.json 结尾      -> 同上（最常见的那种写错）
    返回空串表示「形态上没问题」（目录存不存在由调用方另行判断，
    因为工程可能从别的机器拷来、素材库还没挂上）。
    """
    p = str(path or "").strip()
    if not p:
        return ""
    low = p.lower().replace("\\", "/").rstrip("/")
    if low.endswith(".json"):
        return ("puppet 的 path 要传**模型目录**，不是 model.json 文件：%s\n"
                "（传文件名会拼出 model.json/layers_meta.json，永远不存在）"
                % p)
    return ""


def _num(x, dft=0.0):
    try:
        v = float(x)
        return v if v == v and abs(v) != float("inf") else dft   # nan/inf 回退
    except (TypeError, ValueError):
        return dft


def _sanitize_fig_blend(obj):
    """立绘边界淡入参数（**已废弃**，v3.7.12）。仅为兼容旧工程读入。

    v3.7.12 用户明确要求「只对场景做过渡动画，人物不做」—— 立绘的
    clip 边界交叉淡入（fig_blend_plan/blend_frame）已整体移除，
    这两个键**不再有任何效果**。保留 sanitize 只是把旧工程里的
    键值原样吞掉（load→save 零 diff），避免 save 时冒出新键；
    新代码不要再读它们。
    """
    if not isinstance(obj, dict): return None
    out = {}
    for k in ("fig_blend_ms", "fig_enter_ms"):
        if k not in obj: continue
        v = _num(obj.get(k), -1.0)
        if v < 0: continue
        out[k] = int(max(0, min(2000, v)))
    return out or None


def _sanitize_bg_transition(raw):
    """背景转场载体（工程级，视频导出专用）。返回 dict 或 None。

    v3.7.1/v3.7.2：与 _sanitize_transition（WebGAL 引擎转场）是两套东西 ——
    这个只在**视频导出**里生效（背景层交叉/黑场/滑入/推拉/模糊/冲击波）。
    None = 未设置 -> 导出零介入，老工程逐像素不变。

    形态：{"kind", "duration_ms", "slide_dir", "name", "video_kind", "at"}
    """
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    # v3.7.8：允许 "none" 落盘。UI 的「背景转场：关」现在写的是
    # {"kind":"none"}（而不是删键），这里若把它当脏值丢掉，键会消失，
    # 于是 bg_transition.config() 又回退去读 transition.video_kind，
    # 「关掉转场」保存重开后变成「又开了交叉渐变」。
    # v3.7.16：移除 "black"（黑场已整体下线，见 bg_transition 模块头）。
    if kind not in ("none", "crossfade", "slide", "zoom", "blur",
                    "shockwave"):
        return None
    try:
        dur = int(_num(raw.get("duration_ms"), 600.0))
    except Exception:
        dur = 600
    dur = max(50, min(5000, dur))
    out = {"kind": kind, "duration_ms": dur,
           "at": str(raw.get("at") or "clip")}
    sdir = str(raw.get("slide_dir") or "").strip().lower()
    if sdir in ("left", "right", "bottom", "top"):
        out["slide_dir"] = sdir
    nm = str(raw.get("name") or "")
    if nm:
        out["name"] = nm
    vk = str(raw.get("video_kind") or "").strip().lower()
    if vk:
        out["video_kind"] = vk
    return out


def _sanitize_bgm_fade(raw):
    """BGM 淡入淡出（工程级）。返回 dict 或 None。

    只作用于 BGM/音乐轨（不碰配音）。单位毫秒，夹到 [0, 10000]。

    v3.7.16：**{0,0} 必须保留**（不能当"未设置"丢掉）。旧实现两值都为 0
    就返回 None，于是「我想明确关掉淡入淡出」写 {fade_in:0, fade_out:0}
    会被丢掉，工程又继承工程级默认 —— 用户只能写 1ms 绕过（听感等于无，
    但数据是脏的）。现在：
      · 键**存在**（哪怕值是 0）-> 保留，0 = 明确关闭
      · 键**不存在**（整个 dict 没有 fade_in/fade_out）-> None（未设置）
    淡入/淡出**各自独立**：只有 fade_in 键时，fade_out 缺省 0。
    """
    if not isinstance(raw, dict):
        return None
    has_in = "fade_in" in raw
    has_out = "fade_out" in raw
    if not has_in and not has_out:
        return None            # 完全没有 fade 键 = 未设置
    fi = int(max(0.0, min(10000.0, _num(raw.get("fade_in"), 0.0)))) \
        if has_in else 0
    fo = int(max(0.0, min(10000.0, _num(raw.get("fade_out"), 0.0)))) \
        if has_out else 0
    return {"fade_in": fi, "fade_out": fo}


def _sanitize_transition(raw):
    """转场载体（工程级，全片统一）。返回规范化 dict 或 None。

    None = 未设置 -> 导出走默认淡入淡出（enter/exit），与历史逐字节一致。
    dict 形态见 transitions.to_proj_transition。校验：
      · enter/exit 必须是引擎动画表里的名字（脏名退回默认 enter/exit，
        绝不让导出插一条引擎不认识的动画）
      · duration_ms 夹到 [0, 5000]
      · 「无转场」（enter/exit 皆空）合法，导出据此不插 setTransition
    """
    if not isinstance(raw, dict): return None
    enter = str(raw.get("enter") or "")
    exit_ = str(raw.get("exit") or "")
    try:
        import transitions as TR
    except Exception:
        TR = None
    # 引擎表校验：任一脏名 -> 整体退回默认（None），保守不写坏指令
    if TR is not None:
        if enter and not TR.valid_anim(enter): enter = ""
        if exit_ and not TR.valid_anim(exit_): exit_ = ""
    dur = _num(raw.get("duration_ms"), 300.0)
    dur = int(max(0, min(5000, dur)))
    name = str(raw.get("name") or "")
    vkind = str(raw.get("video_kind") or "fade")
    sdir = str(raw.get("slide_dir") or "")
    # 硬切（无转场）：enter/exit 都空，保留这个明确意图（区别于 None 默认）
    if not enter and not exit_:
        return {"name": name or "无转场", "enter": "", "exit": "",
                "duration_ms": 0, "video_kind": vkind, "slide_dir": ""}
    return {"name": name, "enter": enter, "exit": exit_,
            "duration_ms": dur, "video_kind": vkind, "slide_dir": sdir}


def _sanitize_effects(raw):
    """画面特效载体 effects=[{t,cmd}]（v3.5）。

    为什么需要：提示词包教 AI 用 `setTransform` 滤镜后，导入端若把整条
    指令当台词吞掉，玩家会看到一大串 JSON（实测 bug）。丢掉又会让
    「导入 → 导出」这条链路**静默丢失 AI 写的全部滤镜**。
    所以按时刻存原指令，导出时按时刻 emit 回真实指令。

    校验：t 为有限浮点 >=0；cmd 必须是 str 且首 token 属于
    `setTransform` / `setTempAnimation` / `setFocus` / `setLayer` / `setBlur`
    （白名单，防脏值被执行）。脏项丢弃。

    ★ 2026-12-25：**白名单补 `setLayer` / `setBlur`**（第十话高潮特写：
    图层前置 + 槽位附加虚化）。同 setFocus 的坑——load_dir / 重启时
    sanitize 会把不在白名单里的指令整条丢掉（实测 89 条里 6 条 setLayer
    + 10 条 setBlur 被删，只剩 73 条，预览/导出看不到图层与聚焦）。
    setBlur 的参数体是 JSON 对象 `{"blur":9.0}`，与下方 body[0] in "{["
    的对象/数组校验兼容。

    ★ 2026-12-20：**白名单补 `setFocus`**（镜头聚焦 / 景深）。
    原来只有 setTransform / setTempAnimation —— `focus.set` 写进
    proj["effects"] 的 setFocus 指令一经过 sanitize（load_dir /
    app.open_project / 重启）就被整条丢掉，景深配置随之消失。
    实测：12-20 19:36 备份 9 条 setFocus -> sanitize 后 0 条。
    """
    out = []
    if not isinstance(raw, list): return out
    for it in raw:
        if not isinstance(it, dict): continue
        t = _num(it.get("t"), -1.0)
        cmd = it.get("cmd")
        if t < 0 or not isinstance(cmd, str): continue
        s = cmd.strip().rstrip(";").strip()
        if not s or ":" not in s: continue
        head, _, body = s.partition(":")
        head = head.strip()
        if head not in ("setTransform", "setTempAnimation", "setFocus",
                        "setLayer", "setBlur"): continue
        body = body.strip()
        # 参数体必须像样：setTransform 要求是 JSON 对象；
        # setTempAnimation 要求是 JSON 数组。空的/乱写的一律丢
        # （否则导出时会把脏指令原样吐给引擎）。
        if not body or body[0] not in "{[": continue
        out.append({"t": round(t, 3), "cmd": s})
    return out


def _sanitize_comments(raw):
    """工程级注释载体 comments=[{t,text}]（I3/task-67）：导入端 `//` 与
    `;xxx;` 注释行内容保留，导出端转合法 `;xxx;`。脏项丢弃，绝不抛。"""
    out = []
    if not isinstance(raw, list): return out
    for it in raw:
        if not isinstance(it, dict): continue
        t = _num(it.get("t"), -1.0)
        text = it.get("text")
        if t < 0 or not isinstance(text, str) or not text.strip(): continue
        out.append({"t": round(t, 3), "text": text.strip()})
    return out


def _sanitize_voice(raw):
    """台词级语音引用透传校验。

    形态（v3.6.2 后，需求「语音轴与角色台词轴相对齐」）：
        voice = {"path": "vocal/xxx.wav",      # 相对工程目录
                 "dur": 1.94,                  # 实测音频时长（秒）
                 "voice": "MyGO_千早爱音_v2pp", # 用的音色（可空）
                 "text": "你好",                # 合成时的文本（可空）
                 "detach": False,              # 是否脱离台词独立定位
                 "t": None}                    # detach 时的绝对起始时刻

    **detach 语义**（时间轴语音轨「默认跟台词，可解锁」）：
      detach=False（默认）—— 语音 clip 的起点 = 台词行的 t，实时算。
        拖语音 clip 等于拖台词（改 dialogue[i].t），永远对齐。
      detach=True        —— 语音有自己的 t，可偏离台词。用于「旁白提前」
        「台词前奏」这类精细演出。此时改台词 t 不再影响语音。

    只强制 path 与非负 dur —— 其余是**元信息**，缺失不该让整条台词被拒。
    脏值只丢字段不丢台词（与 motion/expression 同款）。
    """
    if not isinstance(raw, dict):
        return None
    path = raw.get("path")
    if not isinstance(path, str) or not path.strip():
        return None
    out = {"path": path.strip()}
    dur = _num(raw.get("dur"), -1.0)
    if dur >= 0:
        out["dur"] = round(dur, 3)
    for k in ("voice", "text"):
        v = raw.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = v
    if raw.get("mute") is True:
        out["mute"] = True
    # detach：只有显式 True 才脱离。脏值一律当 False（保守：保持跟台词）
    if raw.get("detach") is True:
        out["detach"] = True
        t = _num(raw.get("t"), -1.0)
        if t >= 0:
            out["t"] = round(t, 3)
        else:
            # 声明了 detach 却没给 t —— 不认这个 detach（否则语音无处安放）
            out.pop("detach", None)
    return out


def _sanitize_dialogue(raw):
    """台词表 dialogue：逐项校验 t/dur 浮点 >=0、who/text 字符串；脏项丢弃。

    A4：WebGAL 导出与舞台字幕共用。缺省/非 list 一律 []，绝不抛。
    H2a（task-47）：条目可选 motion/expression（台词级动作表情），复用
    _motion_value_ok 校验（motion_table id 或 Cubism 键名形态）；**脏值
    只丢字段不丢台词**。
    """
    out = []
    if not isinstance(raw, list): return out
    for it in raw:
        if not isinstance(it, dict): continue
        t = _num(it.get("t"), -1.0)
        dur = _num(it.get("dur"), -1.0)
        if t < 0 or dur < 0: continue
        who, text = it.get("who"), it.get("text")
        if not isinstance(who, str) or not isinstance(text, str): continue
        ent = {"t": round(t, 3), "dur": round(dur, 3),
               "who": who, "text": text}
        mv = _sanitize_preset(it.get("motion"),
                              lambda: _MT.motion_ids())
        ex = _sanitize_preset(it.get("expression"),
                              lambda: _MT.expression_ids())
        if mv: ent["motion"] = mv
        if ex: ent["expression"] = ex
        vc = _sanitize_voice(it.get("voice"))
        if vc: ent["voice"] = vc
        out.append(ent)
    return out


def _sanitize_tracks(tracks, proj_for_id, seen_clip_ids=None):
    """校验一组轨道（sanitize 内部共用：v1 顶层与 v2 每幕）。

    `seen_clip_ids`（可选 set）：**跨幕共享**的 clip id 集合。v2 多幕时由
    调用方传入同一个 set，保证「clip id 全工程唯一」（`next_clip_id` 的
    docstring 明确要求跨幕不重名——导出/remote 用 clip id 全局定位，跨幕
    撞 id 会串幕）。不传（v1 单幕）则内部自建。

    ★ v3.11.15：**clip id 去重真正生效 + 与轨道 id 命名空间分离**

    原来有两个缺陷（2026-12-13 实测确认）：

    ① **clip id 从未被去重**。这里把 `seen_ids` 当成 clip id 集合传给
       `_sanitize_clip(seen_clip_ids=...)`，但**从未把 clip id 加进去** ——
       传的是「已知轨道 id」。于是两条 clip 都叫 "c1" 时原样保留
       （实测 `['c1','c1']`）。`_sanitize_clip` 里那句「让调用方后面重排」
       指的是这里，但这里没做。

    ② **clip id 与轨道 id 撞名会被误判重复**。因为共用同一个集合，
       clip 的 id 恰好等于某轨道 id（如都叫 "v1"）时被清成 `''`，
       且同样是「只清不重排」—— 结果是脏 id（实测 `['']`），
       比原来的重名更糟：空 id 无法按 id 定位。

    现在：轨道 id 与 clip id 分成两个集合；clip id 缺失/重复时按
    `next_clip_id` 同一口径重排（`c<最小可用编号>`）。
    """
    out = []
    if not isinstance(tracks, list): return out
    seen_track_ids = set()
    # clip id 集合：v1 内部自建；v2 由调用方跨幕共享（保证全工程唯一）。
    if seen_clip_ids is None:
        seen_clip_ids = set()

    def _fresh_clip_id():
        n = 1
        while ("c%d" % n) in seen_clip_ids:
            n += 1
        return "c%d" % n

    for tr in tracks:
        if not isinstance(tr, dict) or tr.get("kind") not in ("video", "audio"):
            continue
        tid = str(tr.get("id") or "")
        if not tid or tid in seen_track_ids:
            # 冲突/缺失：按同类已用编号重排（别丢轨）
            p = "v" if tr["kind"] == "video" else "a"
            n = 1
            used = {t["id"] for t in out}
            while ("%s%d" % (p, n)) in used:
                n += 1
            tid = "%s%d" % (p, n)
        seen_track_ids.add(tid)
        clips = []
        for c in (tr.get("clips") or []):
            # 只把**clip id** 传进去（不再混用轨道 id 集合）
            cc = _sanitize_clip(c, seen_clip_ids=seen_clip_ids)
            if not cc: continue
            # 重排：空 id 或撞重复 -> 分配新编号
            cid = str(cc.get("id") or "")
            if not cid or cid in seen_clip_ids:
                cid = _fresh_clip_id()
                cc["id"] = cid
            seen_clip_ids.add(cid)
            clips.append(cc)
        _rec = {
            "id": tid, "kind": tr["kind"],
            "name": str(tr.get("name") or tid),
            "hidden": bool(tr.get("hidden", False)),
            "locked": bool(tr.get("locked", False)),
            "clips": clips}
        # ★ 2026-12-20：**轨道深度必须透传**（3D 视差 / 景深依赖它）。
        #
        # 原来这里只抄 id/kind/name/hidden/locked/clips —— `depth` 被丢了。
        # 于是任何一次「加载 → 保存」（load_dir / app.open_project / 重启）
        # 都会把 track.depth 抹掉：实测 8话 12-19 18:11 备份还有
        # depth（BG 0.0 / FIG 0.9），12-20 19:36 备份里就没了，
        # 景深随之失效（`focus.blur_for` 要求 depth 非 None）。
        _dep = tr.get("depth")
        if _dep is not None and not isinstance(_dep, bool):
            try:
                _depv = float(_dep)
            except (TypeError, ValueError):
                _depv = None
            if _depv is not None:
                _rec["depth"] = max(0.0, min(1.0, _depv))
                if tr.get("depth_scale") is True:
                    _rec["depth_scale"] = True
        out.append(_rec)
    return out


def _sanitize_str_list(raw, limit=0):
    """option.set 清洗：契约形态 = 字符串列表（形如 ["met=true", "route=x"]）。

    F2-L2/L3 补丁：**同时接受单个字符串**（"met=true;route=x"）——导入端从
    WebGAL 脚本里拿到的是分号串，直接写进来；旧实现只认 list，字符串会被
    silently 洗成 []（实测 bug：伪幕吸收的 option.set 全部丢失）。
    字符串按未转义分号切分后逐条清洗，语义与列表形态一致。"""
    items = []
    if isinstance(raw, list): items = raw
    elif isinstance(raw, str): items = [x for x in raw.split(";") if x is not None]
    out = []
    for x in items:
        if isinstance(x, str) and x.strip():
            s = x.strip()[:200]
            if limit and len(out) >= limit: break
            out.append(s)
    return out


def _sanitize_choices(raw, act_aids, warn=None):
    """F2-L1 §2.2：choices 清洗（上限/悬空引用容错，绝不抛）。"""
    out = []
    for ch in (raw if isinstance(raw, list) else []):
        if not isinstance(ch, dict): continue
        if len(out) >= MAX_CHOICES_PER_ACT: break
        cid = str(ch.get("cid") or "")
        if not cid: cid = next_id("c", [c["cid"] for c in out])
        t = ch.get("t")
        try:
            t = None if t is None else round(max(0.0, float(t)), 3)
        except (TypeError, ValueError):
            t = None
        opts = []
        for o in (ch.get("options") or []):
            if not isinstance(o, dict): continue
            if len(opts) >= MAX_OPTIONS_PER_CHOICE: break
            text = str(o.get("text") or "").strip()[:100]
            if not text: continue
            tgt = o.get("target")
            tgt = str(tgt) if tgt else None
            if tgt and act_aids and tgt not in act_aids:
                # 悬空引用：保留原名（往返保真），但标记
                if warn is not None: warn.append("选项「%s」目标幕不存在: %s" % (text, tgt))
            opt = {"text": text, "target": tgt,
                   "set": _sanitize_str_list(o.get("set"), 8),
                   "when": (str(o.get("when")).strip()[:120]
                            if o.get("when") else None)}
            opts.append(opt)
        out.append({"cid": cid, "t": t,
                    "prompt": (str(ch.get("prompt")).strip()[:200]
                               if ch.get("prompt") else None),
                    "options": opts})
    return out


def _sanitize_jumps(raw, act_aids, warn=None):
    """F2-L1 §2.2：jumps 清洗。"""
    out = []
    for j in (raw if isinstance(raw, list) else []):
        if not isinstance(j, dict): continue
        try:
            t = round(max(0.0, float(j.get("t"))), 3)
        except (TypeError, ValueError):
            continue
        when = str(j.get("when") or "").strip()[:200]
        if not when: continue
        tgt = j.get("target")
        tgt = str(tgt) if tgt else None
        if tgt and act_aids and tgt not in act_aids and warn is not None:
            warn.append("跳转目标幕不存在: %s" % tgt)
        out.append({"jid": str(j.get("jid") or next_id("j", [x["jid"]
                                                            for x in out])),
                    "t": t, "when": when, "target": tgt})
    return out


def _sanitize_vars(raw):
    """F2-L1：变量声明清洗 [{name, default}]。"""
    out = []
    for v in (raw if isinstance(raw, list) else []):
        if not isinstance(v, dict): continue
        name = str(v.get("name") or "").strip()
        if not name or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name): continue
        out.append({"name": name, "default": v.get("default", 0)})
    return out


def sanitize_project(obj, warn=None):
    """脏文件容错：逐字段校验 + 补默认。不合法返回 None。

    F2-L1：支持两种形状读入——
    - v1（无 acts）：顶层 tracks/dialogue 校验后**保持 v1 形状输出**
      （零破坏：既有全部测试与消费方行为全等）
    - v2（有 acts）：逐幕校验，输出 v2

    warn（可选 list）：收集容错警告（悬空分支引用等）。"""
    if not isinstance(obj, dict) or obj.get("type") != PROJECT_TYPE: return None
    # 画布参数：脏值/越界一律回默认（宽容，别因一个坏字段拒整个工程）
    w = int(_num(obj.get("width"), 1920))
    h = int(_num(obj.get("height"), 1080))
    fps = _num(obj.get("fps"), 30.0)
    if not (16 <= w <= 7680): w = 1920
    if not (16 <= h <= 7680): h = 1080
    if not (1 <= fps <= 240): fps = 30.0

    acts_raw = obj.get("acts")
    if isinstance(acts_raw, list) and acts_raw:
        # ---------- v2 多幕 ----------
        proj = {"type": PROJECT_TYPE, "version": PROJECT_VERSION,
                "width": w, "height": h, "fps": fps,
                "vars": _sanitize_vars(obj.get("vars")), "acts": []}
        # 先定 aid 集合（choices/jumps 悬空校验需要）
        aids, seen = [], set()
        for i, a in enumerate(acts_raw):
            if not isinstance(a, dict): continue
            aid = str(a.get("aid") or "")
            if not aid or aid in seen:
                aid = "a%d" % (i + 1)
                while aid in seen:
                    aid += "_"
            seen.add(aid)
            aids.append((aid, a))
        act_aids = [x[0] for x in aids]
        # ★ v3.11.15：跨幕共享 clip id 集合，保证「clip id 全工程唯一」
        _seen_clip_ids = set()
        for aid, a in aids:
            act = {"aid": aid, "name": str(a.get("name") or aid),
                   "tracks": _sanitize_tracks(a.get("tracks"), proj,
                                              seen_clip_ids=_seen_clip_ids),
                   "dialogue": _sanitize_dialogue(a.get("dialogue")),
                   "choices": _sanitize_choices(a.get("choices"), act_aids, warn),
                   "jumps": _sanitize_jumps(a.get("jumps"), act_aids, warn),
                   "next": (str(a["next"]) if a.get("next") else None)}
            if not act["tracks"]: act["tracks"] = new_act()["tracks"]
            if "comments" in a: act["comments"] = _sanitize_comments(a.get("comments"))
            if "effects" in a: act["effects"] = _sanitize_effects(a.get("effects"))
            if act["next"] and act["next"] not in act_aids and warn is not None:
                warn.append("续幕目标不存在: %s" % act["next"])
            proj["acts"].append(act)
        if not proj["acts"]: return None
        _tr = _sanitize_transition(obj.get("transition"))
        if _tr is not None: proj["transition"] = _tr      # 工程级转场（未设不写键，老工程零 diff）
        _bt = _sanitize_bg_transition(obj.get("bg_transition"))
        if _bt is not None: proj["bg_transition"] = _bt   # 背景转场（视频导出生效）
        _bf = _sanitize_bgm_fade(obj.get("bgm_fade"))
        if _bf is not None: proj["bgm_fade"] = _bf        # BGM 淡入淡出
        _pb = _sanitize_fig_blend(obj)
        if _pb: proj.update(_pb)                          # 立绘边界淡入（同上）
        return proj

    # ---------- v1 单幕（原行为逐字节保留）----------
    tracks = obj.get("tracks")
    if not isinstance(tracks, list): return None
    proj = {"type": PROJECT_TYPE, "version": 1, "width": w, "height": h,
            "fps": fps, "tracks": _sanitize_tracks(tracks, None)}
    if not proj["tracks"]: proj["tracks"] = new_project()["tracks"]     # 至少保证有默认双轨
    # A4：台词表（WebGAL 导出与舞台字幕共用）
    proj["dialogue"] = _sanitize_dialogue(obj.get("dialogue"))
    # I3（task-67）：工程级注释载体（导入保留 → 导出转合法语法）
    proj["comments"] = _sanitize_comments(obj.get("comments"))
    # v3.5：画面特效载体（导入保留 → 导出 emit 成真实 setTransform 指令）
    proj["effects"] = _sanitize_effects(obj.get("effects"))
    _tr = _sanitize_transition(obj.get("transition"))
    if _tr is not None: proj["transition"] = _tr      # 工程级转场（未设不写键，老工程零 diff）
    _bt = _sanitize_bg_transition(obj.get("bg_transition"))
    if _bt is not None: proj["bg_transition"] = _bt   # 背景转场（视频导出生效，未设不写键）
    _bf = _sanitize_bgm_fade(obj.get("bgm_fade"))
    if _bf is not None: proj["bgm_fade"] = _bf        # BGM 淡入淡出（同上）
    _pb = _sanitize_fig_blend(obj)
    if _pb: proj.update(_pb)                          # fig_blend_ms/fig_enter_ms（同上：未设不写键）
    return proj


# G5（task-46）：Cubism 动作/表情键名形态（`角色/动作` 命名空间形态）。
# 自检规则，不依赖 motion_table：含 "/"、长度≤64、无空白/分号/引号/冒号。
_CUBISM_KEY_BAD_RE = re.compile(r"[\s;:\"']")


_LIB_MOTION_KEYS = None       # 素材库实有键名集合（惰性构建，进程级缓存）
_LIB_KEYS_STAMP = None


def _lib_motion_keys():
    """素材库里真实存在的 motion/expression 键名（含**裸键**）。

    为什么需要：2026-11-17 并入的改模整合包里，大批模型用裸键
    （`idle01` / `kime01` …，model.json 的键名本身就是裸的），而
    motion_table 的 id 全是 `anon/idle01` 这种前缀式。只用表内 id 判定
    会把裸键当脏值清掉（用户可见：导出游戏人物没动作）。

    判定要既放行真实键、又挡住编造值，所以额外读一次素材库 model.json
    的键名做白名单扩展。读 97~138 个 model.json 约几十毫秒，用 (路径,
    mtime, size) 戳缓存，避免每次 sanitize 都重扫。

    素材库不存在/读失败 -> 返回空集（退回纯形态判定，不阻断任何操作）。
    """
    global _LIB_MOTION_KEYS, _LIB_KEYS_STAMP
    try:
        lib = os.environ.get("MUPPET_ASSET_LIBRARY") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "webgal_games", "asset_library")
        fig = os.path.join(lib, "figure")
        if not os.path.isdir(fig): return _LIB_MOTION_KEYS or set()
        # 戳：figure 目录的 mtime + 子项数量（新增/删除素材会变）
        st = os.stat(fig)
        stamp = (st.st_mtime, len(os.listdir(fig)))
        if _LIB_MOTION_KEYS is not None and _LIB_KEYS_STAMP == stamp:
            return _LIB_MOTION_KEYS
        keys = set()
        import json as _json
        for role in os.listdir(fig):
            rd = os.path.join(fig, role)
            if not os.path.isdir(rd): continue
            for cos in os.listdir(rd):
                p = os.path.join(rd, cos, "model.json")
                if not os.path.isfile(p): continue
                try:
                    o = _json.load(open(p, encoding="utf-8"))
                except Exception:
                    continue
                mo = o.get("motions")
                if isinstance(mo, dict): keys |= {str(k) for k in mo}
                elif isinstance(mo, list):
                    keys |= {str(x.get("name")) for x in mo
                             if isinstance(x, dict) and x.get("name")}
                ex = o.get("expressions")
                if isinstance(ex, dict): keys |= {str(k) for k in ex}
                elif isinstance(ex, list):
                    keys |= {str(x.get("name")) for x in ex
                             if isinstance(x, dict) and x.get("name")}
        _LIB_MOTION_KEYS = keys
        _LIB_KEYS_STAMP = stamp
        return keys
    except Exception:
        return _LIB_MOTION_KEYS or set()


def _cubism_key_ok(v):
    """值是否是**真实可用**的 Cubism 键名。

    v3.5.13 修（用户实报「导出的游戏里人物都没动作」）：
    原先要求值里必须含 "/"（`anon/idle01` 前缀式）。但 2026-11-17 并入
    素材库的改模整合包里，大批模型用**裸键**（`idle01`/`kime01`…），
    于是 `_sanitize_preset` 把它们判成脏值清掉 —— 导入 48 条 motion
    全灭，导出脚本一个 `-motion` 都不写。

    现在的判据（任一成立即放行）：
      1) 形如 `anon/idle01`（含 "/"，无非法字符）
      2) 命中**素材库实有键名**（裸键 `kime01` 在这里通过）
      素材库读不到时（未装/路径异常）退回「纯标识符形态」兜底，
      否则合法裸键会被误杀——宁可放过一个编造值，也不能把真实动作清空
      （后者的用户可见后果是「人物全都不动」）。
      脏值（空白/分号/冒号/引号/反斜杠/路径特征）在任何档位都会被拒。
    """
    if not isinstance(v, str): return False
    s = v.strip()
    if not s or len(s) > 64: return False
    if _CUBISM_KEY_BAD_RE.search(s) or "\\" in s: return False
    if s.startswith(("/", ".")) or s.endswith("/") or ".." in s: return False
    # 1) 前缀式形态（anon/idle01）
    if "/" in s: return True
    # 2) 素材库实有键名（裸键走这条）—— 这是正常路径
    lib = _lib_motion_keys()
    if lib: return s in lib
    # 3) 素材库不可用时的兜底：只放行纯标识符（不让整条链路瘫掉）
    return bool(re.match(r"^[A-Za-z0-9_\u3040-\u30ff\u4e00-\u9fff\-]+$", s))


def _motion_value_ok(v, ids=None):
    """motion/expression 保留判定的纯函数（G5，供 _sanitize_preset 与测试共用）。

    规则=并集：值命中 motion_table id 集（ids，C2 现行为）**或**值为 Cubism
    键名形态（G5 放行，AI 直接引用素材库 meta.motions 的键名）。两者都不
    满足 -> False（脏值防线不降）。ids 传 None/空 = 只按键名形态判。
    表不可用时的"非空串透传"是 _sanitize_preset 的既有兜底，不在本函数。"""
    if not isinstance(v, str) or not v.strip(): return False
    if ids and v in ids: return True
    return _cubism_key_ok(v)


def _sanitize_preset(raw, ids_fn):
    """motion/expression 透传校验：C2 表内 id 或 G5 Cubism 键名才保留，否则 None。

    motion_table 不可用（import 失败）时宽松透传非空字符串，绝不因表缺失
    拒绝整个 clip（G5 的键名形态在此兜底下同样放行）。

    v3.8.3：被丢弃时**登记告警**。剧本创作会话实测：把动作名当表情名用了
    （`expression: "anon/nf01"`，而 anon 的表情里没有 nf01），19 处无效键
    **静默不渲染**、保存也不报错，直到导出发现人物表情不对才回头查。
    这里不改变「丢键不丢 clip」的既有语义（零回归），只是把丢弃这件事
    记到 _preset_warnings，供 UI/联动在保存时提示。
    """
    if not isinstance(raw, str) or not raw.strip(): return None
    if _MT is None: return raw
    try:
        ids = ids_fn()
    except Exception:
        return raw
    if _motion_value_ok(raw, ids):
        return raw
    # 无效键：登记后照旧丢弃（不丢 clip，零回归）
    try:
        _preset_warnings.append({"value": raw, "n": 1})
    except Exception:
        pass
    return None


# ---- 口型匹配（v3.6.4）------------------------------------------------
# 立绘 clip 上挂一个 `lip` 字段，指向某句语音（voice clip 的 id，即
# "vc:<台词下标>"）。渲染/导出时按语音的音频包络驱动嘴部参数。
#
# 为什么记 id 而不是直接记音频路径：
#   · 语音的真相在 dialogue 里（voice_clips 是投影），用户改台词时间、
#     换语音，lip 不用跟着改；id 会自动指到新的位置
#   · 记路径的话，同一句话换音色后立绘还指着旧文件
LIP_GAIN_MIN, LIP_GAIN_MAX = 0.3, 2.5
# 音频 clip 的线性增益范围（v3.7.0）。0 = 静音，2.0 = +6dB 左右。
# 上限不做太大：单轨超过 2 倍很容易削波，混音是 int16 直加。
CLIP_GAIN_MIN, CLIP_GAIN_MAX = 0.0, 2.0


def _sanitize_lip(raw):
    """lip 字段校验：{"voice": "vc:3", "gain": 1.0}。脏值丢键不丢 clip。

    gain 是这句话的开口度倍率（同一角色不同情绪，喊叫要更开）。
    """
    if not isinstance(raw, dict): return None
    vid = raw.get("voice")
    if not isinstance(vid, str) or not vid.strip(): return None
    vid = vid.strip()
    # 只收本模块自己产生的投影 id 形态（vc:<数字>），防止塞进任意串
    if not re.match(r"^vc:\d+$", vid): return None
    out = {"voice": vid}
    g = raw.get("gain")
    if g is not None:
        n = _num(g, 1.0)
        out["gain"] = round(min(LIP_GAIN_MAX, max(LIP_GAIN_MIN, n)), 3)
    return out


def _sanitize_clip_gain(raw):
    """音频 clip 的线性增益校验（v3.7.0）。

    None / 脏值 -> None（调用方据此**不写键**，保持工程文件干净：
    老工程没有这个键，读回来也不该凭空多一个 1.0）。
    合法值钳到 [CLIP_GAIN_MIN, CLIP_GAIN_MAX]。
    """
    if raw is None: return None
    n = _num(raw, None)
    if n is None: return None
    if n != n: return None                       # NaN
    return round(min(CLIP_GAIN_MAX, max(CLIP_GAIN_MIN, float(n))), 3)


# ══════════════════════════════════════════════════════════════════
#  音频 clip 的音量 / 声道（v3.11.2）
# ══════════════════════════════════════════════════════════════════
#
# ## 字段
#
#   clip["gain"]            静态线性增益（已有，0~2.0）
#   clip["gain_keyframes"]  [{"t": 毫秒, "v": 0~2.0}, ...]  音量关键帧
#   clip["pan"]             声道位置（-1 全左 ~ 0 居中 ~ +1 全右）
#   clip["pan_keyframes"]   [{"t": 毫秒, "v": -1~+1}, ...]  声道关键帧
#
# 语义与 alpha 三层一致（关键帧 >=2 帧 > 静态值），理由也一样：
# 用户「设了关键帧就不该再吃静态值」，否则改了滑块看不到变化。
#
# ## 声道为什么用 -1~+1 而不是 L/R 两个增益
#
# -1~+1 是等功率声像（equal-power pan）的标准输入：一个数就能表达
# 「偏左多少」，且中间值语义清晰。用两个增益表达则要额外约束
# 「L+R 之和不超过 1」，否则会削波，反而更难用。
PAN_MIN, PAN_MAX = -1.0, 1.0
GAIN_KF_MIN, GAIN_KF_MAX = CLIP_GAIN_MIN, CLIP_GAIN_MAX
_PAN_KF_MIN, _PAN_KF_MAX = PAN_MIN, PAN_MAX


def _sanitize_pan(raw):
    """声道位置校验。None/脏值 -> None（不写键）。"""
    if raw is None: return None
    n = _num(raw, None)
    if n is None: return None
    if n != n: return None
    return round(min(PAN_MAX, max(PAN_MIN, float(n))), 4)


def _sanitize_kf_list(raw, lo, hi, vkey="v", min_n=2):
    """通用关键帧列表校验 -> [{"t": 毫秒, "v": 值}] 或 None。

    规则（与 alpha 关键帧一致）：
      · 非列表 / 少于 min_n 帧 -> None
      · 逐项要求 t 是有限非负数、v 是数字；脏项丢弃
      · 按 t 排序并去重（同 t 保留后者）
      · 值钳到 [lo, hi]

    ★ `min_n` 参数（v3.11.2）：加关键帧的**写入路径**必须允许 1 帧。
    第一版硬编码「>=2 否则 None」，导致：
        加第 1 帧 -> 存进 clip["gain_keyframes"]（长度 1）
        下次读回来 -> _sanitize_kf_list 判 <2 -> 返回 None -> 空列表
        加第 2 帧 -> 以为列表是空的，只存了它自己 -> 永远只有 1 帧
    即**第二个关键帧永远加不上**。所以读取用 min_n=1，只有"是否生效"
    才看 >=2。
    """
    if not isinstance(raw, list) or len(raw) < max(1, int(min_n)):
        return None
    out = []
    for kf in raw:
        if not isinstance(kf, dict): continue
        t = _num(kf.get("t"), None)
        v = _num(kf.get(vkey, kf.get("v")), None)
        if t is None or v is None: continue
        if t != t or v != v: continue            # NaN
        if t < 0: continue
        out.append({"t": round(float(t), 1),
                    "v": round(min(hi, max(lo, float(v))), 4)})
    if len(out) < max(1, int(min_n)): return None
    out.sort(key=lambda x: x["t"])
    # 同 t 去重（后者胜）
    dedup = []
    for kf in out:
        if dedup and abs(dedup[-1]["t"] - kf["t"]) < 0.05:
            dedup[-1] = kf
        else:
            dedup.append(kf)
    return dedup if len(dedup) >= max(1, int(min_n)) else None


def gain_keyframes(clip):
    """clip 的音量关键帧列表（无/非法 -> []）。

    `min_n=1`：允许只有 1 帧（用户正在加第一帧的中间状态）。
    「是否生效」由 `gain_at` 判 >=2，不由这里判。
    """
    if not isinstance(clip, dict): return []
    return _sanitize_kf_list(clip.get("gain_keyframes"),
                             GAIN_KF_MIN, GAIN_KF_MAX, min_n=1) or []


def pan_keyframes(clip):
    """clip 的声道关键帧列表（无/非法 -> []）。"""
    if not isinstance(clip, dict): return []
    return _sanitize_kf_list(clip.get("pan_keyframes"),
                             _PAN_KF_MIN, _PAN_KF_MAX, min_n=1) or []


def _kf_value_at(kfs, ms, default):
    """在关键帧序列上按 ms 线性插值；超出总时长保持末帧。"""
    if not kfs:
        return default
    if ms <= kfs[0]["t"]:
        return float(kfs[0]["v"])
    if ms >= kfs[-1]["t"]:
        return float(kfs[-1]["v"])
    for i in range(len(kfs) - 1):
        a, b = kfs[i], kfs[i + 1]
        if a["t"] <= ms <= b["t"]:
            span = b["t"] - a["t"]
            if span <= 1e-9:
                return float(b["v"])
            p = (ms - a["t"]) / span
            return float(a["v"]) * (1.0 - p) + float(b["v"]) * p
    return float(kfs[-1]["v"])


def gain_at(clip, t=None):
    """clip 在 t（clip 内相对秒）的线性增益。

    优先级：gain_keyframes(**>=2 帧**) > gain 静态值 > 1.0。

    ★ v3.11.3（评审 P2）：必须判 **>=2 帧**。
    原来写的是 `if kfs and t is not None:` —— 单帧也走插值，
    而导出侧 `gain_enabled()` 要求 >=2 帧、单帧时用静态值。
    于是「面板显示 0.25、导出用 1.0」：用户看到滑块变了，成片却没变。
    """
    if not isinstance(clip, dict): return 1.0
    kfs = gain_keyframes(clip)
    if len(kfs) >= 2 and t is not None:
        try:
            ms = max(0.0, float(t) * 1000.0)
        except (TypeError, ValueError):
            ms = 0.0
        return _kf_value_at(kfs, ms, 1.0)
    g = _sanitize_clip_gain(clip.get("gain"))
    return 1.0 if g is None else g


def pan_at(clip, t=None):
    """clip 在 t（clip 内相对秒）的声道位置（-1 左 ~ +1 右，0 居中）。

    优先级：pan_keyframes(**>=2 帧**) > pan 静态值 > 0.0。理由同 gain_at。
    """
    if not isinstance(clip, dict): return 0.0
    kfs = pan_keyframes(clip)
    if len(kfs) >= 2 and t is not None:
        try:
            ms = max(0.0, float(t) * 1000.0)
        except (TypeError, ValueError):
            ms = 0.0
        return _kf_value_at(kfs, ms, 0.0)
    p = _sanitize_pan(clip.get("pan"))
    return 0.0 if p is None else p


def gain_enabled(clip):
    """该 clip 是否有「非默认」音量（静态 != 1.0 或有关键帧）。

    导出用它做**零开销快速路径**判断：没动过音量的 clip 走原来的
    int16 直通，逐样本与旧版一致（老工程零回归）。
    """
    if not isinstance(clip, dict): return False
    if len(gain_keyframes(clip)) >= 2: return True
    g = _sanitize_clip_gain(clip.get("gain"))
    return g is not None and abs(g - 1.0) > 1e-6


def pan_enabled(clip):
    """该 clip 是否有非居中声道。"""
    if not isinstance(clip, dict): return False
    if len(pan_keyframes(clip)) >= 2: return True
    p = _sanitize_pan(clip.get("pan"))
    return p is not None and abs(p) > 1e-6


def set_gain_keyframe(clip, t_ms, v):
    """在 clip 上增/改一个音量关键帧。返回 (ok, msg)。

    ★ 允许只存 1 帧。第一版写的是「<2 帧就 return False」——
    那样用户**永远加不了第一个关键帧**（加第 1 个时列表里只有它自己）。
    正确语义：存下来，但 `gain_at` 只在 >=2 帧时才按关键帧插值
    （1 帧等价静态，与 alpha 一致）。
    """
    if not isinstance(clip, dict): return False, "clip 无效"
    try:
        t_ms = float(t_ms)
        v = float(v)
    except (TypeError, ValueError):
        return False, "t/v 必须是数字"
    if t_ms < 0: return False, "t 不能为负"
    if not (GAIN_KF_MIN - 1e-9 <= v <= GAIN_KF_MAX + 1e-9):
        return False, "音量超出范围 %g~%g" % (GAIN_KF_MIN, GAIN_KF_MAX)
    cur = [dict(k) for k in gain_keyframes(clip)]
    cur = [k for k in cur if abs(k["t"] - t_ms) >= 0.05]
    cur.append({"t": round(t_ms, 1),
                "v": round(min(GAIN_KF_MAX, max(GAIN_KF_MIN, v)), 4)})
    cur.sort(key=lambda x: x["t"])
    clip["gain_keyframes"] = cur
    # 有两帧以上才清静态值；只有一帧时保留，避免"只剩一个孤帧"看起来坏了
    if len(cur) >= 2:
        clip.pop("gain", None)
        return True, "音量关键帧 %d 个（已生效）" % len(cur)
    return True, "音量关键帧 1 个（再加一个才开始生效）"


def remove_gain_keyframe(clip, t_ms):
    """删掉某时刻的音量关键帧。返回 (ok, msg)。"""
    if not isinstance(clip, dict): return False, "clip 无效"
    cur = [dict(k) for k in gain_keyframes(clip)]
    before = len(cur)
    cur = [k for k in cur if abs(k["t"] - float(t_ms)) >= 0.05]
    if len(cur) == before:
        return False, "该位置没有音量关键帧"
    if len(cur) < 2:
        clip.pop("gain_keyframes", None)
        return True, "关键帧不足 2 个，已清除全部（回到静态音量）"
    clip["gain_keyframes"] = cur
    return True, "剩 %d 个音量关键帧" % len(cur)


def set_pan_keyframe(clip, t_ms, v):
    """在 clip 上增/改一个声道关键帧。返回 (ok, msg)。允许只存 1 帧（同音量）。"""
    if not isinstance(clip, dict): return False, "clip 无效"
    try:
        t_ms = float(t_ms)
        v = float(v)
    except (TypeError, ValueError):
        return False, "t/v 必须是数字"
    if t_ms < 0: return False, "t 不能为负"
    if not (PAN_MIN - 1e-9 <= v <= PAN_MAX + 1e-9):
        return False, "声道超出范围 %g~%g" % (PAN_MIN, PAN_MAX)
    cur = [dict(k) for k in pan_keyframes(clip)]
    cur = [k for k in cur if abs(k["t"] - t_ms) >= 0.05]
    cur.append({"t": round(t_ms, 1),
                "v": round(min(PAN_MAX, max(PAN_MIN, v)), 4)})
    cur.sort(key=lambda x: x["t"])
    clip["pan_keyframes"] = cur
    if len(cur) >= 2:
        clip.pop("pan", None)
        return True, "声道关键帧 %d 个（已生效）" % len(cur)
    return True, "声道关键帧 1 个（再加一个才开始生效）"


def remove_pan_keyframe(clip, t_ms):
    """删掉某时刻的声道关键帧。返回 (ok, msg)。"""
    if not isinstance(clip, dict): return False, "clip 无效"
    cur = [dict(k) for k in pan_keyframes(clip)]
    before = len(cur)
    cur = [k for k in cur if abs(k["t"] - float(t_ms)) >= 0.05]
    if len(cur) == before:
        return False, "该位置没有声道关键帧"
    if len(cur) < 2:
        clip.pop("pan_keyframes", None)
        return True, "关键帧不足 2 个，已清除全部（回到居中）"
    clip["pan_keyframes"] = cur
    return True, "剩 %d 个声道关键帧" % len(cur)




KF_KEY = "filter_keyframes"


def filter_keyframes(clip, min_n=1):
    """clip 的滤镜关键帧列表（无/非法 -> []）。

    每项 `{"t": 毫秒, "v": {滤镜参数dict}}`。
    """
    if not isinstance(clip, dict):
        return []
    raw = clip.get(KF_KEY)
    if not isinstance(raw, list) or len(raw) < max(1, int(min_n)):
        return []
    out = []
    for kf in raw:
        if not isinstance(kf, dict):
            continue
        t = _num(kf.get("t"), None)
        v = kf.get("v")
        if t is None or t != t or t < 0:
            continue
        if not isinstance(v, dict) or not v:
            continue
        clean = _sanitize_filter(v)
        if not clean:
            continue
        out.append({"t": round(float(t), 1), "v": dict(clean)})
    if len(out) < max(1, int(min_n)):
        return []
    out.sort(key=lambda x: x["t"])
    # 同 t 去重（后者胜）
    dedup = []
    for kf in out:
        if dedup and abs(dedup[-1]["t"] - kf["t"]) < 0.05:
            dedup[-1] = kf
        else:
            dedup.append(kf)
    return dedup if len(dedup) >= max(1, int(min_n)) else []


def filter_keyframes_enabled(clip):
    """有没有 >= 2 帧滤镜关键帧（决定要不要走采样路径）。"""
    return len(filter_keyframes(clip, min_n=2)) >= 2


def _interp_filter(a, b, p):
    """两个滤镜参数 dict 按 p(0~1) 插值。

    缺的键用另一侧的现有值补齐（不插值，直接取）。
    布尔键（glitchFilm 等）：p < 0.5 取 a，否则取 b（不能线性插值）。
    """
    if not isinstance(a, dict):
        return dict(b or {})
    if not isinstance(b, dict):
        return dict(a or {})
    out = {}
    for k in set(a) | set(b):
        va, vb = a.get(k), b.get(k)
        if va is None:
            out[k] = vb
            continue
        if vb is None:
            out[k] = va
            continue
        # 布尔键：不做插值
        if isinstance(va, bool) or isinstance(vb, bool):
            out[k] = bool(vb) if p >= 0.5 else bool(va)
            continue
        try:
            fa, fb = float(va), float(vb)
        except (TypeError, ValueError):
            out[k] = vb
            continue
        out[k] = fa + (fb - fa) * p
    return out


def filter_at(clip, t=None):
    """clip 在 t（clip 内相对秒）的**生效滤镜参数** dict（可能为空）。

    优先级：filter_keyframes(>=2 帧) > filter 静态值 > {}。

    与 `gain_at` / `pan_at` 同口径：有关键帧时**忽略静态值**，
    否则用户改了静态值看不到效果。
    """
    if not isinstance(clip, dict):
        return {}
    kfs = filter_keyframes(clip, min_n=2)
    if kfs and t is not None:
        try:
            ms = max(0.0, float(t) * 1000.0)
        except (TypeError, ValueError):
            ms = 0.0
        if ms <= kfs[0]["t"]:
            return dict(kfs[0]["v"])
        if ms >= kfs[-1]["t"]:
            return dict(kfs[-1]["v"])
        for i in range(len(kfs) - 1):
            a, b = kfs[i], kfs[i + 1]
            if a["t"] <= ms <= b["t"]:
                span = b["t"] - a["t"]
                if span <= 1e-9:
                    return dict(b["v"])
                p = (ms - a["t"]) / span
                return _interp_filter(a["v"], b["v"], p)
        return dict(kfs[-1]["v"])
    f = _sanitize_filter(clip.get("filter"))
    return dict(f) if f else {}


def set_filter_keyframe(clip, t_ms, params):
    """增/改一个滤镜关键帧。返回 (ok, msg)。允许只存 1 帧（同其它关键帧）。"""
    if not isinstance(clip, dict):
        return False, "clip 无效"
    try:
        t_ms = float(t_ms)
    except (TypeError, ValueError):
        return False, "t 必须是数字"
    if t_ms < 0:
        return False, "t 不能为负"
    clean = _sanitize_filter(params)
    if not clean:
        return False, "滤镜参数全部无效"
    cur = [dict(k) for k in filter_keyframes(clip)]
    cur = [k for k in cur if abs(k["t"] - t_ms) >= 0.05]
    cur.append({"t": round(t_ms, 1), "v": dict(clean)})
    cur.sort(key=lambda x: x["t"])
    clip[KF_KEY] = cur
    if len(cur) >= 2:
        clip.pop("filter", None)      # 关键帧生效时清静态值
        return True, "滤镜关键帧 %d 个（已生效）" % len(cur)
    return True, "滤镜关键帧 1 个（再加一个才开始生效）"


def remove_filter_keyframe(clip, t_ms):
    """删掉某时刻的滤镜关键帧。返回 (ok, msg)。"""
    if not isinstance(clip, dict):
        return False, "clip 无效"
    cur = [dict(k) for k in filter_keyframes(clip)]
    before = len(cur)
    try:
        t = float(t_ms)
    except (TypeError, ValueError):
        return False, "t 必须是数字"
    cur = [k for k in cur if abs(k["t"] - t) >= 0.05]
    if len(cur) == before:
        return False, "该位置没有滤镜关键帧"
    if len(cur) < 2:
        clip.pop(KF_KEY, None)
        return True, "关键帧不足 2 个，已清除全部（回到静态滤镜）"
    clip[KF_KEY] = cur
    return True, "剩 %d 个滤镜关键帧" % len(cur)

def lip_bindings(proj, aid=None):
    """全量口型绑定：{figure_clip_id: {"voice","gain"}}（无绑定 = 空 dict）。

    导出/预览都用这一份口径，避免两处各写一遍遍历。
    """
    out = {}
    if not isinstance(proj, dict): return out
    for tr in _tracks_of(proj, aid):
        if not isinstance(tr, dict) or tr.get("kind") == "audio": continue
        for c in tr.get("clips") or []:
            if not isinstance(c, dict): continue
            lp = _sanitize_lip(c.get("lip"))
            if lp:
                cid = str(c.get("id") or "")
                if cid: out[cid] = lp
    return out


def voice_clip_by_id(proj, vid, aid=None):
    """按 "vc:<下标>" 取语音 clip dict；找不到返回 None。"""
    if not isinstance(vid, str): return None
    for c in voice_clips(proj, aid):
        if c.get("id") == vid: return c
    return None


# ---------------- 口型自动匹配（v3.7.0） ----------------
# 为什么需要「时间重叠」这一层
# --------------------------
# `clip["lip"]` 只能记**一句**语音，但一个立绘 clip 常跨好几句台词
# （本片 c21 100 秒里有 3 句）。导出层必须知道「这个片段里到底有哪几句」，
# 才能把窗口内的嘴都动起来 —— 这个函数就是那唯一的口径来源，
# 导出（video_export）与 DSH 命令（lip_commands）都调它。
_LIP_MATCH_MIN_OVERLAP = 0.12      # 秒；太短的擦边重叠不算「说到这句」


def figure_who(track=None):
    """立绘轨 -> 角色名。轨名约定 `FIG-<who>`（与 remote_control 一致）。"""
    name = str((track or {}).get("name") or "")
    if name.upper().startswith("FIG-"):
        return name[4:].strip()
    return ""


_WHO_ALIAS = None


def _who_alias():
    """角色别名表 -> {名称: set(该角色的所有写法)}。

    v3.8.1：立绘轨名用 **slug**（`FIG-anon` -> "anon"），而台词/语音的
    who 用**中文名**（"爱音"、"千早爱音"）。两者直接比字符串永远不相等，
    于是角色过滤形同虚设 —— 这正是「同屏两人必串台」的一半成因。

    这里把 character_library.ROLE_INFO 的 slug/cn 建成双向等价组，
    并对中文名同时收录「全名」和「去掉姓氏前缀后的名」（千早爱音 -> 爱音），
    因为台词里常常只写名字。建表失败（无 character_library）时退回空表，
    行为与旧版一致。
    """
    global _WHO_ALIAS
    if _WHO_ALIAS is not None:
        return _WHO_ALIAS
    alias = {}
    try:
        import character_library as CL
        for slug, cn in CL.ROLE_INFO:
            names = {str(slug).strip().lower(), str(cn).strip().lower()}
            cn_s = str(cn)
            # 中文全名去掉常见姓氏前缀（2 字姓如「千早」「长崎」「椎名」）
            if len(cn_s) >= 3:
                names.add(cn_s[2:].lower())
            if slug == "lib":
                continue
            for n in names:
                if n:
                    alias.setdefault(n, set()).update(names)
        # 用户自建分类也并进来
        with contextlib.suppress(Exception):
            for it in CL._load_custom_roles():
                slug = str(it.get("slug") or "").strip().lower()
                cn = str(it.get("cn") or "").strip().lower()
                if slug and cn:
                    grp = {slug, cn}
                    for n in grp:
                        alias.setdefault(n, set()).update(grp)
        # v3.8.2：**再扫一遍素材库实际角色目录**。
        # 用户手工往 asset_library/figure/ 里加了角色（如 tae/多惠），
        # 但没走「导入模型」注册分类，_load_custom_roles 里就没有它 ——
        # 于是 FIG-tae 与台词「多惠」匹配不上（用户实测反馈的小缺口）。
        # 这里直接看目录：figure/<slug>/ 存在即收录，中文名从
        # 目录里的「改模作者」「角色名」等线索或 common 命名猜。
        with contextlib.suppress(Exception):
            import asset_paths as AP
            root = AP.ensure_library(scan=False)
            fig = os.path.join(root, "figure") if root else ""
            if fig and os.path.isdir(fig):
                for slug in sorted(os.listdir(fig)):
                    d = os.path.join(fig, slug)
                    if not os.path.isdir(d) or slug.startswith("."):
                        continue
                    s_low = slug.strip().lower()
                    grp = {s_low}
                    # 目录里若有一份 role_cn.txt / 角色名.txt 就采用它
                    for fn in ("role_cn.txt", "角色名.txt", "name.txt"):
                        fp = os.path.join(d, fn)
                        if os.path.isfile(fp):
                            with contextlib.suppress(Exception):
                                cn = io.open(fp, encoding="utf-8") \
                                    .read().strip().splitlines()[0].strip()
                                if cn:
                                    grp.add(cn.lower())
                                    if len(cn) >= 3:
                                        grp.add(cn[2:].lower())
                            break
                    # 内置表里有中文名就用它（tae 之外的角色目录都能对上）
                    with contextlib.suppress(Exception):
                        if s_low in CL._ROLE_NAME:
                            cn = str(CL._ROLE_NAME[s_low])
                            grp.add(cn.lower())
                            if len(cn) >= 3:
                                grp.add(cn[2:].lower())
                    # Bestdori 角色表里也有中文名（tae / 多惠 这种手工加的角色
                    # 只靠内置 ROLE_INFO 认不出来，从那里补）
                    with contextlib.suppress(Exception):
                        import bestdori_import as BI
                        for _cid, (_sl, _cn) in BI.ROLE_IDS.items():
                            if _sl.lower() == s_low:
                                grp.add(str(_cn).lower())
                                if len(_cn) >= 3:
                                    grp.add(str(_cn)[2:].lower())
                                break
                    for n in grp:
                        alias.setdefault(n, set()).update(grp)
    except Exception:
        alias = {}
    _WHO_ALIAS = alias
    return alias


def voice_matches_who(vc, who):
    """语音是否属于该角色。返回 True/False/None（None = 无从判断）。

    **只有能确定时才返回 True/False**：语音没填 role、或立绘轨没有角色名，
    一律返回 None —— 调用方据此退回「纯时间重叠」，绝不用猜测去筛语音。

    v3.8.1：判定加上**别名等价**（见 _who_alias）。立绘轨名是 slug
    （`FIG-anon` -> "anon"），台词 who 是中文名（"爱音"/"千早爱音"），
    直接比字符串永远不等 —— 这是同屏串台的一半成因。现在两者先各自
    展开成「等价组」再求交。
    """
    w = str(who or "").strip().lower()
    r = str((vc or {}).get("role") or "").strip().lower()
    if not w or not r:
        return None
    # ① 原样双向包含（旧逻辑，单角色工程照旧生效）
    if w == r or w in r or r in w:
        return True
    # ② 别名等价组求交（slug <-> 中文名）
    al = _who_alias()
    if al:
        gw = set(al.get(w) or {w})
        gr = set(al.get(r) or {r})
        if gw & gr:
            return True
        # 组内再做一次双向包含（"千早爱音" vs 别名 "爱音"）
        for a in gw:
            for b in gr:
                if a and b and (a == b or a in b or b in a):
                    return True
    return False


def clip_span(clip):
    """clip -> (start, dur, end)。脏值按 0 处理，绝不抛。"""
    try:
        s = float((clip or {}).get("start") or 0.0)
    except (TypeError, ValueError):
        s = 0.0
    try:
        d = float((clip or {}).get("dur") or 0.0)
    except (TypeError, ValueError):
        d = 0.0
    if d < 0:
        d = 0.0
    return s, d, s + d


def overlap_voices(proj, clip, aid=None, track=None, who=None):
    """与立绘 clip 时间区间重叠的语音 -> (voices, role_filtered)。

    返回的 voices 按开始时间升序；每项就是 voice_clips() 的 dict 引用。
    `role_filtered=True` 表示「有角色信息且筛过」，False 表示退回全量重叠
    （语音没 role / 立绘轨没角色名时**不做任何猜测性筛选**）。

    who 不传时从 track 名推（FIG-<who>）；track 也不传则只按时间重叠。
    """
    out = []
    if not isinstance(proj, dict):
        return out, False
    s0, d0, s1 = clip_span(clip)
    if d0 <= 0:
        return out, False
    if who is None and track is not None:
        who = figure_who(track)
    vs = []
    for vc in voice_clips(proj, aid):
        if not isinstance(vc, dict):
            continue
        vt, vd, ve = clip_span({"start": vc.get("t") or 0.0,
                                "dur": vc.get("dur") or 0.0})
        if vd <= 0:
            continue
        ov = min(s1, ve) - max(s0, vt)
        if ov < _LIP_MATCH_MIN_OVERLAP:      # 擦边/刚好首尾相接不算
            continue
        vs.append(vc)
    vs.sort(key=lambda v: float(v.get("t") or 0.0))
    if not vs:
        return out, False
    # ===== v3.8.1 修「同屏两人必串台」 =====
    #
    # 用户实测：乐器店那场爱音和多惠同屏，lip.auto 把多惠的
    # 「いらっしゃいませ」绑到爱音立绘上，50 条绑定全错。手工按
    # 「立绘轨角色 == 台词 who」重配才对上。
    #
    # 旧逻辑的致命处：
    #     if yes and not unknown: return yes, True
    #     return vs, False        # ← 只要有一条语音角色不明，就退回全量
    # 同屏场景里几乎总有几条语音没填 role，于是**永远**走全量回落，
    # 角色过滤形同虚设 —— 谁时间先重叠就绑谁，两人同屏必串。
    #
    # 新口径（分层，先严后宽）：
    #   ① 有**明确同角色**的语音 -> 只留它们（哪怕还有别人角色不明）
    #      —— 角色信息是最强信号，同屏时正是靠它区分，不能被"未知"拖回全量。
    #   ② 没有任何同角色语音，但**全部**语音都能判定角色 -> 说明这句确实
    #      不该给这个立绘，返回空（宁可不动嘴，也别绑错人）。
    #   ③ 角色全不明（该工程压根没填 role）-> 退回纯时间重叠（旧行为，
    #      单角色场景下这是正确的）。
    yes, unknown = [], False
    for vc in vs:
        m = voice_matches_who(vc, who) if who else None
        if m is True:
            yes.append(vc)
        elif m is None:
            unknown = True
    if yes:
        # ① 有同角色语音就只留它们（同屏区分的关键）
        return yes, True
    if who and not unknown:
        # ② 全部能判角色、却都不是这个角色 -> 不给这个立绘绑（避免绑错人）
        return out, True
    # ③ 角色信息缺失 -> 纯时间重叠（单角色工程的正确行为）
    return vs, False


def voice_overlap_frames(proj, clip, aid=None, track=None, fps=30.0):
    """clip 窗口内「有语音」的帧数（导出覆盖率自检的分母）。

    多句重叠时不重复计数（按并集算），所以结果不会超过 clip 总帧数。
    """
    vs, _f = overlap_voices(proj, clip, aid, track)
    s0, d0, s1 = clip_span(clip)
    try:
        f = float(fps) or 30.0
    except (TypeError, ValueError):
        f = 30.0
    if f <= 0:
        f = 30.0
    if d0 <= 0 or not vs:
        return 0
    spans = []
    for vc in vs:
        vt = float(vc.get("t") or 0.0)
        vd = float(vc.get("dur") or 0.0)
        a, b = max(s0, vt), min(s1, vt + vd)
        if b > a:
            spans.append((a, b))
    spans.sort()
    total = 0.0
    cur_a = cur_b = None
    for a, b in spans:
        if cur_a is None:
            cur_a, cur_b = a, b
        elif a <= cur_b + 1e-6:
            cur_b = max(cur_b, b)
        else:
            total += cur_b - cur_a
            cur_a, cur_b = a, b
    if cur_a is not None:
        total += cur_b - cur_a
    return int(round(total * f))


# 滤镜（原「特效」页）：只收 setTransform 那套数值键，范围按引擎语义夹紧。
# 未知键一律丢弃（导出器不认识，留着只会让工程文件漂移）。
# v3.6.2：补齐 docx《webgal电影感滤镜1.21》用到的全部键（bevel 斜面浮雕
# 系列 / bloomThreshold / blur），引擎 TransformMap 里都有。
_FILTER_KEYS = {
    # key: (下限, 上限)  —— brightness/saturation 等是倍率，0.0~3.0 足够覆盖
    "brightness": (0.0, 3.0),
    "contrast": (0.0, 3.0),
    "saturation": (0.0, 3.0),
    "gamma": (0.1, 3.0),
    "bloom": (0.0, 2.0),
    "bloomBrightness": (0.0, 2.0),
    "bloomBlur": (0.0, 100.0),
    "bloomThreshold": (0.0, 100.0),
    "colorRed": (0.0, 255.0),
    "colorGreen": (0.0, 255.0),
    "colorBlue": (0.0, 255.0),
    # 斜面浮雕（漫画/赛博感边缘光）：strength / 厚度px / 角度° / 柔化 / 颜色
    "bevel": (0.0, 10.0),
    "bevelThickness": (0.0, 100.0),
    "bevelRotation": (-360.0, 360.0),
    "bevelSoftness": (0.0, 10.0),
    "bevelRed": (0.0, 255.0),
    "bevelGreen": (0.0, 255.0),
    "bevelBlue": (0.0, 255.0),
    # 高斯模糊（docx 里「特写用 20 / 大场景用 5」）
    "blur": (0.0, 100.0),
    "alpha": (0.0, 1.0),
    # ★ v3.11.1：补齐 5 个「_fx_chain 能读、但白名单没有」的键。
    #
    # 这些键之前被 `_sanitize_filter` **直接丢弃** —— 用户设了 sepia=0.5，
    # 写进工程后立刻被过滤掉，导出当然没效果。审核脚本实测：
    #     _sanitize_filter({noise:0.3, pixelSize:4, sepia:0.5,
    #                       vignetting:True, dotFilm:True, brightness:0.8})
    #     -> {'brightness': 0.8, 'dotFilm': True}      # 前四个全丢
    #
    # 范围按 WebGAL 引擎语义：
    #   sepia      0~1    褐色调强度（引擎里也是 0~1 的比例）
    #   noise      0~1    噪点强度
    #   pixelSize  1~64   像素块大小（引擎默认 1 = 不像素化）
    #   vignette   0~2    暗角强度（引擎字段名是 vignette，vignetting 是开关）
    #   vignettingAlpha 0~1  暗角最外圈的 alpha
    "sepia": (0.0, 1.0),
    "noise": (0.0, 1.0),
    "pixelSize": (1.0, 64.0),
    "vignette": (0.0, 2.0),
    "vignettingAlpha": (0.0, 1.0),
}
_FILTER_BOOL_KEYS = ("glitchFilm", "rgbFilm", "oldFilm", "dotFilm",
                     "vignetting")


def _sanitize_filter(raw):
    """滤镜参数校验：数值键夹到合法区间，布尔键只收真布尔。

    返回 None 表示"没有有效滤镜"（调用方据此不写 filter 键）。
    """
    if not isinstance(raw, dict): return None
    out = {}
    for k, (lo, hi) in _FILTER_KEYS.items():
        if k not in raw: continue
        v = raw.get(k)
        if isinstance(v, bool): continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if fv != fv:            # NaN
            continue
        out[k] = round(max(lo, min(hi, fv)), 4)
    for k in _FILTER_BOOL_KEYS:
        v = raw.get(k)
        if isinstance(v, bool) and v: out[k] = True
    return out or None


def _sanitize_clip(c, seen_clip_ids):
    if not isinstance(c, dict): return None
    src = c.get("source")
    if not isinstance(src, dict) or src.get("kind") not in _KINDS: return None
    path = str(src.get("path") or "")
    if not path: return None
    # v3.8.3：puppet 源的路径形态校验。
    # **不丢弃 clip**（丢数据比留个坏 clip 危险得多，用户还想修）；
    # 只登记到工程级告警表，保存/载入时提示。判定与 puppet_path_problem
    # 同一口径 —— 那一处是唯一真源，别在两处各写一套。
    if src["kind"] == "puppet":
        _why = puppet_path_problem(path)
        if _why:
            _puppet_path_warnings.append(
                {"clip": str(c.get("id") or ""), "path": path,
                 "why": _why})
    cid = str(c.get("id") or "")
    if cid in seen_clip_ids: cid = ""            # 让调用方后面重排；先保留 clip
    start = max(0.0, _num(c.get("start"), 0.0))
    dur = _num(c.get("dur"), 0.0)
    if dur < MIN_DUR - EPS: return None
    src_in = max(0.0, _num(c.get("src_in"), 0.0))
    _src_out = {"kind": src["kind"], "path": path,
                "w": int(_num(src.get("w"), 0)),
                "h": int(_num(src.get("h"), 0)),
                "fps": _num(src.get("fps"), 0.0),
                "src_dur": max(0.0, _num(src.get("src_dur"), 0.0))}
    # 素材库引用标记透传：音频页直接引用包内文件时记下相对路径，
    # 导出 WebGAL 时可直接写回素材库相对路径，省一次拷贝。
    for _k in ("lib_file", "lib_name"):
        _v = src.get(_k)
        if isinstance(_v, str) and _v.strip(): _src_out[_k] = _v.strip()
    out = {"id": cid,
           "source": _src_out,
           "start": round(start, 3), "src_in": round(src_in, 3),
           "dur": round(dur, 3), "speed": 1.0,
           "layout": _sanitize_layout(c.get("layout"))}
    # 滤镜（「特效」页改名后新增）：setTransform 参数的子集，脏值丢键不丢 clip
    _filt = _sanitize_filter(c.get("filter"))
    if _filt: out["filter"] = _filt
    # ★ v3.11.10：滤镜关键帧（镜内滤镜渐变）。
    # 与 alpha/gain/pan 同口径：允许只存 1 帧（用户正在加第一帧的中间状态），
    # 「是否生效」由 filter_at 判 >=2，不由校验层判。
    _fkf = filter_keyframes(c, min_n=1)
    if _fkf:
        out[KF_KEY] = _fkf
    # C2：motion / expression 透传（脏值丢键不丢 clip）
    mv = _sanitize_preset(c.get("motion"), _MT.motion_ids)
    ex = _sanitize_preset(c.get("expression"), _MT.expression_ids)
    if mv: out["motion"] = mv
    if ex: out["expression"] = ex
    # 口型匹配（v3.6.4）：figure clip 挂在哪句语音上。
    # 形状 {"voice": <voice_clip_id>, "gain": 0.5~2.0}
    lp = _sanitize_lip(c.get("lip"))
    if lp: out["lip"] = lp
    # 音量（v3.7.0）：BGM / 语音 clip 的线性增益。
    # 只对能出声的源有意义（audio/video），图片和立绘没有音轨，忽略。
    # 1.0 视为默认值**不写键**：老工程读回来不该凭空多一个 gain 字段，
    # 否则 save/load 往返会改变文件内容（测试也按这个口径断言）。
    if src["kind"] in ("audio", "video"):
        g = _sanitize_clip_gain(c.get("gain"))
        if g is not None and abs(g - 1.0) > 1e-9:
            out["gain"] = g
        # ★ v3.11.2：音量关键帧 / 声道 / 声道关键帧
        #
        # 同样只在能出声的源上收。默认值不写键（保持老工程往返一致）：
        #   · gain_keyframes 少于 2 帧 -> 不写（1 帧等于静态，见 _sanitize_kf_list）
        #   · pan == 0（居中）-> 不写
        _gks = _sanitize_kf_list(c.get("gain_keyframes"),
                                 GAIN_KF_MIN, GAIN_KF_MAX, min_n=1)
        if _gks:
            out["gain_keyframes"] = _gks
        _pan = _sanitize_pan(c.get("pan"))
        if _pan is not None and abs(_pan) > 1e-9:
            out["pan"] = _pan
        _pks = _sanitize_kf_list(c.get("pan_keyframes"),
                                 _PAN_KF_MIN, _PAN_KF_MAX, min_n=1)
        if _pks:
            out["pan_keyframes"] = _pks
    # ★ 2026-12-19：**淡入淡出 / 不透明度字段透传**（BUG 修复）。
    #
    # 原来 `_sanitize_clip` 构造的 `out` 里**没有** fade_in_ms / fade_out_ms /
    # alpha / alpha_keyframes 四个字段 —— 于是磁盘上写好的淡出（比如
    # `fade_out_ms=1200`）一经过 `sanitize_project`（load_dir / open_project /
    # 重启 Studio）就被抹掉，预览和导出都不淡出。
    #
    # 实测（8话 c69_x2_n1_n2）：磁盘 fade_out_ms=1200 → 加载后 None。
    # 四个字段都按「脏值丢键不丢 clip」处理，与 motion/expression 同口径。
    for _fk in ("fade_in_ms", "fade_out_ms"):
        _fv = c.get(_fk)
        if _fv is not None:
            try:
                _fv = float(_fv)
            except (TypeError, ValueError):
                continue
            if _fv > 0.0:
                out[_fk] = round(_fv, 1)
    _al = c.get("alpha")
    if _al is not None:
        try:
            _alv = float(_al)
        except (TypeError, ValueError):
            _alv = None
        if _alv is not None:
            out["alpha"] = round(
                0.0 if _alv < 0.0 else (1.0 if _alv > 1.0 else _alv), 4)
    _akfs = _alpha_kf_clean(c.get("alpha_keyframes"))
    if _akfs:
        out["alpha_keyframes"] = [{"t": round(_t, 1), "v": round(_v, 4)}
                                  for _t, _v in _akfs]
    # ★ 2026-12-23：**片段级深度覆盖** clip["depth"]（0~1）。
    # 深度默认是轨道级（track.depth），但同一角色在不同场次可以处在不同远近
    # （9话爱音拐角偷听段退到远景）。clip 带 depth 时优先用它，没有则走轨道值。
    # 脏值丢键不丢 clip；老工程没有这个键 -> 不写键（往返一致）。
    _cdep = c.get("depth")
    if _cdep is not None and not isinstance(_cdep, bool):
        try:
            _cdepv = float(_cdep)
        except (TypeError, ValueError):
            _cdepv = None
        if _cdepv is not None and _cdepv == _cdepv:      # 排除 NaN
            out["depth"] = round(
                0.0 if _cdepv < 0.0 else (1.0 if _cdepv > 1.0 else _cdepv), 4)
    # ★ 2026-12-25：**follow_prev 透传**（BUG 修复，与上面 fade/alpha 同类坑）。
    #
    # 原来 `_sanitize_clip` 的 out 白名单里**没有 FOLLOW_KEY**（follow_prev）——
    # 磁盘上写好的 `follow_prev: false` 一经过 sanitize_project（load_dir /
    # open_project / 重启 Studio）就被抹掉。follow 缺键 = True（默认开启），
    # 于是「显式关掉跟随」的 clip 全部悄悄变回跟随开：
    # merge_layout_with_inherited 第③步「没有关键帧的通道整段用继承值」会把
    # clip 布局钉死在**前一个 clip 末帧的位置**——实测 11话：立希 32.0s
    # 入场 x=0.68，46.9s 起全部 clip 写的是 x=0.32，但 follow 开 + 无 keyframes
    # => 整段继承 0.68，S2 里正好站在灯（x=0.68）身后被完全盖住，
    # 表现为「立希不渲染」，且 frame_errors=0（无异常，纯数据语义）。
    #
    # 口径：只有显式 False 才写键；True/None 不写（缺省即 True，往返一致）。
    if c.get(FOLLOW_KEY) is False:
        out[FOLLOW_KEY] = False
    return out


# ---------------- 同屏立绘统计助手（I1 建立，K1/task-69 转纯信息展示） ----------------
# K1（task-69，用户 2026-11-14 拍板）：**同屏人数无上限**——原"最多 3 人"
# 产品规约全面撤销。本组助手函数**保留**，用途从"拒绝/警告的判定依据"转为
# UI/回执的"当前同屏 N 人"信息展示。判定口径不变：
#   - 立绘 clip = 非音频轨上 source.kind∈{"image","puppet"}，且满足
#     「所在轨名以 FIG 开头（import 的 FIG-<角色> / remote 的 FIG-<who>）」
#     或「source.kind=="puppet"」（puppet 永不是背景）。
#   - 底轨/BG 轨的满幅 image 视为背景，不计。
#   - 时间区间 [start, start+dur) **右开**：A 在 t=5 结束、B 在 t=5 开始
#     不算同时在场（与导出 changeFigure/none 时序一致）。
FIGURE_LIMIT = None            # K1：无上限；助手函数仅供信息展示
_FIGURE_SRC_KINDS = ("image", "puppet")


def is_figure_clip(clip, track=None):
    """单 clip 是否计入同屏人数（判定口径见上方注释）。"""
    if not isinstance(clip, dict): return False
    src = clip.get("source") or {}
    sk = src.get("kind")
    if sk not in _FIGURE_SRC_KINDS: return False
    if sk == "puppet": return True
    tr_name = str((track or {}).get("name") or "").upper()
    return tr_name.startswith("FIG")


def figure_clips_at(proj, t):
    """时刻 t（含）生效的立绘 clip 列表（dict 引用，按轨道序）。"""
    out = []
    if not isinstance(proj, dict): return out
    try:
        tf = float(t)
    except (TypeError, ValueError):
        return out
    for tr in _tracks_of(proj):
        if not isinstance(tr, dict) or tr.get("kind") == "audio": continue
        for c in tr.get("clips") or []:
            if not is_figure_clip(c, tr): continue
            s = _num(c.get("start"), 0.0)
            if s <= tf < s + _num(c.get("dur"), 0.0): out.append(c)
    return out


def figure_slot_id(clip, track=None):
    """立绘的**预览 slot id**：同一角色跨片段复用（v3.6.9 动作连贯）。

    为什么不是 clip id：工程里同一角色切成几十个片段（fig1…fig37），
    按 clip id 派 slot = 每跨一次片段都重建模型实例、动作从头起播。
    用户看到的就是「每 4~5 秒人物重新加载、动作从第 0 帧重来」。

    规则：**同一轨道 + 同一模型路径** = 同一个 slot。
    轨道区分同屏多份相同角色（persona 双开场景），路径区分不同模型。
    拿不到轨道信息时退回路径本身；都没有才用 clip id（最坏情况退化成
    旧的逐片段行为，不会比改之前更糟）。
    """
    src = (clip or {}).get("source") or {}
    path = str(src.get("path") or "")
    if not path:
        return str((clip or {}).get("id") or "")
    tid = ""
    if isinstance(track, dict):
        tid = str(track.get("id") or track.get("name") or "")
    if not tid:
        tid = str((clip or {}).get("_track_id") or (clip or {}).get("track") or "")
    return "fig:%s|%s" % (tid, os.path.normcase(path))


def figure_slot_map(proj):
    """clip id -> slot id 映射（口型按 slot 派发要用）。

    预览按 slot 复用模型，口型表却是按**片段**烘的（vals 是片段内相对
    时间）。口型下发必须把 clip 换成 slot，否则 setLip 发到一个不存在的
    modelId 上，嘴就不动了。
    """
    out = {}
    if not isinstance(proj, dict): return out
    for tr in _tracks_of(proj):
        if not isinstance(tr, dict) or tr.get("kind") == "audio": continue
        for c in tr.get("clips") or []:
            if not is_figure_clip(c, tr): continue
            cid = str(c.get("id") or "")
            if cid: out[cid] = figure_slot_id(c, tr)
    return out


def figure_intervals(proj, exclude_cid=None):
    """全部立绘 clip 的 (start, end, clip) 区间表（end 开区间右端）。"""
    iv = []
    if not isinstance(proj, dict): return iv
    for tr in _tracks_of(proj):
        if not isinstance(tr, dict) or tr.get("kind") == "audio": continue
        for c in tr.get("clips") or []:
            if exclude_cid is not None and c.get("id") == exclude_cid: continue
            if is_figure_clip(c, tr):
                s = _num(c.get("start"), 0.0)
                iv.append((s, s + _num(c.get("dur"), 0.0), c))
    return iv


def figure_overlap_max(proj, t0, t1, exclude_cid=None):
    """区间 [t0,t1) 内任意时刻的最大同屏人数（事件点扫描；端点开闭约定
    同 figure_clips_at）。exclude_cid：排除某 clip 自身（figure.move 用）。"""
    try:
        a0, a1 = float(t0), float(t1)
    except (TypeError, ValueError):
        return 0
    if a1 <= a0: return 0
    ivs = figure_intervals(proj, exclude_cid=exclude_cid)
    pts = {a0, a1}
    for s, e, _c in ivs:
        if a0 <= s < a1: pts.add(s)
        if a0 < e <= a1: pts.add(e)
    sp = sorted(pts)
    best = 0
    for a, b in zip(sp, sp[1:]):
        if b <= a: continue
        mid = (a + b) / 2.0
        n = sum(1 for s, e, _c in ivs if s <= mid < e)
        if n > best: best = n
    return best


def figure_occupancy_note(proj, t0, t1, exclude_cid=None):
    """K1（task-69）后为**纯信息展示**文案（原 I1 拒绝报错用的占位清单）：
    取 [t0,t1) 内首次达到峰值人数的时刻，列出生效立绘的 轨道名@区间。"""
    ivs = [(s, e, c) for s, e, c in figure_intervals(proj, exclude_cid)
           if e > t0 and s < t1]
    if not ivs: return ""
    pts = sorted({t0} | {s for s, _e, _c in ivs if t0 <= s < t1}
                 | {e for _s, e, _c in ivs if t0 < e <= t1} | {t1})
    peak, peak_t = 0, t0
    for a, b in zip(pts, pts[1:]):
        if b <= a: continue
        mid = (a + b) / 2.0
        n = sum(1 for s, e, _c in ivs if s <= mid < e)
        if n > peak: peak, peak_t = n, mid
    if peak <= 0: return ""
    names = []
    for tr in _tracks_of(proj):
        for c in tr.get("clips") or []:
            if exclude_cid is not None and c.get("id") == exclude_cid: continue
            if not is_figure_clip(c, tr): continue
            s = _num(c.get("start"), 0.0)
            if s <= peak_t < s + _num(c.get("dur"), 0.0):
                nm = str(tr.get("name") or tr.get("id") or "?")
                names.append("%s@[%.1f-%.1fs]"
                             % (nm, s, s + _num(c.get("dur"), 0.0)))
    return "同屏峰值 %d 人（t≈%.1fs）：%s" % (peak, peak_t, "、".join(names[:6]))


def normalize_ids(proj):
    """补齐 sanitize 留下的空 id / 去重。load 后调用一次。

    F2-L1：轨道 id 幕内唯一、clip id 全工程唯一（分幕分别处理）。"""
    if is_multi_act(proj):
        clips_used = set()
        for a in proj.get("acts") or []:
            _norm_act_ids(proj, a, clips_used)
        return proj
    used = set()
    for tr in _tracks_of(proj):
        if tr["id"] in used: tr["id"] = next_track_id(proj, tr["kind"])
        used.add(tr["id"])
        for c in tr["clips"]:
            if not c["id"] or c["id"] in used: c["id"] = next_clip_id(proj)
            used.add(c["id"])
    return proj


def _norm_act_ids(proj, act, clips_used):
    """单幕 id 归一（轨道幕内唯一，clip 跨幕唯一由 clips_used 保证）。"""
    used = set()
    for tr in (act.get("tracks") or []):
        if tr.get("id") in used:
            p = "v" if tr.get("kind") == "video" else "a"
            n = 1
            while ("%s%d" % (p, n)) in used:
                n += 1
            tr["id"] = "%s%d" % (p, n)
        used.add(tr.get("id"))
        for c in (tr.get("clips") or []):
            if not c.get("id") or c["id"] in clips_used:
                p = "c"
                n = 1
                while ("%s%d" % (p, n)) in clips_used:
                    n += 1
                c["id"] = "%s%d" % (p, n)
            clips_used.add(c["id"])


# ══════════════════════════════════════════════════════════════════
# 人物 clip 的淡入淡出（v3.11.8）
# ══════════════════════════════════════════════════════════════════
#
# ## 字段
#
#     clip["fade_in_ms"]   淡入时长（毫秒，0/缺失 = 不淡入）
#     clip["fade_out_ms"]  淡出时长（毫秒，0/缺失 = 不淡出）
#
# 与 BGM 的 `fade_in` / `fade_out` 分开命名，避免音频/视频口径混淆。
#
# ## 为什么放在 video_model
#
# `layout_at` 也在这里。两个都是「一个 clip 在某个时刻的呈现参数」，
# 所有消费方（video_export._fig_pass / stage_view / remote_control）
# 统一从这里取，不会出现「预览有淡出、导出没有」这种割裂。

_FADE_MIN_MS = 16.0        # 小于一帧的淡入淡出视为无效


def _fade_alpha_impl(clip, t=None):
    """clip 在 clip 内时刻 t（秒）的不透明度系数（0.0~1.0）。

    Args:
        clip: 片段 dict（含 fade_in_ms / fade_out_ms / dur / start）
        t:    clip 内相对时刻（秒）。None = 不淡入淡出（返回 1.0）

    Returns:
        float 0.0~1.0

    边界：
      · t=None                -> 1.0（静态查询，如属性面板）
      · 无 fade 字段          -> 1.0（零开销快路径）
      · 淡入淡出重叠          -> 按比例压缩，保证中间至少一帧全不透明
      · 时长为 0              -> 1.0
    """
    if t is None:
        return 1.0
    if not isinstance(clip, dict):
        return 1.0

    fi = clip.get("fade_in_ms")
    fo = clip.get("fade_out_ms")
    try:
        fi = float(fi) if fi is not None else 0.0
    except (TypeError, ValueError):
        fi = 0.0
    try:
        fo = float(fo) if fo is not None else 0.0
    except (TypeError, ValueError):
        fo = 0.0
    if fi < _FADE_MIN_MS:
        fi = 0.0
    if fo < _FADE_MIN_MS:
        fo = 0.0
    if fi <= 0.0 and fo <= 0.0:
        return 1.0

    try:
        dur = float(clip.get("dur") or 0.0)
    except (TypeError, ValueError):
        dur = 0.0
    if dur <= 0.0:
        return 1.0

    # ★ 单位统一：fade_* 是毫秒，t / dur 是秒 -> 全部换算成秒再比。
    #   （layout keyframes 那次就栽在 t 是秒、duration 是毫秒，这里不要再犯）
    fi /= 1000.0
    fo /= 1000.0

    t = float(t)
    # 越界钳制（k 有乱序/回退，不要因此闪一下）
    if t <= 0.0:
        t = 0.0
    elif t >= dur:
        t = dur

    # 重叠压缩：淡入 + 淡出 > 时长时，等比缩到「中间留一帧」
    total = fi + fo
    if total > dur:
        k = dur / total if total > 0 else 0.0
        fi *= k
        fo *= k

    a = 1.0
    if fi > 0.0 and t < fi:
        a = t / fi
    if fo > 0.0:
        t_from_end = dur - t
        if t_from_end < fo:
            a_end = t_from_end / fo
            if a_end < a:
                a = a_end
    if a < 0.0:
        a = 0.0
    elif a > 1.0:
        a = 1.0
    return a


def fade_alpha_at(clip, t=None):
    """**兼容别名**（v3.11.10）：等价于 alpha_at。

    保留这个名字是因为已有调用方（video_export 的 fig_jobs 构造、
    stage_view 预览、remote_control）都写的是 fade_alpha_at。
    新代码请用 alpha_at —— 它还会处理关键帧。
    """
    return alpha_at(clip, t)


def fade_enabled(clip):
    """这个 clip 有没有淡入淡出（供导出侧做零开销快路径判断）。"""
    if not isinstance(clip, dict):
        return False
    try:
        fi = float(clip.get("fade_in_ms") or 0)
    except (TypeError, ValueError):
        fi = 0.0
    try:
        fo = float(clip.get("fade_out_ms") or 0)
    except (TypeError, ValueError):
        fo = 0.0
    return (fi >= _FADE_MIN_MS) or (fo >= _FADE_MIN_MS)


# ══════════════════════════════════════════════════════════════════
# clip 关键帧不透明度（v3.11.10，参考剪映）
# ══════════════════════════════════════════════════════════════════
#
# ## 数据结构
#
#     clip["alpha_keyframes"] = [
#         {"t": 0,    "v": 1.0},     # clip 内 0ms  -> 不透明
#         {"t": 2000, "v": 0.0},     # clip 内 2s    -> 全透明
#         {"t": 3500, "v": 1.0},
#     ]
#
#     t: clip 内相对**毫秒**（绝对，不是相对上一帧）
#     v: 0.0 ~ 1.0
#
# ## 为什么要绝对 t 而不是 duration
#
# 剪映的不透明度关键帧交互是「播放头在哪，就在那加一个」——
# 用绝对时刻最直观，且增删关键帧不会影响其它帧的位置。
# （layout 关键帧用 duration 是跟随 camera_path 的既有引擎语义，两者不同源。）

_ALPHA_KF_MIN_GAP_MS = 16.0    # 同一位置（<半帧）视为同一个关键帧


def _alpha_kf_clean(raw):
    """清洗 alpha 关键帧：返回 [(t_ms, v), ...] 按 t 升序；非法返回 []。"""
    if not isinstance(raw, list):
        return []
    out = []
    for kf in raw:
        if not isinstance(kf, dict):
            continue
        try:
            t = float(kf.get("t"))
            v = float(kf.get("v"))
        except (TypeError, ValueError):
            continue
        if t < 0.0:
            t = 0.0
        if v < 0.0:
            v = 0.0
        elif v > 1.0:
            v = 1.0
        out.append((t, v))
    if not out:
        return []
    out.sort(key=lambda x: x[0])
    # 去掉几乎重合的（保留后一个 = 后来者覆盖）
    merged = []
    for t, v in out:
        if merged and abs(t - merged[-1][0]) < _ALPHA_KF_MIN_GAP_MS:
            merged[-1] = (t, v)
        else:
            merged.append((t, v))
    return merged


def alpha_keyframes(clip):
    """clip 的关键帧列表（清洗后）；没有返回 []。"""
    if not isinstance(clip, dict):
        return []
    return _alpha_kf_clean(clip.get("alpha_keyframes"))


def has_alpha_keyframes(clip):
    """这个 clip 有没有**有效**的关键帧动画（>=2 帧）。"""
    return len(alpha_keyframes(clip)) >= 2


def alpha_at(clip, t=None):
    """clip 在 clip 内时刻 t（秒）的不透明度（0.0~1.0）。

    优先级：
      ① alpha_keyframes（>=2 帧）-> 线性插值；超出两端保持端点值
      ② fade_in_ms / fade_out_ms -> 原有线性淡入淡出
      ③ 都没有                  -> 1.0

    Args:
        clip: 片段 dict
        t:    clip 内相对时刻（秒）。None = 静态查询（返回首帧值或 1.0）

    **绝不抛异常**：任何异常都退化为 1.0。
    """
    if not isinstance(clip, dict):
        return 1.0
    try:
        kfs = alpha_keyframes(clip)
        if len(kfs) >= 2:
            if t is None:
                # 静态查询：返回第一个关键帧的值（属性面板回填用）
                return kfs[0][1]
            try:
                tf = float(t)
            except (TypeError, ValueError):
                return kfs[0][1]
            if tf < 0.0:
                tf = 0.0
            ms = tf * 1000.0
            # 超出两端：保持端点
            if ms <= kfs[0][0]:
                return kfs[0][1]
            if ms >= kfs[-1][0]:
                return kfs[-1][1]
            for i in range(len(kfs) - 1):
                t0, v0 = kfs[i]
                t1, v1 = kfs[i + 1]
                if t0 <= ms <= t1:
                    span = t1 - t0
                    if span <= 1e-9:
                        return v1
                    p = (ms - t0) / span
                    a = v0 + (v1 - v0) * p
                    return 0.0 if a < 0.0 else (1.0 if a > 1.0 else a)
            return kfs[-1][1]
        # ★ v3.11.18：退到 fade，但 fade 也「没有」时要认**静态 alpha**。
        #
        # 修的真 bug：`clip["alpha"]`（UI 上不建关键帧、直接拖滑块设的
        # 静态不透明度）此前**没有任何代码消费** —— `alpha_at` 不读它
        # （永远返 1.0）、`alpha_enabled` 不认它（永远返 False，导出侧
        # 直接走零开销快路径跳过）。实测：clip 上写 alpha=0.0，
        # 合成画面亮度仍是 200.00（完全不透明），预览和导出都看不到变化。
        #
        # 现在：fade 没生效时，若写了静态 alpha 就用它。
        # 注意 fade 优先于静态（fade 是「更具体的时间函数」）。
        if fade_enabled(clip):
            return _fade_alpha_impl(clip, t)
        return _static_alpha(clip)
    except Exception:
        return 1.0


def _static_alpha(clip):
    """clip 的静态不透明度（clip["alpha"]），无字段/非法值 -> 1.0。

    v3.11.18：这个字段以前没有任何消费者（见 alpha_at 里的说明）。

    ⚠ **不能用 `clip.get("alpha") or 1.0`**：alpha=0.0 是合法值（完全透明），
    但 `0.0 or 1.0` 会得到 1.0 —— 实测因此「alpha=0 时画面仍全亮」。
    必须显式判 None。这个坑本项目踩过多次（`x or []` 破坏原引用）。
    """
    if not isinstance(clip, dict):
        return 1.0
    raw = clip.get("alpha")
    if raw is None:
        return 1.0
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return 1.0
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def alpha_enabled(clip):
    """这个 clip 有没有任何 alpha 设置（关键帧 / 淡入淡出 / 静态值）。

    导出侧用它做零开销快路径判断 —— 返回 False 时下游完全跳过 alpha 计算。
    ★ v3.11.18：**必须认静态 alpha**，否则 UI 设的静态不透明度被整段忽略
    （实测 bug：alpha=0.0 时画面仍全亮）。
    """
    try:
        if has_alpha_keyframes(clip):
            return True
        if fade_enabled(clip):
            return True
        return _static_alpha(clip) < 0.999
    except Exception:
        return False


def alpha_keyframe_at(clip, t, tol_ms=40.0):
    """找 t（秒）附近是否已有关键帧；返回索引或 -1。

    供 UI 的菱形按钮判断「当前是添加还是删除」。
    """
    kfs = alpha_keyframes(clip)
    if not kfs or t is None:
        return -1
    try:
        ms = float(t) * 1000.0
    except (TypeError, ValueError):
        return -1
    for i, (kt, _kv) in enumerate(kfs):
        if abs(kt - ms) <= tol_ms:
            return i
    return -1


def set_alpha_keyframe(clip, t, v, tol_ms=40.0):
    """在 t（秒）处设置/更新一个关键帧。返回 (ok, msg)。

    · 该位置已有关键帧（±tol_ms）-> 更新它的值
    · 否则插入新帧并保持 t 升序
    · 最多 200 帧（防误操作刷爆）
    """
    if not isinstance(clip, dict):
        return False, "clip 非法"
    if t is None:
        return False, "需要播放头位置"
    try:
        tf = float(t)
    except (TypeError, ValueError):
        return False, "t 非法"
    if tf < 0.0:
        tf = 0.0
    try:
        vf = float(v)
    except (TypeError, ValueError):
        return False, "值非法"
    vf = 0.0 if vf < 0.0 else (1.0 if vf > 1.0 else vf)

    kfs = alpha_keyframes(clip)
    if len(kfs) >= 200:
        return False, "关键帧过多（上限 200）"
    ms = tf * 1000.0
    idx = alpha_keyframe_at(clip, tf, tol_ms=tol_ms)
    if idx >= 0:
        kfs[idx] = (kfs[idx][0], vf)
        msg = "已更新关键帧 #%d（%.2fs = %.0f%%）" % (idx + 1, tf, vf * 100)
    else:
        kfs.append((ms, vf))
        kfs.sort(key=lambda x: x[0])
        msg = "已添加关键帧（%.2fs = %.0f%%，共 %d 帧）" % (
            tf, vf * 100, len(kfs))
    clip["alpha_keyframes"] = [{"t": round(a, 1), "v": round(b, 4)}
                              for a, b in kfs]
    return True, msg


def remove_alpha_keyframe(clip, t, tol_ms=40.0):
    """删除 t（秒）处的关键帧。返回 (ok, msg)。"""
    if not isinstance(clip, dict):
        return False, "clip 非法"
    kfs = alpha_keyframes(clip)
    idx = alpha_keyframe_at(clip, t, tol_ms=tol_ms)
    if idx < 0:
        return False, "该位置没有关键帧"
    kfs.pop(idx)
    if kfs:
        clip["alpha_keyframes"] = [{"t": round(a, 1), "v": round(b, 4)}
                                  for a, b in kfs]
    else:
        clip.pop("alpha_keyframes", None)
    return True, "已删除关键帧（剩 %d 帧）" % len(kfs)
