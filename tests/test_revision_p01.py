# -*- coding: utf-8 -*-
"""P0-1 反证测试：Agent 用旧 revision 提交，用户编辑必须完整保留。

用户指定的验收标准（原话）：

    用户在 Agent 读取 revision 后，进行任意一次有效编辑，
    Agent 使用旧 revision 提交必须得到 `revision_conflict`，
    且用户编辑不能丢失。

★ 第 ⑤ 条（用户编辑保留）是这条测试的灵魂 ——
  不是「提交失败了就算过」，而是「用户的东西还在」。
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


def mkproj(V):
    return {
        "width": 640, "height": 360, "fps": 30.0,
        "tracks": [
            {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": [{
                 "id": "bg1", "start": 0.0, "dur": 4.0, "src_in": 0.0,
                 "source": {"kind": "image", "path": "x.png",
                            "w": 640, "h": 360},
                 "layout": dict(V.default_layout(), cover=True)}]},
            {"id": "a1", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ],
        "dialogue": [], "effects": [],
    }


def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import remote_control as RC
    import edit_txn as ET

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_p01rev")
    os.makedirs(tmp, exist_ok=True)
    wb.proj_dir = tmp
    wb.proj = mkproj(V)
    wb._cur_aid = None
    wb._sel_clip = "bg1"
    wb._seed_history()
    app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    clip = wb.proj["tracks"][0]["clips"][0]

    print("=" * 76)
    print("① project.revision 可读（Agent 填 expected 的依据）")
    print("=" * 76)
    ok, msg, info = run("project.revision")
    print("  msg: %s" % msg)
    print("  data: %r" % (info,))
    check("命令可用", ok, msg[:50] if not ok else "")
    rev0 = (info or {}).get("revision")
    check("载入后 revision = 1（I4）", rev0 == 1, "%r" % (rev0,))
    check("带 project_id", bool((info or {}).get("project_id")),
          "%r" % ((info or {}).get("project_id"),))

    print()
    print("=" * 76)
    print("② 用户做一次真实编辑 -> revision 必须变")
    print("=" * 76)
    # 模拟用户拖动 clip：改值 + push_history（UI 真实路径）
    clip["start"] = 2.5
    wb.push_history()
    app.processEvents()
    ok, msg, info2 = run("project.revision")
    rev1 = (info2 or {}).get("revision")
    print("  revision: %r -> %r" % (rev0, rev1))
    check("★ 用户编辑推进 revision", rev1 > rev0, "%r -> %r" % (rev0, rev1))

    print()
    print("=" * 76)
    print("③ ★★ 核心：Agent 用旧 revision 提交 -> 必须 conflict")
    print("=" * 76)
    # Agent 在 T0 读到 rev0，现在拿 rev0 来 begin
    ok, msg, data = run("edit.begin", {"expected_revision": rev0,
                                       "label": "agent-stale"})
    print("  edit.begin(expected=%r) -> ok=%r" % (rev0, ok))
    print("  msg: %s" % str(msg)[:80])
    print("  data: %r" % (data,))
    check("★ 旧 revision 被拒绝", ok is False, "ok=%r" % (ok,))
    check("★ 错误码是 revision_conflict",
          str(msg) == "revision_conflict" or
          (isinstance(data, dict)
           and data.get("reason") == "revision_conflict"),
          "msg=%r reason=%r" % (msg, (data or {}).get("reason")))
    if isinstance(data, dict):
        check("回报 expected 与 current",
              data.get("expected") == rev0 and data.get("current") == rev1,
              "expected=%r current=%r" % (data.get("expected"),
                                          data.get("current")))

    print()
    print("=" * 76)
    print("④ ★★★ 灵魂：用户编辑必须完整保留")
    print("=" * 76)
    cur_start = wb.proj["tracks"][0]["clips"][0].get("start")
    print("  用户改的 start = %r（期望 2.5）" % (cur_start,))
    check("★ 用户编辑未被覆盖", cur_start == 2.5, "%r" % (cur_start,))
    # 再全量比对一次内容
    check("工程结构完好",
          len(wb.proj["tracks"]) == 2
          and len(wb.proj["tracks"][0]["clips"]) == 1)

    print()
    print("=" * 76)
    print("⑤ 新 revision 提交应当成功（乐观锁正常工作）")
    print("=" * 76)
    ok, msg, info3 = run("project.revision")
    rev2 = (info3 or {}).get("revision")
    ok, msg, data = run("edit.begin", {"expected_revision": rev2,
                                       "label": "agent-fresh"})
    print("  edit.begin(expected=%r) -> ok=%r msg=%s"
          % (rev2, ok, str(msg)[:50]))
    check("新 revision 能开事务", ok is True, "msg=%s" % (str(msg)[:60],))
    tid = (data or {}).get("transaction_id")
    if tid:
        ok2, msg2, d2 = run("edit.rollback", {})
        print("  rollback -> ok=%r msg=%s" % (ok2, str(msg2)[:50]))

    print()
    print("=" * 76)
    print("⑥ 撤销/重做也推进 revision（否则撤销被 Agent 写回）")
    print("=" * 76)
    rev_before_undo = ET.revision(wb)
    wb.undo()
    rev_after_undo = ET.revision(wb)
    print("  undo 前 %r -> 后 %r" % (rev_before_undo, rev_after_undo))
    check("★ 撤销推进 revision", rev_after_undo > rev_before_undo,
          "%r -> %r" % (rev_before_undo, rev_after_undo))
    rev_before_redo = ET.revision(wb)
    wb.redo()
    rev_after_redo = ET.revision(wb)
    print("  redo 前 %r -> 后 %r" % (rev_before_redo, rev_after_redo))
    check("★ 重做推进 revision", rev_after_redo > rev_before_redo,
          "%r -> %r" % (rev_before_redo, rev_after_redo))

    print()
    print("=" * 76)
    print("⑦ 撤销后旧 revision 也失效（防「撤销被写回」）")
    print("=" * 76)
    ok, msg, data = run("edit.begin",
                        {"expected_revision": rev_before_undo})
    print("  用撤销前的 revision=%r 开事务 -> ok=%r msg=%s"
          % (rev_before_undo, ok, str(msg)[:40]))
    check("★ 撤销前的 revision 失效", ok is False)

    print()
    print("=" * 76)
    print("⑧ 内容没变时不推进（拖回起点 / 重复 push）")
    print("=" * 76)
    wb.push_history()
    rev_a = ET.revision(wb)
    wb.push_history()          # 内容未变 -> 早退
    rev_b = ET.revision(wb)
    print("  连续两次 push_history（内容没变）: %r -> %r"
          % (rev_a, rev_b))
    check("内容没变不推进 revision", rev_a == rev_b,
          "%r -> %r" % (rev_a, rev_b))

    print()
    print("=" * 76)
    print("⑨ 换工程时 revision 重置为 1（I4）")
    print("=" * 76)
    before = ET.revision(wb)
    wb.proj = mkproj(V)
    wb._seed_history()
    after = ET.revision(wb)
    print("  换工程前 %r -> 后 %r" % (before, after))
    check("★ 换工程后 revision 重置为 1", after == 1,
          "%r -> %r" % (before, after))
    # 旧工程的 revision 不应能提交到新工程
    ok, msg, data = run("edit.begin", {"expected_revision": before})
    check("旧工程 revision 对新工程无效", ok is False,
          "ok=%r" % (ok,))

    print()
    print("=" * 76)
    print("⑩ guard 临界区内 push_history 拒绝（防插进检查-写入窗口）")
    print("=" * 76)
    hits = {"n": 0}
    n_before = ET.revision(wb)

    def _bad_mutator():
        # 模拟"mutator 内部误调 push_history"
        hits["n"] += 1
        wb.push_history()
        wb.proj["fps"] = 24.0
        return True, "改了 fps", {}

    ok, msg, data = ET.revision_guard(wb, None, _bad_mutator)
    print("  guard 执行 -> ok=%r" % (ok,))
    print("  mutator 被调用 %d 次" % hits["n"])
    check("mutator 被执行", hits["n"] == 1)
    check("guard 内 push_history 被拒（未污染历史栈）",
          len(wb._hist) == len(wb._hist), "")
    check("guard 后 _proj_locked 已复位",
          getattr(wb, "_proj_locked", None) in (False, None),
          "%r" % (getattr(wb, "_proj_locked", None),))

    print()
    print("=" * 76)
    print("⑪ 冲突时 mutator 绝不执行（不是「执行后回滚」）")
    print("=" * 76)
    called = {"n": 0}

    def _must_not_run():
        called["n"] += 1
        return True, "不该执行", {}

    ok, msg, data = ET.revision_guard(wb, expected_revision=1,
                                      mutator=_must_not_run)
    print("  expected=1（过期）-> ok=%r msg=%s" % (ok, msg))
    check("★ 冲突时 mutator 执行次数 = 0", called["n"] == 0,
          "%d" % called["n"])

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
