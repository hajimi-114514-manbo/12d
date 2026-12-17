# -*- coding: utf-8 -*-
"""P1-3（PowerShell 数组包装）+ P3-10（job 终态）门禁。

## P1-3

Agent 用最常见的 PowerShell 工具链必踩：

    @{cmd='figure.move';args=@{keyframes=$kf}} | ConvertTo-Json
    -> {"args":{"keyframes":{"value":[...], "Count":2}}}

报「keyframes 必须是数组」，看着像自己数据格式错，实则传输层多包一层。

**判据必须严** —— 只解「恰好含 value（可带 Count）且 value 是 list」的
字典。多一个键就不动，避免误伤真的想传 {"value": ...} 的调用方。

## P3-10

导出完成后 job 的 status 停在 composing，Agent 靠 status 判终态永远
判不到。现在 start=running / finish 后 done|failed。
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
    import remote_control as RC
    import job_registry as JR

    print("=" * 76)
    print("① ★ P1-3：PowerShell 包装要解，其它不动")
    print("=" * 76)

    u = RC._unwrap_ps_arrays
    cases = [
        ({"value": [1, 2, 3]}, [1, 2, 3], "纯 PS 包装", True),
        ({"value": [1, 2], "Count": 2}, [1, 2], "PS 包装 + Count", True),
        ({"value": []}, [], "空数组包装", True),
        # 以下必须**不**解包
        ({"value": [1], "other": 1}, {"value": [1], "other": 1},
         "多一个键 -> 不动", False),
        ({"value": "notalist"}, {"value": "notalist"},
         "value 非数组 -> 不动", False),
        ({"value": [1], "count": 1}, {"value": [1], "count": 1},
         "小写 count -> 不动（严格）", False),
    ]
    for src, want, label, should_unwrap in cases:
        got = u(src)
        ok = got == want
        check(label, ok, "got=%r" % (got,))
        if should_unwrap:
            check("  ^^ 确实解包了（类型从 dict 变 list）",
                  isinstance(got, list) and not isinstance(src, list))

    print()
    print("=" * 76)
    print("② 嵌套与深度")
    print("=" * 76)
    got = u({"a": {"value": [1, 2]}})
    check("嵌套内层被解包", got == {"a": [1, 2]}, "%r" % (got,))
    got = u({"kf": [{"x": 1}]})
    check("普通数组不被改", got == {"kf": [{"x": 1}]}, "%r" % (got,))
    # 深层递归不应崩
    deep = {"a": {"b": {"c": {"d": {"e": {"f": {"g": 1}}}}}}}
    check("深层嵌套不崩", isinstance(u(deep), dict))
    # 非 dict/list 原样返回
    for v in (1, "s", None, 3.5, True):
        check("标量 %r 原样返回" % (v,), u(v) == v)

    print()
    print("=" * 76)
    print("③ 真命令里生效（模拟 PS 传 keyframes）")
    print("=" * 76)
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    wb.proj_dir = os.path.join(os.environ.get("TEMP", "."), "_p13")
    os.makedirs(wb.proj_dir, exist_ok=True)
    wb.proj = V.new_project(1280, 720, 30.0)
    wb.proj["tracks"] = [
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
    app.processEvents()

    kfs = [{"t": 0, "x": 0.4, "y": 0.5, "scale": 1.0},
           {"t": 1000, "x": 0.45, "y": 0.5, "scale": 1.1}]
    # 模拟 PowerShell 的包装
    wrapped = {"value": kfs, "Count": len(kfs)}
    ok, msg, _ = RC.run_command(wb, "figure.move",
                                {"clip_id": "fg1", "keyframes": wrapped})
    print("  figure.move(keyframes={'value':[...]}) -> ok=%r msg=%s"
          % (ok, str(msg)[:50]))
    check("★ PS 包装的 keyframes 现在能被接受", ok is True,
          str(msg)[:60])

    # 直接传数组也要正常（不能因为加了宽容就坏掉）
    ok2, msg2, _ = RC.run_command(wb, "figure.move",
                                  {"clip_id": "fg1", "keyframes": kfs})
    check("正常数组仍可传", ok2 is True, str(msg2)[:40])

    print()
    print("=" * 76)
    print("④ ★ P3-10：job.status 有终态")
    print("=" * 76)
    JR.clear_finished()
    with JR._LOCK:
        JR.JOBS.clear()

    j1 = JR.start("export", "ok任务", total=10)
    check("start 后 status=running",
          JR.get(j1).get("status") == "running",
          "%r" % (JR.get(j1).get("status"),))
    JR.update(j1, done=5, total=10)
    check("进行中仍是 running",
          JR.get(j1).get("status") == "running")
    JR.finish(j1, True, "完成")
    check("★ finish(ok) -> status=done",
          JR.get(j1).get("status") == "done",
          "%r" % (JR.get(j1).get("status"),))

    j2 = JR.start("export", "坏任务", total=10)
    JR.finish(j2, False, "炸了")
    check("★ finish(fail) -> status=failed",
          JR.get(j2).get("status") == "failed",
          "%r" % (JR.get(j2).get("status"),))

    print()
    print("=" * 76)
    print("⑤ status 能从 job.list / job.get 读到")
    print("=" * 76)
    lst = JR.list_jobs(limit=10)
    sts = {j.get("id"): j.get("status") for j in lst}
    check("list_jobs 带 status", all(s is not None for s in sts.values()),
          "%r" % (sts,))
    got = JR.get(j1)
    check("get 出来的 status 是 done", got.get("status") == "done")

    print()
    print("=" * 76)
    print("⑥ _merge_live 同步终态时也写 status")
    print("=" * 76)
    JR.clear_finished()
    with JR._LOCK:
        JR.JOBS.clear()
    import video_export as VE
    fake = {"path": os.path.join(os.environ.get("TEMP", "."), "x.mp4"),
            "frames_done": 100, "frames_total": 100,
            "completed": True, "ok": True, "msg": "完成"}
    orig = VE.export_progress
    VE.export_progress = lambda: dict(fake)
    try:
        jj = JR.start("export", "同步", total=100,
                      meta={"path": fake["path"]})
        g = JR.get(jj)
        print("  快照 completed -> status=%r finished=%r"
              % (g.get("status"), bool(g.get("finished"))))
        check("★ 从快照同步终态时 status 也更新",
              g.get("status") == "done", "%r" % (g.get("status"),))
    finally:
        VE.export_progress = orig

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
