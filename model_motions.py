# -*- coding: utf-8 -*-
r"""模型编辑器的动作列表 + 中心舞台（v3.8.5）。

用户 2026-12-06：「给模型编辑做一下动作列表,和中心舞台。选择模型后,
给出相应的动作列表并将在舞台中显示l2d组装后的模型,选择动作后,
自动应用舞台」。

== 设计 ==

界面从「单卡片网格」改成三栏：

    ┌──────────┬──────────────────────┬────────────┐
    │ 模型列表 │      中心舞台         │  动作列表   │
    │ （卡片） │  （L2D 实时渲染）     │ （可滚动）  │
    └──────────┴──────────────────────┴────────────┘

  · 点模型 -> 舞台显示该模型的 L2D 组装结果
  · 点动作 -> 舞台立即应用（不重载模型，用 FORCE 切换保留相位）
  · 动作列表来自**角色根**的 `.mtn_exp/motions/<组>/<slug>/*.mtn`
    （不是服装目录 —— 实测 `anonymous/school_winter-2023` 下面没有，
     动作在 `figure/anon/.mtn_exp/`）

== 为什么单独一个模块 ==

`model_editor.py` 已经 598 行。动作扫描 + 舞台控件是独立职责，
放这里便于单独测试，也避免主文件继续膨胀。
"""
import contextlib
import os
import re


# ---- 动作扫描 ---------------------------------------------------------
def role_root_of(model_dir):
    r"""从服装目录向上找「角色根」（含 .mtn_exp 的那一层）。

    素材库结构：
        figure/anon/                       <- 角色根，含 .mtn_exp
            .mtn_exp/motions/PARAM_IMPORT__37/anon/*.mtn
            school_winter-2023/            <- 服装目录，含 model.json + .chara
                model.json 里引用 ../.mtn_exp/...

    model_dir 本身就有 .mtn_exp 时直接用它（单服装模型的情况）。
    都找不到返回 model_dir（退化：无动作库的模型）。
    """
    d = os.path.normpath(str(model_dir or ""))
    if not d or not os.path.isdir(d):
        return d
    if os.path.isdir(os.path.join(d, ".mtn_exp")):
        return d
    parent = os.path.dirname(d)
    if parent and os.path.isdir(os.path.join(parent, ".mtn_exp")):
        return parent
    return d


def slug_of(model_dir):
    """角色 slug。优先从路径里取角色根的名字（anon / tsugumi）。"""
    root = role_root_of(model_dir)
    return os.path.basename(os.path.normpath(root)) or ""


def _clean_label(name):
    """动作文件名 -> 显示名。去掉前缀、扩展名，保留可读部分。"""
    s = os.path.splitext(str(name or ""))[0]
    s = re.sub(r"^\d+_", "", s)          # 去 001_ 这种序号前缀
    return s or "(无名)"


def list_motions(model_dir):
    r"""扫该模型可用的动作 -> [(显示名, 动作引用), ...]。

    **动作引用**的格式是 `l2d_renderer` / 页面 `playMotion` 认的形式，
    也是 4话工程里在用的形式：`<slug>/<动作名>`（如 `anon/nf01`）。

    扫描路径（按优先级，去重）：
        ① <角色根>/.mtn_exp/motions/*/<slug>/*.mtn
        ② <角色根>/.mtn_exp/motions/*/*/<slug>/*.mtn   （再深一层，防结构差异）
        ③ <模型目录>/.mtn_exp/motions/...             （单服装自带动作的模型）

    排序：普通动作在前，`nf*`（默认脸/无表情）在后 —— 用户挑动作时
    通常想要"有戏"的，nf 系列是常用底噪。
    """
    root = role_root_of(model_dir)
    slug = os.path.basename(os.path.normpath(root)) if root else ""
    seen = set()
    out = []

    def _scan(base, want_slug):
        """扫 base 下的 .mtn，按角色子目录过滤。"""
        if not base or not os.path.isdir(base):
            return
        for dirpath, dirnames, filenames in os.walk(base):
            # 只认「路径里有一段等于角色 slug」的目录（那些才是本角色的动作）
            parts = os.path.normpath(dirpath).replace("\\", "/").split("/")
            if want_slug and want_slug not in parts:
                # 也允许 <slug> 作为文件名前缀的情况（少数模型如此）
                pass
            for fn in filenames:
                if not fn.lower().endswith(".mtn"):
                    continue
                # 优先收「路径含 slug」的；否则先记下，作为兜底
                in_slug_dir = (want_slug and want_slug in parts)
                full = os.path.join(dirpath, fn)
                name = _clean_label(fn)
                ref = "%s/%s" % (want_slug, name) if want_slug else name
                if ref in seen:
                    continue
                if not want_slug:
                    seen.add(ref)
                    out.append((name, ref))
                elif in_slug_dir:
                    seen.add(ref)
                    out.append((name, ref))

    # ①② 角色根的动作池（各种可能的中间层）
    for pat in (("motions",),
                ("motions", "*"),
                ("motions", "*", "*")):
        base = os.path.join(root, ".mtn_exp", *pat)
        if any(ch in base for ch in "*?[]"):
            import glob
            for b in glob.glob(base):
                _scan(b, slug)
        else:
            _scan(base, slug)

    # ③ 模型自带动作（少数模型不依赖共享池）
    if os.path.normpath(model_dir) != os.path.normpath(root):
        _scan(os.path.join(model_dir, ".mtn_exp", "motions"), slug or
              os.path.basename(os.path.normpath(model_dir)))

    out.sort(key=lambda t: (t[0].lower().startswith("nf"),
                            t[0].lower()))
    return out


def list_expressions(model_dir):
    r"""扫表情 -> [(显示名, 表情名), ...]。结构类似动作：
    <角色根>/.mtn_exp/expressions/<组>/<slug>/*.exp.json
    """
    root = role_root_of(model_dir)
    slug = os.path.basename(os.path.normpath(root)) if root else ""
    seen = set()
    out = []
    base = os.path.join(root, ".mtn_exp", "expressions")
    if not os.path.isdir(base):
        return out
    for dirpath, _dirnames, filenames in os.walk(base):
        parts = os.path.normpath(dirpath).replace("\\", "/").split("/")
        for fn in filenames:
            low = fn.lower()
            name = None
            if low.endswith(".exp.json"):
                name = fn[:-len(".exp.json")]
            elif low.endswith(".json") and "expressions" in parts:
                name = fn[:-len(".json")]
            if not name:
                continue
            if slug and slug not in parts:
                continue
            if name in seen:
                continue
            seen.add(name)
            out.append((_clean_label(name), _clean_label(name)))
    out.sort(key=lambda t: t[0].lower())
    return out


def has_motion_library(model_dir):
    """该模型是否找得到动作库（用于给用户提示）。"""
    return bool(list_motions(model_dir))
