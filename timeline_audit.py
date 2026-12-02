# -*- coding: utf-8 -*-
"""时间轴一致性校验（v3.8.3）。

## 为什么做这个

剧本创作会话的真实问题：改了台词时间轴，背景 clip 没跟着改，
成片里「背景已经换到河滩，台词还在店里」。它人工核对 160 句台词
才找出 38 秒的累积错位。

它的定位说得很准：「校验的作用是**帮我缩小检查范围**，
不是完全替代判断。只要能把我需要人工看的从 160 句缩到 5 句，就够用了。」

## 两条规则（互补，都不判断语义）

规则 B（本模块先实现）：**该切没切**
  台词里含「场景变更动词」（走出/走进/来到/回到家…），
  但该台词 t±tolerance 秒内**没有背景切换** -> 告警。

规则 A（后续）：**切了但时机错**
  背景切换点不在任何台词边界的 ±2 秒内 -> 告警。

## 为什么不能判断「该是乐器店却是河滩」

程序不知道「走出店门」应该配哪张图。那是语义，只有人能判。
所以这里的定位是「找到可疑的地方列出来」，不是「给出正确答案」。

## 纯只读

不改 proj、不抛异常、不参与渲染。给 UI 保存时提示 + 联动命令用。
"""
import json
import os

# 默认词表（剧本创作会话从 15 章 5823 句正文统计 + 人工剔除歧义后给的）
DEFAULT_WORDS = [
    "走出", "走进", "走到", "来到", "回到", "回到家", "到家",
    "下楼", "上楼", "推开门", "进店", "出店", "走出店门", "走到河边",
    "进门", "出门", "穿过", "绕过", "经过", "走廊尽头", "门口", "柜台前",
]

# 默认容差（秒）。规则 B 用 3 秒（剧本创作会话实测标定）
DEFAULT_TOL_B = 3.0
# 规则 A 用 2 秒
DEFAULT_TOL_A = 2.0

_WORDS_CACHE = {}


def load_words(path=None):
    """读词表 JSON；失败回退内置默认。

    词表结构（剧本创作会话给的）：
        {"words": [...], "excluded": {...}, "tolerance_sec": 3.0, "note": "..."}
    """
    if path and path in _WORDS_CACHE:
        return _WORDS_CACHE[path]
    words, tol = list(DEFAULT_WORDS), DEFAULT_TOL_B
    if path and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            w = d.get("words")
            if isinstance(w, list) and w:
                words = [str(x) for x in w if str(x).strip()]
            t = d.get("tolerance_sec")
            if isinstance(t, (int, float)) and t > 0:
                tol = float(t)
        except Exception:
            pass
    if path:
        _WORDS_CACHE[path] = (words, tol)
    return words, tol


def _is_bg_track(tr):
    """判断一条轨是不是背景轨。

    项目里用轨道名前缀区分：BG-xxx / FIG-xxx / 其它。
    背景轨：名字以 BG 开头（不区分大小写），或 kind=video 且名字含背景/场景。
    """
    name = str(tr.get("name") or "").strip()
    up = name.upper()
    if up.startswith("BG"):
        return True
    if up.startswith("FIG"):
        return False
    if any(k in name for k in ("背景", "场景")):
        return True
    return False


def bg_switch_points(proj, aid=None):
    """返回背景切换时刻列表（升序，秒）。

    切换点 = 每个背景 clip 的 start（第一段除外？不 —— 第一段也是"切进来"，
    但 t=0 的起始不算「切换」，否则每句开头都被认为有切换）。
    """
    pts = []
    try:
        for tr in (proj.get("tracks") or []):
            if tr.get("hidden"):
                continue
            if aid is not None and tr.get("aid") not in (None, aid):
                continue
            if not _is_bg_track(tr):
                continue
            for c in (tr.get("clips") or []):
                try:
                    st = float(c.get("start") or 0.0)
                except (TypeError, ValueError):
                    continue
                # 0 秒处的起始是"一开始就有背景"，不算切换
                if st > 1e-6:
                    pts.append(round(st, 3))
    except Exception:
        return []
    return sorted(set(pts))


def _nearest(pt, points):
    """返回 points 里离 pt 最近的距离；空列表返回 None。"""
    if not points:
        return None
    return min(abs(pt - p) for p in points)


def check_scene_words(proj, aid=None, words=None, tolerance=None,
                      limit=20):
    """规则 B：台词含场景变更词，但附近没有背景切换 -> 告警「该切没切」。

    返回：
        {"ok": bool, "issues": [...], "checked": int,
         "words_used": int, "tolerance": float, "bg_points": int}

    每条形如：
        {"t": 240.9, "word": "走进", "text": "她走进那家店…",
         "nearest_bg": 246.9, "off": 6.0,
         "why": "台词含「走进」但 ±3s 内无背景切换（最近 6.0s 后）"}
    """
    if words is None:
        words, tol_def = load_words(None)
        if tolerance is None:
            tolerance = tol_def
    tol = float(tolerance if tolerance is not None else DEFAULT_TOL_B)
    out = {"ok": True, "issues": [], "checked": 0,
           "words_used": len(words), "tolerance": tol, "bg_points": 0}
    try:
        pts = bg_switch_points(proj, aid)
        out["bg_points"] = len(pts)
        for ln in (proj.get("dialogue") or []):
            try:
                t = float(ln.get("t") or 0.0)
            except (TypeError, ValueError):
                continue
            text = str(ln.get("text") or "")
            if not text:
                continue
            out["checked"] += 1
            hit = [w for w in words if w in text]
            if not hit:
                continue
            d = _nearest(t, pts)
            if d is not None and d <= tol:
                continue          # 附近有切换，正常
            off = None if d is None else round(d, 1)
            if d is None:
                why = ("台词含「%s」但整条时间轴没有背景切换"
                       % hit[0])
            else:
                why = ("台词含「%s」但 ±%.0fs 内无背景切换（最近 %.1fs 外）"
                       % (hit[0], tol, d))
            out["issues"].append({
                "t": round(t, 2), "word": hit[0],
                "text": text[:60], "nearest_bg": (
                    None if d is None else round(t + d, 2)),
                "off": off, "why": why})
            if len(out["issues"]) >= limit:
                break
    except Exception:
        return {"ok": True, "issues": [], "checked": 0,
                "words_used": len(words), "tolerance": tol,
                "bg_points": 0, "skipped": True}
    out["ok"] = not out["issues"]
    return out


def check_bg_sync(proj, aid=None, tolerance=None, limit=20):
    """规则 A：背景切换点不在任何台词边界附近 -> 告警「切了但时机错」。

    「台词边界」= 每句台词的 t（开始）与 t+dur（结束）。
    切换点离所有边界都超过 tolerance -> 怀疑切早了或切晚了。
    """
    tol = float(tolerance if tolerance is not None else DEFAULT_TOL_A)
    out = {"ok": True, "issues": [], "checked": 0, "tolerance": tol}
    try:
        pts = bg_switch_points(proj, aid)
        bounds = []
        for ln in (proj.get("dialogue") or []):
            try:
                t = float(ln.get("t") or 0.0)
            except (TypeError, ValueError):
                continue
            dur = 0.0
            try:
                dur = float(ln.get("dur") or 0.0)
            except (TypeError, ValueError):
                dur = 0.0
            bounds.append(t)
            if dur > 0:
                bounds.append(t + dur)
        out["checked"] = len(pts)
        if not bounds:
            return out
        for p in pts:
            d = _nearest(p, bounds)
            if d is None or d <= tol:
                continue
            out["issues"].append({
                "bg_t": p, "nearest_dialogue": round(p - d, 2)
                if p - d >= 0 else round(p + d, 2),
                "off": round(d, 1),
                "why": ("背景在 %.1fs 切换，但离最近的台词边界 %.1fs"
                        "（超过 %.0fs 容差）" % (p, d, tol))})
            if len(out["issues"]) >= limit:
                break
    except Exception:
        return {"ok": True, "issues": [], "checked": 0,
                "tolerance": tol, "skipped": True}
    out["ok"] = not out["issues"]
    return out


def audit_timeline(proj, aid=None, words_path=None,
                   tol_b=None, tol_a=None):
    """两条规则一起跑。返回 {"ok": bool, "b": {...}, "a": {...}}。"""
    words, _tol = load_words(words_path)
    b = check_scene_words(proj, aid, words=words, tolerance=tol_b)
    a = check_bg_sync(proj, aid, tolerance=tol_a)
    return {"ok": bool(b.get("ok")) and bool(a.get("ok")),
            "b": b, "a": a}


def audit_timeline_text(proj, aid=None, words_path=None, limit=3):
    """一句话摘要（给 toast / 联动回包）；没问题返回 ""。"""
    r = audit_timeline(proj, aid, words_path)
    parts = []
    b, a = r.get("b") or {}, r.get("a") or {}
    bi, ai = b.get("issues") or [], a.get("issues") or []
    if bi:
        head = "；".join("t=%.1f「%s」" % (x["t"], x["word"])
                        for x in bi[:limit])
        more = "" if len(bi) <= limit else " 等 %d 处" % len(bi)
        parts.append("%d 处该切没切（%s%s）" % (len(bi), head, more))
    if ai:
        head = "、".join("%.1fs" % x["bg_t"] for x in ai[:limit])
        more = "" if len(ai) <= limit else " 等 %d 处" % len(ai)
        parts.append("%d 处背景切换不在台词边界（%s%s）"
                     % (len(ai), head, more))
    return "；".join(parts)
