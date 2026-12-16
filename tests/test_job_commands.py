# -*- coding: utf-8 -*-
"""P2 门禁：job.list / job.logs / job.get（长任务查询）。

## 要证明什么

① 能列出正在跑的任务（含进度百分比）
② 能读到日志（按 tail / level / since 筛选）
③ 已完成任务标记 ok / 并能从列表消失（active_only）
④ ★ **多任务互不覆盖**（这是 video_export 那个单一快照做不到的）
⑤ 错误处理：缺参 / 不存在 -> 明确报错，不崩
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
    import job_registry as JR
    import time

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 76)
    print("① job_registry 基础操作")
    print("=" * 76)
    JR.clear_finished()
    jid = JR.start("export", "测试任务", total=100)
    check("start 返回 id", bool(jid))
    j = JR.get(jid)
    check("能查到刚建的任务", j is not None)
    check("初始 active", not j.get("finished"))
    check("初始 progress 结构完整",
          all(k in (j.get("progress") or {})
              for k in ("done", "total", "pct", "stage")),
          "%r" % (sorted((j.get("progress") or {}).keys()),))

    JR.update(jid, done=50, total=100, stage="working")
    j = JR.get(jid)
    check("进度更新生效", (j.get("progress") or {}).get("done") == 50,
          "%r" % ((j.get("progress") or {}).get("done"),))
    check("pct 自动算 50%", (j.get("progress") or {}).get("pct") == 50.0,
          "%r" % ((j.get("progress") or {}).get("pct"),))

    JR.log(jid, "第一条日志")
    JR.log(jid, "出错了", "error")
    j = JR.get(jid)
    check("日志写入", len(j.get("log") or []) == 2,
          "%d" % len(j.get("log") or []))

    JR.finish(jid, True, "完成")
    j = JR.get(jid)
    check("finish 标记完成", bool(j.get("finished")))
    check("finish 记 ok=True", j.get("ok") is True)
    check("成功时进度补到 100%",
          (j.get("progress") or {}).get("pct") == 100.0,
          "%r" % ((j.get("progress") or {}).get("pct"),))

    print()
    print("=" * 76)
    print("② ★ 多任务互不覆盖（video_export 单一快照做不到的事）")
    print("=" * 76)
    JR.clear_finished()
    a = JR.start("export", "任务A", total=100)
    b = JR.start("voice_batch", "任务B", total=200)
    c = JR.start("export", "任务C", total=300)
    JR.update(a, done=10, total=100)
    JR.update(b, done=20, total=200)
    JR.update(c, done=30, total=300)
    ja, jb, jc = JR.get(a), JR.get(b), JR.get(c)
    print("  A=%r  B=%r  C=%r" % (
        (ja.get("progress") or {}).get("done"),
        (jb.get("progress") or {}).get("done"),
        (jc.get("progress") or {}).get("done")))
    check("★ A 的进度没被 B/C 覆盖",
          (ja.get("progress") or {}).get("done") == 10)
    check("★ B 的进度没被 A/C 覆盖",
          (jb.get("progress") or {}).get("done") == 20)
    check("★ C 的进度没被 A/B 覆盖",
          (jc.get("progress") or {}).get("done") == 30)
    lst = JR.list_jobs()
    check("列表有 3 个", len(lst) == 3, "%d" % len(lst))
    # 按 kind 筛
    ex = JR.list_jobs(kind="export")
    check("按 kind 筛出 2 个 export", len(ex) == 2, "%d" % len(ex))
    JR.finish(a, True)
    act = JR.list_jobs(active_only=True)
    check("active_only 只剩 2 个", len(act) == 2, "%d" % len(act))

    print()
    print("=" * 76)
    print("③ job.list 命令")
    print("=" * 76)
    ok, msg, d = run("job.list", {})
    print("  ok=%r  msg=%s" % (ok, msg))
    check("命令成功", ok is True)
    d = d or {}
    check("返回 jobs 列表", isinstance(d.get("jobs"), list),
          "%r" % (type(d.get("jobs")),))
    check("带 summary", bool(d.get("summary")), "%r" % (d.get("summary"),))
    j0 = (d.get("jobs") or [{}])[0]
    check("每条带 id/kind/active/progress",
          all(k in j0 for k in ("id", "kind", "active", "progress")),
          "%r" % (sorted(j0.keys())[:8],))
    ok, _m, d2 = run("job.list", {"kind": "export"})
    check("kind 参数生效",
          all(x.get("kind") == "export"
              for x in ((d2 or {}).get("jobs") or [])),
          "%r" % ([x.get("kind") for x in ((d2 or {}).get("jobs") or [])],))
    ok, _m, d3 = run("job.list", {"active_only": True})
    check("active_only 生效",
          all(x.get("active") for x in ((d3 or {}).get("jobs") or [])),
          "%r" % ([x.get("active") for x in ((d3 or {}).get("jobs") or [])],))

    print()
    print("=" * 76)
    print("④ job.logs 命令")
    print("=" * 76)
    JR.clear_finished()
    jl = JR.start("voice_batch", "日志测试", total=10)
    for i in range(20):
        JR.log(jl, "第 %d 条" % i,
               "error" if i % 5 == 0 else "info")
    JR.finish(jl, True, "完成")

    ok, msg, d = run("job.logs", {"job_id": jl})
    print("  ok=%r  msg=%s" % (ok, msg))
    check("命令成功", ok is True)
    d = d or {}
    check("默认返回 50 条以内", (d.get("returned") or 0) <= 50,
          "%d" % (d.get("returned") or 0))
    check("total 是全部条数 20", d.get("total") == 20,
          "%r" % (d.get("total"),))
    logs = d.get("logs") or []
    check("每条日志是 [ts, level, text]",
          all(isinstance(x, list) and len(x) == 3 for x in logs),
          "%r" % (logs[:1],))

    ok, _m, d = run("job.logs", {"job_id": jl, "tail": 5})
    check("tail=5 只返回 5 条", (d or {}).get("returned") == 5,
          "%r" % ((d or {}).get("returned"),))

    ok, _m, d = run("job.logs", {"job_id": jl, "level": "error"})
    errs = (d or {}).get("logs") or []
    print("  level=error -> %d 条" % len(errs))
    check("level 筛选生效",
          all(x[1] == "error" for x in errs) and len(errs) == 4,
          "%d 条" % len(errs))

    # since 筛选
    if logs:
        ts0 = logs[-3][0]
        ok, _m, d = run("job.logs", {"job_id": jl, "since": ts0})
        got = (d or {}).get("logs") or []
        check("since 筛选生效",
              all(float(x[0]) >= float(ts0) for x in got), "%d 条" % len(got))

    print()
    print("=" * 76)
    print("⑤ job.get 命令")
    print("=" * 76)
    ok, msg, d = run("job.get", {"job_id": jl})
    check("命令成功", ok is True, str(msg)[:40])
    d = d or {}
    check("返回 active=False", d.get("active") is False,
          "%r" % (d.get("active"),))
    check("返回 ok=True", d.get("ok") is True, "%r" % (d.get("ok"),))
    check("带日志", len(d.get("log") or []) == 20,
          "%d" % len(d.get("log") or []))

    print()
    print("=" * 76)
    print("⑥ 错误处理")
    print("=" * 76)
    ok, msg, _ = run("job.logs", {})
    check("缺 job_id -> 报错", ok is False, str(msg)[:40])
    check("提示用 job.list 查", "job.list" in str(msg), str(msg)[:50])
    ok, msg, _ = run("job.get", {"job_id": "__nope__"})
    check("不存在的 job -> 报错", ok is False, str(msg)[:40])
    # 不存在的 job 更新不崩
    JR.update("__nope__", done=1)
    JR.log("__nope__", "x")
    JR.finish("__nope__")
    check("对不存在的 job 操作不崩", True)

    print()
    print("=" * 76)
    print("⑦ 容量控制（日志上限 / 已完成清理）")
    print("=" * 76)
    JR.clear_finished()
    jbig = JR.start("export", "大日志", total=1)
    for i in range(JR.LOG_MAX + 100):
        JR.log(jbig, "x%d" % i)
    j = JR.get(jbig)
    n = len(j.get("log") or [])
    print("  写入 %d 条，保留 %d 条" % (JR.LOG_MAX + 100, n))
    check("★ 日志有上限", n == JR.LOG_MAX, "%d" % n)
    check("保留的是最后几条",
          (j.get("log") or [])[-1][2] == "x%d" % (JR.LOG_MAX + 99),
          "%r" % ((j.get("log") or [])[-1][2],))

    JR.clear_finished()
    for i in range(JR.KEEP_DONE + 30):
        jx = JR.start("export", "n%d" % i, total=1)
        JR.finish(jx, True)
    left = len(JR.list_jobs(limit=500))
    print("  完成 %d 个，留下 %d 个" % (JR.KEEP_DONE + 30, left))
    check("★ 已完成任务会被清理", left <= JR.KEEP_DONE + 5,
          "%d" % left)

    print()
    print("=" * 76)
    print("⑧ 深拷贝：改返回值不影响登记表")
    print("=" * 76)
    JR.clear_finished()
    jd = JR.start("export", "拷贝测试", total=10)
    got = JR.get(jd)
    got["progress"]["done"] = 999
    again = JR.get(jd)
    check("★ 改返回值不污染内部状态",
          (again.get("progress") or {}).get("done") == 0,
          "%r" % ((again.get("progress") or {}).get("done"),))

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
