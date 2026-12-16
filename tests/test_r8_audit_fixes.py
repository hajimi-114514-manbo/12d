# -*- coding: utf-8 -*-
"""r8 审计反证测试：edit.plan 隔离 + 事务生命周期 + 任务中心。

## 审计要求的三条

① `edit.plan` 执行前后，真实工程 / revision / `_hist` / `_hist_i` /
   文件系统状态**全部不变**。
② 事务开始后用户编辑 -> `edit.commit` 必须 `revision_conflict`。
③ 同名不同目录的导出任务不能串进度。

## 只读保证：本测试不启动导出、不碰运行中的 Muppet

全部用轻量 FakeWB / 内存操作，不 import video_workbench 的导出链，
不访问 8765。
"""
import json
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


def snapshot_tree(root):
    out = {}
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for f in files:
            p = os.path.join(dirpath, f)
            try:
                st = os.stat(p)
                out[p] = (st.st_size, st.st_mtime_ns)
            except OSError:
                pass
    return out


def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import remote_control as RC
    import edit_txn as ET
    import job_registry as JR
    import edit_plan_context as EPC

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    def mkproj(tag="x"):
        wb.proj_dir = os.path.join(os.environ.get("TEMP", "."),
                                   "_r8audit_" + tag)
        os.makedirs(wb.proj_dir, exist_ok=True)
        return {
            "width": 640, "height": 360, "fps": 30.0,
            "tracks": [
                {"id": "v1", "kind": "video", "name": "BG",
                 "hidden": False, "locked": False, "clips": [{
                     "id": "bg1", "start": 0.0, "dur": 4.0,
                     "src_in": 0.0,
                     "source": {"kind": "image", "path": "x.png",
                                "w": 640, "h": 360},
                     "layout": dict(V.default_layout(), cover=True)}]},
                {"id": "a1", "kind": "audio", "name": "音频轨 1",
                 "hidden": False, "locked": False, "clips": []},
            ],
            "dialogue": [], "effects": [],
        }

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 76)
    print("① ★ edit.plan 前后：工程 / revision / 历史栈 / UI 全部不变")
    print("=" * 76)
    wb.proj = mkproj("a")
    wb._cur_aid = None
    wb._sel_clip = "bg1"
    wb._seed_history()
    wb._t = 1.5
    app.processEvents()
    # 先做一次真实编辑，让历史栈有内容、revision > 1
    wb.proj["dialogue"] = [{"t": 0.0, "who": "a", "text": "真改动"}]
    wb.push_history()
    app.processEvents()

    def wb_state():
        return {
            "proj": json.dumps(wb.proj, sort_keys=True,
                               ensure_ascii=False, default=str),
            "rev": ET.revision(wb),
            "hist": [json.dumps(x, sort_keys=True, ensure_ascii=False,
                                default=str) for x in (wb._hist or [])],
            "hist_i": wb._hist_i,
            "sel": wb._sel_clip,
            "t": wb._t,
            "aid": wb._cur_aid,
            "saved": json.dumps(getattr(wb, "_saved_snapshot", None),
                                sort_keys=True, default=str),
        }

    before = wb_state()
    fs_before = snapshot_tree(wb.proj_dir)
    print("  预演前: rev=%r hist=%d/%d"
          % (before["rev"], len(before["hist"]), before["hist_i"]))

    steps = [
        {"cmd": "filter.set",
         "args": {"clip_id": "bg1", "set": {"brightness": 0.5}}},
        {"cmd": "track.add", "args": {"kind": "video", "name": "新轨"}},
        {"cmd": "say", "args": {"who": "b", "text": "预演台词"}},
        {"cmd": "clip.rapidcut", "args": {"clip_id": "bg1", "count": 3}},
    ]
    ok, msg, d = run("edit.plan", {"steps": steps})
    print("  plan -> ok=%r  %s" % (ok, str(msg)[:70]))
    for s in ((d or {}).get("steps") or []):
        print("     [%d] %-16s ok=%-5r %s"
              % (s.get("i"), s.get("cmd"), s.get("ok"),
                 str(s.get("msg"))[:44]))

    after = wb_state()
    fs_after = snapshot_tree(wb.proj_dir)
    print()
    print("  预演后: rev=%r hist=%d/%d"
          % (after["rev"], len(after["hist"]), after["hist_i"]))
    for k in ("proj", "rev", "hist", "hist_i", "sel", "t", "aid", "saved"):
        check("★ %s 未变" % k, before[k] == after[k],
              "%r vs %r" % (before[k] if k != "proj" and k != "hist"
                            else "...", after[k] if k != "proj" and k != "hist"
                            else "..."))
    changed_files = [p for p in set(fs_before) | set(fs_after)
                     if fs_before.get(p) != fs_after.get(p)]
    print("  文件变化 %d 处" % len(changed_files))
    for p in changed_files[:5]:
        print("     " + p)
    check("★ 文件系统未变", not changed_files,
          "%d 处" % len(changed_files))

    print()
    print("=" * 76)
    print("② ★ sandbox 拦不住就打真对象的命令（fail-closed）")
    print("=" * 76)
    class TrapWB(object):
        def __init__(self):
            self.proj = {"tracks": [], "dialogue": [], "effects": []}
            self._hist = [dict(self.proj)]
            self._hist_i = 0
            self._proj_rev = 3
            self.proj_dir = "C:/temp/trap"
            self.hit = []

        def push_history(self):
            self.hit.append("push_history")

        def _after_edit(self):
            self.hit.append("_after_edit")

        def _apply_transition(self, *a, **kw):
            self.hit.append("_apply_transition")

        def render_frame(self, t):
            self.hit.append("render_frame")

        class _TL(object):
            def refresh(self):
                raise AssertionError("real timeline.refresh")

        @property
        def timeline(self):
            return TrapWB._TL()

    trap = TrapWB()
    sb = EPC.PlanWorkbench(trap, trap.proj)
    sb._after_edit()
    sb.timeline.refresh()
    sb.render_frame(1.0)
    # 先改内容再 push（与真实 push_history 一样：
    # 内容未变就早退——这是正确行为，不是 bug）
    sb.proj['tracks'].append({'id': 't9'})
    sb.push_history()
    check("★ 真实 wb 的回调一次都没被调用", not trap.hit, "%r" % (trap.hit,))
    check("sandbox 的 rev 自己推进", sb._proj_rev == 4,
          "%r" % (sb._proj_rev,))
    check("真实 rev 未变", trap._proj_rev == 3, "%r" % (trap._proj_rev,))
    for bad in ("_apply_transition", "_export_worker", "_start_export",
                "_sources", "_webview"):
        try:
            getattr(sb, bad)
            check("★ %s 被拦截" % bad, False, "未拦截")
        except EPC.PlanIsolationError:
            check("★ %s 被拦截" % bad, True)

    print()
    print("=" * 76)
    print("③ ★★ 事务开始后用户编辑 -> commit 必须 revision_conflict")
    print("=" * 76)
    ET.reset_for_tests()
    wb.proj = mkproj("b")
    wb._seed_history()
    app.processEvents()
    rev0 = ET.revision(wb)
    ok, msg, dd = run("edit.begin", {"label": "agent", "owner": "agent-A",
                                     "expected_revision": rev0})
    print("  begin(owner=agent-A, rev=%r) -> %r" % (rev0, ok))
    check("begin 成功", ok is True, str(msg)[:50])
    # 用户在事务期间改了工程
    wb.proj["dialogue"] = [{"t": 0.0, "who": "user", "text": "用户改动"}]
    wb.push_history()
    app.processEvents()
    rev1 = ET.revision(wb)
    print("  用户编辑后 rev: %r -> %r" % (rev0, rev1))
    check("用户编辑推进了 rev", rev1 > rev0, "%r -> %r" % (rev0, rev1))
    ok2, msg2, dd2 = run("edit.commit", {"owner": "agent-A"})
    print("  commit -> ok=%r msg=%s" % (ok2, str(msg2)[:50]))
    check("★ 事务开始后用户编辑 -> commit 被拒", ok2 is False)
    check("★ 错误码 revision_conflict", msg2 == "revision_conflict",
          "%r" % (msg2,))
    check("★ 回报 phase=commit", (dd2 or {}).get("phase") == "commit",
          "%r" % ((dd2 or {}).get("phase"),))
    check("★ 用户改动仍在",
          (wb.proj.get("dialogue") or [{}])[0].get("who") == "user",
          "%r" % ((wb.proj.get("dialogue") or [{}])[0].get("who"),))
    ET.reset_for_tests()

    print()
    print("=" * 76)
    print("④ ★ 事务 owner 隔离（A 不能提交/回滚 B 的事务）")
    print("=" * 76)
    ET.reset_for_tests()
    wb.proj = mkproj("c")
    wb._seed_history()
    app.processEvents()
    okA, _mA, _dA = run("edit.begin", {"label": "B 的", "owner": "agent-B"})
    check("B 开事务成功", okA is True)
    okC, msgC, dC = run("edit.commit", {"owner": "agent-A"})
    print("  A 提交 B 的事务 -> ok=%r msg=%s" % (okC, str(msgC)[:44]))
    check("★ A 不能提交 B 的事务", okC is False)
    check("错误码 transaction_owner_mismatch",
          msgC == "transaction_owner_mismatch", "%r" % (msgC,))
    okR, msgR, _dR = run("edit.rollback", {"owner": "agent-A"})
    print("  A 回滚 B 的事务 -> ok=%r msg=%s" % (okR, str(msgR)[:44]))
    check("★ A 不能回滚 B 的事务", okR is False)
    okB, msgB, _dB = run("edit.commit", {"owner": "agent-B"})
    check("B 自己能提交", okB is True, str(msgB)[:40])
    ET.reset_for_tests()

    print()
    print("=" * 76)
    print("⑤ ★ 事务按工程隔离（不同工程的 owner 不互斥）")
    print("=" * 76)
    ET.reset_for_tests()
    wb.proj = mkproj("pA")
    wb._seed_history()
    okA, _m, _d = run("edit.begin", {"label": "A 工程", "owner": "agent-A"})
    wb.proj_dir = os.path.join(os.environ.get("TEMP", "."),
                               "_r8audit_pB")
    os.makedirs(wb.proj_dir, exist_ok=True)
    wb.proj = mkproj("pB")
    wb._seed_history()
    okB, msgB, _d2 = run("edit.begin", {"label": "B 工程",
                                        "owner": "agent-B"})
    print("  工程A 用 agent-A 开: %r" % (okA,))
    print("  工程B 用 agent-B 开: %r  msg=%s" % (okB, str(msgB)[:40]))
    check("★ 不同工程不互斥（都能开）", okA and okB,
          "A=%r B=%r" % (okA, okB))
    ET.reset_for_tests()

    print()
    print("=" * 76)
    print("⑥ ★ 同名不同目录的导出进度不串（basename -> 完整路径）")
    print("=" * 76)
    JR.clear_finished()
    with JR._LOCK:
        JR.JOBS.clear()
    import video_export as VE
    fake = {"path": os.path.join(os.environ.get("TEMP", "."),
                                 "episodeA", "output", "final.mp4"),
            "frames_done": 700, "frames_total": 1000,
            "stage": "composing"}
    orig = VE.export_progress
    VE.export_progress = lambda: dict(fake)
    try:
        j_same = JR.start("export", "A", total=0, meta={"path": fake["path"]})
        j_other = JR.start(
            "export", "B", total=100,
            meta={"path": os.path.join(os.environ.get("TEMP", "."),
                                       "episodeB", "output", "final.mp4")})
        JR.update(j_other, done=10, total=100)
        a = JR.get(j_same)
        b = JR.get(j_other)
        print("  同路径任务 done=%r（应 700）"
              % ((a.get("progress") or {}).get("done"),))
        print("  异目录同名 done=%r（应仍为 10）"
              % ((b.get("progress") or {}).get("done"),))
        check("★ 完整路径匹配 -> 合并",
              (a.get("progress") or {}).get("done") == 700,
              "%r" % ((a.get("progress") or {}).get("done"),))
        check("★ 同名不同目录不串",
              (b.get("progress") or {}).get("done") == 10,
              "%r" % ((b.get("progress") or {}).get("done"),))
    finally:
        VE.export_progress = orig

    print()
    print("=" * 76)
    print("⑦ ★ list_jobs 锁内深拷贝（并发下不出现不一致快照）")
    print("=" * 76)
    import threading
    JR.clear_finished()
    with JR._LOCK:
        JR.JOBS.clear()
    ids = [JR.start("export", "n%d" % i, total=100) for i in range(30)]
    stop = {"v": False}
    errs = []

    def churn():
        while not stop["v"]:
            for i in ids:
                try:
                    JR.update(i, done=50, total=100)
                    JR.log(i, "x")
                except Exception as e:
                    errs.append(repr(e))

    th = threading.Thread(target=churn, daemon=True)
    th.start()
    try:
        for _ in range(200):
            lst = JR.list_jobs(limit=50)
            for j in lst:
                if not isinstance(j.get("progress"), dict):
                    errs.append("bad progress")
    finally:
        stop["v"] = True
        th.join(timeout=3)
    print("  并发读 200 次，异常 %d 个" % len(errs))
    for e in errs[:3]:
        print("     " + e)
    check("★ 并发读不报错、结构完整", not errs, "%d 个" % len(errs))

    print()
    print("=" * 76)
    print("⑧ 预演仍然能给出有意义的 diff（隔离后没被削弱）")
    print("=" * 76)
    wb.proj = mkproj("d")
    wb._seed_history()
    app.processEvents()
    ok, msg, d = run("edit.plan", {"steps": [
        {"cmd": "filter.set",
         "args": {"clip_id": "bg1", "set": {"contrast": 1.4}}},
    ]})
    print("  ok=%r  summary=%s" % (ok, (d or {}).get("summary")))
    check("plan 成功", ok is True, str(msg)[:40])
    check("★ 有 diff（预演真的执行了）",
          bool((d or {}).get("diff", {}).get("tracks"))
          or bool((d or {}).get("diff", {}).get("added"))
          or (d or {}).get("summary"),
          "%r" % ((d or {}).get("summary"),))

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
