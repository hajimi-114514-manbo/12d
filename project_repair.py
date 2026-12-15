# -*- coding: utf-8 -*-
"""project.repair_plan / repair_apply —— 工程自动修复（v3.11.19）。

## 存在理由

`project.validate` 能查出 33 类问题，但只给一句 `suggested_fix` 文本，
Agent 还得自己读工程、自己改、自己再验一遍。这是「闭环验收」缺的最后
一环 —— 发现问题的能力有了，修复能力没有。

## 设计原则：**能修什么，由"有没有艺术判断"决定**

自动修复绝不能改坏工程。所以严格分三档：

    ✅ 可自动修（纯机械、无歧义）
    ⚠️ 可提供方案但需确认（涉及内容取舍）
    ❌ 不修（需要人/LLM 决策）

### ✅ 可自动修（本模块实现）

| code | 修法 | 为什么安全 |
|---|---|---|
| `EXPORT_NO_MULTIPLE` | 宽高改成偶数（+1） | h264 硬要求，改 1 像素无观感影响 |
| `EXPORT_FPS` | fps 夹到 24/30/60 里最近的 | 非法值本来就是错的 |
| `CLIP_ZERO_DUR` | 删掉零时长片段 | 零时长片段**永远不会被渲染**，删了画面不变 |
| `KF_MALFORMED` | 删掉非数组的 keyframes | 已经是坏的，删掉回退到静态值 |
| `KF_SINGLE` | 删掉单帧 keyframes | 单帧等于静态值，删了视觉等价 |
| `FILTER_KEY_DEAD` | 删掉不生效的滤镜键 | 那些键**从来就不生效**，删了画面不变 |
| `EXPR_UNKNOWN` / `MOTION_UNKNOWN` | 删掉未知的动作/表情引用 | 引用无效 = 从未生效，删了画面不变 |
| `LIP_ORPHAN` | 解绑指向不存在语音的口型 | 绑着也没用 |
| `TIMELINE_OVERLAP` | **只报方案，不自动修**（见下） | 涉及取舍 |

### ⚠️ 提供方案但需确认

| code | 为什么不能直接修 |
|---|---|
| `TIMELINE_OVERLAP` | 重叠时该裁谁？用户可能有意图 |
| `CLIP_OVERFLOW` | 该缩片段还是拉长工程？ |
| `VOICE_MISSING` | 要合成语音（耗时且要音色确认） |
| `NO_BACKGROUND` | 补什么背景是创作决定 |
| `FIGURE_OUT_OF_BOUND` | 挪回画面内还是本来就想要出画？ |
| `SOURCE_MISSING` | 素材丢了，程序无法凭空造 |

### ❌ 不修

`FRAME_BLACK` / `AUDIO_CLIPPING` / `AUDIO_SILENT` / `VOICE_MIX_FAILED` /
`MODEL_INCOMPLETE` / `EXPORT_NO_FFMPEG` / `EXPORT_DISK_*`
—— 环境问题或需要人工判断。

## 两条铁律

**① `repair_plan` 绝不改工程**（与 `edit.plan` 同一纪律）。
它在深拷贝上算出「会改什么」，原工程一字节不动。

**② `repair_apply` 必须逐项回报成败**，不能"整体成功/失败"。
Agent 需要知道哪几条修好了、哪几条失败了、为什么。
"""

import contextlib

# 本模块能自动修的 code
AUTO_FIXABLE = {
    "EXPORT_NO_MULTIPLE", "EXPORT_FPS",
    "CLIP_ZERO_DUR", "KF_MALFORMED", "KF_SINGLE",
    "FILTER_KEY_DEAD", "EXPR_UNKNOWN", "MOTION_UNKNOWN",
    "LIP_ORPHAN",
}

# 提供方案但需人工/上层确认（本模块只报不改）
NEEDS_CONFIRM = {
    "TIMELINE_OVERLAP", "CLIP_OVERFLOW", "VOICE_MISSING",
    "VOICE_FILE_MISSING", "NO_BACKGROUND", "FIGURE_OUT_OF_BOUND",
    "SOURCE_MISSING", "SOURCE_EMPTY",
}

# 明确不修
NO_FIX = {
    "FRAME_BLACK", "AUDIO_CLIPPING", "AUDIO_SILENT", "AUDIO_NO_MIX",
    "AUDIO_OVERFLOW", "VOICE_MIX_FAILED", "MODEL_INCOMPLETE",
    "EXPORT_NO_FFMPEG", "EXPORT_DISK_LOW", "EXPORT_DISK_TIGHT",
    "EXPORT_RESOLUTION", "FIGURE_TOO_SMALL", "FIGURE_TRANSPARENT",
    "VISUAL_SKIPPED", "MOTION_TABLE_UNAVAILABLE",
}


def _num(v, d=0.0):
    try:
        f = float(v)
        return f if f == f else d
    except (TypeError, ValueError):
        return d


# ══════════════════════════════════════════════════════════════════
#  各项修复（都只改传入的 proj，不改全局状态）
# ══════════════════════════════════════════════════════════════════

def fix_no_multiple(proj, _issue, _aid):
    """宽高改偶数。返回 (changed, detail)。"""
    w = int(_num(proj.get("width"), 0))
    h = int(_num(proj.get("height"), 0))
    if w <= 0 or h <= 0:
        return False, "画布尺寸非法，跳过"
    nw = w if w % 2 == 0 else w + 1
    nh = h if h % 2 == 0 else h + 1
    if (nw, nh) == (w, h):
        return False, "已经是偶数"
    proj["width"], proj["height"] = nw, nh
    return True, "%dx%d -> %dx%d" % (w, h, nw, nh)


def fix_fps(proj, _issue, _aid):
    """fps 夹到 24/30/60 里最近的（含 25/50 这类合法值不动）。"""
    fps = _num(proj.get("fps"), 0.0)
    if 1.0 <= fps <= 120.0:
        return False, "fps 合法（%g），不动" % fps
    cands = (24.0, 25.0, 30.0, 50.0, 60.0)
    best = min(cands, key=lambda c: abs(c - fps)) if fps > 0 else 30.0
    proj["fps"] = best
    return True, "fps %g -> %g" % (fps, best)


def fix_clip_zero_dur(_proj, _issue, _aid):
    """删掉零时长片段。

    为什么安全：零时长片段在**任何**渲染路径里都不会产生画面
    （`clip_span` 返回的 dur=0，`_track_clip_at` 永远取不到它）。
    删掉只影响工程结构，不影响成片。
    """
    # 实际删除在 _iter_tracks 里做（需要逐轨定位），这里占位
    return True, "（由 apply_all 逐轨删除）"


def fix_kf_malformed(_proj, _issue, _aid):
    return True, "（由 apply_all 逐片段清理）"


def fix_filter_dead(_proj, _issue, _aid):
    return True, "（由 apply_all 逐片段清理）"


# ══════════════════════════════════════════════════════════════════
#  遍历工具
# ══════════════════════════════════════════════════════════════════

def _iter_clips(V, proj, aid=None):
    """遍历 (track, clip)。"""
    out = []
    with contextlib.suppress(Exception):
        for tr in V._tracks_of(proj, aid):
            if not isinstance(tr, dict):
                continue
            for c in (tr.get("clips") or []):
                if isinstance(c, dict):
                    out.append((tr, c))
    return out


# ══════════════════════════════════════════════════════════════════
#  计划
# ══════════════════════════════════════════════════════════════════

def plan(wb, proj, aid=None, codes=None, samples=8, render=True):
    """算出「哪些问题能自动修、会怎么修」——**不改工程**。

    返回 {repairable:[{code,location,action,detail}],
          need_confirm:[{code,location,reason}],
          no_fix:[{code,location}]}
    """
    import project_validate as PV

    # 先体检
    res = PV.validate(wb, proj, aid, samples=samples, render=render)
    all_issues = res.get("errors", []) + res.get("warnings", []) + \
        res.get("infos", [])

    want = None
    if codes:
        if isinstance(codes, str):
            codes = [x.strip() for x in codes.replace(",", " ").split()]
        want = {str(c).upper() for c in codes if c}

    repairable, need_confirm, no_fix = [], [], []
    for it in all_issues:
        code = str(it.get("code") or "")
        if want and code not in want:
            continue
        row = {"code": code, "location": it.get("location"),
               "message": it.get("message")}
        if code in AUTO_FIXABLE:
            row["action"] = _action_of(code)
            repairable.append(row)
        elif code in NEEDS_CONFIRM:
            row["reason"] = it.get("suggested_fix") or "需要人工判断"
            need_confirm.append(row)
        else:
            no_fix.append({"code": code, "location": it.get("location")})
        # 去重（同 code 只留一条）—— 否则 14 个 EXPR_UNKNOWN 会把
        # 计划刷成 14 行，Agent 看不出重点
    return {
        "repairable": _dedup(repairable),
        "repairable_count": len(repairable),
        "need_confirm": _dedup(need_confirm),
        "no_fix": _dedup(no_fix),
        "summary": ("可自动修 %d 项，需确认 %d 项，不可修 %d 项"
                    % (len(repairable), len(need_confirm), len(no_fix))),
        "status_before": res.get("status"),
    }


def _action_of(code):
    return {
        "EXPORT_NO_MULTIPLE": "宽高改成偶数（+1 像素）",
        "EXPORT_FPS": "fps 夹到 24/25/30/50/60 里最近的",
        "CLIP_ZERO_DUR": "删除零时长片段（永不渲染，删了画面不变）",
        "KF_MALFORMED": "删掉损坏的 keyframes（回退静态值）",
        "KF_SINGLE": "删掉单帧 keyframes（等价静态值）",
        "FILTER_KEY_DEAD": "删掉导出不生效的滤镜键",
        "EXPR_UNKNOWN": "删掉未知表情引用（从未生效）",
        "MOTION_UNKNOWN": "删掉未知动作引用（从未生效）",
        "LIP_ORPHAN": "解绑指向不存在语音的口型",
    }.get(code, "（未知）")


def _dedup(rows):
    """同 code 只留一条（带计数）。"""
    seen = {}
    for r in rows:
        k = r.get("code")
        if k in seen:
            seen[k]["count"] = seen[k].get("count", 1) + 1
            continue
        r = dict(r)
        r["count"] = 1
        seen[k] = r
    return list(seen.values())


# ══════════════════════════════════════════════════════════════════
#  执行
# ══════════════════════════════════════════════════════════════════

def apply(wb, proj, aid=None, codes=None, samples=8, render=False):
    """执行自动修复（**就地改 proj**）。

    返回 {applied:[{code,ok,detail,count}], skipped:[...],
          need_confirm:[...], summary, status_after}
    """
    import project_validate as PV
    try:
        import video_model as V
    except Exception:
        V = None

    p = plan(wb, proj, aid, codes=codes, samples=samples, render=render)
    want_codes = {r["code"] for r in p["repairable"]}
    if not want_codes:
        return {
            "applied": [], "skipped": [], "need_confirm": p["need_confirm"],
            "summary": "没有可自动修复的问题",
            "status_before": p.get("status_before"),
            "status_after": p.get("status_before"),
        }

    applied = []

    # ---- 工程级：分辨率 / 帧率 ----
    for code, fn in (("EXPORT_NO_MULTIPLE", fix_no_multiple),
                     ("EXPORT_FPS", fix_fps)):
        if code not in want_codes:
            continue
        try:
            ch, det = fn(proj, None, aid)
            applied.append({"code": code, "ok": bool(ch), "detail": det})
        except Exception as e:
            applied.append({"code": code, "ok": False,
                            "detail": "异常: %r" % (e,)})

    clips = _iter_clips(V, proj, aid) if V is not None else []

    # ---- 零时长片段：删除 ----
    if "CLIP_ZERO_DUR" in want_codes and V is not None:
        n = 0
        try:
            for tr in V._tracks_of(proj, aid):
                if not isinstance(tr, dict):
                    continue
                keep = []
                for c in (tr.get("clips") or []):
                    if isinstance(c, dict) and _num(c.get("dur"), 0.0) <= 0.001:
                        n += 1
                        continue
                    keep.append(c)
                tr["clips"] = keep
            applied.append({"code": "CLIP_ZERO_DUR", "ok": n > 0,
                            "detail": "删除 %d 个零时长片段" % n,
                            "count": n})
        except Exception as e:
            applied.append({"code": "CLIP_ZERO_DUR", "ok": False,
                            "detail": "异常: %r" % (e,)})

    # ---- 片段级：keyframes / 滤镜键 / 动作表情 / 口型 ----
    if V is not None:
        # KF_MALFORMED + KF_SINGLE：删掉无效/单帧 keyframes
        if want_codes & {"KF_MALFORMED", "KF_SINGLE"}:
            n_bad = n_single = 0
            for _tr, c in clips:
                lay = c.get("layout")
                if not isinstance(lay, dict):
                    continue
                kfs = lay.get("keyframes")
                if kfs is None:
                    continue
                if not isinstance(kfs, list):
                    lay.pop("keyframes", None)
                    n_bad += 1
                elif len(kfs) < 2:
                    lay.pop("keyframes", None)
                    n_single += 1
            if "KF_MALFORMED" in want_codes:
                applied.append({"code": "KF_MALFORMED", "ok": n_bad > 0,
                                "detail": "清理 %d 个损坏的 keyframes" % n_bad,
                                "count": n_bad})
            if "KF_SINGLE" in want_codes:
                applied.append({"code": "KF_SINGLE", "ok": n_single > 0,
                                "detail": "删除 %d 个单帧 keyframes" % n_single,
                                "count": n_single})

        # FILTER_KEY_DEAD：删掉不生效的滤镜键（含 filter_keyframes 里的）
        if "FILTER_KEY_DEAD" in want_codes:
            n = 0
            try:
                import filter_support as FS
                dead = FS.dead_keys()
                for _tr, c in clips:
                    for holder in (c,):
                        f = holder.get("filter")
                        if isinstance(f, dict):
                            drop = [k for k in f if k in dead]
                            for k in drop:
                                f.pop(k, None)
                                n += 1
                            if not f:
                                holder.pop("filter", None)
                    kfs = c.get("filter_keyframes")
                    if isinstance(kfs, list):
                        for kf in kfs:
                            if not isinstance(kf, dict):
                                continue
                            v = kf.get("v")
                            if isinstance(v, dict):
                                drop = [k for k in v if k in dead]
                                for k in drop:
                                    v.pop(k, None)
                                    n += 1
                applied.append({"code": "FILTER_KEY_DEAD", "ok": n > 0,
                                "detail": "删除 %d 个不生效的滤镜键" % n,
                                "count": n})
            except Exception as e:
                applied.append({"code": "FILTER_KEY_DEAD", "ok": False,
                                "detail": "异常: %r" % (e,)})

        # EXPR_UNKNOWN / MOTION_UNKNOWN：删掉未知引用
        # ★ v3.11.23：动作/表情清理**必须读模型**，不能只看全局表
        #
        # 全局 motion_table 覆盖不到次角色（实测漏 18% 动作 / 24% 表情），
        # 只用它会把 `tsugumi/idle`（模型里真实存在的动作）当未知删掉
        # —— 删的是能用的东西，属于数据丢失。
        #
        # 判定：全局表认 -> 留；全局表不认但模型有 -> 留；
        #       两边都没有 -> 删；模型读不到 -> **不删**（无从判断）。
        for code, key, tbl in (("MOTION_UNKNOWN", "motion", "motion_ids"),
                               ("EXPR_UNKNOWN", "expression",
                                "expression_ids")):
            if code not in want_codes:
                continue
            n = 0
            kept = 0
            try:
                import motion_table as MT
                import project_validate as _PV
                valid = set(getattr(MT, tbl)() or [])
                for _tr, c in clips:
                    v = c.get(key)
                    if not v or v in valid:
                        continue
                    # 全局表不认 -> 看模型
                    _mm, _me, _mok = _PV.clip_model_assets(c)
                    mine = _mm if key == "motion" else _me
                    if _mok and v in mine:
                        kept += 1      # 模型里真有，保留
                        continue
                    if not _mok:
                        kept += 1      # 读不到模型，不敢删
                        continue
                    c.pop(key, None)
                    n += 1
                _det = "删除 %d 个确认不存在的%s引用" % (
                    n, "动作" if key == "motion" else "表情")
                if kept:
                    _det += "（另有 %d 个模型里存在/无法核实，已保留）" % kept
                applied.append({"code": code, "ok": n > 0,
                                "detail": _det, "count": n,
                                "kept": kept})
            except Exception as e:
                applied.append({"code": code, "ok": False,
                                "detail": "异常: %r" % (e,)})

        # LIP_ORPHAN：解绑指向不存在语音的口型
        if "LIP_ORPHAN" in want_codes:
            n = 0
            try:
                import video_model as _V2
                for _tr, c in clips:
                    lp = c.get("lip")
                    if not isinstance(lp, dict):
                        continue
                    vid = lp.get("voice")
                    if not vid:
                        continue
                    exists = False
                    with contextlib.suppress(Exception):
                        exists = _V2.voice_clip_by_id(proj, vid, aid) is not None
                    if not exists:
                        c.pop("lip", None)
                        n += 1
                applied.append({"code": "LIP_ORPHAN", "ok": n > 0,
                                "detail": "解绑 %d 个失效口型" % n,
                                "count": n})
            except Exception as e:
                applied.append({"code": "LIP_ORPHAN", "ok": False,
                                "detail": "异常: %r" % (e,)})

    # ---- 复检 ----
    after = None
    with contextlib.suppress(Exception):
        after = PV.validate(wb, proj, aid, samples=max(2, samples // 2),
                            render=False)
    ok_n = sum(1 for a in applied if a.get("ok"))
    return {
        "applied": applied,
        "skipped": [],
        "need_confirm": p["need_confirm"],
        "summary": "执行 %d 项，%d 项有改动" % (len(applied), ok_n),
        "status_before": p.get("status_before"),
        "status_after": (after or {}).get("status"),
        "remaining": (after or {}).get("summary"),
    }
