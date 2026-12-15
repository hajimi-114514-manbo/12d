# -*- coding: utf-8 -*-
"""画幅预设（v3.11.11）。

## 为什么需要

参考视频是 **854x360（21:9 宽银幕）**，而 `project.new` 只能手动给
`width`/`height`。Agent 想「做个 21:9 的片子」得自己算像素 ——
还容易算错（21:9 在 1080 高时是 2520 宽，不是 2560）。

本模块把常见画幅集中成**名字**，同时给出：
  · 精确的整数宽高（宽必须是偶数，h264 要求）
  · 画幅比
  · 该比例的常见称呼

## 命名

用「比例」而不是「分辨率」当主键：`"21:9"`、`"16:9"`、`"4:3"`。
因为用户/Agent 想的是「我要宽银幕」，不是「我要 2560x1080」。

同时提供「比例 + 高度」的解析（`resolve("21:9", height=1080)`），
因为同一比例有多个常用分辨率（1080p / 4K）。

## 与导出档位的关系

这是**画布尺寸**（创作时的舞台比例），不是导出档位（720p/540p/480p）。
导出档位见 `batch_export._RES_TAGS`。两者独立：你可以用 21:9 画布
导出 720p（此时会缩放）。
"""

import math

# 名字 -> (宽, 高, 说明)
# 宽高都取「高度=1080 或 720 时」的常用值，且**宽高都是偶数**
PRESETS = {
    # ---- 常见广播/网络 ----
    "16:9":  (1920, 1080, "标准宽屏（B站/YouTube 默认）"),
    "9:16":  (1080, 1920, "竖屏（短视频/Reels）"),
    "4:3":   (1440, 1080, "传统电视"),
    "1:1":   (1080, 1080, "方形（社交平台）"),
    # ---- 电影画幅 ----
    "21:9":  (2520, 1080, "宽银幕（参考片用的这个比例）"),
    "2.39:1": (2520, 1054, "变形宽银幕（Anamorphic Scope）"),
    "2.35:1": (2520, 1072, "经典宽银幕"),
    "1.85:1": (1920, 1038, "北美院线常见（Flat）"),
    "2:1":   (2160, 1080, "Univisium（Netflix 部分原创）"),
    # ---- 参考片实测 ----
    "854:360": (854, 360, "参考片原始尺寸（21:9 的 360p 版）"),
}

# 别名 -> 主键
ALIASES = {
    "21x9": "21:9", "宽银幕": "21:9", "cinema": "21:9", "widescreen": "21:9",
    "16x9": "16:9", "宽屏": "16:9", "hd": "16:9", "1080p": "16:9",
    "9x16": "9:16", "竖屏": "9:16", "vertical": "9:16", "shorts": "9:16",
    "4x3": "4:3", "传统": "4:3",
    "1x1": "1:1", "方形": "1:1", "square": "1:1",
    "2.39x1": "2.39:1", "anamorphic": "2.39:1", "scope": "2.39:1",
    "2.35x1": "2.35:1",
    "1.85x1": "1.85:1", "flat": "1.85:1",
    "2x1": "2:1", "univisium": "2:1",
}


def _even(n):
    """取最近的偶数（h264 要求宽高为 2 的倍数）。"""
    n = int(round(float(n)))
    return n if n % 2 == 0 else n + 1


def names():
    """所有预设名（稳定顺序）。"""
    return list(PRESETS.keys())


def get(name):
    """按名字/别名取预设 -> (w, h, desc) 或 None。"""
    if not name:
        return None
    key = str(name).strip()
    key = ALIASES.get(key.lower(), ALIASES.get(key, key))
    v = PRESETS.get(key)
    if v is None:
        # 再试一次：把 "x" 当 ":"（21x9 -> 21:9）
        alt = key.replace("x", ":").replace("X", ":")
        v = PRESETS.get(alt)
    return v


def resolve(name=None, height=None, width=None):
    """解析出实际宽高 -> (w, h, desc) 或抛 ValueError。

    用法：
        resolve("21:9")                   -> (2520, 1080, ...)
        resolve("21:9", height=720)       -> (1680, 720, ...)
        resolve("16:9", width=1280)       -> (1280, 720, ...)
        直接给 width/height                -> (w, h, "")

    `name` 为空但有 width+height 时直接返回它们（不查预设）。
    """
    # 直接给宽高
    if (not name) and width and height:
        return _even(width), _even(height), "自定义"
    if not name:
        raise ValueError("没有指定画幅（name）也没有给 width+height")

    hit = get(name)
    if hit is None:
        raise ValueError("未知画幅 %r（可用: %s）"
                         % (name, ", ".join(names())))
    base_w, base_h, desc = hit
    ratio = base_w / float(base_h)

    if height:
        h = _even(height)
        w = _even(h * ratio)
        return w, h, desc
    if width:
        w = _even(width)
        h = _even(w / ratio)
        return w, h, desc
    return base_w, base_h, desc


def ratio_of(name):
    """画幅比（浮点）。未知返回 None。"""
    hit = get(name)
    if hit is None:
        return None
    return round(hit[0] / float(hit[1]), 4)


def describe_all():
    """给命令返回用的清单。"""
    out = []
    for k, (w, h, desc) in PRESETS.items():
        out.append({
            "name": k, "width": w, "height": h,
            "ratio": round(w / float(h), 4), "desc": desc,
        })
    return out


def closest(aspect, pmax=1.0):
    """给定宽高（或宽高比），找最接近的预设名。

    Agent 常见需求：「这个工程是 854x360，它是什么画幅？」
    """
    try:
        if isinstance(aspect, (tuple, list)) and len(aspect) >= 2:
            r = float(aspect[0]) / float(aspect[1])
        else:
            r = float(aspect)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if r <= 0:
        return None
    best, best_d = None, 1e9
    for k, (w, h, _d) in PRESETS.items():
        rr = w / float(h)
        d = abs(math.log(max(1e-6, rr) / max(1e-6, r)))
        if d < best_d:
            best, best_d = k, d
    # 差得太多（>8%）就不算匹配
    if best is not None:
        rr = PRESETS[best][0] / float(PRESETS[best][1])
        if abs(rr - r) / max(1e-6, r) > 0.08:
            return None
    return best
