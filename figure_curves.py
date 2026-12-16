# -*- coding: utf-8 -*-
"""figure_curves.py —— 角色属性曲线 + 断点检测（用户需求）。

## 需求原话

> 做一个命令，使 Agent 快速获取某个角色的属性曲线，如 x 位置曲线
> （x 值为纵轴、时间为横轴）、y 位置曲线、size 曲线、alpha 曲线。
> 这样 Agent 能快速发现动画的**断点**，以便对出现断点的时间点进行检查。

## 为什么这个命令有价值

Agent 排查「这个角色为什么突然跳了一下」时，现在的办法是：
    timeline.sample 逐点采样 -> 自己比对 -> 猜哪里跳了

曲线命令把这件事变成一次调用，并且**自动标出断点**。

## 「断点」的三种定义（必须区分）

| 类型 | 定义 | 严重度 |
|---|---|---|
| **jump** | 相邻采样点差值超过阈值（数值突变） | 高 —— 视觉上会"跳" |
| **gap** | 该角色在某段时间**没有 clip**（画面消失） | 高 —— 除非有意 |
| **kink** | 一阶差分的方向突变（速度不连续） | 中 —— 可能看起来"顿一下" |

还有两个派生信号：

| 类型 | 定义 |
|---|---|
| **clip_edge** | clip 边界（首尾相接处）—— 跟随/非跟随的切换点 |
| **flat** | 长时间完全不变 —— 可能忘了做动画 |

## 采样策略

不用固定间隔盲采。**在关键帧时刻和 clip 边界加密**，
中间用粗间隔。理由：断点几乎总在关键帧或边界附近，
均匀粗采样会把突变"糊"成缓变。

具体：
    ① 关键帧时刻 ±0 必采
    ② clip 边界 ±0 必采
    ③ 中间按 `step` 均匀补
    ④ 合并去重、排序、裁剪到区间

## 输出形态

因为要「曲线」，给两样东西：
    · `series`  结构化数据（t / value 数组）+ 统计量 + 断点列表
    · `svg`     SVG 折线图（时间横轴、值纵轴），可直接给人看

SVG 而不是 PNG：文本可读、可 diff、体积极小，且**不需要渲染管线**。
"""
import contextlib
import io
import os
import sys

ROOT = r"D:\work\puppet\muppet_studio"
sys.path.insert(0, ROOT)

#: 四个通道的定义：名字 -> (从 layout 取哪个键, 单位, 中文)
CHANNELS = {
    "x": ("x", "", "X 位置"),
    "y": ("y", "", "Y 位置"),
    "size": ("scale", "x", "大小"),
    "rot": ("rot", "°", "旋转"),
}
#: alpha 不在 layout 里，单独处理
ALPHA = "alpha"
ALL_CHANNELS = ("x", "y", "size", "rot", ALPHA)


def _clip_span(c):
    try:
        s = float(c.get("start") or 0.0)
        d = float(c.get("dur") or 0.0)
        return s, s + d
    except (TypeError, ValueError):
        return 0.0, 0.0


def _kf_times(c):
    """clip 的所有关键帧绝对时刻（layout 与 alpha 各自格式不同）。"""
    out = set()
    lay = c.get("layout") or {}
    kfs = lay.get("keyframes")
    if isinstance(kfs, list):
        base = float(c.get("start") or 0.0)
        acc = base
        for k in kfs:
            if not isinstance(k, dict):
                continue
            with contextlib.suppress(Exception):
                d = float(k.get("duration") or 0.0) / 1000.0
                out.add(round(acc, 4))
                acc += d
                out.add(round(acc, 4))
    # alpha_keyframes: [{"t": 相对毫秒, "v": 值}]
    aks = c.get("alpha_keyframes")
    if isinstance(aks, list):
        base = float(c.get("start") or 0.0)
        for k in aks:
            if not isinstance(k, dict):
                continue
            with contextlib.suppress(Exception):
                out.add(round(base + float(k.get("t") or 0) / 1000.0, 4))
    # 淡入淡出边界也是断点候选
    base = float(c.get("start") or 0.0)
    for key in ("fade_in_ms", "fade_out_ms"):
        with contextlib.suppress(Exception):
            v = float(c.get(key) or 0) / 1000.0
            if v > 0:
                out.add(round(base + v, 4))
    return out


def _track_of_role(proj, role):
    """按角色名找轨道。支持「爱音」匹配「FIG-爱音」。"""
    import video_model as V
    want = str(role or "").strip()
    if not want:
        return None
    tracks = list(V._tracks_of(proj, None))
    # ① 精确
    for t in tracks:
        if str(t.get("name") or "") == want:
            return t
    # ② FIG-xxx
    for t in tracks:
        nm = str(t.get("name") or "")
        if nm.upper().startswith("FIG") and want in nm:
            return t
    # ③ 名字里含
    for t in tracks:
        if want in str(t.get("name") or ""):
            return t
    # ④ 按 model path 里的目录名
    for t in tracks:
        for c in (t.get("clips") or []):
            p = str(((c.get("source") or {}).get("path")) or "")
            if want and want in p:
                return t
    return None


def _sample_at(V, track, clip, t, channel):
    """某时刻某通道的值（含跟随）。返回 (value, source)。"""
    lay = V.layout_at_abs(clip, t)
    src = "clip"
    with contextlib.suppress(Exception):
        if V.follow_enabled(clip):
            inh = V.inherited_of(track, clip)
            if isinstance(inh, dict):
                lay = V.merge_layout_with_inherited(
                    lay, inh.get("layout") or {}, clip)
                src = "follow"
    if channel == ALPHA:
        a = 1.0
        with contextlib.suppress(Exception):
            if V.alpha_enabled(clip):
                a = float(V.alpha_at(
                    clip, max(0.0, t - float(clip.get("start") or 0.0))))
            else:
                inh = None
                with contextlib.suppress(Exception):
                    if V.follow_enabled(clip):
                        inh = V.inherited_of(track, clip)
                if isinstance(inh, dict) and inh.get("alpha") is not None:
                    a = float(inh.get("alpha"))
                    src = "follow"
        return a, src
    key = CHANNELS.get(channel, ("x", "", ""))[0]
    with contextlib.suppress(Exception):
        return float(lay.get(key)), src
    return None, src


def sample_series(wb, proj, role, from_sec=None, to_sec=None,
                  step=None, channels=None, aid=None):
    """采样某角色的属性时间序列。

    返回 dict：
        ok / role / track / channels / from / to / samples
        series {channel: {"t": [...], "v": [...], "min": .., "max": ..}}
        breaks [...]          断点（jump / gap / kink / clip_edge / flat）
        clips [...]           该轨道上的 clip 元信息
    """
    import video_model as V
    tr = _track_of_role(proj, role)
    if tr is None:
        return {"ok": False,
                "error": "找不到角色 %r 的轨道（可用 track.list 看轨道名）"
                         % (role,)}
    clips = sorted([c for c in (tr.get("clips") or [])
                    if isinstance(c, dict)], key=_clip_span)
    if not clips:
        return {"ok": False, "error": "角色 %r 的轨道上没有片段" % (role,)}

    t_lo_all = min(_clip_span(c)[0] for c in clips)
    t_hi_all = max(_clip_span(c)[1] for c in clips)
    try:
        t0 = float(from_sec) if from_sec is not None else t_lo_all
        t1 = float(to_sec) if to_sec is not None else t_hi_all
    except (TypeError, ValueError):
        return {"ok": False, "error": "from_sec / to_sec 必须是数字"}
    t0 = max(t_lo_all, t0)
    t1 = min(t_hi_all, t1)
    if t1 <= t0:
        return {"ok": False,
                "error": "区间无效（%.2f ~ %.2f）" % (t0, t1)}

    try:
        base_step = float(step) if step is not None else 0.1
    except (TypeError, ValueError):
        base_step = 0.1
    base_step = max(0.02, min(2.0, base_step))

    chans = [c for c in (channels or ALL_CHANNELS) if c in ALL_CHANNELS]
    if not chans:
        chans = list(ALL_CHANNELS)

    # ---- 采样时刻：关键帧/边界必采 + 均匀补 ----
    times = set()
    # 均匀
    n = max(2, int(round((t1 - t0) / base_step)) + 1)
    for i in range(n):
        times.add(round(t0 + (t1 - t0) * i / float(n - 1), 4))
    # 关键帧与边界
    edges = set()
    for c in clips:
        s, e = _clip_span(c)
        for tt in (s, e):
            if t0 - 1e-9 <= tt <= t1 + 1e-9:
                edges.add(round(tt, 4))
                times.add(round(tt, 4))
                # 边界的左右邻采样（检出跳变必须贴近边界）
                for d in (-0.001, 0.001):
                    x = round(tt + d, 4)
                    if t0 <= x <= t1:
                        times.add(x)
        for tt in _kf_times(c):
            if t0 - 1e-9 <= tt <= t1 + 1e-9:
                times.add(round(tt, 4))
                for d in (-0.001, 0.001):
                    x = round(tt + d, 4)
                    if t0 <= x <= t1:
                        times.add(x)
    times = sorted(times)
    if len(times) > 4000:
        # 防爆：粗化
        k = len(times) / 4000.0
        times = [times[int(i * k)] for i in range(4000)]

    # ---- 逐点采样 ----
    series = {ch: {"t": [], "v": [], "src": []} for ch in chans}
    for t in times:
        cur = None
        for c in clips:
            s, e = _clip_span(c)
            if s - 1e-9 <= t < e - 1e-9 or (abs(t - e) < 1e-9):
                cur = c
                break
        if cur is None:
            continue
        for ch in chans:
            v, src = _sample_at(V, tr, cur, t, ch)
            if v is None:
                continue
            series[ch]["t"].append(t)
            series[ch]["v"].append(round(float(v), 5))
            series[ch]["src"].append(src)

    # ---- 统计 ----
    out_series = {}
    for ch in chans:
        s = series[ch]
        vs = s["v"]
        if not vs:
            out_series[ch] = {"t": [], "v": [], "min": None, "max": None,
                              "count": 0}
            continue
        out_series[ch] = {
            "t": s["t"],
            "v": vs,
            "min": min(vs),
            "max": max(vs),
            "count": len(vs),
            "unit": (CHANNELS.get(ch) or (None, ""))[1] if ch in CHANNELS
            else "",
            "label": (CHANNELS.get(ch) or (None, None, ch))[2]
            if ch in CHANNELS else "不透明度",
        }

    # ---- 断点检测 ----
    breaks = []
    # ① gap：clip 覆盖的空洞
    covered = []
    for c in clips:
        s, e = _clip_span(c)
        s2, e2 = max(s, t0), min(e, t1)
        if e2 > s2:
            covered.append((s2, e2))
    covered.sort()
    merged = []
    for s, e in covered:
        if merged and s <= merged[-1][1] + 1e-6:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    cursor = t0
    for s, e in merged:
        if s - cursor > 0.05:
            breaks.append({
                "kind": "gap",
                "t": [round(cursor, 3), round(s, 3)],
                "severity": "high",
                "detail": "%.2f~%.2fs 该角色没有片段（画面消失 %.2fs）"
                          % (cursor, s, s - cursor),
            })
        cursor = max(cursor, e)
    if t1 - cursor > 0.05:
        breaks.append({
            "kind": "gap", "t": [round(cursor, 3), round(t1, 3)],
            "severity": "high",
            "detail": "%.2f~%.2fs 该角色没有片段（画面消失 %.2fs）"
                      % (cursor, t1, t1 - cursor),
        })

    # ② jump / kink：逐通道看相邻采样
    for ch in chans:
        s = series[ch]
        ts, vs = s["t"], s["v"]
        if len(vs) < 3:
            continue
        span = (max(vs) - min(vs)) or 1.0
        # ★ 跳变阈值（实测调过：原来 25% 把「动画播完回静态值」也报成突变）
        #
        # 实测反例（7话 爱音 size）：24.444s 从 0.8712 -> 0.8500，
        # 差值 0.021，占全量程 0.0382 的 55% —— 超阈值，但这**是正常的**：
        # 关键帧动画播完回到静态值，设计如此。
        #
        # 判定规则改成：
        #   ① 阈值提到全量程 35% 且绝对值下限更高
        #   ② **落在关键帧/片段边界** -> 降级 low（设计如此）
        #   ③ 只有「镜内突然跳」（不在任何边界附近）才是 high
        _kf_all = set()
        for _c in clips:
            _kf_all |= _kf_times(_c)
        thr = 0.30 if ch == ALPHA else max(0.03, span * 0.35)
        for i in range(1, len(vs)):
            dv = vs[i] - vs[i - 1]
            dt = ts[i] - ts[i - 1]
            if dt <= 1e-9:
                continue
            if abs(dv) >= thr:
                # ★ at_edge 的真义：**两个 clip 之间的接缝**
                #
                # 第一版把「任何 clip 的首尾」都算 boundary，于是单片段
                # 工程里 clip 自己有 keyframes 时：
                #   at_edge=True（首/尾） + at_kf=True -> 判 low
                #   —— 但那个位置根本不在接缝上，应该走 at_kf 分支
                #
                # 实测（tests/test_figure_curves ⑤）：单片段 + 关键帧陡降，
                # 报 at_edge=True at_kf=True sev=high —— 逻辑分支走错了。
                #
                # 现在只把「某 clip 的 end 等于另一个 clip 的 start」算接缝。
                _seams = set()
                for _i, _c1 in enumerate(clips):
                    _e1 = _clip_span(_c1)[1]
                    for _j, _c2 in enumerate(clips):
                        if _i == _j:
                            continue
                        if abs(_clip_span(_c2)[0] - _e1) < 1e-6:
                            _seams.add(round(_e1, 4))
                at_edge = any(abs(ts[i] - sx) < 0.02
                              or abs(ts[i - 1] - sx) < 0.02
                              for sx in _seams)
                at_kf = any(abs(ts[i] - k) < 0.02
                            or abs(ts[i - 1] - k) < 0.02 for k in _kf_all)
                # ★ 严重度判定（实测修正过两轮）
                #
                # 第一版：只要 at_edge 或 at_kf 就降级 low。
                # 结果把**真问题**也降级了：
                #   c2 关掉跟随、自己 x=0.5，而前一段末帧 0.8
                #   -> 边界处跳 0.3，这是"该跟随却没跟随"，必须报 high
                #
                # 正确判据：**边界处的跳变要看该 clip 有没有开跟随**
                #   跟随开启 -> 不该跳，跳了是真问题        high
                #   跟随关闭 -> 用户明确要求各自独立，设计如此  low
                #   关键帧处 -> 动画曲线本身，设计如此        low
                #   镜内无边界无关键帧 -> 数据坏了            high
                _cl = None
                for _c in clips:
                    _s, _e = _clip_span(_c)
                    if _s - 1e-6 <= ts[i] <= _e + 1e-6:
                        _cl = _c
                        break
                _follow = bool(V.follow_enabled(_cl)) if _cl else False
                if at_edge:
                    # 边界跳变：跟随开启才算真问题
                    sev = "high" if _follow else "low"
                elif at_kf:
                    sev = "low"          # 关键帧动画本身
                else:
                    sev = "high"         # 镜内无故跳变
                where = ""
                if at_edge and at_kf:
                    where = ("，位于片段边界+关键帧（跟随%s，%s）"
                             % ("开启" if _follow else "关闭",
                                "★ 该跟随却没跟随" if _follow else "设计如此"))
                elif at_edge:
                    where = ("，位于片段边界（跟随%s，%s）"
                             % ("开启" if _follow else "关闭",
                                "★ 该跟随却没跟随" if _follow else "设计如此"))
                elif at_kf:
                    where = "，位于关键帧（设计如此）"
                else:
                    where = "，★ 镜内无故跳变"
                breaks.append({
                    "kind": "jump",
                    "channel": ch,
                    "t": [round(ts[i - 1], 3), round(ts[i], 3)],
                    "from": vs[i - 1],
                    "to": vs[i],
                    "delta": round(dv, 4),
                    "severity": sev,
                    "at_clip_edge": bool(at_edge),
                    "at_keyframe": bool(at_kf),
                    "detail": "%s 在 %.3fs 突变 %+.*f（%.4f -> %.4f）%s"
                              % (ch, ts[i], 3, dv, vs[i - 1], vs[i], where),
                })
        # kink：一阶差分的符号/量级突变
        if len(vs) >= 4:
            d = [vs[i] - vs[i - 1] for i in range(1, len(vs))]
            med = sorted(abs(x) for x in d)[len(d) // 2] or 1e-9
            for i in range(1, len(d)):
                if (d[i] * d[i - 1] < 0 and abs(d[i]) > med * 8
                        and abs(d[i]) > (0.02 if ch != ALPHA else 0.15)):
                    breaks.append({
                        "kind": "kink",
                        "channel": ch,
                        "t": round(ts[i], 3),
                        "severity": "medium",
                        "detail": "%s 在 %.3fs 方向突变（速度 %.4f -> %.4f）"
                                  % (ch, ts[i], d[i - 1], d[i]),
                    })

    # ③ flat：长时间完全不变
    #
    # ★ 实测噪音治理：原来对**所有通道**报 flat，结果 7话 爱音 报出
    #    rot 0~604s、alpha 0~604s「可能忘了做动画」—— 这两个通道
    #    本来就该全程恒定，报了只是噪音（35 个断点里 30+ 是这种）。
    #
    # 修法：
    #   · x / y / size：本来就"应该会动" -> 照常报
    #   · rot / alpha：只有**该通道在本区间内曾经动过**才报
    #     （说明这里该动却没动，那才可疑）
    SHOULD_MOVE = {"x", "y", "size"}
    for ch in chans:
        s = series[ch]
        ts, vs = s["t"], s["v"]
        if len(vs) < 10:
            continue
        span_ch = (max(vs) - min(vs)) if vs else 0.0
        if ch not in SHOULD_MOVE and span_ch < 1e-6:
            continue          # rot/alpha 全程恒定 -> 不报
        # flat 的最小持续时长：短片段本来就不动，报出来是噪音
        min_dur = 8.0
        run_start = 0
        for i in range(1, len(vs) + 1):
            if i == len(vs) or abs(vs[i] - vs[run_start]) > 1e-9:
                dur = ts[min(i, len(ts) - 1)] - ts[run_start]
                # ★ 只报**长于区间 30%** 的恒定段 —— 短视频里的正常停顿
                # 不该被报成"忘了做动画"
                long_enough = dur >= max(min_dur, (t1 - t0) * 0.30)
                if long_enough and i - run_start >= 8:
                    breaks.append({
                        "kind": "flat",
                        "channel": ch,
                        "t": [round(ts[run_start], 3),
                              round(ts[min(i, len(ts) - 1)], 3)],
                        "value": vs[run_start],
                        "severity": "low",
                        "detail": "%s 在 %.1f~%.1fs 完全不变（%.1fs）"
                                  % (ch, ts[run_start],
                                     ts[min(i, len(ts) - 1)], dur),
                    })
                run_start = i

    # 排序：严重度高的在前，同严重度按时间
    sev_rank = {"high": 0, "medium": 1, "low": 2}
    breaks.sort(key=lambda b: (sev_rank.get(b.get("severity"), 9),
                               b["t"][0] if isinstance(b["t"], list)
                               else b["t"]))

    return {
        "ok": True,
        "role": role,
        "track": str(tr.get("name") or ""),
        "track_id": tr.get("id"),
        "from": round(t0, 3),
        "to": round(t1, 3),
        "step": base_step,
        "samples": len(times),
        "channels": chans,
        "series": out_series,
        "breaks": breaks,
        "break_kinds": sorted({b["kind"] for b in breaks}),
        "clips": [{
            "id": c.get("id"),
            "start": round(_clip_span(c)[0], 3),
            "end": round(_clip_span(c)[1], 3),
            "follow": bool(V.follow_enabled(c)),
            "has_kf": bool((c.get("layout") or {}).get("keyframes")),
            "has_alpha_kf": bool(c.get("alpha_keyframes")),
        } for c in clips],
    }


# ══════════════════════════════════════════════════════════════════
#  SVG 曲线图
# ══════════════════════════════════════════════════════════════════

_PALETTE = {"x": "#4da3ff", "y": "#5fd67a", "size": "#ffb84d",
            "rot": "#c58cff", "alpha": "#ff6b8a"}


def render_svg(data, width=1000, row_h=150, pad=44):
    """把 series 画成 SVG 折线图（每通道一行，时间横轴）。

    为什么用 SVG 不用 PNG：
        · 文本可读、可 diff（Agent/人都能直接看懂数值）
        · 体积 2~10 KB，比 PNG 小两个数量级
        · 不需要渲染管线，纯字符串拼装
    """
    if not isinstance(data, dict) or not data.get("ok"):
        return ""
    chans = [c for c in data.get("channels") or [] if
             (data.get("series") or {}).get(c, {}).get("v")]
    if not chans:
        return ""
    t0, t1 = data.get("from") or 0.0, data.get("to") or 1.0
    span = max(1e-6, t1 - t0)
    H = pad * 2 + row_h * len(chans) + 30
    W = width
    plot_w = W - pad * 2

    def X(t):
        return pad + (t - t0) / span * plot_w

    out = []
    out.append(
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
        'viewBox="0 0 %d %d" font-family="monospace">' % (W, H, W, H))
    out.append('<rect width="%d" height="%d" fill="#14181f"/>' % (W, H))
    out.append('<text x="%d" y="22" fill="#e8eef7" font-size="14">'
               '%s — 属性曲线（%.2f~%.2fs）</text>'
               % (pad, _esc(str(data.get("role") or "")), t0, t1))

    sev_col = {"high": "#ff5f56", "medium": "#ffbd2e", "low": "#5f6b7a"}
    for idx, ch in enumerate(chans):
        top = pad + 30 + idx * row_h
        bot = top + row_h - 26
        s = data["series"][ch]
        ts, vs = s["t"], s["v"]
        vmin, vmax = s.get("min"), s.get("max")
        if vmin is None or vmax is None:
            continue
        if abs(vmax - vmin) < 1e-9:
            vmin, vmax = vmin - 0.5, vmax + 0.5
        vr = vmax - vmin

        def Y(v):
            return bot - (v - vmin) / vr * (bot - top)

        col = _PALETTE.get(ch, "#9aa7b8")
        # 行背景 + 标题
        out.append('<rect x="%d" y="%d" width="%d" height="%d" '
                   'fill="#1b2029" stroke="#2a3140"/>'
                   % (pad, top, plot_w, bot - top))
        out.append('<text x="%d" y="%d" fill="%s" font-size="12">'
                   '%s  [%.4f ~ %.4f]</text>'
                   % (pad + 6, top + 14, col, _esc(ch), vmin, vmax))
        # 网格（3 条水平线）
        for k in (0.25, 0.5, 0.75):
            yy = top + (bot - top) * k
            out.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" '
                       'stroke="#232a36" stroke-width="1"/>'
                       % (pad, yy, pad + plot_w, yy))
        # 折线（★ 降采样：4000 点画出来 320KB，且屏幕上看不出差别）
        #
        # 策略：超过 800 点时按等间隔抽，但**断点附近 ±0.15s 的点保留**
        # （否则抽掉了突变点，图上看不出跳变）。
        if len(ts) >= 2:
            keep = list(range(len(ts)))
            if len(ts) > 800:
                keep = set()
                kh = 800.0 / len(ts)
                idx = 0.0
                while int(idx) < len(ts):
                    keep.add(int(idx))
                    idx += 1.0 / kh
                # 保留断点邻域
                for b in (data.get("breaks") or []):
                    if b.get("kind") == "gap" or b.get("channel") != ch:
                        continue
                    tc = b["t"][0] if isinstance(b["t"], list) else b["t"]
                    for j, tv in enumerate(ts):
                        if abs(tv - float(tc)) <= 0.15:
                            keep.add(j)
                keep = sorted(keep)
            pts = " ".join("%.1f,%.1f" % (X(ts[j]), Y(vs[j])) for j in keep)
            out.append('<polyline points="%s" fill="none" stroke="%s" '
                       'stroke-width="1.6"/>' % (pts, col))
        # clip 边界竖线
        for c in (data.get("clips") or []):
            for tb in (c.get("start"), c.get("end")):
                if tb is None or not (t0 <= float(tb) <= t1):
                    continue
                out.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" '
                           'stroke="#3a4453" stroke-width="1" '
                           'stroke-dasharray="3,3"/>'
                           % (X(float(tb)), top, X(float(tb)), bot))
        # 断点标记（只画本通道的，gap 画在所有行）
        for b in (data.get("breaks") or []):
            if b.get("kind") != "gap" and b.get("channel") != ch:
                continue
            tc = b["t"][0] if isinstance(b["t"], list) else b["t"]
            if not (t0 - 0.1 <= float(tc) <= t1 + 0.1):
                continue
            c2 = sev_col.get(b.get("severity"), "#888")
            out.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" '
                       'stroke="%s" stroke-width="1.4" opacity="0.85"/>'
                       % (X(float(tc)), top, X(float(tc)), bot, c2))
            out.append('<circle cx="%.1f" cy="%d" r="3" fill="%s"/>'
                       % (X(float(tc)), top + 3, c2))
        # 通道名
        out.append('<text x="%d" y="%d" fill="#7d8899" font-size="11">%s</text>'
                   % (pad + plot_w - 60, bot + 16, _esc(ch)))

    # 时间轴
    y_axis = pad + 30 + row_h * len(chans)
    out.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#3a4453"/>'
               % (pad, y_axis, pad + plot_w, y_axis))
    n_tick = 8
    for i in range(n_tick + 1):
        t = t0 + span * i / n_tick
        out.append('<text x="%.1f" y="%d" fill="#7d8899" font-size="10" '
                   'text-anchor="middle">%.1f</text>'
                   % (X(t), y_axis + 14, t))
    out.append('</svg>')
    return "\n".join(out)


def _esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def summarize(data):
    """一句话总结。"""
    if not isinstance(data, dict) or not data.get("ok"):
        return "曲线采样失败：%s" % (data or {}).get("error", "未知")
    bs = data.get("breaks") or []
    if not bs:
        return ("%s 在 %.2f~%.2fs 无断点（%d 个采样点）"
                % (data.get("role"), data.get("from"), data.get("to"),
                   data.get("samples") or 0))
    by = {}
    for b in bs:
        by[b["kind"]] = by.get(b["kind"], 0) + 1
    bits = ["%s×%d" % (k, v) for k, v in sorted(by.items())]
    highs = [b for b in bs if b.get("severity") == "high"]
    msg = "%s 在 %.2f~%.2fs 发现 %d 个断点（%s）" % (
        data.get("role"), data.get("from"), data.get("to"), len(bs),
        "/".join(bits))
    if highs:
        t_first = highs[0]["t"]
        tf = t_first[0] if isinstance(t_first, list) else t_first
        msg += "，首个严重断点在 %.3fs" % tf
    return msg
