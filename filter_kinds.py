# -*- coding: utf-8 -*-
"""三类滤镜 + 高斯模糊预设（v3.11.21）。

## 背景

原来只有两类（场景 13 / 角色 19），参数同源、只是按层拆开。用户要求
改成三类：**人物滤镜 / 场景滤镜 / 通用滤镜**。

「通用」这一类不是凑数 —— 它装的是**与作用层无关**的效果：

    · 高斯模糊（全画面虚化，做「失焦/回忆/闪回」）
    · 暗角 / 胶片颗粒 / 黑白 / 棕褐
    · 色差 / 故障 / 老电影

这些效果放在哪个层都能用，强行归到「场景」或「角色」反而误导
（用户会以为「模糊只能给背景用」）。

## 与既有两类的关系

    人物滤镜  = 原 ROLE_FILTERS（19 条，从成套预设的 fig 层抽出）
    场景滤镜  = 原 SCENE_FILTERS（13 条，从 bg 层抽出）
    通用滤镜  = **新增**（本模块定义，不依赖 docx）

三类**互不重叠**：同一个名字不会同时出现在两类里（除了「通用」里
那些本来就无处不在的）。这一点由测试保证。

## 高斯模糊为什么要做成预设

`blur` 参数在导出链里早就实现了（`cv2.GaussianBlur`，大核自动降分辨率
加速）。但用户不知道「blur=8 是什么样」，也不知道该填多少。

所以给一组**按观感命名**的预设：

    轻微虚化(2) / 轻度虚化(4) / 中度虚化(8) / 重度虚化(16) / 极致虚化(32)

数字 = 高斯核半径（像素）。同时支持通过 `filter.set {"blur": N}` 自由调。

> 为什么半径用「像素」而不是「相对画布百分比」：`blur` 在导出链里
> 就是像素半径，改成相对值会与既有工程/预览不一致。1080p 下
> blur=8 约等于「看不清脸但仍能辨认人」，这是最常用的档。
"""

# ══════════════════════════════════════════════════════════════════
#  三类定义
# ══════════════════════════════════════════════════════════════════

KIND_ROLE = "role"       # 人物滤镜
KIND_SCENE = "scene"     # 场景滤镜
KIND_COMMON = "common"   # 通用滤镜

KINDS = (KIND_ROLE, KIND_SCENE, KIND_COMMON)

KIND_LABELS = {
    KIND_ROLE: "人物滤镜",
    KIND_SCENE: "场景滤镜",
    KIND_COMMON: "通用滤镜",
}

KIND_DESC = {
    KIND_ROLE: "只应用于立绘/人物层（边缘光、人物调色）",
    KIND_SCENE: "只应用于背景层（背景压暗、环境色调）",
    KIND_COMMON: "与作用层无关，任何片段都能用（模糊、暗角、胶片感）",
}


# ══════════════════════════════════════════════════════════════════
#  通用滤镜（新增）
# ══════════════════════════════════════════════════════════════════
#
# 每条都是纯参数 dict，与 film_filters 的既有条目同构（可直接喂给
# `filter.set` / `apply_to_clip`）。

COMMON_FILTERS = [
    # ---------------- 高斯模糊（用户明确要求：程度可调） ----------------
    {
        "name": "轻微虚化",
        "desc": "高斯模糊 2px。几乎看不出，只是柔化边缘",
        "params": {"blur": 2},
        "note": "适合做「镜头不太锐」的轻微柔焦",
        "group": "模糊",
    },
    {
        "name": "轻度虚化",
        "desc": "高斯模糊 4px。柔焦，能看清表情",
        "params": {"blur": 4},
        "note": "人物立绘常用这个档，柔但不糊",
        "group": "模糊",
    },
    {
        "name": "中度虚化",
        "desc": "高斯模糊 8px。看不清细节，能辨认人形",
        "params": {"blur": 8},
        "note": "做景深/失焦背景最常用",
        "group": "模糊",
    },
    {
        "name": "重度虚化",
        "desc": "高斯模糊 16px。只剩色块轮廓",
        "params": {"blur": 16},
        "note": "闪回、回忆、时间跳跃",
        "group": "模糊",
    },
    {
        "name": "极致虚化",
        "desc": "高斯模糊 32px。几乎纯色",
        "params": {"blur": 32},
        "note": "转场过渡、梦幻感",
        "group": "模糊",
    },
    {
        "name": "失焦（虚化+压暗）",
        "desc": "高斯模糊 20px + 压暗 0.75，像镜头没对上焦",
        "params": {"blur": 20, "brightness": 0.75},
        "note": "配合「急剧对焦」使用能做出对焦变化",
        "group": "模糊",
    },

    # ---------------- 暗角 ----------------
    {
        "name": "轻暗角",
        "desc": "四角轻微压暗，视线收拢",
        "params": {"vignetting": True, "vignettingAlpha": 0.25},
        "group": "暗角",
    },
    {
        "name": "重暗角",
        "desc": "四角明显压暗，像老镜头",
        "params": {"vignetting": True, "vignettingAlpha": 0.6},
        "group": "暗角",
    },
    {
        "name": "聚光（强暗角）",
        "desc": "只留中心亮，四周很暗",
        "params": {"vignetting": True, "vignettingAlpha": 0.85,
                   "brightness": 0.95},
        "group": "暗角",
    },

    # ---------------- 胶片 / 复古 ----------------
    {
        "name": "黑白",
        "desc": "完全去色",
        "params": {"saturation": 0.0, "contrast": 1.05},
        "group": "胶片",
    },
    {
        "name": "棕褐（老照片）",
        "desc": "sepia 棕褐色调",
        "params": {"sepia": 0.85, "contrast": 1.05,
                   "brightness": 0.98},
        "group": "胶片",
    },
    {
        "name": "老电影",
        "desc": "棕褐 + 颗粒 + 闪烁 + 暗角",
        "params": {"oldFilm": True, "sepia": 0.4,
                   "vignetting": True, "vignettingAlpha": 0.5,
                   "noise": 0.08},
        "group": "胶片",
    },
    {
        "name": "颗粒感",
        "desc": "只加胶片颗粒，不改色调",
        "params": {"noise": 0.12},
        "group": "胶片",
    },

    # ---------------- 故障 / 电子 ----------------
    {
        "name": "故障（RGB 错位）",
        "desc": "红绿蓝通道错位，电子故障感",
        "params": {"rgbFilm": True},
        "group": "电子",
    },
    {
        "name": "故障（强）",
        "desc": "错位 + 抖动 + 扫描线",
        "params": {"rgbFilm": True, "glitchFilm": True,
                   "noise": 0.05},
        "group": "电子",
    },
    {
        "name": "网点（漫画感）",
        "desc": "半调网点，像印刷/漫画",
        "params": {"dotFilm": True, "pixelSize": 4},
        "group": "电子",
    },
    {
        "name": "像素化",
        "desc": "马赛克，像低分辨率画面",
        "params": {"pixelSize": 8},
        "group": "电子",
    },

    # ---------------- 柔光 / 发光 ----------------
    {
        "name": "柔光",
        "desc": "bloom 泛光，画面发光",
        "params": {"bloom": 0.5, "bloomBlur": 20,
                   "bloomBrightness": 1.0, "bloomThreshold": 0.6},
        "group": "柔光",
    },
    {
        "name": "强泛光（梦幻）",
        "desc": "强 bloom，梦幻/回忆感",
        "params": {"bloom": 0.85, "bloomBlur": 32,
                   "bloomBrightness": 1.15, "bloomThreshold": 0.45},
        "group": "柔光",
    },
]


def common_by_name(name):
    """按名字查通用滤镜 -> dict 或 None。"""
    for f in COMMON_FILTERS:
        if f.get("name") == name:
            return f
    return None


def common_by_group():
    """通用滤镜按 group 分组（给 UI 用）。"""
    out = {}
    for f in COMMON_FILTERS:
        out.setdefault(f.get("group") or "其他", []).append(f)
    # 稳定的组序：模糊 / 暗角 / 胶片 / 电子 / 柔光
    order = ["模糊", "暗角", "胶片", "电子", "柔光", "其他"]
    return [(g, out[g]) for g in order if g in out]


# ══════════════════════════════════════════════════════════════════
#  模糊助手
# ══════════════════════════════════════════════════════════════════

BLUR_MIN = 0
BLUR_MAX = 64

# 常见的「模糊档位」——AI/UI 想按名字给值时用
BLUR_STEPS = [
    (0, "无模糊"),
    (2, "轻微"),
    (4, "轻度"),
    (8, "中度"),
    (16, "重度"),
    (32, "极致"),
]


def blur_label(radius):
    """把像素半径翻译成人话（最近的档位）。"""
    try:
        r = float(radius)
    except (TypeError, ValueError):
        return ""
    best = min(BLUR_STEPS, key=lambda x: abs(x[0] - r))
    if abs(best[0] - r) < 0.5:
        return best[1]
    return "自定义 %.0fpx" % r


def clamp_blur(radius):
    """把模糊半径夹到合法区间并取整。"""
    try:
        r = float(radius)
    except (TypeError, ValueError):
        return 0
    return int(max(BLUR_MIN, min(BLUR_MAX, round(r))))
