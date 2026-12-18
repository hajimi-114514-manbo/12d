# -*- coding: utf-8 -*-
"""edit_txn.py —— 编辑事务与计划（v3.11.14，阶段 4）。

## 存在理由

Agent 完成一个"镜头调整"通常要调 5~8 条命令：

    人物布局 + 运镜关键帧 + 背景滤镜 + 淡入淡出 + 音乐衔接

如果第 5 条失败，前 4 条已经写进工程了 —— Agent 要么手工反向调用撤销
（它需要记住所有原值），要么留个半成品。这正是参考方案说的「原子性」。

本模块提供：

    edit.begin    开事务（拍快照 + 记 revision）
    edit.plan     只读预演（不写工程，报将改什么）
    edit.commit   提交（成功 -> 进历史栈）
    edit.rollback 回滚（失败 -> 恢复快照）

## 关键设计（三个 ID）

    ① project_revision  工程版本号，每次 commit/rollback 自增
    ② operation_id      本次事务的唯一编号（uuid）
    ③ idempotency_key   调用方给的幂等键，同 key 重复提交返回首次结果

## 为什么不复用 undo 栈

`push_history` 是「整工程深拷贝」的线性栈（60 步），适合人工 Ctrl+Z。
事务不是撤销 —— 事务需要：

  · **边界**：begin 到 commit 之间的所有改动算一个单位
  · **回滚**：失败时回到 begin 那一刻，而不是"撤销一步"
  · **版本号**：让两个 Agent 能检测到"我读到的是旧版"
  · **幂等**：网络重试不该把同一次编辑做两遍

所以事务层独立，但 commit 时**仍会 push_history** —— 这样人工 undo
也能一步退回事务前（对用户友好，不破坏既有交互）。

## 嵌套

支持嵌套（begin 两次、rollback 一次只退最内层）。
理由：Agent 可能先开外层事务，调用子流程时子流程自己又开一层。
"""

import contextlib
import copy
import json
import os
import threading
import time
import uuid

# 幂等键 -> (result_ok, msg, data, ts)。只留最近 N 条，防无限增长。
_IDEMPOTENT = {}
_IDEMPOTENT_MAX = 200
_LOCK = threading.RLock()

# 事务栈
#
# ★ 2026-12-18 修（r9 源码评审 P1-2）：**按工程分栈**。
#
# 旧实现是模块级全局 `_STACK = []`，所有工程共用一份。
# 于是工程 A 的 begin 会压进 A 的栈，工程 B 的 begin 压进**同一个**栈。
# 后果（评审实测指出）：
#     · A 的 commit 看栈顶已是 B -> 无法提交
#     · B 的 rollback(to_depth=0) 把 A 的层一起回滚
#     · status() 返回的是全局深度，不是本工程的深度
#
# 现在以规范化工程身份为键：
#     _TXN_STACKS = { project_id: [layer, ...], ... }
#
# begin/commit/rollback/status 只操作**当前工程**那一份。
# `reset_for_tests()` 清掉全部（测试隔离）。
_TXN_STACKS = {}


def _stack_for(wb):
    """取（并惰性创建）当前工程的事务栈。调用方需持 `_LOCK`。"""
    pid = project_id(wb)
    st = _TXN_STACKS.get(pid)
    if st is None:
        st = []
        _TXN_STACKS[pid] = st
    return st


def _stack_of_project(pid):
    """按工程身份取栈（供 status 等只知身份的调用方）。"""
    return _TXN_STACKS.get(pid or "")


def _all_stacks():
    """全部工程的栈（测试清理用）。"""
    return _TXN_STACKS


#: 「当前正在执行事务内的命令」。由 `mark_cmd(wb)` 上下义标记。
#:
#: ## 为什么必须有这个标记
#:
#: 事务期间 push_history 会被两条路径触发：
#:   · 事务内的命令（figure.move / clip.trim ...）  -> **本事务的写入**
#:   · 用户在 UI 上直接拖动                          -> **外部修改**
#:
#: 两者都会 bump_revision、都会在栈非空时到达 bump 函数。
#: 只靠「栈非空」无法区分 —— 那会把用户的拖动也记成自己的写入，
#: 于是 commit 永远不冲突，P0-1 想防的事（覆盖用户修改）又回来了。
#:
#: 用这个标记可以把两者分开：只有命令执行期间的推进才算自己的。
_TXN_CMD_DEPTH = [0]
_CMD_LOCAL = threading.local()


def mark_cmd(wb=None, enter=True):
    """进入/退出「事务内命令」状态。返回是否需要调用方恢复。"""
    if enter:
        _TXN_CMD_DEPTH[0] += 1
        return True
    _TXN_CMD_DEPTH[0] = max(0, _TXN_CMD_DEPTH[0] - 1)
    return False


def in_txn_cmd():
    """当前是否在事务内命令的执行期。"""
    return _TXN_CMD_DEPTH[0] > 0


def _now():
    return time.time()


def revision(wb):
    """读工程版本号（没有就初始化成 0 并返回）。"""
    rev = getattr(wb, "_proj_rev", None)
    if not isinstance(rev, int) or rev < 0:
        rev = 0
        with _LOCK:
            try:
                wb._proj_rev = 0
            except Exception:
                pass
    return rev


def bump_revision(wb):
    """自增版本号（commit / rollback / 结构性改动后调用）。

    ★ P0-1 修复：如果这次推进发生在**事务内命令**的执行期，
    把新值同步写进栈顶的 `own_rev` —— 表示「这个 revision 是我自己写的」。

    commit 比对的是 `own_rev` 而不是 `rev0`，这样：
        · 事务自己的写入        -> own_rev 跟着变，不冲突
        · 用户在事务期间改工程  -> 栈外推进，own_rev 不动 -> 冲突
    """
    with _LOCK:
        rev = revision(wb) + 1
        try:
            wb._proj_rev = rev
        except Exception:
            return 0
        # 只有「事务内命令」造成的推进才算自己的。
        # ★ 2026-12-18 改（P1-2 按工程分栈后）：只看**本工程**的栈顶。
        #
        # 旧实现看全局栈顶，于是 A 工程的写入可能把 B 工程的 own_rev
        # 改掉（两个工程共用一份栈）。现在取本工程栈，跨工程的推进
        # 不会互相污染。
        st = _stack_for(wb)
        if st and in_txn_cmd():
            st[-1]["own_rev"] = rev
        return rev


def _proj_fingerprint(wb):
    """工程内容指纹（用于计划里的"会变吗"判定，不是内容哈希）。"""
    proj = getattr(wb, "proj", None)
    if not isinstance(proj, dict):
        return ""
    try:
        n_tr = len(proj.get("tracks") or [])
        n_cl = sum(len((t or {}).get("clips") or [])
                   for t in (proj.get("tracks") or []))
        n_dl = len(proj.get("dialogue") or [])
        n_fx = len(proj.get("effects") or [])
        return "t%d/c%d/d%d/e%d" % (n_tr, n_cl, n_dl, n_fx)
    except Exception:
        return ""


# ══════════════════════════════════════════════════════════════════
#  幂等表
# ══════════════════════════════════════════════════════════════════

def _idem_key(key, project):
    """幂等键的**完整**键：`(project_id, user_key)`。

    ## 为什么必须含 project_id（GPT 审计 ②）

    原来键就是 `str(key)`。于是：

        工程 A  用了 key="step1"  ->  _IDEMPOTENT["step1"] = A 的结果
        工程 B  也用了 "step1"    ->  命中 A 的结果，直接返回 A 的数据

    B 会拿到一个**别的工程**的返回值，而且 `ok=True` —— 静默错。

    加上 project_id 之后两个工程天然隔离。
    """
    k = str(key or "")
    if not k:
        return ""
    p = str(project or "")
    return "%s\x1f%s" % (p, k)


def idem_get(key, project=""):
    """查幂等键 -> (ok, msg, data) 或 None。"""
    full = _idem_key(key, project)
    if not full:
        return None
    with _LOCK:
        rec = _IDEMPOTENT.get(full)
    if not rec:
        return None
    # 只认 10 分钟内的（过期就当没有，允许重做）
    if _now() - rec[3] > 600:
        return None
    return rec[0], rec[1], copy.deepcopy(rec[2])


def idem_put(key, ok, msg, data, project=""):
    """记幂等键（按工程隔离）。"""
    full = _idem_key(key, project)
    if not full:
        return
    with _LOCK:
        _IDEMPOTENT[full] = (ok, msg, copy.deepcopy(data), _now())
        if len(_IDEMPOTENT) > _IDEMPOTENT_MAX:
            # 丢掉最老的 1/4
            items = sorted(_IDEMPOTENT.items(), key=lambda kv: kv[1][3])
            for k, _v in items[:max(1, len(items) // 4)]:
                _IDEMPOTENT.pop(k, None)


# ══════════════════════════════════════════════════════════════════
#  事务
# ══════════════════════════════════════════════════════════════════

def begin(wb, label="", expected_revision=None, owner=None):
    """开一个事务 -> (ok, msg, data)。

    `expected_revision`：调用方读到的版本号。与当前不符则拒绝。

    ★ P0-1：冲突返回**统一**为 `msg="revision_conflict"`，
    并带 `reason` / `expected` / `current` / `project_id`。

    为什么改成统一文案：原来这里是「工程已变化（当前 rev=2，你读到的是
    1）」这种人话。人看着舒服，但 **Agent 需要机器可判的码** ——
    拿人话去做字符串匹配的 Agent 一定会写错条件。

    人话保留在 `hint` 里，两边都满足。
    """
    with _LOCK:
        cur = revision(wb)
        if expected_revision is not None:
            try:
                exp = int(expected_revision)
            except (TypeError, ValueError):
                return False, "expected_revision 必须是整数", {
                    "reason": "bad_expected", "current": cur}
            if exp != cur:
                return False, "revision_conflict", {
                    "reason": "revision_conflict",
                    "expected": exp,
                    "current": cur,
                    "project_revision": cur,
                    "project_id": project_id(wb),
                    "hint": ("工程已变化（当前 rev=%d，你读到的是 %d）；"
                             "请重新读取 project.revision 后再改"
                             % (cur, exp)),
                }
        proj = getattr(wb, "proj", None)
        if not isinstance(proj, dict):
            return False, "没有打开的工程", None
        # ★ P0-3：**事务所有权**
        #
        # 原实现判「嵌套」只看 `_STACK` 非空。于是：
        #     Agent-A begin
        #     Agent-B begin        <- 被当成 A 的子事务
        #     Agent-A rollback     <- B 的也一起滚掉
        #
        # 修法：只有**同一 owner** 才算嵌套。不同 owner 直接拒绝，
        # 让调用方排队 —— 允许多 owner 并发会让"后回滚的覆盖先提交的"，
        # 这正是 revision 想防的事。
        me = _owner_key(owner)
        # ★ 2026-12-18 改（P1-2）：事务栈**按工程隔离**。
        #
        # 旧实现是全局单栈，工程 B 的 begin 会压进 A 的栈里。
        # 现在只跟**本工程**的栈顶比，跨工程不互斥（各自独立）。
        st = _stack_for(wb)
        if st:
            top = st[-1]
            top_owner = top.get("owner")
            if top_owner and top_owner != me:
                return False, "transaction_busy", {
                    "reason": "transaction_busy",
                    "project_id": project_id(wb),
                    "current_owner": top_owner,
                    "your_owner": me,
                    "depth": len(st),
                    "hint": ("另一个会话正在编辑本工程（owner=%s），"
                             "请等它 commit/rollback 后再试" % top_owner),
                }

        op = uuid.uuid4().hex[:12]
        snap = copy.deepcopy(proj)
        layer = {
            "op": op,
            "label": str(label or ""),
            "snap": snap,
            "rev0": cur,
            "t0": _now(),
            "depth": len(st) + 1,
            "owner": me,
            # P1-2：栈按工程分，这一层仍记工程身份（审计/调试用）
            "project": project_id(wb),
            # P0-1：本事务最后一次写入后的 revision。
            # 初始 = 开始时的值；每次事务内命令推进 revision 时同步更新。
            # commit 比对它（而不是 rev0），才不会把「自己写的」当外部修改。
            "own_rev": cur,
        }
        st.append(layer)
        return True, "事务已开始（%s）" % (label or op), {
            "operation_id": op,
            "depth": len(st),
            "project_revision": cur,
            "label": str(label or ""),
            "fingerprint": _proj_fingerprint(wb),
            "owner": me,
        }


def reset_for_tests():
    """清空**全部**事务栈（**仅供测试**，不要在生产路径调）。

    r8 审计反证测试需要把事务栈清干净再逐条验证。
    P1-2 按工程分栈后，要清的是一个字典里所有工程的栈。
    """
    with _LOCK:
        n = sum(len(v) for v in _TXN_STACKS.values())
        _TXN_STACKS.clear()
    return n


def in_txn(wb=None):
    """当前是否在事务里 -> (bool, depth)。

    ★ P1-2 后按工程查栈。`wb` 为 None 时退回全局合并视图
    （`in_txn()` 无参调用在旧代码里查全局栈，测试里还在用）。
    """
    with _LOCK:
        if wb is None:
            tot = sum(len(v) for v in _TXN_STACKS.values())
            return bool(tot), tot
        st = _stack_for(wb) if wb is not None else []
        return bool(st), len(st)


def commit(wb, operation_id=None, idempotency_key=None, note="",
           expected_revision=None, owner=None):
    """提交事务 -> (ok, msg, data)。会进历史栈（人工 undo 也能退回）。

    ★ r8 审计修复：**提交时重检 revision**。

    原来 `begin()` 检查了 `expected_revision`，但 `commit()` 不复查
    `rev0` 是否仍然有效。于是这条路径没有保护：

        Agent: edit.begin(expected_revision=5)  -> 通过
        用户:   事务期间改了工程              -> revision 变 6
        Agent: edit.commit()                  -> 照样提交，覆盖用户改动

    现在 commit 比对 `rev0` 与当前 revision：
      · 不一致 -> `revision_conflict`，**不提交、不动历史**
      · 调用方可用 `force=True`（见 args）显式覆盖，但那要自己负责
    """
    # 幂等
    hit = idem_get(idempotency_key, project_id(wb))
    if hit is not None:
        return hit[0], hit[1] + "（幂等命中）", hit[2]

    # ★ 提交前重检：事务生命周期内工程是否被别人改过
    with _LOCK:
        st = _stack_for(wb)
        if not st:
            return False, "当前没有进行中的事务（先 edit.begin）", None
        top = st[-1]
    me = _owner_key(owner)
    top_owner = top.get("owner")
    # ★ 2026-12-18 修（r9 源码评审 P1-1）：**不允许省略 owner 绕过检查**。
    #
    # 旧实现 `if owner is not None and top_owner and top_owner != me`
    # 意味着不传 owner 时**完全跳过**所有权校验 ——
    # A 开事务后，B 只要不传 owner 就能提交/回滚。
    #
    # 现在：只要事务有 owner，就用 `_owner_key(owner)` 算出调用方身份
    # （没传就是默认的「进程+线程」），与事务 owner 比较，不同就拒绝。
    # 这样"省略 owner"不再是绕过路径。
    if top_owner and top_owner != me:
        return False, "transaction_owner_mismatch", {
            "reason": "transaction_owner_mismatch",
            "current_owner": top_owner,
            "your_owner": me,
            "hint": ("这个事务不是你开的（事务 owner=%s，你的身份=%s）。"
                     "请用自己会话的 owner 开事务，不要省略 owner"
                     % (top_owner, me)),
        }
    cur_now = revision(wb)
    # ★ P0-1 修复：比对 own_rev（本事务最后一次写入后的值），不是 rev0。
    #
    # 原来比 rev0（事务开始时的值），于是**事务自己的写入**也会被当成
    # 外部修改 —— 实测 figure.move 把 rev 1 推到 2，commit 立刻
    # revision_conflict，正常事务完全不可用。
    #
    # 正确语义：「外部修改」= 不在本事务内的写入。own_rev 只在
    # 「事务内命令」推进 revision 时更新，所以：
    #     own_rev == cur_now   -> 自上次自己写入后没人动过 -> 可以提交
    #     own_rev != cur_now   -> 事务外有人改过           -> 冲突
    expect = top.get("own_rev", top.get("rev0"))
    if isinstance(expect, int) and expect != cur_now:
        return False, "revision_conflict", {
            "reason": "revision_conflict",
            "expected": expect,
            "current": cur_now,
            "rev_at_begin": top.get("rev0"),
            "own_rev": expect,
            "project_revision": cur_now,
            "project_id": project_id(wb),
            "phase": "commit",
            "hint": ("事务期间工程被**外部**修改过（事务内最后一次写入后"
                     "是 rev %d，当前 %d）。请 edit.rollback 后重读 "
                     "project.revision 再做" % (expect, cur_now)),
        }

    with _LOCK:
        st = _stack_for(wb)
        if not st or st[-1].get("op") != top["op"]:
            return False, "事务状态已变化（可能被并发 commit/rollback）", None
        if operation_id and str(operation_id) != top["op"]:
            return False, ("operation_id 不匹配（当前事务是 %s）"
                           % top["op"]), {"operation_id": top["op"]}
        st.pop()
    # 进历史栈（人工 Ctrl+Z 能退回事务前）
    pushed = False
    try:
        if callable(getattr(wb, "push_history", None)):
            wb.push_history()
            pushed = True
    except Exception:
        pushed = False
    rev = bump_revision(wb)
    data = {
        "operation_id": top["op"],
        "project_revision": rev,
        "label": top["label"],
        "elapsed_sec": round(_now() - top["t0"], 3),
        "pushed_history": pushed,
        "note": str(note or ""),
        "fingerprint": _proj_fingerprint(wb),
        "remaining_depth": len(_stack_for(wb)),
    }
    idem_put(idempotency_key, True, "事务已提交", data, project_id(wb))
    return True, "事务已提交（%s，rev=%d）" % (top["label"] or top["op"], rev), data


def rollback(wb, operation_id=None, to_depth=0, owner=None):
    """回滚事务 -> (ok, msg, data)。

    `to_depth`：回滚到还剩几层（0 = 全部回滚）。默认只退最内层
    （to_depth = len-1 的效果）—— 见下。

    ★ r8 审计：加了 `owner` 校验 —— A 不能回滚 B 开的事务
    （回滚会把对方正在编辑的快照整个换掉，破坏性比误提交更大）。
    """
    me_rb = _owner_key(owner)
    with _LOCK:
        st = _stack_for(wb)
        if not st:
            return False, "当前没有进行中的事务", None
        top = st[-1]
        # ★ 2026-12-18 修（r9 源码评审 P1-1）：**不允许省略 owner 绕过**。
        #
        # 与 commit 同口径：事务有 owner 就一定比对，不传就用默认身份
        # （进程+线程）。"不传 owner"不再是绕开校验的通道。
        _top_owner = top.get("owner")
        if _top_owner and _top_owner != me_rb:
            return False, "transaction_owner_mismatch", {
                "reason": "transaction_owner_mismatch",
                "current_owner": _top_owner,
                "your_owner": me_rb,
                "hint": ("这个事务不是你开的（事务 owner=%s，你的身份=%s）。"
                         "请用自己会话的 owner 回滚" % (_top_owner, me_rb)),
            }
        if operation_id and str(operation_id) != top["op"]:
            return False, ("operation_id 不匹配（当前事务是 %s）"
                           % top["op"]), {"operation_id": top["op"]}
        # 默认只退最内层
        try:
            want = int(to_depth)
        except (TypeError, ValueError):
            want = len(st) - 1
        want = max(0, min(want, len(st) - 1))
        rolled = []
        while len(st) > want:
            layer = st.pop()
            rolled.append(layer)
        target = rolled[-1] if rolled else top
    # 恢复快照（最外层那层的快照 = 回滚后的状态）
    try:
        wb.proj = copy.deepcopy(target["snap"])
    except Exception as e:
        return False, "恢复快照失败: %r" % (e,), None
    # 刷 UI
    for fn in ("timeline", "_after_edit"):
        try:
            obj = getattr(wb, fn, None)
            if fn == "timeline":
                obj.refresh()
            elif callable(obj):
                obj()
        except Exception:
            pass
    rev = bump_revision(wb)
    _rem = len(_stack_for(wb))
    data = {
        "operation_id": target["op"],
        "project_revision": rev,
        "rolled_back": [r["op"] for r in rolled],
        "restored_from": target["op"],
        "label": target["label"],
        "remaining_depth": _rem,
        "fingerprint": _proj_fingerprint(wb),
    }
    return True, ("已回滚（%s，rev=%d，剩 %d 层）"
                  % (target["label"] or target["op"], rev, _rem)), data


def status(wb):
    """事务状态 -> (ok, msg, data)。

    ★ P1-2 后只报**当前工程**的栈（不是全局深度）。
    """
    with _LOCK:
        st = _stack_for(wb)
        depth = len(st)
        layers = [{"operation_id": s["op"], "label": s["label"],
                   "rev0": s["rev0"],
                   "elapsed_sec": round(_now() - s["t0"], 2)}
                  for s in st]
    rev = revision(wb)
    dirty = bool(getattr(wb, "_dirty", False))
    return True, ("事务中（%d 层）" % depth if depth else "没有进行中的事务"), {
        "in_transaction": bool(depth),
        "depth": depth,
        "layers": layers,
        "project_revision": rev,
        "fingerprint": _proj_fingerprint(wb),
        "dirty": dirty,
        "idempotent_cached": len(_IDEMPOTENT),
    }


# ══════════════════════════════════════════════════════════════════
#  计划（dry run）
# ══════════════════════════════════════════════════════════════════

def diff_snapshots(before, after):
    """两个工程快照的结构差异（只报"改了哪些地方"，不逐字段展开）。

    为什么不做完整 JSON diff：工程动辄几 MB，完整 diff 对 Agent 是噪声。
    Agent 真正需要的：「会动到哪些轨道/片段/台词」。
    """
    out = {"tracks": [], "added": [], "removed": [],
           "dialogue_delta": 0, "effects_delta": 0}
    if not isinstance(before, dict) or not isinstance(after, dict):
        return out

    def _by_id(p):
        d = {}
        for tr in (p.get("tracks") or []):
            if not isinstance(tr, dict):
                continue
            for c in (tr.get("clips") or []):
                if isinstance(c, dict) and c.get("id"):
                    d[str(c["id"])] = (tr.get("name"), c)
        return d

    b = _by_id(before)
    a = _by_id(after)
    out["added"] = sorted(set(a) - set(b))
    out["removed"] = sorted(set(b) - set(a))
    changed = []
    for cid in sorted(set(a) & set(b)):
        tb, cb = b[cid]
        ta, ca = a[cid]
        if json.dumps(cb, sort_keys=True, ensure_ascii=False) != \
                json.dumps(ca, sort_keys=True, ensure_ascii=False):
            keys = []
            for k in set(cb) | set(ca):
                if json.dumps(cb.get(k), sort_keys=True) != \
                        json.dumps(ca.get(k), sort_keys=True):
                    keys.append(k)
            changed.append({"clip_id": cid, "track": ta,
                            "changed_fields": sorted(keys)})
    out["tracks"] = changed
    try:
        out["dialogue_delta"] = (len(after.get("dialogue") or [])
                                 - len(before.get("dialogue") or []))
    except Exception:
        pass
    try:
        out["effects_delta"] = (len(after.get("effects") or [])
                                - len(before.get("effects") or []))
    except Exception:
        pass
    return out


def summarize_diff(d):
    """把 diff 变成一句话。"""
    if not isinstance(d, dict):
        return "无变化"
    parts = []
    if d.get("added"):
        parts.append("新增 %d 个片段" % len(d["added"]))
    if d.get("removed"):
        parts.append("删除 %d 个片段" % len(d["removed"]))
    if d.get("tracks"):
        parts.append("修改 %d 个片段" % len(d["tracks"]))
    if d.get("dialogue_delta"):
        parts.append("台词 %+d" % d["dialogue_delta"])
    if d.get("effects_delta"):
        parts.append("特效 %+d" % d["effects_delta"])
    return "、".join(parts) if parts else "无变化"


# ══════════════════════════════════════════════════════════════════
#  P0-1：工程 revision 一致性 + 原子提交
# ══════════════════════════════════════════════════════════════════
#
# ## 要解决的问题
#
#     T0  Agent 读 project.revision = 5
#     T1  用户拖动 clip（push_history，revision 仍是 5）
#     T2  Agent 带 expected_revision=5 提交
#     T3  「成功」—— 但用的是 T0 的整份快照
#         -> T1 的用户改动被覆盖，无人知晓
#
# 不需要第二个 Agent，用户一边看一边改就中招，而且**静默**。
#
# ## revision 语义
#
#     revision = 该工程自「创建/加载」以来被成功提交的修改次数
#
#     I1  单调不减（撤销也不减 —— 撤销是一次修改）
#     I2  任何让 proj 内容变化并**已生效**的操作完成后，revision 必须 +1
#     I3  revision 变化后，之前读到的 revision 全部失效
#     I4  加载/新建工程时重置为 1（0 表示「未知」，不当成有效版本）
#
# 为什么是计数器不是内容哈希：Agent 需要知道「我读的东西有没有变」，
# 不是「内容是否等价」。计数器 O(1)，内容哈希要每次算 400KB JSON。
# 代价：撤销回同一状态后 revision 变了 -> Agent 会要求重读。
# 这是**安全侧误报**，可接受。

_PROJ_LOCK = threading.RLock()

# guard 嵌套深度（同线程重入时不必重复置 _proj_locked）
_GUARD_DEPTH = threading.local()


def _owner_key(owner=None):
    """事务所有者的标识（P0-3）。

    显式给了就用它；没给则按「进程 + 线程」派生。

    ## 为什么默认要带线程

    DSH 的写命令都在**主线程队列**里执行，所以主线程派生的 owner 是
    同一个。但 `edit.begin` 也可能从 HTTP 线程直接调（`no_wait` 类命令）。
    带线程名可以天然把这两种情况分开。

    ## 为什么不是"随机 ID"

    随机 ID 会让同一 Agent 的两次 begin 被当成两个 owner，
    嵌套事务就永远不成立（`edit.begin` 里再套一个会报 busy）。
    必须**可复现**才是所有权。
    """
    if owner:
        return str(owner)
    try:
        th = threading.current_thread().name or "main"
    except Exception:
        th = "main"
    return "pid%d/%s" % (os.getpid(), th)


def project_id(wb):
    r"""工程身份（用于幂等键隔离、事务栈隔离、审计标识）。

    ★ 2026-12-18 修（r9 源码评审 P1-4）：**返回规范化绝对路径**，
    不再只用目录 basename。

    原来 `D:/A/第八话` 和 `D:/B/第八话` 都返回 `第八话` ——
    不同工程撞同一个身份，事务隔离和幂等键都会串。

    ## 顺序

    1. 工程内持久化的 `id`（最稳定，重启不变）
    2. 工程目录的规范化绝对路径
    3. 工程名
    4. "" （都不可得）

    ## 为什么用绝对路径而不是 basename

    目录名是用户可改的、可重名的，不是稳定身份。绝对路径在同一台机器上
    唯一。若将来需要跨机器，再引入工程文件里的持久化 UUID（本轮未做）。
    """
    proj = getattr(wb, "proj", None)
    if isinstance(proj, dict):
        pid = proj.get("id")
        if pid:
            return str(pid)
    for attr in ("proj_dir", "proj_path"):
        p = getattr(wb, attr, None)
        if p:
            try:
                ap = os.path.abspath(str(p))
                return os.path.normcase(os.path.normpath(ap)) or ""
            except Exception:
                pass
    proj = getattr(wb, "proj", None)
    if isinstance(proj, dict):
        pid = proj.get("name")
        if pid:
            return str(pid)
    return ""


def reset_revision(wb, value=1):
    """载入/新建工程时重置版本号（I4）。

    为什么是 1 不是 0：0 表示「未知」，不能被当成有效版本参与比较。
    """
    with _PROJ_LOCK:
        try:
            wb._proj_rev = int(value)
        except Exception:
            return 0
        return int(value)


def revision_info(wb):
    """读 revision 详情（`project.revision` 命令的返回体）。"""
    rev = revision(wb)
    out = {
        "revision": rev,
        "project_id": project_id(wb),
        "dirty": False,
        "hist_index": -1,
        "hist_len": 0,
        "locked": bool(getattr(wb, "_proj_locked", False)),
    }
    with contextlib.suppress(Exception):
        out["dirty"] = bool(wb.project_dirty())
    with contextlib.suppress(Exception):
        out["hist_index"] = int(getattr(wb, "_hist_i", -1))
        out["hist_len"] = len(getattr(wb, "_hist", []) or [])
    return out


def _depth():
    try:
        return int(getattr(_GUARD_DEPTH, "n", 0))
    except Exception:
        return 0


def _set_depth(n):
    with contextlib.suppress(Exception):
        _GUARD_DEPTH.n = n


def revision_guard(wb, expected_revision=None, mutator=None):
    """**原子提交**：检查 revision + 执行修改 + 推进，三步不可分。

    参数：
        expected_revision  调用方读到的版本号；None = 不检查（内部调用）
        mutator            无参函数，返回 (ok, msg, data)

    返回：
        (ok, msg, data)
        冲突时 ok=False，msg="revision_conflict"，
        data 带 expected / current / project_id，**且 mutator 不会被执行**

    ## 为什么这样就够（单进程 + 主线程模型）

    危险不是多线程竞争，而是：
      ① 跨请求：Agent 的 check 和 write 是两次独立请求
      ② 主线程内交错：用户事件插在 check 和 write 之间

    这个函数把三步合成一个块，且块内**禁止 processEvents**
    （靠 `_proj_locked` 让 push_history 响亮失败），
    所以「检查时的 revision」一直有效到「写入完成」。
    """
    if not callable(mutator):
        return False, "内部错误：mutator 必须是可调用对象", None

    depth = _depth()
    with _PROJ_LOCK:
        cur = revision(wb)
        if expected_revision is not None:
            try:
                exp = int(expected_revision)
            except (TypeError, ValueError):
                return False, "expected_revision 必须是整数", {
                    "reason": "bad_expected", "current": cur}
            if exp != cur:
                return False, "revision_conflict", {
                    "reason": "revision_conflict",
                    "expected": exp,
                    "current": cur,
                    "project_id": project_id(wb),
                    "hint": "工程已被修改，请重新读取 project.revision 后再试",
                }

        # 进入临界区：标记锁定（最外层才置，重入不重复）
        try:
            if depth == 0:
                wb._proj_locked = True
            _set_depth(depth + 1)
            ok, msg, data = mutator()
        finally:
            _set_depth(depth)
            try:
                if depth == 0:
                    wb._proj_locked = False
            except Exception:
                pass

        if ok:
            rev = bump_revision(wb)
            if isinstance(data, dict):
                data.setdefault("project_revision", rev)
            else:
                data = {"project_revision": rev}
        return bool(ok), msg, data


def note_mutation(wb, label=""):
    """**记录一次已发生的修改**（用于 push_history 等既有入口）。

    与 revision_guard 的分工：
      revision_guard  包住「还没发生」的修改（能拒绝）
      note_mutation   标记「已经发生」的修改（只能记录）

    `push_history` 走这条：它的早退已经保证了「入栈 == 内容变了」，
    所以入栈后就该推进 revision。
    """
    with _PROJ_LOCK:
        return bump_revision(wb)
