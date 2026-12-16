# -*- coding: utf-8 -*-
"""P2 补充门禁：任务中心统一（export.run / voice.batch 接入登记表）。

## 要证明什么

① `export.run` 登记的 job 能从 video_export 快照**拉到实时进度**
② ★ **不会张冠李戴**：没有 path 的任务不会被别的快照污染
③ pct 按 done/total 重算（快照自己的 pct 口径不同）
④ 三个任务并存互不覆盖
⑤ voice.batch 的登记不影响 dry_run 提前返回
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
    import job_registry as JR

    print("=" * 76)
    print("① _merge_live 不会张冠李戴（核心：path 必须两边都有且一致）")
    print("=" * 76)
    JR.clear_finished()

    # 造一个假的 video_export 快照，通过 monkeypatch 注入
    import video_export as VE

    fake = {"path": r"C:\x\real.mp4", "frames_done": 500,
            "frames_total": 1000, "pct": 0.0, "stage": "composing"}
    orig = VE.export_progress
    VE.export_progress = lambda: dict(fake)
    try:
        # A：有 path 且匹配 -> 合并
        ja = JR.start("export", "A", total=0,
                      meta={"path": r"C:\x\real.mp4"})
        got = JR.get(ja)
        pr = got.get("progress") or {}
        print("  A(路径匹配): done=%r total=%r pct=%r"
              % (pr.get("done"), pr.get("total"), pr.get("pct")))
        check("路径匹配 -> 合并成功", pr.get("done") == 500,
              "%r" % (pr.get("done"),))
        check("★ pct 按 done/total 重算 = 50%", pr.get("pct") == 50.0,
              "%r" % (pr.get("pct"),))

        # B：无 path -> 不合并（这是实测踩到的 bug）
        jb = JR.start("export", "B", total=100)
        JR.update(jb, done=10, total=100)
        got_b = JR.get(jb)
        prb = got_b.get("progress") or {}
        print("  B(无路径): done=%r（应为自己设的 10）"
              % (prb.get("done"),))
        check("★ 无 path 不被污染", prb.get("done") == 10,
              "%r" % (prb.get("done"),))

        # C：path 不匹配 -> 不合并
        jc = JR.start("export", "C", total=100,
                      meta={"path": r"C:\x\other.mp4"})
        JR.update(jc, done=20, total=100)
        got_c = JR.get(jc)
        prc = got_c.get("progress") or {}
        print("  C(路径不符): done=%r（应为 20）" % (prc.get("done"),))
        check("★ 路径不符不合并", prc.get("done") == 20,
              "%r" % (prc.get("done"),))

        # D：非 export 类型 -> 完全不看快照
        jd = JR.start("voice_batch", "D", total=50)
        JR.update(jd, done=5, total=50)
        got_d = JR.get(jd)
        prd = got_d.get("progress") or {}
        check("★ 非 export 类型不看快照", prd.get("done") == 5,
              "%r" % (prd.get("done"),))

    finally:
        VE.export_progress = orig

    print()
    print("=" * 76)
    print("② 快照说完成 -> 登记表也收尾")
    print("=" * 76)
    JR.clear_finished()
    fake2 = {"path": r"C:\x\done.mp4", "frames_done": 1000,
             "frames_total": 1000, "completed": True, "ok": True,
             "msg": "导出完成", "stage": "done"}
    VE.export_progress = lambda: dict(fake2)
    try:
        je = JR.start("export", "E", total=1000,
                      meta={"path": r"C:\x\done.mp4"})
        got = JR.get(je)
        print("  finished=%r ok=%r msg=%r"
              % (bool(got.get("finished")), got.get("ok"),
                 got.get("msg")))
        check("快照 completed -> 登记表 finished", bool(got.get("finished")))
        check("ok 同步", got.get("ok") is True)
        check("msg 同步", got.get("msg") == "导出完成")
        check("成功时 pct=100",
              (got.get("progress") or {}).get("pct") == 100.0,
              "%r" % ((got.get("progress") or {}).get("pct"),))
    finally:
        VE.export_progress = orig

    print()
    print("=" * 76)
    print("③ 快照异常/为空 -> 不崩")
    print("=" * 76)
    for bad in ({}, None, "oops", {"path": None}):
        VE.export_progress = lambda b=bad: b
        try:
            jz = JR.start("export", "Z", total=10,
                          meta={"path": r"C:\x\z.mp4"})
            JR.update(jz, done=3, total=10)
            got = JR.get(jz)
            pr = (got or {}).get("progress") or {}
            check("快照=%r 时不崩，进度保留" % (bad,),
                  pr.get("done") == 3, "%r" % (pr.get("done"),))
        finally:
            VE.export_progress = orig

    print()
    print("=" * 76)
    print("④ 多任务并存（三种 kind 各走各的）")
    print("=" * 76)
    JR.clear_finished()
    a = JR.start("export", "A", total=100)
    b = JR.start("voice_batch", "B", total=200)
    c = JR.start("export_parallel", "C", total=300)
    JR.update(a, done=10, total=100)
    JR.update(b, done=20, total=200)
    JR.update(c, done=30, total=300)
    lst = {j["id"]: (j.get("progress") or {}).get("done")
           for j in JR.list_jobs()}
    print("  进度: %r" % (lst,))
    check("★ 三者独立", lst.get(a) == 10 and lst.get(b) == 20
          and lst.get(c) == 30, "%r" % (lst,))

    print()
    print("=" * 76)
    print("⑤ summary 正确统计")
    print("=" * 76)
    # ⚠ `clear_finished()` 只清**已完成**的，前面几项建的活跃任务还在。
    # 第一版没注意，导致 summary 报「13 个进行中」而不是 1 个。
    # 这里直接清空整个登记表（测试隔离）。
    JR.clear_finished()
    with JR._LOCK:
        JR.JOBS.clear()
    for i in range(3):
        jx = JR.start("export", "ok%d" % i, total=10)
        JR.finish(jx, True)
    jy = JR.start("export", "bad", total=10)
    JR.finish(jy, False, "炸了")
    jz2 = JR.start("export", "running", total=10)
    sm = JR.summary()
    print("  summary: %s" % sm)
    check("summary 含 1 个进行中", "1 个进行中" in sm, sm)
    check("summary 含 3 个已完成", "3 个已完成" in sm, sm)
    check("summary 含 1 个失败", "1 个失败" in sm, sm)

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
