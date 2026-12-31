# -*- coding: utf-8 -*-
"""验证 project.validate 在真实工程上的输出。"""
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
    import remote_control as RC

    host = QWidget()
    host.resize(1200, 800)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    _proj8 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "projects", "8话")
    if not wb.load_dir(_proj8):
        print("加载失败")
        return 1
    app.processEvents()

    def run(args=None):
        return RC.run_command(wb, "project.validate", args or {})

    print("=" * 74)
    print("① 全量体检（含渲染抽样）")
    print("=" * 74)
    ok, msg, d = run()
    check("命令成功", ok, msg)
    if not ok:
        return 1
    print("  summary: %s" % msg)
    print("  status: %s" % d["status"])
    print("  duration: %.2f" % d["duration"])
    print("  errors=%d warnings=%d infos=%d repairable=%d"
          % (len(d["errors"]), len(d["warnings"]), len(d["infos"]),
             d["repairable_count"]))
    print()
    print("  六类检查统计:")
    for cat, st in d["checks"].items():
        print("    %-8s checked=%-4d err=%-2d warn=%-2d info=%d"
              % (cat, st["checked"], st["errors"], st["warnings"],
                 st["infos"]))

    check("有六类统计", len(d["checks"]) >= 5, "%d 类" % len(d["checks"]))
    check("status 合法", d["status"] in ("ok", "warning", "error"))

    print()
    print("  errors:")
    for it in d["errors"][:8]:
        print("    [%s] %s @ %s" % (it["code"], it["message"][:60],
                                    it["location"][:40]))
        if it.get("suggested_fix"):
            print("         fix: %s" % it["suggested_fix"])
    if not d["errors"]:
        print("    （无）")
    print("  warnings:")
    for it in d["warnings"][:12]:
        print("    [%s] %s @ %s" % (it["code"], it["message"][:60],
                                    it["location"][:40]))
    if not d["warnings"]:
        print("    （无）")

    print()
    print("=" * 74)
    print("② 只跑某几类")
    print("=" * 74)
    ok, msg, d2 = run({"cats": "素材,导出", "render": False})
    check("cats 过滤可用", ok, msg)
    if ok:
        print("  checks: %r" % (list(d2["checks"].keys()),))
        check("只跑了指定的类", set(d2["checks"]) <= {"素材", "导出"},
              "%r" % (list(d2["checks"].keys()),))

    print()
    print("=" * 74)
    print("③ render=False 时跳过画面渲染")
    print("=" * 74)
    ok, msg, d3 = run({"cats": "画面", "render": False})
    check("可用", ok, msg)
    if ok:
        skip = [i for i in d3["infos"] if i["code"] == "VISUAL_SKIPPED"]
        print("  VISUAL_SKIPPED: %s" % bool(skip))
        check("明确报告跳过渲染", bool(skip))

    print()
    print("=" * 74)
    print("④ 造一个坏工程，看能不能查出来")
    print("=" * 74)
    import copy
    import video_model as V
    good = wb.proj
    bad = copy.deepcopy(good)
    # a) 素材路径改坏
    for tr in V._tracks_of(bad, None):
        for c in (tr.get("clips") or []):
            s = c.get("source") or {}
            if s.get("kind") == "image":
                s["path"] = "D:/__not_exist__/nope.png"
                break
        break
    # b) 造一个零时长片段
    if bad.get("tracks") and bad["tracks"][0].get("clips"):
        bad["tracks"][0]["clips"].append({
            "id": "bad_zero", "start": 999.0, "dur": 0.0, "src_in": 0.0,
            "source": {"kind": "image", "path": "D:/x.png"},
            "layout": dict(V.default_layout())})
    wb.proj = bad
    app.processEvents()
    ok, msg, d4 = run({"cats": "素材,时间轴,导出", "render": False})
    check("坏工程能体检", ok, msg)
    codes = {i["code"] for i in d4["errors"] + d4["warnings"] + d4["infos"]}
    print("  检出的 code: %r" % (sorted(codes),))
    check("查出了素材缺失", "SOURCE_MISSING" in codes)
    check("查出了零时长片段", "CLIP_ZERO_DUR" in codes)
    check("status 变成 error", d4["status"] == "error", d4["status"])

    wb.proj = good
    app.processEvents()

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
