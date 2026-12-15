# -*- coding: utf-8 -*-
"""验证：画幅预设 + 滤镜键支持度告警（两个功能一起测）。"""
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
    import video_model as V
    import aspect_presets as AP
    import filter_support as FS
    import numpy as np
    import cv2

    host = QWidget()
    host.resize(1200, 800)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 74)
    print("① aspect_presets 模块")
    print("=" * 74)
    check("预设 >= 8 个", len(AP.names()) >= 8, "%d" % len(AP.names()))
    w, h, d = AP.resolve("21:9")
    check("21:9 -> 2520x1080", (w, h) == (2520, 1080), "%dx%d" % (w, h))
    w2, h2, _ = AP.resolve("21:9", height=720)
    check("21:9@720 -> 1680x720", (w2, h2) == (1680, 720), "%dx%d" % (w2, h2))
    check("别名 宽银幕", AP.get("宽银幕")[:2] == (2520, 1080))
    check("closest(854,360)", AP.closest((854, 360)) == "854:360",
          "%r" % AP.closest((854, 360)))
    # 宽高必须是偶数
    w3, h3, _ = AP.resolve("2.39:1")
    check("偶数宽高", w3 % 2 == 0 and h3 % 2 == 0, "%dx%d" % (w3, h3))

    print()
    print("=" * 74)
    print("② aspect.list 命令")
    print("=" * 74)
    ok, msg, d = run("aspect.list")
    check("命令成功", ok, msg)
    check("返回 presets", len((d or {}).get("presets") or []) >= 8)

    print()
    print("=" * 74)
    print("③ project.new 各种画幅")
    print("=" * 74)
    for aspect, want in (("21:9", (2520, 1080)), ("9:16", (1080, 1920)),
                         ("1:1", (1080, 1080)), ("4:3", (1440, 1080))):
        ok, msg, _ = run("project.new", {"aspect": aspect})
        got = (wb.proj.get("width"), wb.proj.get("height"))
        check("%-6s -> %r" % (aspect, want), got == want, "%r" % (got,))

    print()
    print("=" * 74)
    print("④ filter_support.audit 的结论")
    print("=" * 74)
    a = FS.audit()
    print("  %s" % a["summary"])
    check("总 206 条", a["total"] == 206, "%d" % a["total"])
    check("空操作只有 2 条", len(a["dead"]) == 2, "%d" % len(a["dead"]))
    check("运镜通道 149 条", len(a["anim"]) == 149, "%d" % len(a["anim"]))
    check("有效率 > 90%", a["pass_rate"] > 90, "%.0f%%" % a["pass_rate"])

    print()
    print("=" * 74)
    print("⑤ check_params 判定")
    print("=" * 74)
    r1 = FS.check_params({"reflectionFilm": 1})
    check("纯死键 -> 全 dead", r1["dead"] == ["reflectionFilm"], "%r" % r1["dead"])
    check("提示含「空操作」", "空操作" in r1["hint"], r1["hint"][:40])
    r2 = FS.check_params({"brightness": 1, "godrayFilm": 1})
    check("混合 -> dead 只挑死的", r2["dead"] == ["godrayFilm"], "%r" % r2["dead"])
    check("混合时不说空操作", "空操作" not in r2["hint"] or "整条" not in r2["hint"])
    r3 = FS.check_params({"brightness": 1, "bevel": 1})
    check("全活 -> dead 空", r3["dead"] == [])
    check("全活 -> 无提示", not r3["hint"])

    print()
    print("=" * 74)
    print("⑥ filter.set 对死键的告警")
    print("=" * 74)
    # 造工程
    tmp = os.path.join(os.environ.get("TEMP", "."), "_sup")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "b.png")
    a1 = np.zeros((200, 320, 3), np.uint8)
    a1[:, :] = (150, 150, 150)
    cv2.imwrite(img, a1)
    run("project.new", {"aspect": "16:9", "fps": 30})
    wb.proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": [{
             "id": "bg1", "start": 0.0, "dur": 5.0, "src_in": 0.0,
             "source": {"kind": "image", "path": img, "w": 320, "h": 200},
             "layout": dict(V.default_layout(), scale=1.0, cover=True)}]},
        {"id": "a1", "kind": "audio", "name": "音频轨 1", "hidden": False,
         "locked": False, "clips": []},
    ]
    app.processEvents()
    # 现在 filter.set 只认白名单键，reflectionFilm 会被 dropped
    ok, msg, d = run("filter.set", {"clip_id": "bg1",
                                    "params": {"reflectionFilm": 1,
                                               "brightness": 1.2}})
    check("命令成功", ok, msg)
    print("  msg: %s" % msg)
    print("  dropped: %r" % (d or {}).get("dropped"))
    print("  dead_keys: %r" % (d or {}).get("dead_keys"))
    check("reflectionFilm 被 sanitize 丢弃",
          "reflectionFilm" in ((d or {}).get("dropped") or []),
          "%r" % (d or {}).get("dropped"))

    print()
    print("=" * 74)
    print("⑦ project.validate 会报 FILTER_KEY_DEAD")
    print("=" * 74)
    # 直接塞一个死键（绕过 sanitize，模拟老工程 / 手工编辑）
    proj = wb.proj
    proj["tracks"][0]["clips"][0]["filter"] = {
        "brightness": 1.2, "godrayFilm": True}
    app.processEvents()
    ok, msg, d = run("project.validate", {"cats": "导出", "render": False})
    check("体检成功", ok, msg)
    codes = {i["code"] for i in
             (d["errors"] + d["warnings"] + d["infos"])}
    print("  codes: %r" % (sorted(codes),))
    check("报出 FILTER_KEY_DEAD", "FILTER_KEY_DEAD" in codes,
          "%r" % (sorted(codes),))
    for it in d["warnings"]:
        if it["code"] == "FILTER_KEY_DEAD":
            print("    %s" % it["message"][:80])

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
