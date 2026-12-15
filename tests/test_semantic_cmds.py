# -*- coding: utf-8 -*-
"""验证 project.summary / dialogue.inspect / clip.inspect。"""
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
    if not wb.load_dir(r"D:\work\puppet\muppet_studio\projects\8话"):
        print("  加载失败")
        return 1
    app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 74)
    print("① project.summary")
    print("=" * 74)
    ok, msg, d = run("project.summary")
    check("命令成功", ok, msg)
    if ok:
        print("  msg: %s" % msg)
        for k in ("duration", "duration_text", "canvas", "tracks", "clips"):
            print("    %-14s %r" % (k, d.get(k)))
        print("    characters (%d):" % len(d["characters"]))
        for c in d["characters"][:5]:
            print("      %-8s clips=%-3d 共 %6.1fs  kf=%d"
                  % (c["who"], c["clips"], c["total_sec"], c["with_kf"]))
        print("    effects: %r" % (d["effects"],))
        print("    dialogue: %r" % (d["dialogue"],))
        print("    missing_assets: %r" % d["missing_assets"])
        print("    notes:")
        for n in d["notes"]:
            print("      · %s" % n)
        check("有 characters", len(d["characters"]) > 0)
        check("有 effects 统计", isinstance(d["effects"], dict))
        check("没有拼错的字段名 dieffect", "dieffect" not in d)

    print()
    print("=" * 74)
    print("② dialogue.inspect")
    print("=" * 74)
    ok, msg, d = run("dialogue.inspect", {"limit": 3})
    check("命令成功", ok, msg)
    if ok:
        print("  msg: %s" % msg)
        print("  total=%d voiced=%d unvoiced=%d filtered=%d"
              % (d["total"], d["voiced"], d["unvoiced"], d["filtered"]))
        for it in d["items"]:
            print("    #%d t=%.2f [%s] %s" % (it["index"], it["t"],
                                              it["who"],
                                              it["text"][:36]))
            if it.get("voice"):
                print("        voice=%r" % (it["voice"],))
            if it.get("lip_bound_by"):
                print("        lip=%r" % (it["lip_bound_by"],))
        check("limit 生效", d["filtered"] <= 3, "%d" % d["filtered"])

    # 只看没配音的
    ok2, msg2, d2 = run("dialogue.inspect", {"only": "unvoiced", "limit": 5})
    check("only=unvoiced 可用", ok2, msg2)
    if ok2:
        check("筛出来的都没配音",
              all(not x["has_voice"] for x in d2["items"]),
              "%d 条" % len(d2["items"]))
        print("  未配音 %d 条（示例 %d）" % (d2["unvoiced"], len(d2["items"])))

    # 按角色筛
    who = (d["items"][0]["who"] if d and d.get("items") else "")
    if who:
        ok3, msg3, d3 = run("dialogue.inspect", {"who": who, "limit": 2})
        check("who 筛选用可用", ok3, msg3)
        if ok3:
            check("筛出来的都是该角色",
                  all(x["who"] == who for x in d3["items"]), who)

    print()
    print("=" * 74)
    print("③ clip.inspect")
    print("=" * 74)
    import video_model as V
    proj = wb.proj
    kf_clip = None
    for tr in V._tracks_of(proj, None):
        for c in (tr.get("clips") or []):
            lay = c.get("layout") or {}
            if isinstance(lay.get("keyframes"), list) and len(lay["keyframes"]) >= 2:
                kf_clip = c
                break
        if kf_clip:
            break
    target = kf_clip or (proj["tracks"][0]["clips"][0])
    ok, msg, d = run("clip.inspect", {"clip_id": target.get("id")})
    check("命令成功", ok, msg)
    if ok:
        print("  msg: %s" % msg)
        for k in ("clip_id", "track", "start", "dur", "end",
                  "has_layout_keyframes", "follow_prev", "follow_explicit"):
            print("    %-22s %r" % (k, d.get(k)))
        print("    layout: %r" % (d.get("layout"),))
        print("    source exists: %r" % (d["source"]["exists"],))
        print("    filter 键数: %d" % len(d.get("filter") or {}))
        print("    alpha: %r" % (d.get("alpha"),))
        if d.get("audio"):
            print("    audio: %r" % (d["audio"],))
        if d.get("follow_result"):
            print("    follow_result: %r" % (d["follow_result"],))
        check("有 layout", isinstance(d.get("layout"), dict))
        check("有 alpha 三层", isinstance(d.get("alpha"), dict))
        check("有 source.exists", "exists" in d["source"])

    # 错误路径
    ok, msg, _ = run("clip.inspect", {"clip_id": "__nope__"})
    check("找不到片段时报错", ok is False, msg)
    ok, msg, _ = run("clip.inspect", {})
    check("缺 clip_id 时报错", ok is False, msg)

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
