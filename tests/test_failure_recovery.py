# -*- coding: utf-8 -*-
"""P0-5 补充：Agent 命令执行失败后的恢复能力（用户 P0-05「建立失败恢复测试」）。

## 要证明什么

Agent 拿到一个失败的命令时，必须能回答三件事：

    ① 失败在哪一步（不是笼统的 "失败了"）
    ② 工程状态有没有被破坏（能不能继续用）
    ③ 下一步该怎么做（可操作的提示）

这三条缺任何一条，Agent 都会退化成"盲试"。

## 覆盖的失败类型

    A 参数非法（会被校验拒绝）
    B 目标不存在（clip_id 打错）
    C 冲突（revision 过期 / 事务被占用）
    D 副作用被拒（想在生产命令里做不该做的）
    E 命令内部异常（防崩）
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
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import remote_control as RC
    import edit_txn as ET
    import json

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    wb.proj_dir = r"C:\temp\_p05fail"
    wb.proj = V.new_project(640, 360, 30.0)
    wb.proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": [{
             "id": "bg1", "start": 0.0, "dur": 4.0, "src_in": 0.0,
             "source": {"kind": "image", "path": "x.png",
                        "w": 640, "h": 360},
             "layout": dict(V.default_layout(), cover=True)}]},
        {"id": "a1", "kind": "audio", "name": "音频轨 1",
         "hidden": False, "locked": False, "clips": []},
    ]
    wb._cur_aid = None
    wb._sel_clip = "bg1"
    wb._seed_history()
    app.processEvents()

    def snap():
        return json.dumps(wb.proj, sort_keys=True, default=str)

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 76)
    print("A 参数非法：必须说明「哪个参数」而不是笼统失败")
    print("=" * 76)
    before = snap()
    cases = [
        ("alpha.set 不给值", "alpha.set", {"clip_id": "bg1"}),
        ("filter.set 什么都不给", "filter.set", {"clip_id": "bg1"}),
        ("clip.add 缺 source", "clip.add", {}),
        ("camera.apply 非法 ease", "camera.apply", {"ease": "__nope__"}),
    ]
    for label, cmd, args in cases:
        ok, msg, _d = run(cmd, args)
        print("  %-24s ok=%-5r msg=%s" % (label, ok, str(msg)[:56]))
        check("%s 返回 ok=False" % label, ok is False)
        check("%s 有人话说明（非空）" % label, bool(str(msg).strip()))
    check("★ 全部失败后工程未被破坏", snap() == before)

    print()
    print("=" * 76)
    print("B 目标不存在：必须指出是哪个 id")
    print("=" * 76)
    before = snap()
    ok, msg, _d = run("filter.set",
                      {"clip_id": "__no_such_clip__",
                       "set": {"brightness": 0.5}})
    print("  filter.set 错 clip_id -> ok=%r msg=%s" % (ok, str(msg)[:56]))
    check("★ 目标不存在时 ok=False", ok is False)
    check("★ 错误信息可以定位（含 id 或说明找不到）",
          "no_such_clip" in str(msg) or "找不到" in str(msg)
          or "需要 clip_id" in str(msg), "%r" % (str(msg)[:50],))
    check("工程未被破坏", snap() == before)

    print()
    print("=" * 76)
    print("C 冲突：revision 过期 / 事务被占用（都是可恢复的）")
    print("=" * 76)
    # C1 revision 过期
    ok, _m, info = run("project.revision")
    rev0 = (info or {}).get("revision")
    wb.proj["dialogue"] = [{"t": 0.0, "who": "a", "text": "x"}]
    wb.push_history()
    app.processEvents()
    ok, msg, data = run("edit.begin", {"expected_revision": rev0})
    print("  edit.begin 旧 revision -> ok=%r msg=%s" % (ok, str(msg)[:40]))
    check("C1 revision 冲突被拒", ok is False)
    check("C1 带 current（Agent 能立刻重试）",
          (data or {}).get("current") is not None,
          "%r" % ((data or {}).get("current"),))
    check("C1 带 hint（告诉 Agent 怎么做）",
          bool((data or {}).get("hint")),
          "%r" % ((data or {}).get("hint"),))

    # C2 事务被别的 owner 占用
    ET.reset_for_tests()  # P1-2 后：清掉全部工程的事务栈
    okA, _ma, _da = ET.begin(wb, "A", owner="owner-A")
    okB, msgB, dB = ET.begin(wb, "B", owner="owner-B")
    print("  事务占用 -> B ok=%r msg=%s" % (okB, str(msgB)[:30]))
    check("C2 冲突被拒", okB is False)
    check("C2 带 current_owner", (dB or {}).get("current_owner") == "owner-A",
          "%r" % ((dB or {}).get("current_owner"),))
    check("C2 带 hint", bool((dB or {}).get("hint")))
    ET.reset_for_tests()  # P1-2 后：清掉全部工程的事务栈

    print()
    print("=" * 76)
    print("D 副作用被拒：Agent 想用生产命令时必须得到明确理由")
    print("=" * 76)
    for cmd in ("voice.synth", "export.run", "project.save"):
        ok, msg, data = run("edit.plan",
                            {"steps": [{"cmd": cmd, "args": {}}]})
        st = ((data or {}).get("steps") or [{}])[0]
        print("  %-16s -> ok=%-5r side=%-11r %s"
              % (cmd, ok, st.get("side_effect"),
                 str(st.get("msg"))[:40]))
        check("D %s 被拒" % cmd, ok is False)
        check("D %s 报出副作用类型" % cmd,
              st.get("side_effect") in ("filesystem", "process",
                                        "project_io"),
              "%r" % (st.get("side_effect"),))

    print()
    print("=" * 76)
    print("E 命令内部异常：不能把进程带崩")
    print("=" * 76)
    # 直接调一个会抛的命令包装，看 remote_control 是否兜住
    before = snap()
    ok, msg, _d = run("clip.inspect", {"clip_id": "__nope__"})
    print("  clip.inspect 错 id -> ok=%r msg=%s" % (ok, str(msg)[:50]))
    check("E 不崩（有明确返回）", ok is False)
    check("E 工程未被破坏", snap() == before)

    # 未知命令
    ok, msg, _d = run("__no_such_command__", {})
    print("  未知命令 -> ok=%r msg=%s" % (ok, str(msg)[:50]))
    check("E 未知命令有明确提示",
          "未知" in str(msg) or "不支持" in str(msg), "%r" % (str(msg)[:40],))

    print()
    print("=" * 76)
    print("F ★ 失败后可恢复：同一命令修好参数能立刻成功")
    print("=" * 76)
    ok1, _m1, _d1 = run("filter.set", {"clip_id": "bg1"})       # 失败
    ok2, _m2, d2 = run("filter.set",
                       {"clip_id": "bg1", "set": {"brightness": 0.6}})
    eff = (d2 or {}).get("effect") or {}
    print("  先失败 ok=%r，再修好 ok=%r reached=%r"
          % (ok1, ok2, eff.get("stage_reached")))
    check("★ 修好参数后立即成功", ok1 is False and ok2 is True)
    check("★ 成功后 stages 正常", eff.get("stage_reached") == "applied",
          "%r" % (eff.get("stage_reached"),))

    print()
    print("=" * 76)
    print("G 事务里失败 -> rollback 能完整恢复")
    print("=" * 76)
    ET.reset_for_tests()  # P1-2 后：清掉全部工程的事务栈
    marker = "回滚前的内容"
    wb.proj["dialogue"] = [{"t": 0.0, "who": "a", "text": marker}]
    wb._seed_history()
    before_txn = snap()
    ok, _m, d = ET.begin(wb, "txn", owner="tester")
    if ok:
        wb.proj["dialogue"].append({"t": 1.0, "who": "b", "text": "新增"})
        # 中间再做一个会失败的
        run("filter.set", {"clip_id": "__nope__", "set": {"a": 1}})
        ET.rollback(wb, owner="tester")  # P1-1 后：必须传正确 owner
    after_txn = snap()
    print("  回滚前后一致: %r" % (before_txn == after_txn,))
    check("★ rollback 完整恢复工程", before_txn == after_txn)
    check("★ 回滚后内容正确",
          (wb.proj.get("dialogue") or [{}])[0].get("text") == marker)
    ET.reset_for_tests()  # P1-2 后：清掉全部工程的事务栈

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
