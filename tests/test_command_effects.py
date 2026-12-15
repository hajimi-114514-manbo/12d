# -*- coding: utf-8 -*-
"""P0-2 门禁：edit.plan 的副作用白名单（GPT 审计 ①）。

## 三层验证

① **声明完整性**：117 条命令必须都在 `command_effects.EFFECTS` 里。
   没声明的默认 unknown -> 不能预演。这是「新命令不会自动获得权限」的保证。

② **拒绝正确性**：有外部副作用的命令必须被拒，且报出类型。

③ ★ **memory 类命令真的不写文件**（机械验证，不靠声明）。
   预演一批 memory 命令，比对文件系统 mtime/size 快照。若有变化 -> 失败。
   这一条是「声明可能撒谎」的兜底：人可以声明错，文件系统不会。
"""
import io
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name
          + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def snapshot(root, limit=4000):
    """目录树的 (path -> (size, mtime_ns)) 快照。"""
    out = {}
    n = 0
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs
                   if d not in (".git", "__pycache__", "node_modules")]
        for f in files:
            p = os.path.join(dirpath, f)
            try:
                st = os.stat(p)
                out[p] = (st.st_size, st.st_mtime_ns)
            except OSError:
                pass
            n += 1
            if n > limit:
                return out
    return out


def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import remote_control as RC
    import command_effects as CE

    print("=" * 76)
    print("① 声明完整性（117 条命令，一条都不能漏）")
    print("=" * 76)
    handlers = set(RC._HANDLERS)
    declared = set(CE.EFFECTS)
    missing = sorted(handlers - declared)
    print("  命令 %d 条，已声明 %d 条" % (len(handlers), len(declared)))
    if missing:
        print("  未声明: %r" % (missing,))
    check("★ 所有命令都已声明副作用", not missing, "%r" % (missing,))
    # ★ 声明了但不在 _HANDLERS，不一定是错 ——
    # `runtime.import` / `assets.query` 这类是 HTTP 层直跑的特殊命令
    # （不进主线程队列，所以在 _HANDLERS 里没有）。
    # 给它们声明是对的（万一将来有人绕道加进 plan，也要被拒）。
    HTTP_SPECIAL = {"runtime.import", "assets.query", "assets.scan"}
    extra = sorted(declared - handlers - HTTP_SPECIAL)
    if declared - handlers:
        print("  声明但不在 _HANDLERS: %r（HTTP 层特殊命令，允许）"
              % (sorted(declared - handlers),))
    check("除 HTTP 特殊命令外没有多余声明", not extra, "%r" % (extra,))

    print()
    print("=" * 76)
    print("② 分类正确性")
    print("=" * 76)
    for k, v in CE.stats().items():
        print("  %-12s %3d" % (k, v))
    check("unknown 数为 0（全部明确）", CE.stats()[CE.SIDE_UNKNOWN] == 0,
          "%d" % CE.stats()[CE.SIDE_UNKNOWN])

    print()
    print("=" * 76)
    print("③ 高危命令必须被拒（含 GPT 点名的三个）")
    print("=" * 76)
    high = {
        "voice.synth": CE.SIDE_FS,
        "voice.batch": CE.SIDE_FS,
        "export.run": CE.SIDE_PROCESS,
        "export.parallel": CE.SIDE_PROCESS,
        "preview.contact_sheet": CE.SIDE_FS,
        "project.repair_apply": CE.SIDE_FS,
        "app.open_project": CE.SIDE_PROJECT_IO,
        "runtime.import": CE.SIDE_FS,
        "webgal.export": CE.SIDE_FS,
        "project.save": CE.SIDE_PROJECT_IO,
        "project.load": CE.SIDE_PROJECT_IO,
        "app.restart": CE.SIDE_PROCESS,
        "voice.probe": CE.SIDE_NETWORK,
        "edit.plan": CE.SIDE_MEMORY,   # 特殊：宁可声明 memory 也要 NEVER_PLAN 拦
    }
    for cmd, want in high.items():
        if cmd not in handlers:
            continue
        got = CE.kind_of(cmd)
        ok, why = CE.can_plan(cmd)
        check("%-24s 分类=%s 且被拒" % (cmd, want),
              got == want and not ok, "got=%s can_plan=%r" % (got, ok))

    print()
    print("=" * 76)
    print("④ 安全命令必须放行")
    print("=" * 76)
    safe = ["filter.set", "alpha.set", "alpha.keyframe", "clip.split",
            "clip.move", "figure.ease", "camera.apply", "say",
            "motion.set", "expression.set", "audio.set", "follow.set",
            "state.get", "clip.inspect", "project.revision",
            "timeline.sample", "project.summary"]
    for cmd in safe:
        if cmd not in handlers:
            continue
        ok, why = CE.can_plan(cmd)
        check("%-22s 放行" % cmd, ok, why[:40])

    print()
    print("=" * 76)
    print("⑤ ★ 机械验证：memory 类命令确实不写文件")
    print("=" * 76)
    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_p02fs")
    os.makedirs(tmp, exist_ok=True)
    wb.proj_dir = tmp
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

    # 预演一批 memory 命令
    steps = [
        {"cmd": "filter.set", "args": {"clip_id": "bg1",
                                       "set": {"brightness": 0.8}}},
        {"cmd": "alpha.set", "args": {"clip_id": "bg1", "alpha": 0.9}},
        {"cmd": "figure.ease", "args": {"clip_id": "bg1", "ease": "easeOut"}},
        {"cmd": "clip.move", "args": {"clip_id": "bg1", "start": 0.5}},
        {"cmd": "state.get", "args": {}},
    ]
    # 快照三个可能被写的目录
    roots = [tmp, os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))]
    before = {r: snapshot(r) for r in roots if os.path.isdir(r)}
    proj_before = V.clone_project(wb.proj)

    ok, msg, data = RC.run_command(wb, "edit.plan", {"steps": steps})
    print("  edit.plan -> ok=%r" % (ok,))
    print("  msg: %s" % str(msg)[:90])
    print("  步骤结果:")
    for r in ((data or {}).get("steps") or []):
        print("     %-14s ok=%-5r %s"
              % (r.get("cmd"), r.get("ok"), str(r.get("msg"))[:46]))

    time.sleep(0.2)
    after = {r: snapshot(r) for r in roots if os.path.isdir(r)}

    changed = []
    for r in before:
        b, a = before[r], after.get(r, {})
        for p in set(b) | set(a):
            if b.get(p) != a.get(p):
                changed.append(p)
    print()
    print("  文件系统变化 %d 处" % len(changed))
    for c in changed[:10]:
        print("     " + c)
    check("★ 预演没有写任何文件（memory 类可信）", not changed,
          "%d 处变化" % len(changed))

    # 原工程未被改
    import json
    same = (json.dumps(proj_before, sort_keys=True, default=str)
            == json.dumps(wb.proj, sort_keys=True, default=str))
    check("★ 原工程未被预演改动", same)

    print()
    print("=" * 76)
    print("⑥ 混入高危命令时：整步被拒，且不执行后续")
    print("=" * 76)
    steps2 = [
        {"cmd": "filter.set", "args": {"clip_id": "bg1",
                                       "set": {"contrast": 1.1}}},
        {"cmd": "export.run", "args": {}},
        {"cmd": "alpha.set", "args": {"clip_id": "bg1", "alpha": 0.5}},
    ]
    ok, msg, data = RC.run_command(wb, "edit.plan",
                                   {"steps": steps2, "stop_on_error": True})
    st = (data or {}).get("steps") or []
    print("  ok=%r  failed_at=%r  执行了 %d 步"
          % (ok, (data or {}).get("failed_at"), len(st)))
    for r in st:
        print("     %-12s ok=%-5r side=%-11r %s"
              % (r.get("cmd"), r.get("ok"), r.get("side_effect"),
                 str(r.get("msg"))[:40]))
    check("高危步骤被拒", len(st) >= 2 and st[1].get("ok") is False)
    check("★ stop_on_error 时后续步骤不执行", len(st) == 2,
          "执行了 %d 步" % len(st))
    check("整体 ok=False", ok is False)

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
