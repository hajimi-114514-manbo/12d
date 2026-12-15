# -*- coding: utf-8 -*-
"""滤镜参数支持度检查（v3.11.11）。

## 存在理由

`stage_effects` 有 206 条预设，其中 10 条用了**视频导出链不认识的键**。
用户点「水下/波光粼粼」时，`reflectionFilm` 被静默忽略 ——
画面完全没变，但 UI 显示"已应用"。这类静默失效最难查。

本模块提供：
  · `dead_keys()`            导出链完全不读的键
  · `check_params(params)`   某个滤镜参数 dict 里哪些键是死的
  · `warn_for(name)`         某个 stage_effect 预设名的告警文案
  · `audit()`                全量审计（给 project.validate / 命令用）

## 三轮修正的教训（写在这里避免以后重犯）

初版审计得出「155 条效果全是空操作」——**完全错了**，因为：

  ① 只解析 `setTransform`，把 149 条 `setTempAnimation`（镜头动画）
     全判成"没有参数"-> 死
  ② 修正后又把 `position`/`scale`/`x`/`y` 当滤镜键 ->
     于是「缓慢推近」「横向摇摄」这些镜头动画全判死
  ③ 最终搞清：`video_export` **支持** `setTempAnimation`（运镜通道，
     1345 行起有专门模块），那 149 条是**生效的**

**结论：判定「空操作」必须同时知道 (a) 指令类型 (b) 该类型走哪条消费通道。**
只看「键在不在滤镜白名单里」会大面积误判。

## 最终数据（2026-12-15，206 条）

    ✓ 完全生效                              47 (23%)
    ~ 走运镜通道（setTempAnimation，生效）    149 (72%)
    △ 部分降级（部分键没人读）                 8 (4%)
    ✗ 完全空操作                              2 (1%)
"""

import io
import json
import os
import re

ROOT = os.path.dirname(os.path.abspath(__file__))

# 导出链（video_export._fx_*）完全不读的键。
# 这些都是 WebGAL 引擎特有、视频侧没实现的：
#   reflectionFilm   引擎的"倒影/水面"滤镜
#   godrayFilm       引擎的"丁达尔光"（体积光）
#   shockwaveFilter  引擎的"冲击波"
#   shakePower/Speed 引擎的"镜头震动"
#   radiusAlphaFilter 引擎"圆形遮罩"
#   vignettingBlur   引擎暗角的模糊量
#   lightX/Y/Angle/Intensity 引擎"打光"参数
#   red / blue       赛博朋克配色（引擎用 red/blue，导出认 colorRed/colorBlue）
DEAD_KEYS = {
    "reflectionFilm": "倒影/水面滤镜（引擎特有）",
    "godrayFilm": "丁达尔体积光（引擎特有）",
    "shockwaveFilter": "冲击波（引擎特有）",
    "shakePower": "镜头震动强度（引擎特有）",
    "shakeSpeed": "镜头震动频率（引擎特有）",
    "radiusAlphaFilter": "圆形遮罩（引擎特有）",
    "vignettingBlur": "暗角模糊量（引擎特有）",
    "lightX": "打光 X（引擎特有）",
    "lightY": "打光 Y（引擎特有）",
    "lightAngle": "打光角度（引擎特有）",
    "lightIntensity": "打光强度（引擎特有）",
    "red": "用了 red，导出认 colorRed",
    "blue": "用了 blue，导出认 colorBlue",
}

# 走运镜/布局通道的键。
#
# ⚠ 这里必须包含 `x` / `y`：它们在 `setTempAnimation` 里是 `position` 的
# 平铺写法（`{"x": -50, "y": 0}`），由运镜通道消费，**不是**滤镜键。
# 早期审计把它们当滤镜键，导致 4 条效果被误判成「有死键」。
ANIM_CHANNELS = {"scale", "position", "rotation", "alpha", "x", "y"}


def dead_keys():
    """导出链完全不读的键集合。"""
    return set(DEAD_KEYS)


def explain(key):
    """某键为什么是死的。"""
    return DEAD_KEYS.get(str(key or ""), "")


def check_params(params):
    """检查一个滤镜参数 dict -> {dead: [...], live: [...], hint: str}。"""
    if not isinstance(params, dict) or not params:
        return {"dead": [], "live": [], "hint": ""}
    dead = sorted(k for k in params if k in DEAD_KEYS)
    live = sorted(k for k in params if k not in DEAD_KEYS)
    hint = ""
    if dead:
        parts = ["%s（%s）" % (k, DEAD_KEYS[k]) for k in dead]
        hint = ("⚠ 这些键在**视频导出**里不生效，画面不会有这个效果：%s"
                % "、".join(parts))
        if len(dead) == len(params):
            hint += " —— **整条效果等于空操作**"
    return {"dead": dead, "live": live, "hint": hint}


def _parse_cmds(code_list):
    """-> (setTransform 的键集合, 是否有 setTempAnimation)"""
    tk = set()
    has_anim = False
    for c in (code_list or []):
        s = str(c or "")
        if s.strip().startswith("setTempAnimation"):
            has_anim = True
        m = re.search(r"setTransform:\s*(\{.*?\})", s)
        if m:
            try:
                d = json.loads(m.group(1))
                if isinstance(d, dict):
                    tk |= set(d)
            except Exception:
                tk |= set(re.findall(r'"(\w+)"\s*:', m.group(1)))
    return tk, has_anim


def audit():
    """全量审计 stage_effects -> 分类结果。

    返回 {total, ok:[], anim:[], degraded:[], dead:[], dead_keys:{},
          summary}
    """
    try:
        import stage_effects as SE
    except Exception as e:
        return {"total": 0, "ok": [], "anim": [], "degraded": [],
                "dead": [], "dead_keys": {}, "summary": "读不到 stage_effects: %r" % (e,)}

    import video_model as V
    live_keys = set(V._FILTER_KEYS) | set(V._FILTER_BOOL_KEYS)
    # 导出链实际读的（以 video_export 的 p.get 为准）
    try:
        src = io.open(os.path.join(ROOT, "video_export.py"),
                      encoding="utf8").read()
        read = set(re.findall(r'p\.get\("(\w+)"', src))
        NOISE = {"bg", "filter", "id", "source", "start", "src_in",
                 "speed_fps", "frames_done", "frames_total", "elapsed",
                 "pump", "motion", "expression", "lip", "gain", "pan",
                 "voice"}
        fx_read = (read - NOISE) & (live_keys | {"vignetting"})
    except Exception:
        fx_read = live_keys

    ok, anim, degraded, dead = [], [], [], []
    dead_count = {}
    for it in SE.STAGE_EFFECTS:
        nm = it.get("name") or "?"
        tk, has_anim = _parse_cmds(it.get("code"))
        if not tk:
            if has_anim:
                anim.append(nm)
            else:
                dead.append({"name": nm, "dead": [], "why": "没有任何参数"})
            continue
        other = tk & ANIM_CHANNELS
        fx = tk & fx_read
        dk = tk - fx_read - ANIM_CHANNELS
        if dk:
            for k in dk:
                dead_count[k] = dead_count.get(k, 0) + 1
            if not fx and not other:
                dead.append({"name": nm, "dead": sorted(dk),
                             "why": "滤镜键全不认"})
            else:
                degraded.append({"name": nm, "dead": sorted(dk),
                                 "live": sorted(fx | other)})
        else:
            ok.append(nm)

    total = len(SE.STAGE_EFFECTS)
    return {
        "total": total,
        "ok": ok,
        "anim": anim,
        "degraded": degraded,
        "dead": dead,
        "dead_keys": dead_count,
        "pass_rate": round(100.0 * (len(ok) + len(anim)) / total, 1)
        if total else 0.0,
        "summary": ("%d 条特效：%d 完全生效 / %d 走运镜通道 / "
                    "%d 部分降级 / %d 空操作（有效率 %.0f%%）"
                    % (total, len(ok), len(anim), len(degraded), len(dead),
                       (100.0 * (len(ok) + len(anim)) / total) if total else 0)),
    }


def warn_for_effect_name(name, effects=None):
    """给某个 stage_effect 预设名生成告警文案（空串 = 没问题）。"""
    if effects is None:
        try:
            import stage_effects as SE
            effects = SE.STAGE_EFFECTS
        except Exception:
            return ""
    if not name:
        return ""
    for it in effects:
        if (it.get("name") or "") != name:
            continue
        tk, has_anim = _parse_cmds(it.get("code"))
        if not tk:
            return ""
        info = check_params({k: 1 for k in tk if k not in ANIM_CHANNELS})
        return info["hint"]
    return ""
