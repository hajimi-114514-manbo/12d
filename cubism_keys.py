# -*- coding: utf-8 -*-
"""Cubism 模型的动作/表情键解析与归一化（v3.11.27）。

## 为什么要有这个模块

同一个动作名在工程里有三种写法，而模型只认其中一种：

| 来源 | 写法 | 素世模型实际认的 |
|------|------|------------------|
| 工程 clip / 全局动作表 | `soyo/smile03` | `smile03`（裸键） |
| anon / tomori 模型 | `anon/nf01` | `anon/nf01`（带角色前缀） |
| 素世 model.json | `smile03` | `smile03` |

素世的 model.json 用**裸键**（44 个动作组全是 `smile03` 这种），而工程和
全局动作表用**角色前缀**。于是同一个 ID 在不同链路上行为不一致：

- **导出 / Node 后端**：按 model.json 的键查文件 -> `soyo/smile03` 找不到
  -> 动作不播 -> 立绘冻在默认姿势（用户看到的「木桩」）。
- **实时预览（页面）**：`playMotion` 按组名匹配，精确匹配失败后用
  `groups.find(k => k.includes(want))` 兜底 —— 但组名比请求名**短**
  （`smile03` 不含 `soyo/smile03`），这个兜底永远不命中 -> 同样木桩。

三处各写一份「剥前缀」的逻辑必然漂移（本次就已经漂移过一次：
导出侧改了、页面侧没改）。所以把规则收在这里，各链路只调这一个函数。

## 规则（刻意保守）

1. **完整键命中就原样返回** —— anon/tomori 等带前缀的模型完全不受影响。
2. 完整键没命中、但**斜杠后的裸名**在模型键集合里 -> 返回裸名。
3. 裸名也不在 -> **原样透传**（下游按既有语义报错/降级，绝不吞掉未知键）。

## 缓存

模型键集合按 (模型目录, mtime) 缓存 —— model.json 很少变，但工程里
每个 clip 每帧都要问一次「这个键属于哪个模型」，不缓存就是纯浪费。
"""
import io
import json
import os
import threading

_LOCK = threading.RLock()
_MODEL_KEY_CACHE = {}        # 模型目录 -> (mtime, motions, expressions)
_MAX_CACHE = 64


def _read_json(path):
    try:
        with io.open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except Exception:
        return None


def _names_from(value, dict_key=None):
    """从 dict / list 结构里取出动作或表情的名字集合。

    Cubism 模型清单有两种写法：
    · dict：键就是动作组名（`{"smile03": [{"file": ...}]}`）
    · list：每项带 Name/name/id/Id（`[{"Name": "anon/nf01", ...}]`）
    """
    keys = set()
    if isinstance(value, dict):
        keys.update(str(k) for k in value)
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                name = (item.get("Name") or item.get("name") or
                        item.get("id") or item.get("Id"))
                if name:
                    keys.add(str(name))
    return keys


def model_keys(model_dir):
    """模型目录 -> (动作键集合, 表情键集合)。

    读 model.json；读不到返回 (空集, 空集) —— 调用方据此「不归一化」，
    保持既有行为不变（宁可原样透传，也不要猜）。
    """
    d = os.path.normpath(str(model_dir or ""))
    if not d:
        return frozenset(), frozenset()
    if not os.path.isdir(d):
        d = os.path.dirname(d)
    mj = os.path.join(d, "model.json")
    if not os.path.isfile(mj):
        return frozenset(), frozenset()
    try:
        mtime = os.path.getmtime(mj)
    except OSError:
        mtime = 0.0
    with _LOCK:
        hit = _MODEL_KEY_CACHE.get(d)
        if hit is not None and hit[0] == mtime:
            return hit[1], hit[2]
    data = _read_json(mj)
    if not isinstance(data, dict):
        with _LOCK:
            _MODEL_KEY_CACHE[d] = (mtime, frozenset(), frozenset())
        return frozenset(), frozenset()
    motions = set()
    expressions = set()
    motions |= _names_from(data.get("motions"))
    expressions |= _names_from(data.get("expressions"))
    refs = data.get("FileReferences")
    if isinstance(refs, dict):
        motions |= _names_from(refs.get("Motions"))
        expressions |= _names_from(refs.get("Expressions"))
    out = (frozenset(motions), frozenset(expressions))
    with _LOCK:
        if len(_MODEL_KEY_CACHE) >= _MAX_CACHE:
            _MODEL_KEY_CACHE.pop(next(iter(_MODEL_KEY_CACHE)), None)
        _MODEL_KEY_CACHE[d] = (mtime, out[0], out[1])
    return out


def normalize_key(value, keys):
    """把工程里的角色前缀键映射到模型实际键；无法确认则原样透传。

    `keys` 是该模型的键集合（动作或表情）。空集合 = 不知道 -> 原样返回。
    """
    v = str(value or "")
    if not v or not keys or v in keys:
        return v
    if "/" in v:
        short = v.rsplit("/", 1)[-1]
        if short in keys:
            return short
    return v


def normalize_motion(value, model_dir):
    """按模型的动作键归一化动作名。"""
    motions, _ = model_keys(model_dir)
    return normalize_key(value, motions)


def normalize_expression(value, model_dir):
    """按模型的表情键归一化表情名。"""
    _, expressions = model_keys(model_dir)
    return normalize_key(value, expressions)
