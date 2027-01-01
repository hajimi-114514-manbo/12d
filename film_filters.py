# -*- coding: utf-8 -*-
"""电影感滤镜预设库（纯数据，无 Qt / 无 IO 副作用）。

来源：《webgal电影感滤镜1.21（新增多种低模糊滤镜）.docx》
（B站北风的猫 5306 教学整合版 3.1.1 附带，原作者另有其人与 KanameVZ /
草莓大福no 等友情提供，见每个条目的 credit）。

每个滤镜是**一对** setTransform 参数：
    bg   —— 背景层（-target=bg-main）
    fig  —— 立绘层（-target=fig-<槽位>）
这样「背景压暗 + 人物提亮」这类电影感光效才成立（只调一层会脱节）。

用法：
    from film_filters import FILM_FILTERS, by_name
    for f in FILM_FILTERS:      # f["name"] / f["desc"] / f["bg"] / f["fig"]
        ...
    p = by_name("火光/爆炸↑")
"""
# 来源标注（UI 说明里带上，尊重原作者）
CREDIT_MAIN = "北风的猫5306"
CREDIT_KANAME = "KanameVZ"
CREDIT_STRAWBERRY = "草莓大福no"

# 每个条目：
#   name  显示名（去掉 docx 里的分号/箭头等噪声）
#   desc  一句话说明（用于卡片副标题）
#   bg    背景层参数（None = 该滤镜只调人物）
#   fig   人物层参数（None = 该滤镜只调背景）
#   credit 作者
#   note  额外操作提示（如「特写用高斯模糊20」）
FILM_FILTERS = [
    {
        "name": "火光/爆炸",
        "desc": "暖橙强光，背景压暗突出人物轮廓光",
        "credit": CREDIT_MAIN,
        "bg": {"brightness": 0.9, "contrast": 0.8, "saturation": 0.5,
               "gamma": 0.6, "colorRed": 255, "colorGreen": 218,
               "colorBlue": 184, "bloom": 1, "bloomBrightness": 0.8,
               "bloomBlur": 8, "bevelRed": 255, "bevelGreen": 194,
               "bevelBlue": 125},
        "fig": {"brightness": 0.75, "contrast": 1.1, "saturation": 0.8,
                "gamma": 1, "colorRed": 255, "colorGreen": 234,
                "colorBlue": 217, "bloom": 0.6, "bloomBrightness": 0.7,
                "bloomBlur": 4, "bevel": 2, "bevelThickness": 20,
                "bevelRotation": 80, "bevelRed": 255, "bevelGreen": 201,
                "bevelBlue": 125},
    },
    {
        "name": "黑暗（有灯光）",
        "desc": "夜戏有光源，人物保留细节",
        "credit": CREDIT_MAIN,
        "bg": {"brightness": 0.7, "contrast": 0.8, "saturation": 0.7,
               "gamma": 0.5, "colorRed": 255, "colorGreen": 255,
               "colorBlue": 255, "bloom": 1, "bloomBrightness": 0.7,
               "bloomBlur": 10},
        "fig": {"brightness": 0.6, "contrast": 1.1, "saturation": 0.9,
                "gamma": 0.9, "colorRed": 255, "colorGreen": 255,
                "colorBlue": 255, "bloom": 0.2, "bloomBrightness": 0.9,
                "bloomBlur": 10, "bevel": 1, "bevelThickness": 18,
                "bevelRotation": 30, "bevelRed": 204, "bevelGreen": 204,
                "bevelBlue": 204},
    },
    {
        "name": "清晨/黄昏（轻）",
        "desc": "淡暖色日光，日常对话首选",
        "credit": CREDIT_MAIN,
        "bg": {"brightness": 0.7, "contrast": 0.8, "saturation": 0.7,
               "gamma": 0.5, "colorRed": 255, "colorGreen": 234,
               "colorBlue": 214, "bloom": 1, "bloomBrightness": 0.7,
               "bloomBlur": 10},
        "fig": {"brightness": 0.6, "contrast": 1.1, "saturation": 0.9,
                "gamma": 0.9, "colorRed": 255, "colorGreen": 234,
                "colorBlue": 217, "bloom": 0.4, "bloomBrightness": 0.9,
                "bloomBlur": 10, "bevel": 1, "bevelThickness": 10,
                "bevelRotation": 30, "bevelRed": 255, "bevelGreen": 238,
                "bevelBlue": 224},
    },
    {
        "name": "黑暗（无灯光）",
        "desc": "纯暗场，人物只剩轮廓",
        "credit": CREDIT_MAIN,
        "bg": {"brightness": 0.7, "contrast": 0.8, "saturation": 0.7,
               "gamma": 0.5, "colorRed": 222, "colorGreen": 222,
               "colorBlue": 222, "bloom": 1, "bloomBrightness": 0.7,
               "bloomBlur": 10},
        "fig": {"brightness": 0.4, "contrast": 1.1, "saturation": 0.9,
                "gamma": 0.7, "colorRed": 255, "colorGreen": 255,
                "colorBlue": 255, "bloom": 0.2, "bloomBrightness": 0.9,
                "bloomBlur": 10, "bevel": 0.2, "bevelThickness": 18,
                "bevelRotation": 130, "bevelRed": 161, "bevelGreen": 161,
                "bevelBlue": 161},
    },
    {
        "name": "白天",
        "desc": "标准日景，亮度适中不发灰",
        "credit": CREDIT_MAIN,
        "bg": {"brightness": 0.7, "contrast": 1.1, "saturation": 0.8,
               "gamma": 0.5, "colorRed": 255, "colorGreen": 255,
               "colorBlue": 255, "bloom": 0.5, "bloomBrightness": 0.8,
               "bloomBlur": 10},
        "fig": {"brightness": 0.6, "contrast": 1.1, "saturation": 0.8,
                "gamma": 0.6, "colorRed": 255, "colorGreen": 255,
                "colorBlue": 255, "bloom": 0.7, "bloomBrightness": 0.6,
                "bloomBlur": 10, "bevel": 1, "bevelThickness": 18,
                "bevelRotation": 30, "bevelRed": 255, "bevelGreen": 255,
                "bevelBlue": 255},
    },
    {
        "name": "黄昏（重）·室外",
        "desc": "强烈夕照，暖橙压全场",
        "credit": CREDIT_MAIN,
        "bg": {"brightness": 0.9, "contrast": 0.8, "saturation": 0.7,
               "gamma": 0.5, "colorRed": 255, "colorGreen": 205,
               "colorBlue": 171, "bloom": 0.7, "bloomBrightness": 0.8,
               "bloomBlur": 10},
        "fig": {"brightness": 0.4, "contrast": 1.2, "saturation": 0.7,
                "gamma": 0.8, "colorRed": 255, "colorGreen": 213,
                "colorBlue": 176, "bloom": 0.5, "bloomBlur": 10,
                "bevel": 1, "bevelThickness": 18, "bevelRotation": 30,
                "bevelRed": 255, "bevelGreen": 204, "bevelBlue": 148},
    },
    {
        "name": "黄昏（重）·室内",
        "desc": "室内夕照，比室外版略亮",
        "credit": CREDIT_MAIN,
        "bg": {"brightness": 0.9, "contrast": 0.8, "saturation": 0.7,
               "gamma": 0.5, "colorRed": 255, "colorGreen": 203,
               "colorBlue": 171, "bloom": 0.7, "bloomBrightness": 0.9,
               "bloomBlur": 10},
        "fig": {"brightness": 0.5, "contrast": 1.2, "saturation": 0.7,
                "gamma": 0.8, "colorRed": 255, "colorGreen": 208,
                "colorBlue": 176, "bloom": 0.5, "bloomBlur": 10,
                "bevel": 1, "bevelThickness": 18, "bevelRotation": 30,
                "bevelRed": 255, "bevelGreen": 184, "bevelBlue": 148},
    },
    {
        "name": "面光·黄昏",
        "desc": "暖光打脸，面部更立体",
        "credit": CREDIT_MAIN,
        "bg": {"brightness": 0.7, "contrast": 0.8, "saturation": 0.7,
               "gamma": 0.5, "colorRed": 255, "colorGreen": 203,
               "colorBlue": 171, "bloom": 0.6, "bloomBrightness": 0.8,
               "bloomBlur": 10},
        "fig": {"brightness": 0.5, "contrast": 1, "saturation": 0.7,
                "gamma": 1, "colorRed": 255, "colorGreen": 208,
                "colorBlue": 176, "bloom": 0.4, "bloomBrightness": 1.8,
                "bloomBlur": 10, "bevel": 0.3, "bevelThickness": 18,
                "bevelRotation": 30, "bevelRed": 255, "bevelGreen": 184,
                "bevelBlue": 148},
    },
    {
        "name": "面光·白天",
        "desc": "冷白面光，清爽纪实感",
        "credit": CREDIT_MAIN,
        "bg": {"brightness": 0.8, "contrast": 0.8, "saturation": 0.7,
               "gamma": 0.5, "colorRed": 227, "colorGreen": 227,
               "colorBlue": 227, "bloom": 0.7, "bloomBrightness": 0.8,
               "bloomBlur": 10},
        "fig": {"brightness": 0.75, "contrast": 1, "saturation": 0.8,
                "gamma": 0.7, "colorRed": 255, "colorGreen": 255,
                "colorBlue": 255, "bloom": 0.5, "bloomBrightness": 1,
                "bloomBlur": 10, "bevel": 0.5, "bevelThickness": 18,
                "bevelRotation": 30, "bevelRed": 196, "bevelGreen": 185,
                "bevelBlue": 185},
    },
    {
        "name": "面光·清晨黄昏",
        "desc": "柔暖面光，清晨/黄昏通用",
        "credit": CREDIT_MAIN,
        "bg": {"brightness": 0.7, "contrast": 0.8, "saturation": 0.7,
               "gamma": 0.5, "colorRed": 255, "colorGreen": 234,
               "colorBlue": 214, "bloom": 1, "bloomBrightness": 0.7,
               "bloomBlur": 10},
        "fig": {"brightness": 0.8, "contrast": 1.1, "saturation": 0.9,
                "gamma": 0.8, "colorRed": 242, "colorGreen": 216,
                "colorBlue": 194, "bloom": 0.5, "bloomBrightness": 0.8,
                "bloomBlur": 10, "bevel": 1, "bevelThickness": 15,
                "bevelRotation": 30, "bevelRed": 255, "bevelGreen": 212,
                "bevelBlue": 176},
    },
    {
        "name": "淡色黄昏",
        "desc": "高饱和暖黄，KanameVZ 提供",
        "credit": CREDIT_KANAME,
        "bg": None,
        "fig": {"brightness": 1, "contrast": 1, "saturation": 1.5,
                "colorRed": 255, "colorGreen": 251, "colorBlue": 217,
                "bloomThreshold": 10, "bevel": 1, "bevelThickness": 15,
                "bevelSoftness": 1, "bevelRed": 253, "bevelGreen": 255,
                "bevelBlue": 181},
        "note": "背景按景别另加高斯模糊：特写 blur=20，大场景 blur=5",
    },
    {
        "name": "黑夜微光",
        "desc": "极暗环境留一点光，KanameVZ 提供",
        "credit": CREDIT_KANAME,
        "bg": None,
        "fig": {"colorRed": 209, "colorGreen": 224, "colorBlue": 255,
                "bevel": 1, "bevelThickness": 10, "bevelRotation": 30,
                "bevelSoftness": 0, "bevelRed": 119, "bevelGreen": 168,
                "bevelBlue": 252},
    },
    {
        "name": "室内暖光",
        "desc": "室内暖黄灯，适合日常/居家戏",
        "credit": CREDIT_STRAWBERRY,
        "bg": {"brightness": 0.9, "contrast": 0.8, "saturation": 0.5,
               "gamma": 0.6, "colorRed": 255, "colorGreen": 218,
               "colorBlue": 184, "bloom": 1, "bloomBrightness": 0.8,
               "bloomBlur": 2, "bevelRed": 255, "bevelGreen": 194,
               "bevelBlue": 125},
        "fig": {"brightness": 0.75, "contrast": 1.1, "saturation": 0.8,
                "gamma": 1, "colorRed": 255, "colorGreen": 234,
                "colorBlue": 217, "bloom": 0.6, "bloomBrightness": 0.7,
                "bloomBlur": 1, "bevel": 2, "bevelThickness": 5,
                "bevelRotation": 80, "bevelRed": 255, "bevelGreen": 201,
                "bevelBlue": 125},
    },
    {
        "name": "清爽室内白天",
        "desc": "通透室内，虚影不参与调色",
        "credit": CREDIT_STRAWBERRY,
        "bg": {"brightness": 0.7, "contrast": 1.1, "saturation": 0.8,
               "gamma": 0.5, "colorRed": 255, "colorGreen": 255,
               "colorBlue": 255, "bloom": 0.5, "bloomBrightness": 1,
               "bloomBlur": 10},
        "fig": {"brightness": 0.6, "contrast": 1.1, "saturation": 0.9,
                "gamma": 0.9, "colorRed": 255, "colorGreen": 234,
                "colorBlue": 217, "bloom": 0.7, "bloomBrightness": 1,
                "bloomBlur": 2, "bevel": 1, "bevelThickness": 4,
                "bevelRotation": 30, "bevelRed": 255, "bevelGreen": 238,
                "bevelBlue": 224},
    },
    {
        "name": "夜晚室内白光",
        "desc": "夜戏室内白炽灯，冷白偏青",
        "credit": CREDIT_STRAWBERRY,
        "bg": {"brightness": 0.7, "contrast": 0.8, "saturation": 0.7,
               "gamma": 0.5, "colorRed": 255, "colorGreen": 255,
               "colorBlue": 255, "bloom": 1, "bloomBrightness": 1,
               "bloomBlur": 2},
        "fig": {"brightness": 0.6, "contrast": 1.1, "saturation": 0.9,
                "gamma": 0.9, "colorRed": 255, "colorGreen": 255,
                "colorBlue": 255, "bloom": 0.5, "bloomBrightness": 1,
                "bloomBlur": 2, "bevel": 1, "bevelThickness": 8,
                "bevelRotation": 30, "bevelRed": 204, "bevelGreen": 204,
                "bevelBlue": 204},
    },
    {
        "name": "白天室外晴天",
        "desc": "晴朗户外，高亮高饱和",
        "credit": CREDIT_STRAWBERRY,
        "bg": {"brightness": 0.8, "contrast": 0.8, "saturation": 0.7,
               "gamma": 0.5, "colorRed": 227, "colorGreen": 227,
               "colorBlue": 227, "bloom": 0.7, "bloomBrightness": 1,
               "bloomBlur": 10},
        "fig": {"brightness": 0.75, "contrast": 1, "saturation": 0.8,
                "gamma": 0.7, "colorRed": 255, "colorGreen": 255,
                "colorBlue": 255, "bloom": 0.5, "bloomBrightness": 0.85,
                "bloomBlur": 4, "bevel": 0.5, "bevelThickness": 8,
                "bevelRotation": 30, "bevelRed": 196, "bevelGreen": 185,
                "bevelBlue": 185},
    },
    {
        "name": "黄昏重·室外",
        "desc": "浓重黄昏（户外），橙红压暗",
        "credit": CREDIT_MAIN,
        "bg": {
            "brightness": 0.9, "contrast": 0.8, "saturation": 0.7,
            "gamma": 0.5, "colorRed": 255, "colorGreen": 205,
            "colorBlue": 171, "bloom": 0.7, "bloomBrightness": 0.8,
            "bloomBlur": 10
        },
        "fig": {
            "brightness": 0.4, "contrast": 1.2, "saturation": 0.7,
            "gamma": 0.8, "colorRed": 255, "colorGreen": 213,
            "colorBlue": 176, "bloom": 0.5, "bloomBlur": 10,
            "bevel": 1, "bevelThickness": 18, "bevelRotation": 30,
            "bevelRed": 255, "bevelGreen": 204, "bevelBlue": 148
        },
    },
    {
        "name": "黄昏重·室内",
        "desc": "浓重黄昏（室内），人物压得更暗",
        "credit": CREDIT_MAIN,
        "bg": {
            "brightness": 0.9, "contrast": 0.8, "saturation": 0.7,
            "gamma": 0.5, "colorRed": 255, "colorGreen": 203,
            "colorBlue": 171, "bloom": 0.7, "bloomBrightness": 0.9,
            "bloomBlur": 10
        },
        "fig": {
            "brightness": 0.5, "contrast": 1.2, "saturation": 0.7,
            "gamma": 0.8, "colorRed": 255, "colorGreen": 208,
            "colorBlue": 176, "bloom": 0.5, "bloomBlur": 10,
            "bevel": 1, "bevelThickness": 18, "bevelRotation": 30,
            "bevelRed": 255, "bevelGreen": 184, "bevelBlue": 148
        },
    },
    {
        "name": "淡色黄昏变体",
        "desc": "淡色黄昏的近亲，多了 blur 1 与 gamma 1.1",
        "credit": CREDIT_KANAME,
        "bg": None,
        "fig": {
            "blur": 1, "brightness": 1, "contrast": 1,
            "saturation": 1.1, "gamma": 1.1, "colorRed": 255,
            "colorGreen": 251, "colorBlue": 217, "bloomThreshold": 10,
            "bevel": 1, "bevelThickness": 15, "bevelSoftness": 1,
            "bevelRed": 253, "bevelGreen": 255, "bevelBlue": 181
        },
    },
    # ★ 2026-12-26：用户要求加的**人物滤镜「背影」**。
    #   只作用于立绘层（bg=None），brightness=0 把人物 RGB 全置 0，
    #   alpha 通道不动 -> 保留人物轮廓的纯黑剪影，背景完全不受影响。
    #   走 _fx_chain_rgba（clip["filter"] / setTransform fig-* 均支持），
    #   导出 / 普通预览 / preview.frame 同一条合成语义。
    {
        "name": "背影",
        "desc": "人物立绘变为全黑剪影（保留轮廓，背景不变）",
        "credit": "",
        "bg": None,
        "fig": {"brightness": 0.0},
    },
]


def by_name(name):
    """按显示名查预设；找不到返回 None。"""
    for f in FILM_FILTERS:
        if f["name"] == name: return f
    return None


# ══════════════════════════════════════════════════════════════════
#  按作用层拆分：场景滤镜 / 角色滤镜（v3.11.1）
# ══════════════════════════════════════════════════════════════════
#
# ## 为什么要拆
#
# `FILM_FILTERS` 是「成套」的：每条同时含 bg + fig 两套参数，应用时必须
# 同时作用于背景轨和立绘轨。整场统一观感时这是对的，但用户常见的需求
# 是**只调一层**：
#
#     · 只给背景加暗角/压暗，人物保持原色
#     · 只给某个角色加边缘光，背景不动
#     · 一场戏两个角色，只给其中一个调色
#
# 所以额外提供两个**独立目录**，参数完全同源（从同一份 docx 抽取），
# 只是按层拆开，便于 UI 分两组展示并支持拖到单个 clip。
#
# ## 去重规则（**踩过坑，别改**）
#
# 只按**参数签名**去重，**不看名字**。
#
# 第一版按「归一化名字」去重，把 `黑暗（有灯光）` 和 `黑暗（无灯光）`
# 当成重复删掉了一条 —— 它们是**两条不同的滤镜**（有光源 vs 无光源，
# brightness 0.6 vs 0.4、bevel 1 vs 0.2）。名字去掉括号后相同，
# 参数却不同。按参数签名去重就不会有这个问题。
#
# 名字相同 + 参数也相同 = 真重复（docx 里同一配方换了名字写两遍）。
# 那种情况保留先出现的，把后一个名字记进 `also` 作为别名。

def _pick(key):
    """从成套预设抽出一层参数，构造按层拆分的目录。

    ## 命名（v3.11.1 定稿）

    两个目录里的条目**默认沿用成套预设的名字**（`火光/爆炸` 在场景目录和
    角色目录里都叫这个），因为：
      · 用户找的是「火光/爆炸这个观感」，不是「火光/爆炸的 bg 参数」
      · 加前缀（如「场景·火光/爆炸」）会让卡片变长、且搜索要输前缀

    区分靠 **UI 分组**（场景滤镜组 / 角色滤镜组各一个标题），不靠名字。
    数据层用 `kind` 字段区分（`catalog()` 返回带 kind）。
    """
    out = []
    seen = {}
    for f in FILM_FILTERS:
        p = f.get(key)
        if not isinstance(p, dict) or not p:
            continue
        # 参数签名：只比参数，不比名字（见上方「去重规则」）
        sig = tuple(sorted(p.items()))
        if sig in seen:
            item = seen[sig]
            if f["name"] not in item["also"] and f["name"] != item["name"]:
                item["also"].append(f["name"])
            continue
        item = {
            "name": f["name"],
            "desc": f.get("desc") or "",
            "credit": f.get("credit") or "",
            "params": dict(p),
            "also": [],
            "note": f.get("note") or "",
            # 这套配方的 bg/fig 是否成对（成对的在 UI 上提示"可两层一起用"）
            "paired": bool(f.get("bg")) and bool(f.get("fig")),
        }
        seen[sig] = item
        out.append(item)
    return out


SCENE_FILTERS = _pick("bg")
ROLE_FILTERS = _pick("fig")


def scene_by_name(name):
    """按名字查场景滤镜（也认别名）。"""
    for f in SCENE_FILTERS:
        if f["name"] == name or name in f.get("also", []):
            return f
    return None


def role_by_name(name):
    """按名字查角色滤镜（也认别名）。"""
    for f in ROLE_FILTERS:
        if f["name"] == name or name in f.get("also", []):
            return f
    return None


def _common_items():
    """通用滤镜 -> catalog 同构的条目（v3.11.21）。"""
    try:
        import filter_kinds as FK
    except Exception:
        return []
    out = []
    for f in FK.COMMON_FILTERS:
        out.append({
            "kind": FK.KIND_COMMON,
            "name": f.get("name"),
            "desc": f.get("desc") or "",
            "credit": "",
            "params": dict(f.get("params") or {}),
            "also": [],
            "note": f.get("note") or "",
            "group": f.get("group") or "",
            "paired": False,
        })
    return out


def catalog(kind="both", group=None):
    """给 UI 用的卡片目录。

    kind: 'scene' / 'role' / 'common' / 'both' / 'all'
    返回 [{kind, name, desc, credit, params, also, note, group?}]

    ## ★ v3.11.21：三类（人物 / 场景 / 通用）

    原来只有 scene / role 两类。新增 **common**（通用）—— 装与作用层
    无关的效果（高斯模糊、暗角、胶片、故障、柔光）。这些放哪个层都能用，
    强行归到 scene 或 role 反而误导（用户会以为"模糊只能给背景用"）。

    `kind` 的取值：
      · 'role'   -> 人物滤镜（19 条）
      · 'scene'  -> 场景滤镜（13 条）
      · 'common' -> 通用滤镜（19 条）
      · 'both'   -> role + scene（**老含义，保持不变**）
      · 'all'    -> 三类全给（新）

    ★ 'both' 的语义**故意不变**（仍是 role+scene）—— 既有的 UI 代码和
    测试都按这个语义写，改成"三类"会让它们静默少拿或多拿一批条目。

    group: 只对 common 生效，按 group 过滤（模糊/暗角/胶片/电子/柔光）。
    """
    if kind == "scene":
        items = [dict(f, kind="scene") for f in SCENE_FILTERS]
    elif kind == "role":
        items = [dict(f, kind="role") for f in ROLE_FILTERS]
    elif kind == "common":
        items = _common_items()
    elif kind == "all":
        items = ([dict(f, kind="role") for f in ROLE_FILTERS]
                 + [dict(f, kind="scene") for f in SCENE_FILTERS]
                 + _common_items())
    else:
        items = ([dict(f, kind="scene") for f in SCENE_FILTERS]
                 + [dict(f, kind="role") for f in ROLE_FILTERS])
    if group and kind in ("common", "all"):
        g = str(group).strip()
        items = [x for x in items if str(x.get("group") or "") == g]
    return items


def kind_of_name(name):
    """某个预设名属于哪一类 -> 'role'/'scene'/'common'/None。

    名字可能在两类里都有（同一条成分配方按层拆开），这时**按优先级**
    返回 role > scene > common（人物层更具体）。调用方要全部的话用
    `kinds_of_name`。
    """
    ks = kinds_of_name(name)
    for k in ("role", "scene", "common"):
        if k in ks:
            return k
    return None


def kinds_of_name(name):
    """某个名字出现的所有类别（有序去重）。"""
    out = []
    if not name:
        return out
    for k, lst in (("role", ROLE_FILTERS), ("scene", SCENE_FILTERS)):
        if any(f.get("name") == name for f in lst):
            out.append(k)
    if any(f.get("name") == name for f in _common_items()):
        out.append("common")
    return out


def kind_meta():
    """三类的元信息（给 UI 建标题 / 命令返回用）。"""
    try:
        import filter_kinds as FK
    except Exception:
        return []
    out = []
    for k in FK.KINDS:
        n = len(catalog(k))
        if k == FK.KIND_COMMON:
            groups = [g for g, _ in FK.common_by_group()]
        else:
            groups = []
        out.append({"kind": k, "label": FK.KIND_LABELS[k],
                    "desc": FK.KIND_DESC[k], "count": n,
                    "groups": groups})
    return out


def apply_to_clip(clip, preset, kind=None):
    """把参数写进 clip["filter"]。

    preset 可以是：
      · 场景/角色目录的条目（带 `params`）—— 直接用
      · 成套条目（带 bg/fig）—— 按 kind 取对应层

    返回实际写入的 dict（空 = 没写）。调用方负责判断 clip 类型。
    """
    if not isinstance(clip, dict) or preset is None:
        return {}
    filt = None
    if isinstance(preset.get("params"), dict):
        filt = preset["params"]
    else:
        k = str(kind or preset.get("_kind") or "")
        if k in ("scene", "bg"):
            filt = preset.get("bg")
        elif k in ("role", "fig"):
            filt = preset.get("fig")
        else:
            filt = preset.get("bg")
    if not isinstance(filt, dict) or not filt:
        return {}
    clip["filter"] = dict(filt)
    return clip["filter"]
