# -*- coding: utf-8 -*-
"""验证滤镜关键帧的 UI：面板按钮、回填、拖播放头跟随。"""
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
    import numpy as np
    import cv2

    host = QWidget()
    host.resize(1300, 850)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_fxkfui")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "bg.png")
    a = np.zeros((200, 320, 3), np.uint8)
    a[:, :] = (170, 170, 170)
    cv2.imwrite(img, a)

    proj = V.new_project(640, 360, 30.0)
    proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": [{
             "id": "bg1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
             "source": {"kind": "image", "path": img, "w": 320, "h": 200},
             "layout": dict(V.default_layout(), scale=1.0, cover=True)}]},
        {"id": "a1", "kind": "audio", "name": "音频轨 1", "hidden": False,
         "locked": False, "clips": []},
    ]
    wb.proj = proj
    wb._cur_aid = None
    wb._sel_clip = "bg1"
    app.processEvents()

    clip = proj["tracks"][0]["clips"][0]

    print("=" * 74)
    print("① 面板有 ◇ 按钮")
    print("=" * 74)
    check("btn_fx_kf 存在", hasattr(wb, "btn_fx_kf"))
    check("有 tooltip", bool(wb.btn_fx_kf.toolTip()), )

    print()
    print("=" * 74)
    print("② 在播放头处加关键帧（用滑块值）")
    print("=" * 74)
    # 设定滑块：亮度 40%
    wb.sld_fx_brightness.setValue(40)
    app.processEvents()
    wb._t = 0.5
    wb._fill_clip_props()
    app.processEvents()
    wb._toggle_fx_keyframe()
    app.processEvents()
    kfs = V.filter_keyframes(clip)
    print("  帧数: %d" % len(kfs))
    if kfs:
        print("  第 1 帧: t=%.0fms v=%r" % (kfs[0]["t"], kfs[0]["v"]))
    check("加了 1 帧", len(kfs) == 1, "%d" % len(kfs))
    check("值来自滑块（brightness≈0.4）",
          kfs and abs((kfs[0]["v"] or {}).get("brightness", 0) - 0.4) < 0.02,
          "%r" % (kfs[0]["v"] if kfs else None))

    print()
    print("=" * 74)
    print("③ 第二帧（播放头 5.5s，亮度 180%）")
    print("=" * 74)
    wb._t = 5.5
    wb._fill_clip_props()
    app.processEvents()
    wb.sld_fx_brightness.setValue(180)
    app.processEvents()
    wb._toggle_fx_keyframe()
    app.processEvents()
    kfs = V.filter_keyframes(clip)
    print("  帧数: %d" % len(kfs))
    for k in kfs:
        print("    t=%.0fms brightness=%.3f"
              % (k["t"], (k["v"] or {}).get("brightness", 0)))
    check("加了 2 帧", len(kfs) == 2, "%d" % len(kfs))
    check("已生效", V.filter_keyframes_enabled(clip) is True)

    print()
    print("=" * 74)
    print("④ 面板回填跟随播放头")
    print("=" * 74)
    vals = []
    for t in (1.0, 3.0, 5.0):
        wb._t = t
        wb._fill_clip_props()
        app.processEvents()
        v = wb.sld_fx_brightness.value()
        vals.append(v)
        print("    t=%.1f  面板亮度滑块 = %d%%  提示=%r"
              % (t, v, wb.fx_hint.text()[:40]))
    check("滑块随播放头变化", len(set(vals)) > 1, "%r" % (vals,))
    check("单调递增（对应 0.4->1.8）",
          all(vals[i] <= vals[i + 1] + 1 for i in range(len(vals) - 1)),
          "%r" % (vals,))

    print()
    print("=" * 74)
    print("⑤ 再点一次同一个位置 = 删除该帧")
    print("=" * 74)
    wb._t = 5.5
    wb._fill_clip_props()
    app.processEvents()
    wb._toggle_fx_keyframe()
    app.processEvents()
    kfs = V.filter_keyframes(clip)
    print("  删后帧数: %d" % len(kfs))
    check("删到不足 2 帧 -> 整组清空", len(kfs) == 0, "%d" % len(kfs))

    print()
    print("=" * 74)
    print("⑥ 播放头在片段外时拒绝")
    print("=" * 74)
    wb._t = 99.0
    before = len(V.filter_keyframes(clip))
    wb._toggle_fx_keyframe()
    app.processEvents()
    check("片段外加不了",
          len(V.filter_keyframes(clip)) == before)

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
