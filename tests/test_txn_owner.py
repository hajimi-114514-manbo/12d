# -*- coding: utf-8 -*-
"""P0-3 门禁：事务所有权 + 幂等键按工程隔离（GPT 审计 ②）。

## 修的两个问题

问题 A：两个 Agent 的事务被当成嵌套
    `_STACK` 全局，判嵌套只看「栈非空」
    -> Agent-B 在 A 的事务里 begin 会被当成 A 的子事务
    -> A 回滚时 B 的也滚掉

问题 B：幂等键跨工程串
    键 = str(key)，不含 project_id
    -> 工程 A 用 "step1"，工程 B 也用 "step1" -> 拿到 A 的结果

## 为什么「不同 owner 直接拒绝」而不是允许并发

允许 A、B 各自持快照同时编辑，后回滚的会把先提交的覆盖掉 ——
这正是 revision 想防的事。所以拒绝，让调用方排队。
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


def clear_stack(ET):
    """清空事务栈（测试之间隔离）。

    ★ P1-2 后：事务栈按工程分，`_STACK` 已不存在，改用
    reset_for_tests() 清掉全部工程的栈（唯一可靠的清理入口）。
    """
    ET.reset_for_tests()

def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import edit_txn as ET

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    wb.proj = V.new_project(640, 360, 30.0)
    wb.proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": []},
        {"id": "a1", "kind": "audio", "name": "音频轨 1",
         "hidden": False, "locked": False, "clips": []},
    ]
    wb._cur_aid = None
    # ★ r8 审计后加：事务 owner 互斥按**工程**隔离，
    # 而 project_id() 在没 proj_dir 时返回 ""。
    # 两个空 id 无法判断是不是同一工程 -> 不互斥
    # （误拒绝未保存的新工程比误放行更糟）。
    # 所以本测试必须给工程身份，否则测的不是真实场景。
    wb.proj_dir = os.path.join(os.environ.get("TEMP", "."), "_txnowner")
    os.makedirs(wb.proj_dir, exist_ok=True)
    wb._seed_history()
    app.processEvents()

    print("=" * 76)
    print("① 同一 owner 可以嵌套（正常用法不能被破坏）")
    print("=" * 76)
    clear_stack(ET)
    ok1, _m1, d1 = ET.begin(wb, "A1", owner="agent-A")
    ok2, _m2, d2 = ET.begin(wb, "A2", owner="agent-A")
    print("  A begin  -> ok=%r owner=%r" % (ok1, (d1 or {}).get("owner")))
    print("  A 再begin -> ok=%r depth=%r" % (ok2, (d2 or {}).get("depth")))
    check("同一 owner 第一层能开", ok1)
    check("同一 owner 第二层能开（嵌套）", ok2)
    check("depth 递增到 2", (d2 or {}).get("depth") == 2,
          "%r" % ((d2 or {}).get("depth"),))
    clear_stack(ET)

    print()
    print("=" * 76)
    print("② ★ 不同 owner 被拒绝（不再被误当嵌套）")
    print("=" * 76)
    okA, _ma, da = ET.begin(wb, "A", owner="agent-A")
    okB, msgB, dB = ET.begin(wb, "B", owner="agent-B")
    print("  A begin -> ok=%r" % (okA,))
    print("  B begin -> ok=%r msg=%r" % (okB, str(msgB)[:40]))
    print("  data: %r" % ({k: v for k, v in (dB or {}).items()
                          if k in ("reason", "current_owner", "your_owner")},))
    check("★ 不同 owner 被拒", okB is False)
    check("★ 错误码是 transaction_busy", msgB == "transaction_busy",
          "%r" % (msgB,))
    check("回报当前 owner", (dB or {}).get("current_owner") == "agent-A",
          "%r" % ((dB or {}).get("current_owner"),))
    check("回报你的 owner", (dB or {}).get("your_owner") == "agent-B",
          "%r" % ((dB or {}).get("your_owner"),))
    check("★ 栈深度没被 B 污染",
          ET.status(wb)[2]["depth"] == 1,
          "%d" % ET.status(wb)[2]["depth"])

    print()
    print("=" * 76)
    print("③ ★★ A 回滚不能滚掉 B 的东西（这是 bug 的实质）")
    print("=" * 76)
    # 让 B 在 A 的事务期间改点东西（模拟真实场景）
    wb.proj["dialogue"] = [{"t": 0.0, "who": "x", "text": "A的"}]
    ET.commit(wb, owner="agent-A")  # P1-1 后：A 的事务必须用 A 的 owner 提交
    okB2, msgB2, dB2 = ET.begin(wb, "B", owner="agent-B")
    print("  A commit 后 B begin -> ok=%r" % (okB2,))
    check("A 提交后 B 能开事务", okB2)
    wb.proj["dialogue"].append({"t": 1.0, "who": "y", "text": "B的"})
    n_before = len(wb.proj["dialogue"])
    ET.rollback(wb, owner="agent-B")  # P1-1 后：B 的事务必须用 B 的 owner 回滚
    n_after = len(wb.proj.get("dialogue") or [])
    print("  B 回滚: dialogue %d -> %d" % (n_before, n_after))
    check("★ B 回滚只影响 B 自己", n_after == 1, "%d" % n_after)
    check("A 的内容还在",
          (wb.proj.get("dialogue") or [{}])[0].get("text") == "A的",
          "%r" % ((wb.proj.get("dialogue") or [{}])[0].get("text"),))
    clear_stack(ET)

    print()
    print("=" * 76)
    print("④ owner 默认值可复现（同一线程两次 begin 视为同一 owner）")
    print("=" * 76)
    clear_stack(ET)
    ok3, _m3, d3 = ET.begin(wb, "x1")
    ok4, _m4, d4 = ET.begin(wb, "x2")
    o3, o4 = (d3 or {}).get("owner"), (d4 or {}).get("owner")
    print("  默认 owner: %r / %r" % (o3, o4))
    check("同一线程默认 owner 相同", o3 == o4 and bool(o3),
          "%r vs %r" % (o3, o4))
    check("默认 owner 能嵌套（不被自己拒绝）", ok3 and ok4)
    clear_stack(ET)

    print()
    print("=" * 76)
    print("⑤ ★ 幂等键按工程隔离")
    print("=" * 76)
    # 清掉历史，避免干扰
    ET._IDEMPOTENT.clear()
    wb.proj_dir = r"C:\temp\_p03\projA"
    pidA = ET.project_id(wb)
    ET.idem_put("step1", True, "A的结果", {"who": "A"}, pidA)
    wb.proj_dir = r"C:\temp\_p03\projB"
    pidB = ET.project_id(wb)
    hitB = ET.idem_get("step1", pidB)
    print("  projA 存 step1；projB 查 step1 -> %r" % (hitB,))
    check("★ 工程 B 查不到 A 的幂等结果", hitB is None)
    ET.idem_put("step1", True, "B的结果", {"who": "B"}, pidB)
    hA = ET.idem_get("step1", pidA)
    hB = ET.idem_get("step1", pidB)
    print("  projA 自己的 -> %r" % ((hA or [None, None, None])[2],))
    print("  projB 自己的 -> %r" % ((hB or [None, None, None])[2],))
    check("工程 A 拿到 A 的结果",
          (hA or [None, None, {}])[2].get("who") == "A",
          "%r" % ((hA or [None, None, {}])[2],))
    check("工程 B 拿到 B 的结果",
          (hB or [None, None, {}])[2].get("who") == "B",
          "%r" % ((hB or [None, None, {}])[2],))
    check("两个工程 ID 不同", pidA != pidB, "%r vs %r" % (pidA, pidB))

    print()
    print("=" * 76)
    print("⑥ 无 project_id 时退化行为安全（不串到有 id 的工程）")
    print("=" * 76)
    ET._IDEMPOTENT.clear()
    ET.idem_put("k9", True, "无工程", {"who": "none"}, "")
    h_none = ET.idem_get("k9", "")
    h_some = ET.idem_get("k9", "projX")
    print("  空 project_id 查自己 -> %r" % ((h_none or [None, None, None])[2],))
    print("  空 project_id 查 projX -> %r" % (h_some,))
    check("空 project_id 能查到自己", h_none is not None)
    check("有 id 的工程查不到空工程的结果", h_some is None)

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
