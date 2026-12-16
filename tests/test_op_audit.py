# -*- coding: utf-8 -*-
"""P2 门禁：命令执行审计（op.audit / op.log / op.clear）。

## 要证明什么

① 所有写命令自动被记录（挂在 run_command 唯一入口上）
② ★ 纯查询默认不记，开 record_reads 才记
③ ★ args 脱敏（路径只留 basename、大字段只留长度）
④ ★ 从 effect 里抽出「真的生效了吗」（changed / stage）
⑤ only_failed / only_changed / cmd 前缀 / since_seq 筛选
⑥ op.log 带撤销提示
⑦ 环形缓冲不无限增长
⑧ ★ 审计失败不影响命令本身
⑨ dump 能落盘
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
    import op_audit as OA

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    wb.proj_dir = r"C:\temp\_opaudit"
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

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 76)
    print("① 写命令自动被记录")
    print("=" * 76)
    OA.configure(record_reads=False)
    OA.clear()
    run("filter.set", {"clip_id": "bg1", "set": {"brightness": 0.7}})
    recs = OA.query()
    print("  跑完 filter.set -> %d 条记录" % len(recs))
    check("写命令被记录", len(recs) >= 1, "%d" % len(recs))
    if recs:
        r = recs[0]
        for k in ("seq", "ts", "cmd", "args", "ok", "msg", "ms",
                  "project", "revision", "side_effect"):
            check("记录含 %r" % k, k in r, "%r" % (sorted(r.keys()),))

    print()
    print("=" * 76)
    print("② ★ 纯查询默认不记，开了才记")
    print("=" * 76)
    OA.clear()
    run("project.revision", {})
    run("clip.inspect", {"clip_id": "bg1"})
    n0 = len(OA.query())
    print("  默认（record_reads=False）-> %d 条" % n0)
    check("★ 纯查询默认不记", n0 == 0, "%d" % n0)
    OA.configure(record_reads=True)
    run("project.revision", {})
    n1 = len(OA.query())
    print("  开了之后 -> %d 条" % n1)
    check("★ 开了后能记到", n1 >= 1, "%d" % n1)
    OA.configure(record_reads=False)

    print()
    print("=" * 76)
    print("③ ★ args 脱敏")
    print("=" * 76)
    OA.clear()
    long_text = "这是一段很长的文本" * 50
    run("filter.set", {"clip_id": "bg1", "set": {"brightness": 0.5}})
    r = (OA.query() or [{}])[0]
    args = r.get("args") or {}
    print("  args: %r" % (args,))
    check("clip_id 保留", args.get("clip_id") == "bg1", "%r" % (args.get("clip_id"),))
    check("★ 大字段只留长度（set）",
          isinstance(args.get("set"), str) and "keys" in str(args.get("set")),
          "%r" % (args.get("set"),))

    # 路径脱敏
    OA.clear()
    run("filter.set", {"clip_id": "bg1",
                       "path": r"D:\very\deep\secret\dir\file.mp4",
                       "set": {"a": 1}})
    r = (OA.query() or [{}])[0]
    pv = str((r.get("args") or {}).get("path") or "")
    print("  路径字段: %r" % (pv,))
    check("★ 路径只留 basename",
          "very" not in pv and "secret" not in pv, "%r" % (pv,))

    print()
    print("=" * 76)
    print("④ ★ 从 effect 抽出「真的生效了吗」")
    print("=" * 76)
    OA.clear()
    # 正常写 -> applied
    run("filter.set", {"clip_id": "bg1", "set": {"contrast": 1.1}})
    # 写无效键 -> requested（键被 sanitize 丢弃）
    run("filter.set", {"clip_id": "bg1", "set": {"__nokey__": 1}})
    recs = OA.query()
    by_stage = {}
    for r in recs:
        by_stage.setdefault(r.get("stage") or "?", []).append(r.get("cmd"))
    print("  stage 分布: %r" % ({k: len(v) for k, v in by_stage.items()},))
    check("★ 有 stage=applied 的记录", "applied" in by_stage,
          "%r" % (sorted(by_stage),))
    check("★ 有 stage=requested 的记录（无效键）",
          "requested" in by_stage, "%r" % (sorted(by_stage),))
    check("changed 字段存在",
          all("changed" in r for r in recs))

    print()
    print("=" * 76)
    print("⑤ 各种筛选")
    print("=" * 76)
    OA.clear()
    run("filter.set", {"clip_id": "bg1", "set": {"brightness": 0.6}})
    run("alpha.set", {"clip_id": "bg1"})            # 会失败
    run("clip.inspect", {"clip_id": "bg1"})
    allr = OA.query()
    print("  全部 %d 条" % len(allr))
    failed = OA.query(only_failed=True)
    print("  only_failed: %d 条" % len(failed))
    check("only_failed 生效",
          all(not r.get("ok") for r in failed) and len(failed) >= 1,
          "%d" % len(failed))
    pref = OA.query(cmd="filter.")
    print("  cmd='filter.' -> %d 条" % len(pref))
    check("cmd 前缀筛选生效",
          all(r["cmd"].startswith("filter.") for r in pref) and len(pref) >= 1,
          "%r" % ([r["cmd"] for r in pref],))
    changed = OA.query(only_changed=True)
    print("  only_changed: %d 条" % len(changed))
    check("only_changed 生效",
          all(r.get("changed") for r in changed), "%d" % len(changed))
    if allr:
        s0 = allr[-1]["seq"]
        later = OA.query(since_seq=s0)
        check("since_seq 生效",
              all(r["seq"] > s0 for r in later), "%d 条" % len(later))

    print()
    print("=" * 76)
    print("⑥ op.log 带撤销提示")
    print("=" * 76)
    OA.clear()
    run("filter.set", {"clip_id": "bg1", "set": {"saturation": 0.8}})
    recs = OA.query()
    seq = recs[0]["seq"]
    ok, msg, d = run("op.log", {"seq": seq})
    print("  ok=%r msg=%s" % (ok, msg))
    check("op.log 成功", ok is True, str(msg)[:40])
    check("★ 有 undo_hint", bool((d or {}).get("undo_hint")),
          "%r" % ((d or {}).get("undo_hint"),))
    check("undo_hint 提到 filter.set",
          "filter.set" in str((d or {}).get("undo_hint")),
          str((d or {}).get("undo_hint"))[:50])
    ok, msg, _ = run("op.log", {"seq": 999999})
    check("不存在的 seq -> 报错", ok is False, str(msg)[:40])
    ok, msg, _ = run("op.log", {})
    check("缺 seq -> 报错", ok is False, str(msg)[:40])

    print()
    print("=" * 76)
    print("⑦ op.audit 命令的 summary / dump")
    print("=" * 76)
    ok, msg, d = run("op.audit", {"summary": True})
    print("  summary: %s" % msg)
    check("summary 模式成功", ok is True and bool((d or {}).get("summary")))
    tmp = os.path.join(os.environ.get("TEMP", "."), "_opaudit_dump.jsonl")
    if os.path.isfile(tmp):
        os.remove(tmp)
    ok, msg, d = run("op.audit", {"dump": tmp})
    print("  dump: %s" % str(msg)[:60])
    check("dump 成功", ok is True, str(msg)[:40])
    check("文件真的写了", os.path.isfile(tmp))
    if os.path.isfile(tmp):
        n = sum(1 for _ in open(tmp, encoding="utf-8"))
        print("  文件行数: %d" % n)
        check("行数 = 记录数", n == (d or {}).get("count"),
              "%d vs %r" % (n, (d or {}).get("count")))
        import json
        first = json.loads(open(tmp, encoding="utf-8").readline())
        check("JSONL 可解析且含 cmd", "cmd" in first, "%r" % (sorted(first)[:6],))
        os.remove(tmp)

    print()
    print("=" * 76)
    print("⑧ ★ 环形缓冲不无限增长")
    print("=" * 76)
    OA.clear()
    for i in range(OA.KEEP + 80):
        OA.record(wb, "filter.set", {"clip_id": "bg1", "i": i},
                  True, "x", {}, elapsed_ms=1.0)
    recs = OA.query(limit=OA.KEEP + 200)
    print("  写 %d 条，留 %d 条（上限 %d）"
          % (OA.KEEP + 80, len(recs), OA.KEEP))
    check("★ 缓冲有上限", len(recs) == OA.KEEP, "%d" % len(recs))
    check("保留的是最新几条", recs[0]["args"].get("i") == OA.KEEP + 79,
          "%r" % (recs[0]["args"].get("i"),))

    print()
    print("=" * 76)
    print("⑨ ★ 审计失败不影响命令本身")
    print("=" * 76)
    # 临时把 record 弄炸
    orig = OA.record
    OA.record = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        ok, msg, _ = run("filter.set",
                         {"clip_id": "bg1", "set": {"brightness": 0.55}})
        print("  审计炸了之后 filter.set -> ok=%r msg=%s"
              % (ok, str(msg)[:40]))
        check("★ 命令照常成功", ok is True, str(msg)[:40])
    finally:
        OA.record = orig

    print()
    print("=" * 76)
    print("⑩ op.clear")
    print("=" * 76)
    OA.clear()
    run("filter.set", {"clip_id": "bg1", "set": {"brightness": 0.4}})
    check("清空前有记录", len(OA.query()) >= 1)
    ok, msg, _ = run("op.clear", {})
    check("op.clear 成功", ok is True, str(msg)[:30])
    check("★ 清空后为 0", len(OA.query()) == 0, "%d" % len(OA.query()))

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
