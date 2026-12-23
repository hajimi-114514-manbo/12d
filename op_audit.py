# -*- coding: utf-8 -*-
"""op_audit.py —— 命令执行审计（P2：Agent 执行日志和操作审计）。

## 要解决的问题

现在只能看到「任务」（导出/语音）的日志，看不到**谁在什么时候改了什么**：

```python
# 现在能查：
job.list   -> 有几个导出在跑
job.logs   -> 那个导出到哪一步了

# 查不到：
user 在 14:32 把 FIG-爱音 c40 的 scale 从 0.85 改成 0.92
agent-A 在 14:33 跑了一次 edit.plan（失败）
agent-B 在 14:35 调了 filter.set，但那个键被 sanitize 丢弃了
```

Agent 自主改工程时，出问题后无法回溯：**是哪个调用、什么参数、改前改后是什么**。

## 设计

### 挂在哪

`remote_control.run_command()` 是**唯一入口**（welcome 那条路除外，
它不碰工程）。在它外面包一层，所有命令自动被记录，不需要逐个改。

### 记什么

```python
{
  "seq":       123,              # 自增序号（交叉机器时看时间戳）
  "ts":        1765... ,         # Unix 时间戳
  "cmd":       "filter.set",
  "args":      {...},            # 脱敏后（见下）
  "ok":        true,
  "msg":       "已设 bg1 的滤镜",
  "ms":        12.3,             # 耗时
  "project":   "7话",            # project_id
  "revision":  7,                # 执行后 revision（能串到 revision 链）
  "side_effect": "memory",       # 来自 command_effects 声明
  "changed":   true/false/null,  # 从 effect 里抽的"是否真的生效"
  "stage":     "applied",        # 五阶段的最高阶段
  "undo":      "..."             # 可选：反向操作提示
}
```

### 脱敏

args 里可能有超长内容（`params` 一整个滤镜表、`text` 整句台词）。
策略：
    · 字符串 > 200 字符 -> 截断 + 标注
    · 已知的大字段（params/set/keyframes/steps）-> 只记键名与长度
    · 不记任何路径的绝对前缀（只留 basename）

### 只记写命令

`none` 类型（纯查询）不记 —— 否则 `project.revision` 这种被
Agent 高频调用的查询会把日志刷爆。**但可以按需开**
（`op.audit {"record_reads": true}`）。

### 环形缓冲 + 可选落盘

内存里保留最近 N 条（默认 500）。需要持久化时：
`op.audit {"dump": "path.jsonl"}` 把它写出去。

## 为什么不做成"完整时间机器"

真正的可撤销审计要在每个命令前拍快照，内存/磁盘代价极大。
而 `edit.begin/commit` 已经提供了快照能力 —— 想精确回滚就用事务。
审计的职责是**可追溯**，不是**可回滚**。这个边界要写清楚，
否则会做出一个又慢又不准的东西。
"""
import contextlib
import copy
import json
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

#: 内存里保留的条数
KEEP = 500
#: args 里字符串的最大长度
STR_MAX = 200
#: 只记键名+长度的大字段
BIG_KEYS = ("params", "set", "keyframes", "steps", "filter",
            "alpha_keyframes", "keyframes", "items", "logs")

#: 永不记录的命令（审计自身的元操作）
#:
#: 为什么必须有：`op.clear` 是 memory 类型 -> 会被记录 -> 清完立刻
#: 又多出一条 -> **永远清不干净**。实测（test_op_audit ⑩）：
#: 清后仍有 1 条。
#:
#: `op.audit` 同理 —— 查审计这个动作本身写进审计，会无限自我增殖
#: （每查一次多一条，下次查又多一条）。
NEVER_RECORD = frozenset({"op.clear", "op.audit", "op.log"})

_LOCK = threading.RLock()
_BUF = []
_SEQ = [0]
_CFG = {"record_reads": False, "enabled": True}


def _now():
    return time.time()


def configure(**kw):
    """改配置。支持的键：record_reads / enabled。"""
    with _LOCK:
        for k in ("record_reads", "enabled"):
            if k in kw:
                _CFG[k] = bool(kw[k])
        return dict(_CFG)


def config():
    with _LOCK:
        return dict(_CFG)


# ── 脱敏 ──────────────────────────────────────────────────────────

def _short(s):
    """字符串截断。"""
    t = str(s)
    if len(t) <= STR_MAX:
        return t
    return t[:STR_MAX] + "…(%d chars)" % len(t)


def _sanitize(v, depth=0):
    """递归脱敏 args。"""
    if depth > 4:
        return "…"
    if isinstance(v, str):
        # 路径只留 basename（避免泄漏用户目录结构）
        if ("\\" in v or "/" in v) and len(v) > 12:
            base = os.path.basename(v.rstrip("\\/"))
            if base:
                return _short(base) + "  (path)"
        return _short(v)
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    if isinstance(v, dict):
        out = {}
        for k, vv in list(v.items())[:40]:
            if str(k) in BIG_KEYS:
                with contextlib.suppress(Exception):
                    if isinstance(vv, dict):
                        out[str(k)] = "<%d keys>" % len(vv)
                    elif isinstance(vv, (list, tuple)):
                        out[str(k)] = "<%d items>" % len(vv)
                    else:
                        out[str(k)] = _sanitize(vv, depth + 1)
                    continue
            out[str(k)] = _sanitize(vv, depth + 1)
        return out
    if isinstance(v, (list, tuple)):
        if len(v) > 20:
            return [_sanitize(x, depth + 1) for x in v[:20]] + \
                   ["…(%d more)" % (len(v) - 20)]
        return [_sanitize(x, depth + 1) for x in v]
    return _short(v)


# ── 记录 ──────────────────────────────────────────────────────────

def record(wb, cmd, args, ok, msg, data, elapsed_ms=None):
    """记一条。由 `run_command` 包装层调用。"""
    if str(cmd or "") in NEVER_RECORD:
        return None
    with _LOCK:
        if not _CFG["enabled"]:
            return None
    se = ""
    try:
        import command_effects as CE
        se = CE.kind_of(cmd)
        if se == "none" and not _CFG["record_reads"]:
            return None          # 纯查询默认不记
    except Exception:
        pass

    pid = ""
    rev = None
    with contextlib.suppress(Exception):
        import edit_txn as ET
        rev = ET.revision(wb)
        pid = ET.project_id(wb)

    # 从 effect 里抽"是否真的生效"
    changed = None
    stage = ""
    with contextlib.suppress(Exception):
        eff = (data or {}).get("effect") if isinstance(data, dict) else None
        if isinstance(eff, dict):
            changed = bool(eff.get("changed")) if "changed" in eff else None
            stage = str(eff.get("stage_reached") or "")

    rec = {
        "seq": 0,
        "ts": round(_now(), 3),
        "cmd": str(cmd),
        "args": _sanitize(args or {}),
        "ok": bool(ok),
        "msg": _short(str(msg or "")),
        "ms": round(float(elapsed_ms), 1) if elapsed_ms is not None else None,
        "project": pid,
        "revision": rev,
        "side_effect": se,
        "changed": changed,
        "stage": stage,
    }
    with _LOCK:
        _SEQ[0] += 1
        rec["seq"] = _SEQ[0]
        _BUF.append(rec)
        if len(_BUF) > KEEP:
            del _BUF[:len(_BUF) - KEEP]
    return rec


def query(since_seq=None, cmd=None, only_failed=False, only_changed=False,
          limit=100):
    """查审计记录（新的在前）。"""
    with _LOCK:
        items = list(_BUF)
    if since_seq is not None:
        with contextlib.suppress(Exception):
            s0 = int(since_seq)
            items = [r for r in items if r["seq"] > s0]
    if cmd:
        pat = str(cmd)
        items = [r for r in items
                 if r["cmd"] == pat or r["cmd"].startswith(pat)]
    if only_failed:
        items = [r for r in items if not r.get("ok")]
    if only_changed:
        items = [r for r in items if r.get("changed")]
    items.sort(key=lambda r: r["seq"], reverse=True)
    return copy.deepcopy(items[:max(1, int(limit or 100))])


def summary():
    """一句话概览。"""
    with _LOCK:
        items = list(_BUF)
    if not items:
        return "没有审计记录"
    bad = [r for r in items if not r.get("ok")]
    ch = [r for r in items if r.get("changed")]
    bits = ["%d 条记录" % len(items)]
    if ch:
        bits.append("%d 条真生效" % len(ch))
    if bad:
        bits.append("%d 条失败" % len(bad))
    return "，".join(bits)


def dump(path):
    """把记录写成 JSONL（可追加）。返回写入条数。"""
    with _LOCK:
        items = list(_BUF)
    if not items:
        return 0
    n = 0
    try:
        d = os.path.dirname(os.path.abspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            for r in items:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
                n += 1
    except Exception:
        return 0
    return n


def clear():
    with _LOCK:
        _BUF.clear()
        _SEQ[0] = 0


# ── 反向操作提示 ──────────────────────────────────────────────────

#: 哪些命令名暗示了「怎么撤销」。不是完整的时间机器，只是给 Agent
#: 一个「下一步该调什么」的提示。
UNDO_HINTS = {
    "clip.add": "用 clip.remove {clip_id} 删回来",
    "clip.remove": "用 edit.rollback（若在事务内）或重新添加素材",
    "clip.split": "用 clip.remove 删掉多出的那段，再把前段 dur 改回",
    "clip.trim": "用 clip.trim 把边缘改回，或 edit.rollback",
    "filter.set": "用 filter.set {clear:true} 清掉",
    "alpha.set": "用 alpha.set {alpha:1.0} 或 clear",
    "follow.set": "用 follow.set {on:false/true} 改回",
    "figure.add": "用 figure.remove 删回",
    "figure.remove": "用 edit.rollback 或重新添加",
    "track.add": "用 track.remove（若存在）",
    "act.add": "用 act.remove 删回",
}


def undo_hint(cmd):
    """给某命令一个撤销提示（可能为空）。"""
    return UNDO_HINTS.get(str(cmd or ""), "")


# ── 包装层 ────────────────────────────────────────────────────────

def wrap_run_command(fn):
    """把 `run_command` 包一层，自动记审计。

    为什么必须包在 run_command 上而不是逐个命令改：
        逐个改会漏（这一轮已经因为「各处各写一遍」漏过一次跟随）。

    返回 (ok, msg, data)。审计失败**绝不影响**命令本身。
    """
    def wrapper(wb, cmd, args):
        t0 = time.time()
        ok, msg, data = fn(wb, cmd, args)
        with contextlib.suppress(Exception):
            record(wb, cmd, args, ok, msg, data,
                   elapsed_ms=(time.time() - t0) * 1000.0)
        return ok, msg, data
    wrapper.__name__ = getattr(fn, "__name__", "run_command")
    wrapper.__doc__ = getattr(fn, "__doc__", None)
    return wrapper
