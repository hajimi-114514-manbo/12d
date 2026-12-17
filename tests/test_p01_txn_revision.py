# -*- coding: utf-8 -*-
"""P0-1 修复的双向验证：
    ① 事务自己的写入 -> commit 成功（P0-1 报的问题）
    ② 用户在事务期间改工程 -> commit 仍必须拒绝（原来的保护不能丢）
    ③ UI 直接拖动（不经命令）在事务期间 -> 也应算外部修改
"""
import os
import sys

ROOT = r"D:\work\puppet\muppet_studio"
sys.path.insert(0, ROOT)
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

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    def mkwb(tag):
        wb.proj_dir = os.path.join(os.environ.get("TEMP", "."), "_p01b_" + tag)
        os.makedirs(wb.proj_dir, exist_ok=True)
        wb.proj = V.new_project(1280, 720, 30.0)
        wb.proj["tracks"] = [
            {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": [{
                 "id": "bg1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                 "source": {"kind": "image", "path": "x.png",
                            "w": 1280, "h": 720},
                 "layout": dict(V.default_layout(), cover=True)}]},
            {"id": "f1", "kind": "figure", "name": "立绘", "hidden": False,
             "locked": False, "clips": [{
                 "id": "fg1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                 "who": "FIG-爱音",
                 "source": {"kind": "image", "path": "y.png",
                            "w": 400, "h": 900},
                 "layout": dict(V.default_layout())}]},
            {"id": "a1", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ]
        wb._cur_aid = None
        wb._sel_clip = "fg1"
        wb._seed_history()
        ET.reset_for_tests()
        app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 76)
    print("① 事务自己的写入 -> commit 成功（P0-1 本体）")
    print("=" * 76)
    mkwb("a")
    r0 = ET.revision(wb)
    ok, _m, _d = run("edit.begin", {"label": "a", "owner": "A",
                                    "expected_revision": r0})
    check("begin 成功", ok)
    ok1, m1, _ = run("figure.move", {"clip_id": "fg1", "x": 0.42})
    check("figure.move 成功", ok1, str(m1)[:30])
    ok2, m2, _ = run("figure.move", {"clip_id": "fg1", "y": 0.45})
    check("第二次 figure.move 成功", ok2, str(m2)[:30])
    r1 = ET.revision(wb)
    print("  revision: %r -> %r（事务内两次写入）" % (r0, r1))
    check("★ 事务内多次写入后 commit 成功", run("edit.commit",
                                                 {"owner": "A"})[0])

    print()
    print("=" * 76)
    print("② ★★ 用户在事务期间改工程 -> commit 必须仍被拒绝")
    print("=" * 76)
    mkwb("b")
    r0 = ET.revision(wb)
    run("edit.begin", {"label": "b", "owner": "A", "expected_revision": r0})
    run("figure.move", {"clip_id": "fg1", "x": 0.44})
    print("  Agent 写入后 revision = %r" % (ET.revision(wb),))
    # 模拟用户在事务期间改工程：直接改 proj + push_history
    # **不经过 run_command**，所以 mark_cmd 不生效 -> 算外部修改
    wb.proj["dialogue"] = [{"t": 0.0, "who": "user", "text": "用户改动"}]
    wb.push_history()
    app.processEvents()
    r2 = ET.revision(wb)
    print("  用户改动后 revision = %r" % (r2,))
    ok3, m3, d3 = run("edit.commit", {"owner": "A"})
    print("  commit -> ok=%r msg=%s" % (ok3, str(m3)[:44]))
    check("★ 外部修改后 commit 被拒绝", ok3 is False, str(m3)[:40])
    check("★ 错误码 revision_conflict", m3 == "revision_conflict", "%r" % (m3,))
    check("★ 用户改动仍在",
          (wb.proj.get("dialogue") or [{}])[0].get("who") == "user",
          "%r" % ((wb.proj.get("dialogue") or [{}])[0].get("who"),))
    check("回报带 rev_at_begin",
          (d3 or {}).get("rev_at_begin") is not None,
          "%r" % ((d3 or {}).get("rev_at_begin"),))
    ET.reset_for_tests()

    print()
    print("=" * 76)
    print("③ 外部修改后再开新事务 -> 正常可提交")
    print("=" * 76)
    mkwb("c")
    r0 = ET.revision(wb)
    run("edit.begin", {"label": "c1", "owner": "A", "expected_revision": r0})
    run("figure.move", {"clip_id": "fg1", "x": 0.4})
    wb.proj["dialogue"] = [{"t": 0.0, "who": "u", "text": "x"}]
    wb.push_history()
    okc, _mc, _ = run("edit.commit", {"owner": "A"})
    check("第一次 commit 冲突", okc is False)
    # rollback + 重开
    run("edit.rollback", {"owner": "A"})
    r_now = ET.revision(wb)
    okb, _mb, _ = run("edit.begin", {"label": "c2", "owner": "A",
                                     "expected_revision": r_now})
    check("重开事务成功", okb)
    run("figure.move", {"clip_id": "fg1", "x": 0.46})
    okd, md, _ = run("edit.commit", {"owner": "A"})
    check("★ 重开的正常事务能提交", okd, str(md)[:40])

    print()
    print("=" * 76)
    print("④ mark_cmd 深度正确复位（异常路径也不泄漏）")
    print("=" * 76)
    check("初始深度 0", ET._TXN_CMD_DEPTH[0] == 0,
          "%r" % (ET._TXN_CMD_DEPTH[0],))
    run("figure.move", {"clip_id": "nonexistent", "x": 0.1})
    check("命令失败后深度复位", ET._TXN_CMD_DEPTH[0] == 0,
          "%r" % (ET._TXN_CMD_DEPTH[0],))

    print()
    print("=" * 76)
    print("⑤ rev0 / own_rev 语义")
    print("=" * 76)
    mkwb("d")
    r0 = ET.revision(wb)
    run("edit.begin", {"label": "d", "owner": "A", "expected_revision": r0})
    run("figure.move", {"clip_id": "fg1", "x": 0.3})
    run("figure.move", {"clip_id": "fg1", "x": 0.35})
    st = ET.status(wb)
    print("  status: %r" % (st,))
    okE, mE, dE = run("edit.commit", {"owner": "A"})
    check("commit 成功", okE, str(mE)[:30])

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
