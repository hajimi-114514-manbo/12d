# -*- coding: utf-8 -*-
"""缓动曲线（速度曲线）—— layout 关键帧的 ease 支持（v3.11.16）。

## 存在理由

现在布局关键帧是**纯线性插值**：

    out[ch] = a * (1.0 - p) + b * p

人物平移看起来是"匀速滑动"，机械、没有重量感。真实动画里几乎不用线性：
起步要加速、停之前要减速（ease in/out），或者带一点回弹（back）。

## 设计

**每帧一个 `ease` 字段**，描述"从这一帧到下一帧"用什么曲线：

    {"duration": 1000, "x": 0.3, "ease": "easeInOut"}     # 段用这个
    {"duration": 1000, "x": 0.3}                         # 缺省 = linear

为什么挂在**起点帧**而不是终点帧：直觉上「我这一段用 easeOut」指的是
从这一帧出发的那段，与 CSS `transition-timing-function` 挂在前一个状态的
思路一致；也更符合「我要人物缓入到这个位置」的说法。

## 向后兼容（硬要求）

`ease` 缺省 = `linear` = 现有行为**逐像素不变**。
老工程没有 `ease` 字段 -> 走线性 -> 与 v3.11.15 完全一致。

## 曲线集合

不用三次贝塞尔（那要解方程），用**闭式函数**，代价是分数次乘加：

    linear       p
    easeIn       p^2          慢起
    easeOut      1-(1-p)^2    慢停
    easeInOut    2p^2 (p<.5) / 1-2(1-p)^2 (p>=.5)
    easeInCubic  p^3
    easeOutCubic 1-(1-p)^3
    easeInOutCubic
    backOut      带一点过冲（停过头再回来）—— 表现"惯性"
    backIn       起步先退一点再冲
    backInOut
    bounceOut    落地弹跳
    elasticOut   弹性
    stepStart    直接跳到终值
    stepEnd      到段末才跳

过冲类（back/elastic/bounce）会返回值 **超出 [0,1]** 的 p ——
这是**故意的**（过冲就是超过目标再回来）。插值外层不能把 p 夹到 [0,1]，
否则过冲效应消失。这是最容易写错的一处。
"""

import math

# 名字 -> (中文名, 说明)
EASES = {
    "linear": ("线性", "匀速，无缓动（缺省行为）"),
    "easeIn": ("缓入", "慢起快收，适合「开始移动」"),
    "easeOut": ("缓出", "快起慢停，适合「到达位置」"),
    "easeInOut": ("缓入缓出", "两头慢中间快，最常用的平滑位移"),
    "easeInCubic": ("强缓入", "起步更慢"),
    "easeOutCubic": ("强缓出", "停下来更柔"),
    "easeInOutCubic": ("强缓入缓出", "很平滑，适合长距离移动"),
    "backOut": ("惯性过冲", "冲过目标一点再回来，有重量感"),
    "backIn": ("起势后退", "先往反方向退一点再冲"),
    "backInOut": ("双向过冲", "两头都有惯性"),
    "bounceOut": ("落地弹跳", "到位置后弹两下"),
    "elasticOut": ("弹性", "到位置后来回振荡（幅度会衰减）"),
    "stepStart": ("阶跃（起点跳）", "开局直接到终值"),
    "stepEnd": ("阶跃（终点跳）", "到段末才跳到终值"),
}

# 这些会返回超出 [0,1] 的值（过冲），插值时不能夹紧
OVERSHOOT = {"backOut", "backIn", "backInOut", "bounceOut", "elasticOut"}

# 别名
ALIASES = {
    "in": "easeIn", "out": "easeOut", "inout": "easeInOut",
    "ease": "easeInOut", "smooth": "easeInOut",
    "inoutcubic": "easeInOutCubic", "incubic": "easeInCubic",
    "outcubic": "easeOutCubic",
    "back": "backOut", "bounce": "bounceOut", "elastic": "elasticOut",
    "step": "stepEnd", "none": "linear", "": "linear",
}


def norm(name):
    """规范化缓动名 -> 合法名字（非法 -> "linear"）。"""
    if not name:
        return "linear"
    k = str(name).strip()
    if k in EASES:
        return k
    low = k.lower().replace("_", "").replace("-", "").replace(" ", "")
    for cand in EASES:
        if cand.lower() == low:
            return cand
    return ALIASES.get(low, "linear")


def is_valid(name):
    """是不是一个认识的名字（用于校验，区分"非法"和"linear"）。"""
    if not name:
        return True
    k = str(name).strip()
    if k in EASES:
        return True
    low = k.lower().replace("_", "").replace("-", "").replace(" ", "")
    return any(c.lower() == low for c in EASES) or low in ALIASES


def apply(name, p):
    """把线性进度 p(0~1) 映射成缓动后的进度。

    返回**可能超出 [0,1]**（过冲类）。调用方不要夹紧。
    """
    try:
        p = float(p)
    except (TypeError, ValueError):
        return 0.0
    if p <= 0.0:
        # 过冲类在 p=0 应该正好 0（backIn/backOut 的公式在 0 处就是 0）
        n = norm(name)
        if n == "bounceOut":
            return 0.0
        if n == "elasticOut":
            return 0.0
        return 0.0
    if p >= 1.0:
        return 1.0
    n = norm(name)

    if n == "linear":
        return p
    if n == "easeIn":
        return p * p
    if n == "easeOut":
        return 1.0 - (1.0 - p) * (1.0 - p)
    if n == "easeInOut":
        if p < 0.5:
            return 2.0 * p * p
        q = 1.0 - p
        return 1.0 - 2.0 * q * q
    if n == "easeInCubic":
        return p * p * p
    if n == "easeOutCubic":
        q = 1.0 - p
        return 1.0 - q * q * q
    if n == "easeInOutCubic":
        if p < 0.5:
            return 4.0 * p * p * p
        q = 1.0 - p
        return 1.0 - 4.0 * q * q * q
    if n == "backOut":
        # 标准 back：c1=1.70158 -> 约 10% 过冲
        c1 = 1.70158
        c3 = c1 + 1.0
        q = p - 1.0
        return 1.0 + c3 * q * q * q + c1 * q * q
    if n == "backIn":
        c1 = 1.70158
        c3 = c1 + 1.0
        return c3 * p * p * p - c1 * p * p
    if n == "backInOut":
        c1 = 1.70158
        c2 = c1 * 1.525
        if p < 0.5:
            q = 2.0 * p
            return 0.5 * (q * q * ((c2 + 1.0) * q - c2))
        q = 2.0 * p - 2.0
        return 0.5 * (q * q * ((c2 + 1.0) * q + c2) + 2.0)
    if n == "bounceOut":
        n1, d1 = 7.5625, 2.75
        x = p
        if x < 1.0 / d1:
            return n1 * x * x
        if x < 2.0 / d1:
            x -= 1.5 / d1
            return n1 * x * x + 0.75
        if x < 2.5 / d1:
            x -= 2.25 / d1
            return n1 * x * x + 0.9375
        x -= 2.625 / d1
        return n1 * x * x + 0.984375
    if n == "elasticOut":
        c4 = (2.0 * math.pi) / 3.0
        return math.pow(2.0, -10.0 * p) * math.sin((p * 10.0 - 0.75) * c4) + 1.0
    if n == "stepStart":
        return 1.0
    if n == "stepEnd":
        return 0.0
    return p


def lerp(a, b, p, ease=None):
    """按缓动在 a、b 之间插值。

    ⚠ **不要在这里夹紧 p** —— 过冲类故意超调（backOut 的峰值约 1.1），
    夹紧会让"惯性"消失。这是本模块最容易写错的一处。
    """
    pe = apply(ease, p)
    return a * (1.0 - pe) + b * pe


def describe_all():
    """给命令返回用的清单。"""
    out = []
    for k, (cn, desc) in EASES.items():
        out.append({"name": k, "cn": cn, "desc": desc,
                    "overshoot": k in OVERSHOOT})
    return out


def peak(name, samples=200):
    """采样出这条曲线的极值（用于验证过冲真的存在）。"""
    lo, hi = 1e9, -1e9
    for i in range(samples + 1):
        p = i / float(samples)
        v = apply(name, p)
        lo = min(lo, v)
        hi = max(hi, v)
    return round(lo, 4), round(hi, 4)
