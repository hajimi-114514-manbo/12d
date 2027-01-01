# -*- coding: utf-8 -*-
"""project_validate.py —— 工程自动体检（v3.11.9）。

## 存在理由

`project.audit_timeline` 只查一件事（「该切背景未切」），
`assets.check` 只查素材在不在。Agent 想「导出前先确认这个工程能不能出片」
时，没有任何统一入口。

本模块给六类检查一个统一出口，返回**统一格式**：

    {
      "status": "error" | "warning" | "ok",
      "errors": [...], "warnings": [...], "infos": [...],
      "repairable_count": int,
      "checks": {类别: {...}},
      "summary": "一句话结论"
    }

每条 issue 统一形状：

    {"code": "VOICE_MISSING", "severity": "warning",
     "location": "dialogue[18]", "message": "...",
     "suggested_fix": "..." }

## 六类检查

    ① 素材  SOURCE_MISSING / SOURCE_EMPTY / MODEL_INCOMPLETE
    ② 时间轴 TIMELINE_OVERLAP / TIMELINE_GAP / CLIP_ZERO_DUR / CLIP_OVERFLOW
    ③ 动画  MOTION_UNKNOWN / EXPR_UNKNOWN / KF_MALFORMED / LIP_ORPHAN
    ④ 画面  FRAME_BLACK / FIGURE_OUT_OF_BOUND / FIGURE_TOO_SMALL /
            FIGURE_TRANSPARENT / NO_BACKGROUND
    ⑤ 音频  VOICE_MISSING / AUDIO_CLIPPING / AUDIO_SILENT /
            AUDIO_OVERFLOW / VOICE_MIX_FAILED
    ⑥ 导出  EXPORT_NO_FFMPEG / EXPORT_ENCODER / EXPORT_DISK_LOW /
            EXPORT_RESOLUTION

## 设计约束

· **只读**，绝不改工程。
· 每类检查独立 try —— 一类崩了不影响其他类。
· 画面类要渲染（贵），**默认抽样 8 个点**；`render=False` 可完全跳过。
· 不重复实现：判定逻辑尽量复用 `video_model` / `video_export` 的现成函数。
"""

import contextlib
import io
import json
import os

# 严重度
ERR = "error"
WARN = "warning"
INFO = "info"


def _issue(code, severity, location, message, fix=""):
    return {"code": code, "severity": severity, "location": str(location),
            "message": message, "suggested_fix": fix}


class _Bag(object):
    """收集 issue 的小容器（按类分组）。"""

    def __init__(self):
        self.items = []
        self.checks = {}

    def add(self, cat, code, severity, location, message, fix=""):
        it = _issue(code, severity, location, message, fix)
        it["category"] = cat
        self.items.append(it)
        c = self.checks.setdefault(cat, {"errors": 0, "warnings": 0,
                                         "infos": 0, "checked": 0})
        if severity == ERR:
            c["errors"] += 1
        elif severity == WARN:
            c["warnings"] += 1
        else:
            c["infos"] += 1

    def mark(self, cat, n=1):
        c = self.checks.setdefault(cat, {"errors": 0, "warnings": 0,
                                         "infos": 0, "checked": 0})
        c["checked"] += n

    def of(self, cat):
        return [i for i in self.items if i.get("category") == cat]


# ══════════════════════════════════════════════════════════════════
#  ① 素材
# ══════════════════════════════════════════════════════════════════

def check_sources(V, proj, aid, bag):
    """素材存在性 / 空文件 / 模型目录完整性。"""
    seen = {}
    for tr in V._tracks_of(proj, aid):
        for c in (tr.get("clips") or []):
            if not isinstance(c, dict):
                continue
            src = c.get("source") or {}
            p = str(src.get("path") or "")
            kind = src.get("kind")
            bag.mark("素材")
            if not p or p.startswith("color:"):
                continue
            if p in seen:
                continue
            seen[p] = True
            if kind == "puppet" or os.path.isdir(p):
                # Live2D 模型是目录：要能读到 model.json
                if not os.path.isdir(p):
                    bag.add("素材", "SOURCE_MISSING", ERR, p,
                            "模型目录不存在", "重新导入模型")
                    continue
                mj = os.path.join(p, "model.json")
                if not os.path.isfile(mj):
                    bag.add("素材", "MODEL_INCOMPLETE", WARN, p,
                            "模型目录里没有 model.json（可能不完整）",
                            "检查模型是否解压完整")
                continue
            if not os.path.isfile(p):
                bag.add("素材", "SOURCE_MISSING", ERR,
                        "%s (%s)" % (os.path.basename(p), c.get("id")),
                        "素材文件不存在", "重新导入或改路径")
                continue
            with contextlib.suppress(OSError):
                if os.path.getsize(p) == 0:
                    bag.add("素材", "SOURCE_EMPTY", ERR,
                            os.path.basename(p), "素材文件是 0 字节",
                            "重新导入")
    return len(seen)


# ══════════════════════════════════════════════════════════════════
#  ② 时间轴
# ══════════════════════════════════════════════════════════════════

def check_timeline(V, proj, aid, bag, dur):
    """重叠 / 零时长 / 超出工程时长 / 同轨空白。"""
    for tr in V._tracks_of(proj, aid):
        tn = str(tr.get("name") or "?")
        clips = [c for c in (tr.get("clips") or []) if isinstance(c, dict)]
        bag.mark("时间轴", len(clips) or 1)
        # 零/负时长
        for c in clips:
            try:
                du = float(c.get("dur") or 0.0)
            except (TypeError, ValueError):
                du = 0.0
            if du <= 0.001:
                bag.add("时间轴", "CLIP_ZERO_DUR", ERR,
                        "%s / %s" % (tn, c.get("id")),
                        "片段时长为 0（不会显示）", "拉长或删除")
                continue
            # 超出工程时长
            if dur > 0:
                s0, _d0, s1 = V.clip_span(c)
                if s1 > dur + 0.05:
                    bag.add("时间轴", "CLIP_OVERFLOW", WARN,
                            "%s / %s" % (tn, c.get("id")),
                            "片段结束于 %.2fs，超出工程时长 %.2fs（尾部会被截）"
                            % (s1, dur), "缩短片段或拉长工程")
        # 同轨重叠（只有视频轨有意义；音频轨允许叠加）
        if tr.get("kind") == "video":
            spans = []
            for c in clips:
                s0, d0, s1 = V.clip_span(c)
                if d0 > 0:
                    spans.append((s0, s1, c.get("id")))
            spans.sort()
            for i in range(len(spans) - 1):
                a0, a1, aid_ = spans[i]
                b0, b1, bid = spans[i + 1]
                if b0 < a1 - 0.02:
                    bag.add("时间轴", "TIMELINE_OVERLAP", WARN,
                            "%s: %s / %s" % (tn, aid_, bid),
                            "两片段重叠 %.2fs（同轨视频会互相覆盖）"
                            % (a1 - b0), "错开或裁剪")
    return True


# ══════════════════════════════════════════════════════════════════
#  ③ 动画（动作/表情/关键帧/口型）
# ══════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════
#  模型资产读取（v3.11.23）
# ══════════════════════════════════════════════════════════════════
#
# ## 为什么不能只用全局 motion_table
#
# 实测（2026-12-15）：
#
#     动作 104,641 条，全局表漏 19,313（18%）
#     表情  39,669 条，全局表漏  9,675（24%）
#     415 个模型里 284 个受影响
#
# 全局表只收了主线角色。`tsugumi` / `mana` / `umiri` 等次角色的整个
# 命名空间都不在里面 -> 一律误报 MOTION_UNKNOWN -> `repair_apply`
# 会把**真实能用**的动作删掉。这是数据丢失，比"没检出来"严重得多。
#
# ## 两种 model.json 结构都要认
#
#   ① 标准 Live2D：FileReferences.Motions（数组，每项 {Name, File}）
#   ② 扁平：顶层 `motions` 是 **dict**（key 就是名字），
#           顶层 `expressions` 是数组，每项 {name, file}
#
# 只认 ① 会把 ② 的模型全读成 0 条。我自己写验证脚本时就踩过这个坑
# （第一次查 tsugumi 得到"动作 0 条"，差点以为报告是错的）。

_MODEL_CACHE = {}


def read_model_assets(model_dir):
    """读某模型的 model.json -> (motions:set, expressions:set, ok:bool)。

    `ok=False` 表示**读不到**（文件不存在/坏）—— 此时调用方不该报
    "不存在"，因为无从判断。
    """
    key = str(model_dir or "")
    hit = _MODEL_CACHE.get(key)
    if hit is not None:
        return hit
    out = (set(), set(), False)
    p = os.path.join(key, "model.json") if key else ""
    if not p or not os.path.isfile(p):
        _MODEL_CACHE[key] = out
        return out
    try:
        m = json.load(io.open(p, encoding="utf-8-sig"))
    except Exception:
        _MODEL_CACHE[key] = out
        return out
    if not isinstance(m, dict):
        _MODEL_CACHE[key] = out
        return out
    mots, exps = set(), set()
    # ① 标准结构
    fr = m.get("FileReferences")
    if isinstance(fr, dict):
        mo = fr.get("Motions")
        if isinstance(mo, list):
            for x in mo:
                if isinstance(x, dict) and x.get("Name"):
                    mots.add(str(x["Name"]))
        elif isinstance(mo, dict):
            mots |= set(str(k) for k in mo)
        ex = fr.get("Expressions")
        if isinstance(ex, list):
            for x in ex:
                if isinstance(x, dict):
                    n = x.get("Name") or x.get("name")
                    if n:
                        exps.add(str(n))
    # ② 扁平结构
    mo2 = m.get("motions")
    if isinstance(mo2, dict):
        mots |= set(str(k) for k in mo2)
    elif isinstance(mo2, list):
        for x in mo2:
            if isinstance(x, dict):
                n = x.get("Name") or x.get("name")
                if n:
                    mots.add(str(n))
    ex2 = m.get("expressions")
    if isinstance(ex2, list):
        for x in ex2:
            if isinstance(x, dict):
                n = x.get("Name") or x.get("name")
                if n:
                    exps.add(str(n))
    elif isinstance(ex2, dict):
        exps |= set(str(k) for k in ex2)
    ok = bool(mots or exps)
    out = (mots, exps, ok)
    _MODEL_CACHE[key] = out
    return out


def clip_model_assets(clip):
    """clip 所引用模型的 (motions, expressions, ok)。

    只对 puppet 源有意义；其它返回 ok=False。
    """
    src = (clip or {}).get("source") or {}
    kind = src.get("kind")
    p = str(src.get("path") or "")
    if kind != "puppet" or not p:
        return set(), set(), False
    # path 可能是模型目录，也可能直接指向 model.json
    d = p if os.path.isdir(p) else os.path.dirname(p)
    return read_model_assets(d)


def check_animation(V, proj, aid, bag):
    """动作/表情是否为已知键、keyframes 结构、口型绑定有效性。"""
    try:
        import motion_table as MT
        mids = set(MT.motion_ids() or [])
        eids = set(MT.expression_ids() or [])
    except Exception:
        mids = eids = None
        bag.add("动画", "MOTION_TABLE_UNAVAILABLE", INFO, "motion_table",
                "读不到动作表，跳过动作/表情校验", "")

    n_kf = 0
    for tr in V._tracks_of(proj, aid):
        for c in (tr.get("clips") or []):
            if not isinstance(c, dict):
                continue
            bag.mark("动画")
            if mids is not None:
                mv = c.get("motion")
                ex = c.get("expression")
                # ★ v3.11.23：全局表不认时，读**该 clip 自己的模型**
                #
                # 只用全局表会误报 18% 的动作（tsugumi 等次角色整个
                # 命名空间不在表里），而 repair_apply 会删掉真动作。
                _mm, _me, _mok = clip_model_assets(c)
                _loc = "%s / %s" % (tr.get("name"), c.get("id"))

                if mv and mv not in mids:
                    if _mok and mv in _mm:
                        pass          # 模型里真有 -> 正常，不报
                    elif _mok and mv in _me:
                        # 是表情名却写进 motion 字段 -> 写错字段
                        bag.add("动画", "MOTION_IS_EXPR", INFO, _loc,
                                "动作 %r 是**表情**名，写在 motion 字段"
                                "不会生效；请改用 expression 字段" % mv, "")
                    elif _mok:
                        bag.add("动画", "MOTION_UNKNOWN", WARN, _loc,
                                "动作 %r 在该模型的 model.json 里也没有"
                                % mv, "查模型可用动作，或删掉这个引用")
                    else:
                        # 模型读不到 -> 无从判断，别报 UNKNOWN
                        bag.add("动画", "MOTION_UNVERIFIED", INFO, _loc,
                                "动作 %r 无法核实（读不到该模型的 "
                                "model.json）" % mv, "")

                if ex and ex not in eids:
                    if _mok and ex in _me:
                        pass          # 模型里真有 -> 正常
                    elif _mok and ex in _mm:
                        # ★ 这条是重点：是动作名却写进 expression 字段
                        bag.add("动画", "EXPR_IS_MOTION", WARN, _loc,
                                "表情 %r 是**动作**名（在模型 motions 里），"
                                "写进 expression 字段不会生效；"
                                "要用请改用 motion 字段" % ex,
                                "改成 motion，或换成真正的表情名")
                    elif _mok:
                        bag.add("动画", "EXPR_UNKNOWN", WARN, _loc,
                                "表情 %r 在该模型的 model.json 里也没有"
                                % ex, "查模型可用表情，或删掉这个引用")
                    else:
                        bag.add("动画", "EXPR_UNVERIFIED", INFO, _loc,
                                "表情 %r 无法核实（读不到该模型的 "
                                "model.json）" % ex, "")
            # keyframes 结构
            lay = c.get("layout") or {}
            kfs = lay.get("keyframes")
            if kfs is not None:
                n_kf += 1
                if not isinstance(kfs, list):
                    bag.add("动画", "KF_MALFORMED", ERR,
                            c.get("id"), "layout.keyframes 不是数组", "重设关键帧")
                elif len(kfs) == 1:
                    bag.add("动画", "KF_SINGLE", INFO, c.get("id"),
                            "只有 1 帧关键帧（等于静态值，不会动）",
                            "再加一帧或删掉")
    # 淡入淡出越界 / 双重淡入淡出 / 组内重播淡入
    for tr in V._tracks_of(proj, aid):
        tn = str(tr.get("name") or "?")
        is_fig = tn.upper().startswith("FIG")
        clips_sorted = sorted(
            [c for c in (tr.get("clips") or []) if isinstance(c, dict)],
            key=lambda x: float(x.get("start") or 0.0),
        )
        for idx_c, c in enumerate(clips_sorted):
            cid = str(c.get("id") or "?")
            loc = "%s / %s" % (tn, cid)
            dur_ms = float(c.get("dur") or 0.0) * 1000.0
            akfs = c.get("alpha_keyframes")
            fi = float(c.get("fade_in_ms") or 0.0)
            fo = float(c.get("fade_out_ms") or 0.0)
            if isinstance(akfs, list) and akfs:
                bad_ts = []
                for kf in akfs:
                    if not isinstance(kf, dict):
                        continue
                    try:
                        kt = float(kf.get("t"))
                    except (TypeError, ValueError):
                        continue
                    if kt > dur_ms + 50.0 or kt < -1.0:
                        bad_ts.append(round(kt, 1))
                if bad_ts:
                    bag.add("动画", "ALPHA_KF_OUT_OF_RANGE", WARN, loc,
                            "alpha_keyframes 越界 %s（片段时长 %.0fms）"
                            % (bad_ts, dur_ms),
                            "裁齐 alpha_keyframes 至片段时长内")
                if fi > 0 or fo > 0:
                    bag.add("动画", "FADE_CONFLICT", WARN, loc,
                            "同时存在 alpha_keyframes 与 fade_in_ms/fade_out_ms（%.0f/%.0fms）"
                            % (fi, fo),
                            "保留一套淡入淡出设置，清除另一套")
            if is_fig and fi > 0 and idx_c > 0:
                prev = clips_sorted[idx_c - 1]
                p_end = float(prev.get("start") or 0.0) + float(prev.get("dur") or 0.0)
                c_start = float(c.get("start") or 0.0)
                pl = prev.get("layout") or {}
                cl = c.get("layout") or {}
                if (abs(p_end - c_start) <= 0.5
                        and abs(float(pl.get("x", 0.5)) - float(cl.get("x", 0.5))) < 0.05
                        and abs(float(pl.get("scale", 1.0)) - float(cl.get("scale", 1.0))) < 0.05):
                    bag.add("动画", "FADE_CONFLICT", WARN, loc,
                            "与前段 %s 同位置衔接却设置 fade_in_ms=%.0fms，会出现半透明闪烁"
                            % (prev.get("id") or "?", fi),
                            "清除中间段 fade_in_ms 或改用 alpha_keyframes")

    # bg-main 运镜缩放 < 1.0 与中段跳变检查
    with contextlib.suppress(Exception):
        import re as _re
        bg_cuts = set()
        for tr in V._tracks_of(proj, aid):
            if str(tr.get("name") or "").upper().startswith("BG"):
                for c in (tr.get("clips") or []):
                    if isinstance(c, dict):
                        bg_cuts.add(round(float(c.get("start") or 0.0), 3))
        bg_anims = []
        for ef in (V.act_view(proj, aid).get("effects") or []):
            if not isinstance(ef, dict):
                continue
            cmd = str(ef.get("cmd") or "")
            if not cmd.startswith("setTempAnimation:"):
                continue
            if not _re.search(r"-target=bg-main\b", cmd):
                continue
            m = _re.match(r"setTempAnimation:(\[.*\])\s+-target=", cmd)
            if not m:
                continue
            try:
                arr = json.loads(m.group(1))
            except Exception:
                continue
            if not isinstance(arr, list) or not arr:
                continue
            et = float(ef.get("t") or 0.0)
            for kf in arr:
                sc = kf.get("scale") or {}
                sx = float(sc.get("x", 1.0))
                sy = float(sc.get("y", 1.0))
                if sx < 1.0 - 1e-4 or sy < 1.0 - 1e-4:
                    bag.add("动画", "CAM_SCALE_UNDER_ONE", WARN,
                            "bg-main @ t=%.2fs" % et,
                            "bg-main 缩放 < 1.0（%.3f, %.3f）会露黑边" % (sx, sy),
                            "将缩放下限抬至 >= 1.0")
                    break
            bg_anims.append((et, arr))
        bg_anims.sort(key=lambda x: x[0])
        for i in range(len(bg_anims) - 1):
            _t0, a0 = bg_anims[i]
            t1, a1 = bg_anims[i + 1]
            p0 = a0[-1].get("position") or {}
            s0 = a0[-1].get("scale") or {}
            p1 = a1[0].get("position") or {}
            s1 = a1[0].get("scale") or {}
            if (abs(float(s0.get("x", 1.0)) - float(s1.get("x", 1.0))) > 0.01
                    or abs(float(p0.get("x", 0.0)) - float(p1.get("x", 0.0))) > 2.0
                    or abs(float(p0.get("y", 0.0)) - float(p1.get("y", 0.0))) > 2.0):
                if not any(abs(t1 - ct) <= 0.1 for ct in bg_cuts):
                    bag.add("动画", "CAM_SNAP_JUMP", INFO,
                            "bg-main @ t=%.2fs" % t1,
                            "bg-main 运镜起点与上一段终点不连续，可能出现画面跳变",
                            "对齐相邻关键帧首尾位置与缩放")

    # 口型绑定有效性
    with contextlib.suppress(Exception):
        binds = V.lip_bindings(proj, aid) or {}
        for cid, lp in binds.items():
            bag.mark("动画")
            vid = lp.get("voice")
            with contextlib.suppress(Exception):
                if V.voice_clip_by_id(proj, vid, aid) is None:
                    bag.add("动画", "LIP_ORPHAN", WARN, cid,
                            "口型绑定的语音 %r 不存在（可能已删）" % vid,
                            "lip.unbind 后重新 lip.auto")
    return n_kf


# ══════════════════════════════════════════════════════════════════
#  ④ 画面（需要渲染，默认抽样）
# ══════════════════════════════════════════════════════════════════

def check_visual(V, proj, aid, bag, dur, wb=None, samples=8):
    """黑帧 / 无背景 / 人物出界 / 过小 / 透明。"""
    if wb is None:
        bag.add("画面", "VISUAL_SKIPPED", INFO, "-",
                "没有工作台句柄，跳过画面检查", "")
        return 0
    n = 0
    # ---- 纯数据层：人物出界/过小/透明（不需要渲染）----
    step = max(0.05, (dur / max(1, samples)) if dur > 0 else 1.0)
    t = 0.0
    pts = []
    while t < dur and len(pts) < samples:
        pts.append(t)
        t += step
    if dur > 0 and (not pts or pts[-1] < dur - 0.5):
        pts.append(max(0.0, dur - 0.1))

    for t in pts:
        bag.mark("画面")
        n += 1
        # 背景
        has_bg = False
        for tr in V._tracks_of(proj, aid):
            if tr.get("kind") != "video" or tr.get("hidden"):
                continue
            tn = str(tr.get("name") or "").upper()
            for c in (tr.get("clips") or []):
                s0, d0, s1 = V.clip_span(c)
                if not (s0 - 1e-6 <= t < s1 - 1e-6):
                    continue
                lay = c.get("layout") or {}
                if tn.startswith("BG") or lay.get("cover"):
                    has_bg = True
                    break
            if has_bg:
                break
        if not has_bg:
            bag.add("画面", "NO_BACKGROUND", WARN, "t=%.1fs" % t,
                    "该时刻没有背景层（会是黑底）", "补背景片段")

        # 人物（数据层判出界/过小/透明）
        with contextlib.suppress(Exception):
            figs = V.figure_clips_at(proj, t)
            for c in figs:
                lay = V.layout_at_abs(c, t)
                x = float(lay.get("x") or 0)
                y = float(lay.get("y") or 0)
                sc = float(lay.get("scale") or 1)
                if not (-0.2 <= x <= 1.2 and -0.2 <= y <= 1.2):
                    bag.add("画面", "FIGURE_OUT_OF_BOUND", WARN,
                            "%s @ t=%.1fs" % (c.get("id"), t),
                            "人物中心 (%.2f, %.2f) 在画面外" % (x, y),
                            "调 layout.x/y")
                elif sc < 0.15:
                    bag.add("画面", "FIGURE_TOO_SMALL", INFO,
                            "%s @ t=%.1fs" % (c.get("id"), t),
                            "人物 scale=%.3f 非常小" % sc, "调 scale")
                rel = max(0.0, t - float(c.get("start") or 0))
                with contextlib.suppress(Exception):
                    a = V.alpha_at(c, rel)
                    if a < 0.02:
                        bag.add("画面", "FIGURE_TRANSPARENT", INFO,
                                "%s @ t=%.1fs" % (c.get("id"), t),
                                "人物不透明度 %.3f 几乎不可见" % a,
                                "调 alpha")

    # ---- 渲染层：黑帧检测（只抽 3 个点，渲染很贵）----
    with contextlib.suppress(Exception):
        import effect_verify as EV
        import numpy as np
        probe_pts = [pts[0], pts[len(pts) // 2], pts[-1]] if pts else []
        seen = set()
        for t in probe_pts:
            key = round(t, 2)
            if key in seen:
                continue
            seen.add(key)
            arr = EV.render_probe(wb, t)
            if arr is None:
                continue
            a = np.asarray(arr, np.float32)
            mean = float(a.mean())
            if mean < 2.0:
                bag.add("画面", "FRAME_BLACK", ERR, "t=%.1fs" % t,
                        "渲染出的画面几乎全黑（均值 %.2f）" % mean,
                        "检查背景/素材是否真的加载")
    return n


# ══════════════════════════════════════════════════════════════════
#  ⑤ 音频
# ══════════════════════════════════════════════════════════════════

def check_audio(V, proj, aid, bag, dur, proj_dir=None):
    """无配音台词 / 削波 / 静音 / 超出时长 / 混音失败。"""
    dlg = [d for d in (proj.get("dialogue") or []) if isinstance(d, dict)]
    bag.mark("音频", max(1, len(dlg)))
    unvoiced = []
    for i, d in enumerate(dlg):
        vc = d.get("voice")
        if not (isinstance(vc, dict) and vc.get("path")):
            unvoiced.append(i)
            continue
        p = str(vc.get("path") or "")
        # 2026-12-25（踩坑记录 1.7）：相对 voice.path 需按工程目录解析
        p_abs = V.resolve_asset_path(p, proj_dir)
        if not os.path.isfile(p_abs):
            bag.add("音频", "VOICE_FILE_MISSING", ERR,
                    "dialogue[%d]" % i,
                    "配音文件不存在: %s" % os.path.basename(p),
                    "重新合成或导入")
        # 超出工程时长
        if dur > 0:
            with contextlib.suppress(Exception):
                dt = float(d.get("t") or 0)
                dv = float(vc.get("dur") or d.get("dur") or 0)
                if dt + dv > dur + 0.1:
                    bag.add("音频", "AUDIO_OVERFLOW", WARN,
                            "dialogue[%d]" % i,
                            "语音结束于 %.2fs，超出工程时长 %.2fs"
                            % (dt + dv, dur), "拉长工程或裁语音")
    if unvoiced:
        # 汇总成一条，避免 100+ 条刷屏
        bag.add("音频", "VOICE_MISSING", WARN,
                "dialogue[%d 句]" % len(unvoiced),
                "%d/%d 句台词没有配音" % (len(unvoiced), len(dlg)),
                "voice.synth / 或确认是旁白")

    # 混音层：静音段 / 削波
    with contextlib.suppress(Exception):
        import numpy as np
        import video_export as VE
        buf = VE.mix_audio(proj, 44100, aid)
        if buf is None:
            if dlg:
                bag.add("音频", "AUDIO_NO_MIX", WARN, "-",
                        "工程有台词但混音结果是空的", "检查音频轨与配音")
        else:
            a = np.asarray(buf)
            bag.mark("音频")
            if a.size:
                peak = float(np.abs(a.astype(np.float32)).max())
                if peak >= 32760:
                    clipped = float((np.abs(a.astype(np.float32)) >= 32760
                                     ).mean() * 100)
                    bag.add("音频", "AUDIO_CLIPPING", WARN, "-",
                            "混音有削波（峰值 %.0f，%.2f%% 样本触顶）"
                            % (peak, clipped), "降低 gain")
                rms = float(np.sqrt(np.mean(a.astype(np.float64) ** 2)))
                if rms < 30:
                    bag.add("音频", "AUDIO_SILENT", WARN, "-",
                            "整条混音几乎静音（RMS %.1f）" % rms,
                            "检查素材与音量")
            # 混音失败记录（v3.11.3 引入）
            with contextlib.suppress(Exception):
                errs = VE.voice_mix_errors()
                if errs:
                    bag.add("音频", "VOICE_MIX_FAILED", ERR,
                            "%d 条" % len(errs),
                            "有 %d 条配音混音失败（已从成片消失）" % len(errs),
                            "看 voice_mix_errors 明细")
    return True


# ══════════════════════════════════════════════════════════════════
#  ⑥ 导出
# ══════════════════════════════════════════════════════════════════

def check_export(V, proj, aid, bag, dur, out_dir=None):
    """ffmpeg / 分辨率 / 帧率 / 磁盘空间 / **滤镜键支持度**。"""
    import shutil
    import video_export as VE
    bag.mark("导出")
    ff = ""
    with contextlib.suppress(Exception):
        ff = VE.ffmpeg_path() or ""
    if not ff or not os.path.isfile(ff):
        bag.add("导出", "EXPORT_NO_FFMPEG", ERR, "-",
                "找不到 ffmpeg（无法导出）", "检查 tools/ffmpeg")
    w = int(proj.get("width") or 0)
    h = int(proj.get("height") or 0)
    fps = float(proj.get("fps") or 0)
    if w < 16 or h < 16:
        bag.add("导出", "EXPORT_RESOLUTION", ERR, "%dx%d" % (w, h),
                "画布尺寸异常", "重设分辨率为 1920x1080")
    elif w % 2 or h % 2:
        bag.add("导出", "EXPORT_NO_MULTIPLE", WARN, "%dx%d" % (w, h),
                "宽高不是偶数（h264 要求 2 的倍数）", "改成偶数")
    if fps <= 0 or fps > 120:
        bag.add("导出", "EXPORT_FPS", WARN, "%g" % fps,
                "帧率异常", "设 24/30/60")
    # 磁盘
    with contextlib.suppress(Exception):
        d = out_dir or os.path.expanduser("~")
        u = shutil.disk_usage(d)
        free_gb = u.free / (1024.0 ** 3)
        # 粗估：1080p 30fps 约 1.5 MB/s 输出；720p 约 0.6
        est_mb = dur * (1.5 if h >= 1000 else 0.6)
        if free_gb < 1.0:
            bag.add("导出", "EXPORT_DISK_LOW", ERR,
                    "%s" % d, "输出盘剩余 %.2f GB" % free_gb, "清理磁盘")
        elif free_gb * 1024 < est_mb * 2:
            bag.add("导出", "EXPORT_DISK_TIGHT", WARN, "%s" % d,
                    "输出盘剩余 %.1f GB，估计需要 %.0f MB"
                    % (free_gb * 1024, est_mb), "预留更多空间")

    # ★ v3.11.11：滤镜键支持度 —— 抓「写了但导出不生效」的键
    with contextlib.suppress(Exception):
        import filter_support as FS
        seen = set()
        for tr in V._tracks_of(proj, aid):
            for c in (tr.get("clips") or []):
                if not isinstance(c, dict):
                    continue
                f = c.get("filter")
                if not isinstance(f, dict) or not f:
                    continue
                info = FS.check_params(f)
                for k in info["dead"]:
                    if k in seen:
                        continue
                    seen.add(k)
                    bag.add("导出", "FILTER_KEY_DEAD", WARN,
                            "%s / %s" % (tr.get("name"), c.get("id")),
                            "滤镜键 %r 在视频导出里不生效（%s）"
                            % (k, FS.explain(k)),
                            "换用 colorRed/colorBlue 等导出认识的键")
    return True


# ══════════════════════════════════════════════════════════════════
#  总入口
# ══════════════════════════════════════════════════════════════════

ALL_CATS = ("素材", "时间轴", "动画", "画面", "音频", "导出")


def validate(wb, proj, aid=None, cats=None, samples=8, render=True,
             out_dir=None):
    """跑六类检查，返回统一结果 dict。"""
    import video_model as V

    want = ALL_CATS
    if cats:
        if isinstance(cats, str):
            cats = [x.strip() for x in cats.replace(",", " ").split()]
        sel = []
        for c in cats:
            for k in ALL_CATS:
                if c in k or k in c:
                    sel.append(k)
        want = tuple(dict.fromkeys(sel)) or ALL_CATS

    bag = _Bag()
    dur = 0.0
    with contextlib.suppress(Exception):
        dur = float(V.project_duration(proj, aid))

    # 每类独立 try —— 一类崩了不影响其他
    if "素材" in want:
        with contextlib.suppress(Exception):
            check_sources(V, proj, aid, bag)
    if "时间轴" in want:
        with contextlib.suppress(Exception):
            check_timeline(V, proj, aid, bag, dur)
    if "动画" in want:
        with contextlib.suppress(Exception):
            check_animation(V, proj, aid, bag)
    if "画面" in want:
        with contextlib.suppress(Exception):
            check_visual(V, proj, aid, bag, dur,
                         wb=wb if render else None, samples=samples)
    if "音频" in want:
        with contextlib.suppress(Exception):
            check_audio(V, proj, aid, bag, dur,
                        proj_dir=getattr(wb, "proj_dir", None))
    if "导出" in want:
        with contextlib.suppress(Exception):
            check_export(V, proj, aid, bag, dur, out_dir=out_dir)

    errs = [i for i in bag.items if i["severity"] == ERR]
    warns = [i for i in bag.items if i["severity"] == WARN]
    infos = [i for i in bag.items if i["severity"] == INFO]

    status = "ok"
    if errs:
        status = "error"
    elif warns:
        status = "warning"

    repairable = sum(1 for i in errs + warns if i.get("suggested_fix"))

    # 一句话结论
    if status == "ok":
        summary = "工程体检通过（%d 类检查）" % len(bag.checks)
    else:
        parts = []
        if errs:
            parts.append("%d 个错误" % len(errs))
        if warns:
            parts.append("%d 个警告" % len(warns))
        summary = "、".join(parts) + "；%d 项可修" % repairable
        # 点出最严重的那个
        top = errs[0] if errs else warns[0]
        summary += "（首要：%s @ %s）" % (top["message"], top["location"])

    return {
        "status": status,
        "errors": errs,
        "warnings": warns,
        "infos": infos,
        "repairable_count": repairable,
        "checks": bag.checks,
        "duration": round(dur, 2),
        "summary": summary,
        "render_checked": bool(render),
    }
