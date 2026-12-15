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
    """规范化缓动名 -> 合法名字（非法 -> "linear"）。

    `bezier(x1,y1,x2,y2)` 会被规范化成**标准写法**（去掉多余的小数位、
    空格），让同一条曲线只有一种字符串表现 —— 否则
    `"bezier(0.4,0,0.2,1)"` 和 `"bezier(0.40, 0, .2, 1)"` 会被当成两条
    不同的曲线，UI 回填和缓存都会反复 miss。
    """
    if not name:
        return "linear"
    k = str(name).strip()
    # 自定义贝塞尔优先
    bez = parse_custom(k)
    if bez is not None:
        return custom(*bez)
    if k in EASES:
        return k
    low = k.lower().replace("_", "").replace("-", "").replace(" ", "")
    for cand in EASES:
        if cand.lower() == low:
            return cand
    return ALIASES.get(low, "linear")


def is_valid(name):
    """是不是一个认识的写法（用于校验，区分"非法"和"linear"）。

    `bezier(...)` 只要**四个数都能解析**就算合法（x 会被夹到 [0,1]，
    y 允许越界 —— 那是过冲）。
    """
    if not name:
        return True
    if parse_custom(name) is not None:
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
    pe = evaluate(ease, p)
    return a * (1.0 - pe) + b * pe


# ══════════════════════════════════════════════════════════════════
#  三次贝塞尔（v3.11.17）
# ══════════════════════════════════════════════════════════════════
#
# 14 条固定曲线不够用。真实剪辑常有「先快后慢但结尾不要完全停」这种
# 中间态 —— 那是**参数化**的曲线，不是离散枚举能覆盖的。
#
# CSS `cubic-bezier(x1, y1, x2, y2)` 就是标准答案：
#   控制点 P0=(0,0)、P1=(x1,y1)、P2=(x2,y2)、P3=(1,1)
#   曲线参数 t 在 [0,1]；x(t) 是时间、y(t) 是进度
#
# ## 关键难点：这是**反解**问题
#
# 给一个时间进度 p（= x），要得到 y。但参数方程是
#   x(t) = 3(1-t)^2 t x1 + 3(1-t) t^2 x2 + t^3
#   y(t) = 3(1-t)^2 t y1 + 3(1-t) t^2 y2 + t^3
# 只能**先由 x 反解 t，再算 y**。
#
# ## 解法：Newton-Raphson + 二分兜底
#
# Newton 快（3~4 次收敛）但在 x(t) 导数接近 0 时会震荡（比如
# cubic-bezier(0, 0, 1, 1) 这种极端曲线）。所以：
#   ① 先牛顿法迭代（最多 8 次）
#   ② 若 |误差| 还大，改用二分（区间必收敛）
#
# 为什么不用查表：查表要么精度不够（影响肉眼可辨的加速度），
# 要么占内存。这里只有在**真正用贝塞尔**时才走这条路径（固定曲线
# 仍走闭式函数，零额外开销）。

def _bezier_axis(t, a1, a2):
    """单轴三次贝塞尔（P0=0, P3=1）。

    B(t) = 3(1-t)^2 t a1 + 3(1-t) t^2 a2 + t^3
    展开成快速形式（Horner）：
        = ((1 + 3a1 - 3a2) t + (3a2 - 6a1)) t + 3a1) t
    """
    c = 1.0 + 3.0 * a1 - 3.0 * a2
    b = 3.0 * a2 - 6.0 * a1
    a = 3.0 * a1
    return ((c * t + b) * t + a) * t


def _bezier_axis_d(t, a1, a2):
    """单轴导数 d B/dt。

    B'(t) = 3(1-t)^2 a1 + 6(1-t)t(a2-a1) + 3t^2(1-a2)
          = 3c t^2 + 2b t + a    （对 Horner 形式求导）
    """
    c = 1.0 + 3.0 * a1 - 3.0 * a2
    b = 3.0 * a2 - 6.0 * a1
    a = 3.0 * a1
    return (3.0 * c * t + 2.0 * b) * t + a


def _solve_t_for_x(x, x1, x2, eps=1e-7):
    """由时间进度 x 反解参数 t。

    Newton-Raphson 起步，失败则二分兜底。
    返回 [0,1] 内的 t。
    """
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    # ---- Newton ----
    t = x          # 初值取 x（对常见曲线足够近）
    for _i in range(8):
        err = _bezier_axis(t, x1, x2) - x
        if abs(err) < eps:
            return t
        d = _bezier_axis_d(t, x1, x2)
        if abs(d) < 1e-9:
            break          # 导数太小 -> Newton 会飞，转二分
        t2 = t - err / d
        # 越界就退到中点（避免飞出 [0,1]）
        if not (0.0 <= t2 <= 1.0):
            break
        t = t2
    # ---- 二分兜底（区间必收敛，最多 32 次够 1e-7）----
    lo, hi = 0.0, 1.0
    t = x
    for _i in range(40):
        v = _bezier_axis(t, x1, x2)
        if abs(v - x) < eps:
            return t
        if v < x:
            lo = t
        else:
            hi = t
        t = (lo + hi) * 0.5
    return t


def bezier(x1, y1, x2, y2, p):
    """CSS 风格的 cubic-bezier 求值。

    参数顺序与 CSS 一致：`cubic-bezier(x1, y1, x2, y2)`。
    x1/x2 会被夹到 [0,1]（CSS 强制要求，否则曲线不是单调函数、无法反解）；
    y1/y2 **不夹** —— 过冲正是靠它们超出 [0,1] 实现的。
    """
    try:
        x1 = float(x1); y1 = float(y1)
        x2 = float(x2); y2 = float(y2)
        p = float(p)
    except (TypeError, ValueError):
        return p
    # x 必须单调 -> 夹到 [0,1]（这是 CSS 的规则，不是我们的保守）
    x1 = 0.0 if x1 < 0 else (1.0 if x1 > 1 else x1)
    x2 = 0.0 if x2 < 0 else (1.0 if x2 > 1 else x2)
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    t = _solve_t_for_x(p, x1, x2)
    return _bezier_axis(t, y1, y2)


_CUSTOM_PREFIX = "bezier"


def custom(x1, y1, x2, y2):
    """构造一条自定义曲线的名字 -> "bezier(x1,y1,x2,y2)"。

    存进 `keyframes[i]["ease"]` 的就是这个字符串。
    为什么用字符串而不是对象：`ease` 已经是一串字符，保持同类型最简单；
    且 JSON 里可读（`"ease": "bezier(0.4,0,0.2,1)"` 一眼知道是什么）。
    """
    def _f(v):
        v = float(v)
        # 去掉多余的 .0（让字符串干净、且同一条曲线只有一种写法）
        return ("%g" % v)
    return "%s(%s,%s,%s,%s)" % (_CUSTOM_PREFIX, _f(x1), _f(y1),
                                _f(x2), _f(y2))


_BEZ_RE = None


def parse_custom(name):
    """解析 "bezier(x1,y1,x2,y2)" -> (x1,y1,x2,y2) 或 None。"""
    global _BEZ_RE
    if not name:
        return None
    s = str(name).strip()
    if not s.lower().startswith(_CUSTOM_PREFIX):
        return None
    if _BEZ_RE is None:
        import re as _re
        _BEZ_RE = _re.compile(
            r"^bezier\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,"
            r"\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\)$", _re.I)
    m = _BEZ_RE.match(s)
    if not m:
        return None
    try:
        return tuple(float(m.group(i)) for i in (1, 2, 3, 4))
    except (TypeError, ValueError):
        return None


def evaluate(name, p):
    """统一入口：按名字求值（支持固定曲线与 bezier(...)）。"""
    hit = parse_custom(name)
    if hit is not None:
        return bezier(hit[0], hit[1], hit[2], hit[3], p)
    return apply(name, p)


def is_custom(name):
    return parse_custom(name) is not None


def describe_custom_presets():
    """常用贝塞尔预设（方便 UI 一键选，也便于文档举例）。"""
    return [
        {"name": custom(0.25, 0.1, 0.25, 1.0), "cn": "标准缓动 ease",
         "desc": "CSS 默认，通用"},
        {"name": custom(0.42, 0.0, 1.0, 1.0), "cn": "加速 ease-in",
         "desc": "慢起，适合离场"},
        {"name": custom(0.0, 0.0, 0.58, 1.0), "cn": "减速 ease-out",
         "desc": "慢停，适合入场"},
        {"name": custom(0.42, 0.0, 0.58, 1.0), "cn": "缓入缓出 ease-in-out",
         "desc": "两头慢"},
        {"name": custom(0.34, 1.56, 0.64, 1.0), "cn": "回弹 back-out",
         "desc": "过冲约 15%（y2>1）"},
        {"name": custom(0.68, -0.55, 0.27, 1.55), "cn": "强回弹",
         "desc": "两头都过冲"},
        {"name": custom(0.16, 1.0, 0.3, 1.0), "cn": "急停（结尾几乎不动）",
         "desc": "y1 很高 -> 起步极快，末尾漫长"},
        {"name": custom(0.87, 0.0, 0.13, 1.0), "cn": "强缓入缓出",
         "desc": "中段极快"},
    ]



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
