# -*- coding: utf-8 -*-
"""r9 源码评审 P1-1/2/3/4 门禁。

## 评审提出的四条（评审对象 r9 基线 `191d369`）

**P1-1 事务所有权校验可被省略 owner 绕过**
旧实现 `if owner is not None and top_owner and top_owner != me`
—— 不传 owner 时**完全跳过**检查。A 开事务后，B 只要不传 owner
就能提交/回滚。

**P1-2 事务栈没有按工程隔离**
模块级全局 `_STACK = []`，所有工程共用一份。A 工程的层与 B 工程的层
压在同一个栈里，B 的 rollback 会一起回滚 A，status 报的是全局深度。

**P1-3 PlanWorkbench 暴露真实工作台引用**
`object.__setattr__(self, "_source", source)` 存了真实 wb。Python
属性查找：`__dict__` 里有 `_source` 时不走 `__getattr__`，预演命令
一句 `wb._source` 就拿到真实对象，绕过整个隔离边界。

**P1-4 工程身份使用目录 basename，存在碰撞**
`D:/A/第八话` 和 `D:/B/第八话` 都返回 `第八话`，不同工程撞同一个身份，
事务隔离和幂等键都会串。

## 本测试断言

四条各一组反证：**之前能绕过的路径，现在必须被拒**。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name
          + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    import edit_txn as ET
    import edit_plan_context as EPC

    print("=" * 76)
    print("① ★ P1-4：project_id 必须用绝对路径，不只用 basename")
    print("=" * 76)

    class W:
        proj_dir = r"D:\Projects\第八话"

    class W2:
        proj_dir = r"D:\Backup\第八话"

    class W3:
        proj_dir = r"D:\Projects\第八话\sub"

    a = ET.project_id(W())
    b = ET.project_id(W2())
    c = ET.project_id(W3())
    print("  D:\\Projects\\第八话    -> %s" % a)
    print("  D:\\Backup\\第八话       -> %s" % b)
    print("  D:\\Projects\\第八话\\sub -> %s" % c)
    check("★ 同 basename 不同路径 -> 不同身份", a != b,
          "%r vs %r" % (a, b))
    check("★ 子目录与父目录不混淆", c != a, "%r vs %r" % (c, a))
    check("★ 是绝对路径（含盘符）", "d:" in a.lower() or "c:" in a.lower(),
          a[:30])
    # 幂等键按新身份隔离
    class Wid:
        proj_dir = r"D:\A\p1"
        proj = {"id": "myid"}
    check("工程内 id 优先（最稳定）",
          ET.project_id(Wid()) == "myid", ET.project_id(Wid()))

    print()
    print("=" * 76)
    print("② ★ P1-1：不传 owner 不得绕过所有权校验")
    print("=" * 76)
    ET.reset_for_tests()

    class Wb:
        proj_dir = r"D:\p\tx1"
        proj = {"tracks": [], "effects": [], "dialogue": []}
        _proj_rev = 1

    w = Wb()
    ok, m, _ = ET.begin(w, owner="agent-A")
    check("A 开事务成功", ok is True, m)

    ok2, m2, _ = ET.commit(w)  # 不传 owner
    print("  B 不传 owner 提交 -> ok=%r %s" % (ok2, m2))
    check("★ 不传 owner 提交被拒", ok2 is False, m2)
    check("★ 错误码 transaction_owner_mismatch",
          m2 == "transaction_owner_mismatch", m2)

    ok3, m3, _ = ET.rollback(w)  # 不传 owner
    print("  B 不传 owner 回滚 -> ok=%r %s" % (ok3, m3))
    check("★ 不传 owner 回滚被拒", ok3 is False, m3)
    check("★ 回滚错误码",
          m3 == "transaction_owner_mismatch", m3)

    # 传错 owner 也要拒
    ok4, m4, _ = ET.commit(w, owner="agent-C")
    check("★ 传错误 owner 被拒", ok4 is False, m4)

    # 正确 owner 能过
    ok5, m5, _ = ET.commit(w, owner="agent-A")
    check("★ 正确 owner 能提交", ok5 is True, m5)
    ET.reset_for_tests()

    print()
    print("=" * 76)
    print("③ ★ P1-2：事务栈按工程隔离")
    print("=" * 76)
    ET.reset_for_tests()

    class Wp:
        def __init__(s, p):
            s.proj_dir = p
            s.proj = {"tracks": [], "effects": [], "dialogue": []}
            s._proj_rev = 1

    wa = Wp(r"D:\a\proj")
    wb = Wp(r"D:\b\proj")
    ET.begin(wa, owner="A1")
    ET.begin(wb, owner="B1")
    dA = ET.status(wa)[2]["depth"]
    dB = ET.status(wb)[2]["depth"]
    print("  A 层=%d  B 层=%d（各自 1，不互相叠加）" % (dA, dB))
    check("★ 各自独立 1 层", dA == 1 and dB == 1, "A=%d B=%d" % (dA, dB))

    # B 回滚不应影响 A
    ET.rollback(wb, owner="B1")
    afterA = ET.status(wa)[2]["depth"]
    print("  回滚 B 后 A 还剩=%d（应仍为 1）" % afterA)
    check("★ B 回滚不影响 A", afterA == 1, "%d" % afterA)

    # A 仍可正常提交
    okA, mA, _ = ET.commit(wa, owner="A1")
    check("★ A 仍能提交", okA is True, mA)

    # 嵌套在同一工程内成立
    ET.reset_for_tests()
    a2 = Wp(r"D:\c\proj")
    ok1, _m1, _ = ET.begin(a2, owner="X")
    ok2, _m2, _ = ET.begin(a2, owner="X")   # 同 owner 同工程 = 嵌套
    check("★ 同工程同 owner 嵌套成立", ok2 is True)
    ET.rollback(a2, owner="X")
    ET.rollback(a2, owner="X")
    ET.reset_for_tests()

    print()
    print("=" * 76)
    print("④ ★ P1-3：PlanWorkbench 不得暴露真实工作台")
    print("=" * 76)

    class RealWB:
        proj = {"tracks": [], "dialogue": []}
        _proj_rev = 3
        _t = 1.5
        _sel_clip = "c1"

        def push_history(self):
            raise AssertionError("真实 push_history 被调用！")

        def _after_edit(self):
            raise AssertionError("真实 _after_edit 被调用！")

    real = RealWB()
    sb = EPC.PlanWorkbench(real, real.proj)

    # 读 _source 必须失败
    try:
        got = sb._source
        check("★ 读 _source 被拒绝", False,
              "拿到 %r" % (got,))
    except EPC.PlanIsolationError:
        check("★ 读 _source 被拒绝", True)

    # 代理不得持有真实对象
    check("★ 代理没有 _source 属性",
          "_source" not in object.__getattribute__(sb, "__dict__"),
          "keys=%r" % (list(object.__getattribute__(sb, "__dict__").keys()),))

    # 标量仍能读到（不破坏功能）
    check("★ 标量属性仍可读（_t）", sb._t == 1.5, "%r" % (sb._t,))
    check("★ 标量属性仍可读（_sel_clip）",
          sb._sel_clip == "c1", "%r" % (sb._sel_clip,))

    # UI 回调仍然是 no-op
    try:
        sb._after_edit()
        sb.timeline.refresh()
        sb.render_frame(1.0)
        sb.push_history()
        check("★ UI 回调不碰真实对象", True)
    except AssertionError as e:
        check("★ UI 回调不碰真实对象", False, str(e))

    # 危险方法仍 fail-closed
    for bad in ("_apply_transition", "_export_worker", "_sources"):
        try:
            getattr(sb, bad)
            check("★ %s 被拦截" % bad, False, "未拦截")
        except EPC.PlanIsolationError:
            check("★ %s 被拦截" % bad, True)

    # 真实对象从未被修改
    check("★ 真实 proj 未被改",
          real.proj == {"tracks": [], "dialogue": []},
          "%r" % (real.proj,))

    print()
    print("=" * 76)
    print("⑤ ★ P0 回归：事务内自己的写入仍能提交（不因 P1 修复而回归）")
    print("=" * 76)
    ET.reset_for_tests()

    class Wc:
        proj_dir = r"D:\p\p0"
        proj = {"tracks": [], "effects": [], "dialogue": []}
        _proj_rev = 1

    wc = Wc()
    ok, _m, _ = ET.begin(wc, owner="A", expected_revision=1)
    check("begin 成功", ok)
    # 事务内命令推进 revision
    ET.mark_cmd(enter=True)
    wc.proj["dialogue"].append({"who": "u", "text": "t"})
    ET.note_mutation(wc)
    ET.mark_cmd(enter=False)
    okc, mc, _ = ET.commit(wc, owner="A")
    check("★ 事务内写入后 commit 成功", okc is True, mc)

    # 外部修改仍被拒
    ET.reset_for_tests()
    wc2 = Wc()
    ET.begin(wc2, owner="A")
    ET.mark_cmd(enter=True)
    ET.note_mutation(wc2)
    ET.mark_cmd(enter=False)
    wc2.proj["effects"] = [{"t": 0}]   # 外部直接改，不在 mark_cmd 内
    ET.note_mutation(wc2)
    ok2, m2, _ = ET.commit(wc2, owner="A")
    check("★ 外部修改后 commit 仍被拒", ok2 is False, m2)
    check("★ 错误码 revision_conflict",
          m2 == "revision_conflict", m2)
    ET.reset_for_tests()

    print()
    if FAILS:
        print("失败 %d 项:" % len(FAILS))
        for f in FAILS:
            print("  - " + f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
