# -*- coding: utf-8 -*-
"""effect_verify.py —— 写命令的「效果自证」层（v3.11.8）。

## 存在理由

今天（2026-12-15）修了 5 个**静默失效**的 bug，全都是：

    命令返回 ok:true  →  数据写进工程  →  导出/预览里根本没生效

| bug | Agent 会看到 |
|---|---|
| 滤镜白名单缺 5 个键 | `filter.set` 成功，参数被 `_sanitize_filter` 丢掉 |
| `dotFilm` 未实现 | 键存进工程了，渲染侧从没实现 |
| `bevel` 恒被跳过 | 参数生效了，但两条 bg 配方只给颜色键被 `if bevel<=0` 跳过 |
| `follow` 吞掉 keyframes | `follow.set` 成功，本片段自己的位移动画被覆盖 |
| 立体声吞掉配音 | `audio.set pan` 成功，所有配音从成片消失 |

**Agent 没有任何手段能自证「刚才那个改动到底生效没有」** —— 它只能
调命令、看 `ok:true`、继续下一步，直到成片错了才发现。

本模块给写命令补上 `effect` 字段，让每次写操作都能回答：

    「我要改的东西，**生效后**和**生效前**有区别吗？」

## 三层探针（按代价从低到高）

    ① data    只读回工程数据比对（微秒级）
              —— 抓「参数被 sanitize 丢掉」
    ② sample  调 timeline.sample 的采样函数比对（亚毫秒）
              —— 抓「关键帧/跟随覆盖了静态值」
    ③ pixel   小尺寸渲染前后 diff（4.5~13 ms）
              —— 抓「存了但渲染不生效」

默认只跑 ①②；`pixel` 要显式开（`verify="pixel"` 或 `deep=true`），
因为它的代价比命令本身高两个量级。

## 设计约束

· **绝不让验证失败导致命令失败** —— 命令已经成功改了工程，
  验证只是附加信息。所有探针都用 suppress 包住。
· **不重复实现采样** —— sample 层直接调 video_model 里导出在用的函数。
· 只读，不改工程、不进历史栈。
"""

import contextlib
import json

# 探针级别
LEVEL_DATA = "data"
LEVEL_SAMPLE = "sample"
LEVEL_PIXEL = "pixel"
_ORDER = (LEVEL_DATA, LEVEL_SAMPLE, LEVEL_PIXEL)


def _sig(d):
    """把 dict 变成可比较的签名（排序 + 稳定序列化）。"""
    try:
        return json.dumps(d or {}, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return repr(d)


def _num_diff(a, b, eps=1e-6):
    """两个数是否有实质差异。"""
    try:
        return abs(float(a) - float(b)) > eps
    except (TypeError, ValueError):
        return a != b


# ══════════════════════════════════════════════════════════════════
#  ① 数据层：读回工程数据比对
# ══════════════════════════════════════════════════════════════════

def snapshot_clip(clip):
    """取 clip 的「可比较快照」（只取会生效的字段）。"""
    if not isinstance(clip, dict):
        return {}
    out = {}
    for k in ("filter", "alpha", "alpha_keyframes", "fade_in_ms",
              "fade_out_ms", "gain", "gain_keyframes", "pan", "pan_keyframes",
              "follow_prev", "layout", "motion", "expression", "lip"):
        if k in clip:
            out[k] = clip.get(k)
    return out


def verify_data(before, after):
    """数据层：clip 的哪些字段真的变了。"""
    changed = []
    for k in sorted(set(before) | set(after)):
        if _sig(before.get(k)) != _sig(after.get(k)):
            changed.append(k)
    removed = [k for k in before if k not in after]
    added = [k for k in after if k not in before]
    return {
        "level": LEVEL_DATA,
        "ok": True,
        "changed_keys": changed,
        "added": added,
        "removed": removed,
        "changed": bool(changed or added or removed),
    }


def verify_sanitize_dropped(intent, stored, key="filter"):
    """参数层：**请求写的键** vs **实际存下的键** —— 抓 sanitize 丢键。

    这是今天最典型的静默失效：`filter.set {"noise":0.3}` 返回成功，
    但 `_sanitize_filter` 把 noise 丢了（白名单没有它），画面不变。

    返回 dropped 列表；非空就是「请求了但没生效」。
    """
    if not isinstance(intent, dict):
        return {"level": LEVEL_DATA, "ok": True, "dropped": [],
                "changed": False}
    stored_d = stored if isinstance(stored, dict) else {}
    dropped = []
    for k, v in intent.items():
        if k not in stored_d:
            dropped.append(k)
        else:
            try:
                if isinstance(v, (int, float)) and isinstance(
                        stored_d[k], (int, float)):
                    if _num_diff(v, stored_d[k], 1e-3):
                        dropped.append(k)
                elif v != stored_d[k]:
                    dropped.append(k)
            except Exception:
                dropped.append(k)
    return {
        "level": LEVEL_DATA,
        "ok": not dropped,
        "dropped": dropped,
        "changed": bool(dropped),
        "note": ("这些键请求写入但**没有存进工程**（被校验丢弃或夹值了）"
                 if dropped else ""),
    }


# ══════════════════════════════════════════════════════════════════
#  ② 采样层：调导出同一套函数，看「最终生效值」
# ══════════════════════════════════════════════════════════════════

def sample_clip_effective(clip, track, t_abs):
    """clip 在 t_abs 的**最终生效值**（与导出同口径）。

    直接复用 video_model 的函数，不重复实现。
    """
    import video_model as V
    if not isinstance(clip, dict):
        return {}
    try:
        st = float(clip.get("start") or 0.0)
        du = float(clip.get("dur") or 0.0)
    except (TypeError, ValueError):
        st, du = 0.0, 0.0
    rel = max(0.0, min(t_abs - st, du)) if du > 0 else max(0.0, t_abs - st)
    out = {"in_clip_sec": round(rel, 3)}
    with contextlib.suppress(Exception):
        lay = dict(V.layout_at_abs(clip, t_abs))
        lay.pop("keyframes", None)
        out["layout"] = {k: round(float(lay[k]), 4) for k in
                         ("x", "y", "scale", "rot") if k in lay}
    with contextlib.suppress(Exception):
        out["alpha"] = round(float(V.alpha_at(clip, rel)), 4)
    with contextlib.suppress(Exception):
        out["gain"] = round(float(V.gain_at(clip, rel)), 4)
    with contextlib.suppress(Exception):
        out["pan"] = round(float(V.pan_at(clip, rel)), 4)
    # 跟随：与导出同口径地合并
    if track is not None:
        with contextlib.suppress(Exception):
            inh = V.inherited_of(track, clip)
            if inh is not None:
                out["follow_applied"] = True
                out["follow_from"] = inh.get("prev_id")
                out["inherited_layout"] = {
                    k: round(float(v), 4) for k, v in inh["layout"].items()
                    if k in ("x", "y", "scale", "rot")}
    return out


def verify_sample(before_eff, after_eff):
    """采样层：**最终生效值**有没有变化。"""
    keys = ("layout", "alpha", "gain", "pan")
    changed = []
    detail = {}
    for k in keys:
        if k not in before_eff and k not in after_eff:
            continue
        a, b = before_eff.get(k), after_eff.get(k)
        if a == b:
            continue
        if isinstance(a, dict) and isinstance(b, dict):
            sub = [kk for kk in set(a) | set(b) if _num_diff(a.get(kk, 0),
                                                            b.get(kk, 0))]
            if sub:
                changed.append(k)
                detail[k] = {"before": a, "after": b, "channels": sub}
        elif _num_diff(a, b):
            changed.append(k)
            detail[k] = {"before": a, "after": b}
    return {
        "level": LEVEL_SAMPLE,
        "ok": True,
        "changed": bool(changed),
        "changed_keys": changed,
        "delta": detail,
    }


def verify_static_shadowed(clip, t_abs, key):
    """抓「设了静态值但被关键帧/跟随覆盖」（今天踩过的 alpha/follow 坑）。

    key ∈ {"alpha", "gain", "pan", "layout"}
    返回 True 表示**静态值被上层覆盖**，改了静态值看不到效果。
    """
    import video_model as V
    if not isinstance(clip, dict):
        return {"level": LEVEL_SAMPLE, "ok": True, "shadowed": False,
                "changed": False}
    shadowed = False
    reason = ""
    with contextlib.suppress(Exception):
        if key in ("alpha", "layout"):
            pass
        if key == "alpha":
            if len(V.alpha_keyframes(clip)) >= 2:
                shadowed, reason = True, "已被 alpha 关键帧覆盖"
            elif float(clip.get("fade_in_ms") or 0) >= 16 or \
                    float(clip.get("fade_out_ms") or 0) >= 16:
                shadowed, reason = True, "已被淡入淡出覆盖"
        if key in ("gain", "pan"):
            kfs = (V.gain_keyframes(clip) if key == "gain"
                   else V.pan_keyframes(clip))
            if len(kfs) >= 2:
                shadowed = True
                reason = "已被 %s 关键帧覆盖" % key
        if key == "layout":
            lay = clip.get("layout") or {}
            if isinstance(lay.get("keyframes"), list) and \
                    len(lay["keyframes"]) >= 2:
                shadowed, reason = True, "已被布局关键帧覆盖"
            elif V.follow_enabled(clip):
                shadowed, reason = True, "跟随会覆盖未设关键帧的通道"
    return {
        "level": LEVEL_SAMPLE,
        "ok": True,
        "shadowed": shadowed,
        "changed": shadowed,
        "reason": reason,
    }


# ══════════════════════════════════════════════════════════════════
#  ③ 像素层：小尺寸渲染前后 diff
# ══════════════════════════════════════════════════════════════════

def render_probe(wb, t, settle=2):
    """渲染 t 的小尺寸帧（复用预览那条 ≤800 宽的快路径）。

    ## ⚠ `settle` 参数是必需的，不是保险

    Live2D 源的 `frame()` **是有状态的** —— 每调一次就推进内部状态
    （抽帧/物理/动作进度）。实测（2026-12-15，真实 8话）：

        render_probe 连续两次（中间无其它渲染）: mean=0.0000  ← 稳定
        但中间插一次 _after_edit（它会 render_frame）:
            mean=4.0809 / 6.55%  ← **差异来自状态推进，不是滤镜**

    这会让 pixel 探针把「Live2D 推进」误判成「效果生效」。
    所以这里**连续渲染 settle 次，返回最后一次**：前面的调用把状态
    推到稳定，最后一次才是可比较的。

    代价：settle=2 时约 26 ms（640 宽实测 13 ms/次）。只在
    `verify="pixel"` 显式开启时才走这条路。

    返回 numpy 数组或 None。**不改工程、不动 UI 状态**。
    """
    import copy
    import video_export as VE
    proj = getattr(wb, "proj", None)
    if not isinstance(proj, dict):
        return None
    # 缩到 ≤640 宽（比预览的 800 更小：验证只要"有没有变"，不要细节）
    pw = int(proj.get("width") or 1920)
    ph = int(proj.get("height") or 1080)
    maxw = 640
    s = 1.0 if pw <= maxw else maxw / float(pw)
    w = max(2, int(round(pw * s)) & ~1)
    h = max(2, int(round(ph * s)) & ~1)
    p = copy.copy(proj)
    p["width"], p["height"] = w, h
    arr = None
    for _i in range(max(1, int(settle or 1))):
        try:
            arr = VE.compose_frame(p, t, wb._sources.get,
                                   aid=getattr(wb, "_cur_aid", None),
                                   subtitle=False, fx=True)
        except Exception:
            return None
    if arr is None:
        return None
    import numpy as np
    return np.asarray(arr)


def verify_pixel(before_arr, after_arr, thr_mean=0.3, thr_pct=0.5):
    """像素层：两帧的差异。"""
    if before_arr is None or after_arr is None:
        return {"level": LEVEL_PIXEL, "ok": False, "changed": False,
                "error": "渲染失败（拿不到帧）"}
    import numpy as np
    a = np.asarray(before_arr, np.float32)
    b = np.asarray(after_arr, np.float32)
    if a.shape != b.shape:
        return {"level": LEVEL_PIXEL, "ok": True, "changed": True,
                "note": "帧尺寸变了（%r -> %r）" % (a.shape, b.shape)}
    d = np.abs(a - b)
    mean = float(d.mean())
    pct = float((d > 2).mean() * 100.0)
    return {
        "level": LEVEL_PIXEL,
        "ok": True,
        "changed": mean > thr_mean and pct > thr_pct,
        "mean_diff": round(mean, 4),
        "changed_pct": round(pct, 3),
    }


# ══════════════════════════════════════════════════════════════════
#  对外入口：把上面三层拼成一个 effect 字典
# ══════════════════════════════════════════════════════════════════

def build(clip, track, t_abs, before_data=None, before_eff=None,
          before_frame=None, intended=None, key="filter",
          level=LEVEL_SAMPLE, wb=None, shadow_key=None):
    """组装 effect 字段。

    参数都是「改之前先抓一份」，改完再传进来比对。
    `level` 控制跑哪几层（data / sample / pixel）。
    """
    lv = str(level or LEVEL_SAMPLE).strip().lower()
    if lv not in _ORDER:
        lv = LEVEL_SAMPLE
    maxi = _ORDER.index(lv)

    eff = {"level": lv, "changed": False, "notes": []}

    # ① data
    if maxi >= 0 and before_data is not None:
        after_data = snapshot_clip(clip)
        d = verify_data(before_data, after_data)
        eff["data"] = d
        if d["changed"]:
            eff["changed"] = True
            eff["notes"].append("数据层：%s 变了" % ", ".join(
                d["changed_keys"] + d["added"][:3]))
    # ①b sanitize 丢键
    if intended is not None:
        cur = clip.get(key) if isinstance(clip, dict) else None
        s = verify_sanitize_dropped(intended, cur, key)
        eff["sanitize"] = s
        if s["dropped"]:
            eff["changed"] = True
            eff["notes"].append("★ 这些键没存进工程：%r" % (s["dropped"],))

    # ② sample
    if maxi >= 1 and before_eff is not None:
        after_eff = sample_clip_effective(clip, track, t_abs)
        sm = verify_sample(before_eff, after_eff)
        eff["sample"] = sm
        if sm["changed"]:
            eff["changed"] = True
            eff["notes"].append("采样层：%s 变了" % ", ".join(
                sm["changed_keys"]))
    # ②b 静态值被覆盖
    if shadow_key:
        sh = verify_static_shadowed(clip, t_abs, shadow_key)
        eff["shadow"] = sh
        if sh.get("shadowed"):
            eff["notes"].append("★ %s" % sh.get("reason"))

    # ③ pixel
    if maxi >= 2 and before_frame is not None and wb is not None:
        after_frame = render_probe(wb, t_abs)
        px = verify_pixel(before_frame, after_frame)
        eff["pixel"] = px
        if px.get("changed"):
            eff["changed"] = True
            eff["notes"].append("像素层：画面变了（mean %.2f / %.1f%%）"
                                % (px.get("mean_diff", 0),
                                   px.get("changed_pct", 0)))
        elif px.get("ok"):
            eff["notes"].append("★ 画面**没有变化** —— 改的东西没进渲染")

    eff["verified"] = True
    # ★ P0-5：**整体五阶段汇总**
    #
    # 上面的 `eff["verified"] = True` 是历史遗留 —— 它表示的其实是
    # 「自证流程跑完了」，不是「效果验证通过」。Agent 看到 verified=True
    # 会以为效果达到了，而实际可能只到「数据写进去了」。
    #
    # 这里给一个**真正按阶段存在性**算出来的汇总，放在 eff["stages"]。
    # 保留旧的 verified 字段不动（既有测试依赖它），但新增
    # `stage_reached` / `stage_verified` 供 Agent 判读。
    try:
        _has_data = "data" in eff
        _has_san = "sanitize" in eff
        _has_smp = "sample" in eff
        _has_px = "pixel" in eff
        _dropped = (eff.get("sanitize") or {}).get("dropped") or []
        _data_changed = bool((eff.get("data") or {}).get("changed"))
        _smp_changed = bool((eff.get("sample") or {}).get("changed"))
        _px = eff.get("pixel") or {}
        _px_changed = bool(_px.get("changed")) if _has_px else None
        _smp_shadow = bool((eff.get("shadow") or {}).get("shadowed"))

        st = make_stages(
            requested=(intended is not None) or _has_data or True,
            accepted=(not _dropped) if _has_san else None,
            applied=(_data_changed or _smp_changed) if (
                _has_data or _has_smp) else None,
            observed=(_px_changed if _has_px
                      else (_smp_changed if _has_smp else None)),
            verified=None,        # 没给预期 -> 明确是 None
            notes={
                STAGE_ACCEPTED: ("被丢弃: %r" % (_dropped,)) if _dropped else "",
                STAGE_APPLIED: "data=%r sample=%r"
                % (_data_changed, _smp_changed),
                STAGE_OBSERVED: ("pixel changed=%r mean=%r"
                                 % (_px_changed, _px.get("mean_diff")))
                if _has_px else "未做像素观测（传 verify=\"pixel\" 可开）",
                STAGE_VERIFIED: ("静态值被覆盖，无法验证最终效果"
                                 if _smp_shadow else
                                 "未给预期，只能证明「变了」不能证明「变对了」"),
            })
        eff["stages"] = st["stages"]
        eff["stage_reached"] = st["reached"]
        eff["stage_verified"] = st["verified_state"]
        eff["stage_summary"] = describe_stages(st)
        eff["stage_hint"] = degrade_reason(st)
    except Exception:
        pass
    return eff


# ── 便捷组合：改前抓快照 ──────────────────────────────────────

def catch_before(wb, clip, track, t_abs, level=LEVEL_SAMPLE,
                 shadow_key=None):
    """改之前抓一份基线（给 build() 用）。"""
    lv = str(level or LEVEL_SAMPLE).strip().lower()
    if lv not in _ORDER:
        lv = LEVEL_SAMPLE
    maxi = _ORDER.index(lv)
    out = {}
    with contextlib.suppress(Exception):
        out["data"] = snapshot_clip(clip)
    if maxi >= 1:
        with contextlib.suppress(Exception):
            out["eff"] = sample_clip_effective(clip, track, t_abs)
    if maxi >= 2 and wb is not None:
        with contextlib.suppress(Exception):
            out["frame"] = render_probe(wb, t_abs)
    return out


# ══════════════════════════════════════════════════════════════════
#  ⑤ 五阶段语义（P0-5）
# ══════════════════════════════════════════════════════════════════
#
# ## 为什么需要
#
# 原来只有 `level` + `changed`。Agent 看到 `ok=True, changed=True`
# 会以为「效果达到了」。但那可能只是**参数写进工程了**，画面没变：
#
#     filter.set {"noise": 0.3}  ->  changed=True
#     但 noise 被 _sanitize_filter 丢了 -> 画面不变
#
# 把「写进去了」当成「生效了」，是这一整轮反复踩的同一类错误
# 在**报告层**的体现。

STAGE_REQUESTED = "requested"
STAGE_ACCEPTED = "accepted"
STAGE_APPLIED = "applied"
STAGE_OBSERVED = "observed"
STAGE_VERIFIED = "verified"

STAGES = (STAGE_REQUESTED, STAGE_ACCEPTED, STAGE_APPLIED,
          STAGE_OBSERVED, STAGE_VERIFIED)

STAGE_LABELS = {
    STAGE_REQUESTED: "已请求（意图记录）",
    STAGE_ACCEPTED: "已被接受（校验通过的参数）",
    STAGE_APPLIED: "已写入（工程数据变了）",
    STAGE_OBSERVED: "已观测（从工程重采样确有差异）",
    STAGE_VERIFIED: "已验证（差异符合预期）",
}

#: 五阶段里最高的那个「已证明」阶段。
#: 用法：`reached = highest_stage(stages)`
def highest_stage(stages):
    """返回 stages 里**连续**达到的最高阶段。

    必须连续：`verified=True` 但 `applied=False` 是自相矛盾的，
    这种情况判 `requested`（最保守）。
    """
    if not isinstance(stages, dict):
        return ""
    last = ""
    for k in STAGES:
        v = stages.get(k)
        # None = 无法验证，但**阶段本身到达了**（比如 observed=None 表示
        # 没做观测，那就不算到达）
        if v is True:
            last = k
        elif v is None:
            # None 表示「这一阶段不适用/没做」-> 不阻断，继续看下一阶段
            continue
        else:
            break
    return last


def make_stages(requested=None, accepted=None, applied=None,
                observed=None, verified=None, notes=None):
    """构造 stages 字典（带每阶段的人话说明）。"""
    out = {
        STAGE_REQUESTED: requested,
        STAGE_ACCEPTED: accepted,
        STAGE_APPLIED: applied,
        STAGE_OBSERVED: observed,
        STAGE_VERIFIED: verified,
    }
    st = {
        "stages": out,
        "reached": highest_stage(out),
        "verified_state": ("verified" if verified is True
                           else ("failed" if verified is False
                                 else "unknown")),
    }
    if notes:
        st["stage_notes"] = dict(notes)
    return st


def describe_stages(st):
    """把 stages 翻译成一句人话（给 msg 用）。"""
    if not isinstance(st, dict):
        return ""
    reached = st.get("reached") or ""
    vs = st.get("verified_state") or ""
    if reached == STAGE_VERIFIED:
        return "已验证生效"
    if reached == STAGE_OBSERVED:
        if vs == "failed":
            return "有差异但不符合预期"
        return "已观测到差异（未验证是否符合预期）"
    if reached == STAGE_APPLIED:
        return "已写入工程（尚未观测画面）"
    if reached == STAGE_ACCEPTED:
        return "参数已被接受（未写入）"
    if reached == STAGE_REQUESTED:
        return "仅记录了请求"
    return "无可用证据"


def degrade_reason(st):
    """为什么没能到 verified（给 Agent 的行动建议）。"""
    if not isinstance(st, dict):
        return ""
    reached = st.get("reached") or ""
    if reached == STAGE_VERIFIED:
        return ""
    if reached == STAGE_OBSERVED:
        return ("画面确有差异，但没有给预期（方向/量级），"
                "只能证明「变了」不能证明「变对了」")
    if reached == STAGE_APPLIED:
        return ("数据已写入，但没有做画面观测。"
                "要确认视觉效果请传 verify=\"pixel\"")
    if reached == STAGE_ACCEPTED:
        return "参数被接受但工程数据没变（可能目标 clip/字段不对）"
    if reached == STAGE_REQUESTED:
        return "只记录了请求，后续阶段全部失败"
    return "没有任何阶段证据"


# ---- 把各 level 的结果统一归到五阶段 ----

def stages_from_data(d):
    """data 级结果 -> stages。

    data 级能证明：参数被接受（accepted）+ 写进去了（applied）。
    **不能**证明画面变了 —— 所以 observed / verified 都是 None。
    """
    if not isinstance(d, dict):
        return make_stages()
    dropped = d.get("dropped") or []
    changed = bool(d.get("changed"))
    return make_stages(
        requested=True,
        accepted=not dropped,
        applied=changed,
        observed=None,
        verified=None,
        notes={
            STAGE_ACCEPTED: ("被丢弃的键: %r" % (dropped,)) if dropped else "",
            STAGE_APPLIED: "changed_keys=%r" % (d.get("changed_keys"),),
            STAGE_OBSERVED: "data 级不做渲染观测",
        })


def stages_from_sample(d):
    """sample 级结果 -> stages。

    sample 级能证明：写进去了（applied）+ 从工程重采样确有差异（observed）。
    仍然**不能**证明画面变了（影子/被后续覆盖都可能），所以 verified=None。
    """
    if not isinstance(d, dict):
        return make_stages()
    changed = bool(d.get("changed"))
    shadowed = bool(d.get("shadowed"))
    return make_stages(
        requested=True,
        accepted=True,
        applied=changed or shadowed,
        observed=changed,
        verified=None,
        notes={
            STAGE_OBSERVED: ("changed_keys=%r" % (d.get("changed_keys"),))
            if changed else "重采样无差异",
            STAGE_VERIFIED: ("被后续设置遮蔽（%s），无法验证最终效果"
                             % (d.get("reason") or ""))
            if shadowed else "",
        })


def stages_from_pixel(d, expect=None):
    """pixel 级结果 -> stages。

    pixel 级能证明：画面确实变了（observed）。
    `verified` 要看有没有给预期：
        expect=None            -> verified=None（只能证明变了）
        expect={"changed":True} -> verified = 确实变了
        expect={"changed":False}-> verified = 确实没变
        expect={"min_diff":x}   -> verified = 差异不低于 x
    """
    if not isinstance(d, dict):
        return make_stages()
    if not d.get("ok"):
        return make_stages(
            requested=True,
            accepted=True,
            applied=None,
            observed=False,
            verified=False,
            notes={STAGE_OBSERVED: d.get("error") or "渲染失败"})
    changed = bool(d.get("changed"))
    mean_diff = d.get("mean_diff")
    verified = None
    if isinstance(expect, dict):
        if "changed" in expect:
            verified = (changed == bool(expect["changed"]))
        elif "min_diff" in expect:
            try:
                verified = float(mean_diff or 0.0) >= float(expect["min_diff"])
            except (TypeError, ValueError):
                verified = None
    return make_stages(
        requested=True,
        accepted=True,
        applied=True,
        observed=changed,
        verified=verified,
        notes={
            STAGE_OBSERVED: "mean_diff=%r changed_pct=%r"
            % (d.get("mean_diff"), d.get("changed_pct")),
            STAGE_VERIFIED: ("给了预期 %r" % (expect,)) if expect else
            "未给预期，只能证明「变了」",
        })


def attach_stages(result, level=None):
    """给一个既有结果**补上** stages 字段（向后兼容用）。

    ## 两种输入形态（必须区分，否则会算错）

    ① **扁平**结果（单个 `verify_data` / `verify_sample` / `verify_pixel`
       的返回）—— 按 level 直接算 stages。

    ② **嵌套**结果（`build()` 的返回：`{data, sample, pixel, sanitize, ...}`）
       —— 它内部**已经**生成了 `stages` / `stage_reached`，
       这里**直接返回**，不要覆盖。

    第一版没区分形态，对 `build()` 的返回又算了一遍，
    结果 `level` 被当成顶层值，stages 全空。
    """
    if not isinstance(result, dict):
        return result
    # ① 嵌套形态：build() 已经算好了
    if "stages" in result:
        return result
    # ② 嵌套但没算（老数据）-> 按子块推断
    if any(k in result for k in ("data", "sample", "pixel", "sanitize")):
        out = dict(result)
        try:
            _dropped = (result.get("sanitize") or {}).get("dropped") or []
            _dc = bool((result.get("data") or {}).get("changed"))
            _sc = bool((result.get("sample") or {}).get("changed"))
            _px = result.get("pixel") or {}
            _has_px = "pixel" in result
            st = make_stages(
                requested=True,
                accepted=(not _dropped) if "sanitize" in result else None,
                applied=(_dc or _sc) if ("data" in result
                                         or "sample" in result) else None,
                observed=(bool(_px.get("changed")) if _has_px
                          else (_sc if "sample" in result else None)),
                verified=None,
            )
            out["stages"] = st["stages"]
            out["stage_reached"] = st["reached"]
            out["stage_verified"] = st["verified_state"]
            out["stage_summary"] = describe_stages(st)
            out["stage_hint"] = degrade_reason(st)
            # 兼容裸名（与扁平分支一致，避免两套名字并存）
            out.setdefault("reached", st["reached"])
            out.setdefault("verified_state", st["verified_state"])
            out.setdefault("stage_notes", st.get("stage_notes") or {})
        except Exception:
            pass
        return out
    # ③ 扁平形态
    lv = str(level or result.get("level") or "").strip().lower()
    if lv == LEVEL_PIXEL:
        st = stages_from_pixel(result)
    elif lv == LEVEL_SAMPLE:
        st = stages_from_sample(result)
    else:
        st = stages_from_data(result)
    out = dict(result)
    # ★ 统一键名：`make_stages()` 返回的是 `reached` / `verified_state`，
    # 但写命令侧读的是 `stage_reached` / `stage_verified`。
    # 第一版直接 update 导致两套名字并存，Agent 读到哪个看运气。
    # 三个都写，保证任何一处读都能拿到。
    out["stages"] = st["stages"]
    out["stage_reached"] = st["reached"]
    out["stage_verified"] = st["verified_state"]
    out["stage_summary"] = describe_stages(st)
    out["stage_hint"] = degrade_reason(st)
    # 兼容：也保留裸名，老调用方若读 reached 也能用
    out.setdefault("reached", st["reached"])
    out.setdefault("verified_state", st["verified_state"])
    out.setdefault("stage_notes", st.get("stage_notes") or {})
    return out
