# -*- coding: utf-8 -*-
"""验证阶段 4：edit.begin/commit/rollback/status/plan。

核心验证：**edit.plan 必须不改原工程**（这是"预演"的定义）。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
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
    import numpy as np
    import cv2

    host = QWidget()
    host.resize(1000, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_txn")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "b.png")
    a = np.zeros((180, 320, 3), np.uint8)
    a[:, :] = (160, 160, 160)
    cv2.imwrite(img, a)

    def make_proj():
        proj = V.new_project(640, 360, 30.0)
        proj["tracks"] = [
            {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": [{
                 "id": "bg1", "start": 0.0, "dur": 10.0, "src_in": 0.0,
                 "source": {"kind": "image", "path": img, "w": 320,
                            "h": 180},
                 "layout": dict(V.default_layout(), scale=1.0,
                                cover=True)}]},
            {"id": "a1", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ]
        wb.proj = proj
        wb._cur_aid = None
        wb._proj_rev = 0
        app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 74)
    print("① edit.status 初始")
    print("=" * 74)
    make_proj()
    ok, msg, d = run("edit.status")
    check("命令成功", ok, msg)
    print("  in_transaction=%r depth=%r rev=%r"
          % (d.get("in_transaction"), d.get("depth"),
             d.get("project_revision")))
    check("初始不在事务里", d.get("in_transaction") is False)

    print()
    print("=" * 74)
    print("② begin -> 改 -> rollback（工程必须恢复）")
    print("=" * 74)
    ok, msg, d = run("edit.begin", {"label": "测试回滚"})
    check("begin 成功", ok, msg)
    op = d.get("operation_id")
    print("  operation_id=%s depth=%r" % (op, d.get("depth")))
    orig_dur = wb.proj["tracks"][0]["clips"][0]["dur"]
    print("  改前 dur=%.2f" % orig_dur)
    wb.proj["tracks"][0]["clips"][0]["dur"] = 3.0
    wb.proj["tracks"][0]["clips"].append(
        {"id": "extra", "start": 99, "dur": 1})
    app.processEvents()
    ok, msg, d = run("edit.rollback", {"operation_id": op})
    check("rollback 成功", ok, msg)
    print("  msg: %s" % msg)
    cur_dur = wb.proj["tracks"][0]["clips"][0]["dur"]
    n_clips = len(wb.proj["tracks"][0]["clips"])
    print("  回滚后 dur=%.2f  片段数=%d" % (cur_dur, n_clips))
    check("dur 已恢复", abs(cur_dur - orig_dur) < 1e-6,
          "%.2f vs %.2f" % (cur_dur, orig_dur))
    check("多出的片段已被移除", n_clips == 1, "%d" % n_clips)
    check("rev 自增", d.get("project_revision", 0) >= 1,
          "%r" % d.get("project_revision"))

    print()
    print("=" * 74)
    print("③ begin -> 改 -> commit（改动保留 + 进历史）")
    print("=" * 74)
    ok, msg, d = run("edit.begin", {"label": "提交测试"})
    check("begin 成功", ok, msg)
    wb.proj["tracks"][0]["clips"][0]["dur"] = 7.0
    app.processEvents()
    ok, msg, d = run("edit.commit", {"note": "改为 7 秒"})
    check("commit 成功", ok, msg)
    print("  msg: %s" % msg)
    print("  pushed_history=%r elapsed=%rs"
          % (d.get("pushed_history"), d.get("elapsed_sec")))
    check("改动保留", abs(wb.proj["tracks"][0]["clips"][0]["dur"] - 7.0) < 1e-6)
    check("已进历史栈", d.get("pushed_history") is True)

    print()
    print("=" * 74)
    print("④ 幂等键（同 key 重复提交返回首次结果，不重复执行）")
    print("=" * 74)
    ok, msg, d = run("edit.begin", {"label": "幂等测试"})
    wb.proj["tracks"][0]["clips"][0]["dur"] = 8.0
    app.processEvents()
    ok1, msg1, d1 = run("edit.commit", {"idempotency_key": "k-001"})
    check("首次 commit 成功", ok1, msg1)
    rev1 = (d1 or {}).get("project_revision")
    # 网络重试：再开一个事务再提交同 key
    run("edit.begin", {"label": "重试"})
    wb.proj["tracks"][0]["clips"][0]["dur"] = 9.0
    app.processEvents()
    ok2, msg2, d2 = run("edit.commit", {"idempotency_key": "k-001"})
    print("  第二次 msg: %s" % msg2)
    print("  第二次 rev: %r（首次 %r）" % ((d2 or {}).get("project_revision"),
                                          rev1))
    check("幂等命中（msg 里标明）", "幂等" in str(msg2), msg2[:50])
    check("返回的是首次结果（rev 相同）",
          (d2 or {}).get("project_revision") == rev1)
    # 清掉未提交的事务
    run("edit.rollback")

    print()
    print("=" * 74)
    print("⑤ ★ edit.plan 只读预演（不能改原工程）")
    print("=" * 74)
    make_proj()
    before_json = json.dumps(wb.proj, sort_keys=True, ensure_ascii=False)
    steps = [
        {"cmd": "project.new", "args": {"width": 1280, "height": 720}},
    ]
    # 用不破坏结构的步骤：改滤镜 + 切分
    steps = [
        {"cmd": "filter.set", "args": {"clip_id": "bg1",
                                       "params": {"brightness": 0.5}}},
        {"cmd": "clip.rapidcut", "args": {"clip_id": "bg1", "count": 3}},
    ]
    ok, msg, d = run("edit.plan", {"steps": steps})
    check("plan 命令成功", ok, msg)
    print("  msg: %s" % msg)
    print("  steps:")
    for s in d["steps"]:
        print("    [%d] %-16s ok=%-5r %s"
              % (s["i"], s["cmd"], s["ok"], str(s["msg"])[:50]))
    print("  diff: added=%r removed=%r changed=%d"
          % (d["diff"]["added"], d["diff"]["removed"],
             len(d["diff"]["tracks"])))
    print("  summary: %s" % d["summary"])
    after_json = json.dumps(wb.proj, sort_keys=True, ensure_ascii=False)
    check("★ 原工程**未被修改**", before_json == after_json)
    check("diff 报告了改动", len(d["diff"]["tracks"]) > 0
          or d["diff"]["added"] or d["diff"]["removed"])
    check("note 说明是预演", "未改" in str(d.get("note")), str(d.get("note"))[:40])

    print()
    print("=" * 74)
    print("⑥ plan 里的失败步骤要报出来")
    print("=" * 74)
    bad = [
        {"cmd": "filter.set", "args": {"clip_id": "bg1",
                                       "params": {"brightness": 0.6}}},
        {"cmd": "__nope__", "args": {}},
        {"cmd": "filter.set", "args": {"clip_id": "bg1",
                                       "params": {"contrast": 1.5}}},
    ]
    ok, msg, d = run("edit.plan", {"steps": bad})
    print("  msg: %s" % msg)
    check("failed_at 指出第 2 步", d.get("failed_at") == 1,
          "%r" % d.get("failed_at"))
    check("只执行了 2 步（stop_on_error）", d.get("executed") == 2,
          "%r" % d.get("executed"))
    check("第 3 步没执行",
          all(s["i"] < 2 for s in d["steps"]))
    after_json2 = json.dumps(wb.proj, sort_keys=True, ensure_ascii=False)
    check("失败时原工程仍未被修改", before_json == after_json2)

    print()
    print("=" * 74)
    print("⑦ expected_revision 冲突检测")
    print("=" * 74)
    make_proj()
    ok, msg, d = run("edit.begin", {"label": "rev 测试",
                                    "expected_revision": 99})
    check("rev 不符时拒绝", ok is False, msg[:70])
    print("  msg: %s" % msg)
    check("提示里带当前 rev", "rev" in str(msg).lower())

    print()
    print("=" * 74)
    print("⑧ 嵌套事务")
    print("=" * 74)
    make_proj()
    ok1, _m1, d1 = run("edit.begin", {"label": "外层"})
    ok2, _m2, d2 = run("edit.begin", {"label": "内层"})
    print("  外层 depth=%r  内层 depth=%r"
          % ((d1 or {}).get("depth"), (d2 or {}).get("depth")))
    check("嵌套深度 2", (d2 or {}).get("depth") == 2)
    wb.proj["tracks"][0]["clips"][0]["dur"] = 1.0
    ok, msg, d = run("edit.rollback")
    print("  rollback 内层: %s" % msg)
    check("只退一层，还剩 1 层", (d or {}).get("remaining_depth") == 1,
          "%r" % (d or {}).get("remaining_depth"))
    ok, msg, d = run("edit.status")
    check("status 报还在事务里", (d or {}).get("in_transaction") is True)
    run("edit.rollback")   # 清干净

    print()
    print("=" * 74)
    print("⑨ 错误路径")
    print("=" * 74)
    make_proj()
    ok, msg, _ = run("edit.commit")
    check("没事务时 commit 报错", ok is False, msg[:50])
    ok, msg, _ = run("edit.rollback")
    check("没事务时 rollback 报错", ok is False, msg[:50])
    run("edit.begin")   # 开一个
    ok, msg, _ = run("edit.commit", {"operation_id": "__wrong__"})
    check("operation_id 不符报错", ok is False, msg[:60])
    run("edit.rollback")
    ok, msg, _ = run("edit.plan", {"steps": []})
    check("空 steps 报错", ok is False, msg[:40])

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
