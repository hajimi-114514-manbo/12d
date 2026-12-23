# -*- coding: utf-8 -*-
"""focus.py —— 镜头聚焦 / 景深（DOF）。

## 用户需求

> 目前不是有高斯模糊嘛，可以给镜头弄一个聚焦的功能
> 也可以给不同轨道添加 3d 效果属性（以远近程度确定在镜头下缩放的大小和移动的距离）

这两句其实是**同一套光学模型**的两面：

    · 聚焦（focus）  选一层清晰，其余层按「离焦距离」模糊
    · 深度（depth）  每层有一个远近，决定它受镜头推拉/平移的影响强度

所以一次做掉：轨道加 `depth`，镜头加 `focus` + `aperture`。

## 光学模型（简化但自洽）

真实光学里，离焦模糊量 ≈ 光圈 × |物距 - 焦距| / 物距。这里用线性近似：

    blur_px = aperture * |depth_track - focus_depth| * BLUR_GAIN

    depth      0.0 = 最远（背景底图）  1.0 = 最近（最前立绘）
    focus      焦点所在深度（0~1）
    aperture   光圈（0 = 全清晰，越大景深越浅）
    BLUR_GAIN  缩放系数，让 aperture=1 时最近/最远的模糊量约 12px

### 为什么 depth 用 0~1 而不是物理距离

工程里没有真实焦距/物距数据，也没人愿意标"这层离镜头 3.2 米"。
0~1 的相对深度足够表达"背景在最远、两个立绘有前后"，
而且 Agent 容易理解、UI 好做拖动条。

## 视差（depth 的第二个作用）

镜头平移时，远处的东西动得少、近处动得多（这就是"3D 效果"）：

    position_effective = camera_position * (PARALLAX_BASE
                                           + PARALLAX_GAIN * depth)

`PARALLAX_BASE=0.35, PARALLAX_GAIN=0.9` 时：

    depth=0.0（最远） -> 0.35 倍位移
    depth=1.0（最近） -> 1.25 倍位移

背景动得慢、前景动得快 —— 这就是推轨时的纵深感。
缩放同理，但幅度更小（否则近处会撑爆画面）：

    scale_effective = 1 + (camera_scale - 1) * (SCALE_BASE
                                                + SCALE_GAIN * depth)

## 兼容性（关键约束）

**没有 depth 字段的轨道必须逐像素不变**。老工程、老导出结果不能变。

所以：
    · track.get("depth") 为 None -> 视差系数取 1.0（等于现在的行为）
    · 没有 effects 里 focus 指令 -> blur 全 0

这条是硬要求：这个项目里"改了但老工程输出变了"比"功能没做完"更严重。
"""
import math

#: 模糊增益：aperture=1 且 depth 差 = 1.0 时的模糊半径（像素）
BLUR_GAIN = 12.0
#: 视差基数（深度 0 时的位移倍率）
PARALLAX_BASE = 0.35
#: 视差随深度的增量（深度 1 时 = BASE + GAIN）
PARALLAX_GAIN = 0.90
#: 缩放的视差幅度（比位移小，否则近处会撑出画面）
SCALE_BASE = 0.55
SCALE_GAIN = 0.60
#: depth 默认值（None 表示"不参与视差"，与老行为完全一致）
DEPTH_DEFAULT = None


def depth_of(track):
    """取轨道的深度。返回 None 表示**未设置**（走老路径，逐像素不变）。

    ## 为什么默认是 None 而不是 0.5

    0.5 会让所有老工程突然获得"中等视差"—— 画面全变。
    None 是"这条路我不参与"，视差系数保持 1.0，等价于现有行为。
    """
    if not isinstance(track, dict):
        return None
    v = track.get("depth")
    if v is None:
        return None
    try:
        d = float(v)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, d))


def depth_of_clip(track, clip=None):
    """取「这一刻这条轨」的深度：**clip["depth"] 优先**，否则退回轨道 depth。

    ## 为什么需要片段级覆盖（2026-12-23）

    深度是"这一层离镜头多远"。同一角色在不同场次站位不同 —— 9话拐角偷听段
    爱音从近景退到远景（躲到拐角后面）。只靠 track.depth（全片一个值）表达不了：
    要么全片近、要么全片远，都会和另一段的构图打架。

    所以 clip 上可以带 `depth`（0~1），有就用它，没有就用轨道值。
    两边都没有 -> None（未设，走老路径，逐像素不变）。
    """
    if isinstance(clip, dict) and clip.get("depth") is not None:
        d = depth_of(clip)           # depth_of 只读 .get("depth")，clip 同样适用
        if d is not None:
            return d
    return depth_of(track)


def auto_depth_of(track, index=0, total=1):
    """没设 depth 时按轨道顺序猜一个（只在显式开启自动分层时用）。

    背景轨（BG）给 0.0，立绘按出现顺序从 0.85 递减到 0.55 ——
    保证"后加的立绘更靠前"，符合直觉。
    """
    nm = str((track or {}).get("name") or "").upper()
    if nm.startswith("BG"):
        return 0.0
    if total <= 1:
        return 0.85
    # index 0 -> 0.85, index total-1 -> 0.55
    step = (0.85 - 0.55) / max(1, total - 1)
    return max(0.55, 0.85 - step * index)


def parallax_factor(depth, axis="position"):
    """深度 -> 视差系数。depth=None 时返回 1.0（老行为）。

        position: 0.35 + 0.90 * depth    (0.35 ~ 1.25)
        scale:    0.55 + 0.60 * depth    (0.55 ~ 1.15)
    """
    if depth is None:
        return 1.0
    if axis == "scale":
        return SCALE_BASE + SCALE_GAIN * depth
    return PARALLAX_BASE + PARALLAX_GAIN * depth


#: 没设深度时的**中性深度**（视差按它算）。
#:
#: 为什么要一个中性值而不是「不参与视差」：用户要的是「镜头移动时近处
#: 移动多、远处移动少」这个**整体关系**。如果一条没设深度的立绘按 1.0
#: 全量位移，它就会比设了深度的近景还动得多 —— 关系反了，看起来像
#: 「它飘在镜头前面」。
#:
#: 0.55 落在前景立绘（常见 0.55~0.9）与背景（0.0）之间，作为默认的
#: 「中景」处理。仍然**不改动 layout 里存的坐标**，只是位移/缩放增量
#: 按深度系数缩放。
NEUTRAL_DEPTH = 0.55


def parallax_depth(depth, neutral=True):
    """视差用的深度：None 时取中性深度（neutral=True）。"""
    if depth is None:
        return NEUTRAL_DEPTH if neutral else None
    return depth


def perspective_layout(track, lay):
    """Scale an opted-in figure by depth without changing its stored layout."""
    if (not isinstance(track, dict) or track.get("depth_scale") is not True
            or not str(track.get("name") or "").upper().startswith("FIG")
            or lay.get("cover")):
        return lay
    depth = depth_of(track)
    if depth is None:
        return lay
    return dict(lay, scale=float(lay["scale"]) * (0.8 + 0.4 * depth))


def blur_for(depth, focus, aperture):
    """按离焦距离算模糊半径（像素）。

        blur = aperture * |depth - focus| * BLUR_GAIN

    depth 为 None（未设深度）时返回 0 —— 不参与聚焦，保持清晰。
    这正是"没配置就不改变"的兜底。
    """
    if depth is None:
        return 0.0
    try:
        f = float(focus)
        a = float(aperture)
    except (TypeError, ValueError):
        return 0.0
    if a <= 0.0:
        return 0.0
    return max(0.0, min(64.0, a * abs(float(depth) - f) * BLUR_GAIN))


def focus_targets(tracks, focus_depth, aperture, focus_track=None):
    """算每条轨该模糊多少 -> {track_id: blur_px}。

    参数：
        tracks       轨道列表
        focus_depth  焦点深度（0~1）
        aperture     光圈（0 = 全清晰）
        focus_track  指定"这条轨必须清晰"（给了就用它的 depth 当焦点）

    返回 (blurs, info)：
        blurs  {id(track): blur}   —— 用 id() 做键，轨道没有稳定 id
        info   {focus, aperture, focused:[names], blurred:{name: px}}

    ## focus_track 的语义

    "让爱音清晰"比"把焦点设到 0.83"自然得多。给了 focus_track 就用
    那条轨的 depth 覆盖 focus_depth —— 但那条轨没有 depth 时退回
    focus_depth。
    """
    tracks = [t for t in (tracks or []) if isinstance(t, dict)]
    f = max(0.0, min(1.0, float(focus_depth or 0.0)))
    a = max(0.0, float(aperture or 0.0))

    # 指定了目标轨道 -> 用它的 depth 当焦点
    if focus_track:
        for t in tracks:
            if str(t.get("name") or "") == str(focus_track) or \
                    str(t.get("id") or "") == str(focus_track):
                d = depth_of(t)
                if d is not None:
                    f = d
                break

    blurs = {}
    focused, blurred = [], {}
    for t in tracks:
        d = depth_of(t)
        b = blur_for(d, f, a)
        blurs[id(t)] = b
        nm = str(t.get("name") or "")
        if d is not None and abs(d - f) < 0.02:
            focused.append(nm)
        elif b > 0.05:
            blurred[nm] = round(b, 2)
    return blurs, {"focus": round(f, 4), "aperture": round(a, 3),
                   "focused": focused, "blurred": blurred}


def build_cmd(focus, aperture, duration=0, ease=None, target="stage"):
    """生成一条聚焦指令（写进 proj["effects"]，与运镜同一条通道）。

    格式沿用 `setTempAnimation` 的兄弟写法，但用独立指令名 `setFocus`
    避免和运镜解析混在一起：

        setFocus:{"focus":0.85,"aperture":0.8} -target=stage

    为什么单独一条指令而不是塞进运镜：运镜有 5 个通道（scale/position/
    rotation/alpha/blur），而 blur 在 `_camera_lift` 里明确不处理 ——
    混在一起会让"运镜的 blur 到底生效没有"永远说不清。
    """
    import json
    obj = {"focus": round(float(focus), 4),
           "aperture": round(float(aperture), 4)}
    if duration:
        obj["duration"] = int(duration)
    if ease:
        obj["ease"] = str(ease)
    return "setFocus:%s -target=%s" % (
        json.dumps(obj, separators=(",", ":"), ensure_ascii=False),
        target)


def parse_cmd(cmd):
    """解析 setFocus 指令 -> {"focus","aperture","duration","ease"} 或 None。"""
    import json
    s = str(cmd or "").strip()
    if not s.lower().startswith("setfocus"):
        return None
    i = s.find(":")
    if i < 0:
        return None
    j = s.find(" -target=", i)
    body = s[i + 1:j] if j > 0 else s[i + 1:]
    try:
        d = json.loads(body)
    except Exception:
        return None
    if not isinstance(d, dict):
        return None
    out = {}
    for k in ("focus", "aperture"):
        try:
            out[k] = float(d.get(k))
        except (TypeError, ValueError):
            return None
    out["duration"] = 0
    try:
        out["duration"] = int(d.get("duration") or 0)
    except (TypeError, ValueError):
        pass
    out["ease"] = str(d.get("ease") or "") or None
    return out


def sample_at(keys, ms):
    """在一串聚焦关键帧上采样（支持缓动）。

    keys 形如 [{"t":0,"focus":0.2,"aperture":0.8},
               {"t":1200,"focus":0.9,"aperture":0.8}]

    复用 `camera_path.sample_at` 的思路：段内线性 + ease 挂在起点帧。
    **不夹紧过冲**（与 layout / camera 的缓动同一个坑）。
    """
    ks = [k for k in (keys or []) if isinstance(k, dict)]
    if not ks:
        return None
    if len(ks) == 1:
        return {"focus": float(ks[0].get("focus") or 0.0),
                "aperture": float(ks[0].get("aperture") or 0.0)}
    ts = [float(k.get("t") or 0.0) for k in ks]
    total = ts[-1]
    m = max(0.0, min(float(ms), total)) if total > 0 else 0.0
    idx = 0
    for i in range(len(ts) - 1):
        if m >= ts[i] - 1e-6:
            idx = i
    t0, t1 = ts[idx], ts[idx + 1]
    span = t1 - t0
    p = 1.0 if span <= 1e-9 else max(0.0, min(1.0, (m - t0) / span))
    _pe = p
    _ease = ks[idx].get("ease")
    if _ease:
        try:
            import easing as _EZ
            _pe = _EZ.evaluate(_ease, p)
        except Exception:
            _pe = p
    a = ks[idx]
    b = ks[idx + 1]
    out = {}
    for k in ("focus", "aperture"):
        va = float(a.get(k) or 0.0)
        vb = float(b.get(k) or 0.0)
        out[k] = va * (1.0 - _pe) + vb * _pe
    return out
