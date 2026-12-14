# -*- coding: utf-8 -*-
"""验证 clip 属性面板的滤镜编辑栏。

用户需求：「clip 的片段属性中没有滤镜编辑栏，需要修复」

要确认：
  ① 选中视频 clip 时滤镜栏可见，音频 clip 时隐藏
  ② 下拉列表按 clip 类型只列对应组（场景/角色）
  ③ 选预设 -> 写入 clip["filter"]
  ④ 拖滑块 -> 改对应参数（百分比 -> 倍率）
  ⑤ 清除 -> 删掉 filter
  ⑥ 换 clip 时面板正确回填
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "l2d_native", "python"))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    import numpy as np
    import cv2
    from PySide6.QtWidgets import QApplication, QWidget

    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_model as V
    import film_filters as FF
    import video_workbench as VW

    host = QWidget()
    host.resize(1400, 880)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_fxpanel")
    os.makedirs(tmp, exist_ok=True)
    bg = os.path.join(tmp, "bg.png")
    fig = os.path.join(tmp, "fig.png")
    aud = os.path.join(tmp, "a.wav")
    for pth, col in ((bg, (100, 150, 200, 255)), (fig, (60, 140, 220, 255))):
        a = np.zeros((200, 300, 4), np.uint8)
        a[:, :] = col
        cv2.imwrite(pth, a)
    # 最小 wav
    import struct
    with open(aud, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt ")
        f.write(struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16))
        f.write(b"data" + struct.pack("<I", 0))

    proj = V.new_project(1920, 1080, 30.0)
    proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": [{
             "id": "bg1", "start": 0.0, "dur": 10.0, "src_in": 0.0,
             "source": {"kind": "image", "path": bg, "w": 300, "h": 200},
             "layout": dict(V.default_layout(), scale=1.0, cover=True)}]},
        {"id": "v2", "kind": "video", "name": "FIG-灯", "hidden": False,
         "locked": False, "clips": [{
             "id": "fig1", "start": 0.0, "dur": 10.0, "src_in": 0.0,
             "source": {"kind": "puppet", "path": fig, "w": 300, "h": 200},
             "layout": dict(V.default_layout(), scale=0.6)}]},
        {"id": "a1", "kind": "audio", "name": "音频轨 1", "hidden": False,
         "locked": False, "clips": [{
             "id": "au1", "start": 0.0, "dur": 10.0, "src_in": 0.0,
             "source": {"kind": "audio", "path": aud}}]},
    ]
    wb.proj = proj
    app.processEvents()

    bg_clip = proj["tracks"][0]["clips"][0]
    fig_clip = proj["tracks"][1]["clips"][0]
    au_clip = proj["tracks"][2]["clips"][0]

    def sel(cid):
        wb._sel_clip = cid
        wb._fill_clip_props()
        app.processEvents()

    # 注意：Qt 的 isVisible() 要求**整条父链**都可见。测试里顶层 host
    # 从未 show()，所以所有子控件的 isVisible() 恒为 False —— 那是测试
    # 环境问题，不是实现问题。用 isHidden()（反映显式 setVisible(False)）
    # 判真实意图。
    print("== ① 可见性（用 isHidden 判显式隐藏）==")
    sel("bg1")
    check("背景 clip：滤镜栏未隐藏",
          not wb.cmb_fx.isHidden() and not wb.fx_group.isHidden(),
          "cmb_hidden=%s grp_hidden=%s"
          % (wb.cmb_fx.isHidden(), wb.fx_group.isHidden()))
    sel("au1")
    check("音频 clip：滤镜栏隐藏", wb.cmb_fx.isHidden())

    print()
    print("== ② 下拉列表按类型分组 ==")
    sel("bg1")
    names = [wb.cmb_fx.itemText(i) for i in range(wb.cmb_fx.count())]
    print("  背景下拉 %d 项（含「无滤镜」）：%s..." % (len(names), names[1:4]))
    check("背景 = 场景滤镜组",
          len(names) - 1 == len(FF.SCENE_FILTERS),
          "%d vs %d" % (len(names) - 1, len(FF.SCENE_FILTERS)))
    sel("fig1")
    names2 = [wb.cmb_fx.itemText(i) for i in range(wb.cmb_fx.count())]
    print("  立绘下拉 %d 项：%s..." % (len(names2), names2[1:4]))
    check("立绘 = 角色滤镜组",
          len(names2) - 1 == len(FF.ROLE_FILTERS),
          "%d vs %d" % (len(names2) - 1, len(FF.ROLE_FILTERS)))

    print()
    print("== ③ 选预设写入 ==")
    sel("bg1")
    before = dict(bg_clip.get("filter") or {})
    wb.cmb_fx.setCurrentIndex(1)     # 第 1 个场景预设
    app.processEvents()
    got = bg_clip.get("filter") or {}
    want = FF.SCENE_FILTERS[0]["params"]
    check("写入 clip['filter']", bool(got), "%d 键" % len(got))
    check("参数与预设一致", got == want,
          "差: %r" % (sorted(set(got) ^ set(want)) if got != want else [],))

    print()
    print("== ④ 拖滑块改参数 ==")
    wb.sld_fx_brightness.setValue(50)     # 50% -> 0.5
    app.processEvents()
    got2 = bg_clip.get("filter") or {}
    check("brightness 变成 0.5", got2.get("brightness") == 0.5,
          "%r" % (got2.get("brightness"),))
    wb.sld_fx_bevel.setValue(150)         # 1.5
    app.processEvents()
    got3 = bg_clip.get("filter") or {}
    check("bevel 变成 1.5", abs(float(got3.get("bevel") or 0) - 1.5) < 1e-6,
          "%r" % (got3.get("bevel"),))
    check("bevel 自动补 thickness",
          got3.get("bevelThickness") is not None,
          "%r" % (got3.get("bevelThickness"),))

    print()
    print("== ⑤ 清除 ==")
    wb._fx_clear()
    app.processEvents()
    check("filter 已删除", not bg_clip.get("filter"),
          "%r" % (bg_clip.get("filter"),))
    check("下拉回到「无滤镜」", wb.cmb_fx.currentIndex() == 0,
          "idx=%d" % wb.cmb_fx.currentIndex())

    print()
    print("== ⑥ 换 clip 时回填 ==")
    # 给立绘设一个预设，再切回背景看是否正确显示
    sel("fig1")
    wb.cmb_fx.setCurrentIndex(1)
    app.processEvents()
    f1 = fig_clip.get("filter") or {}
    check("立绘写入成功", bool(f1), "%d 键" % len(f1))
    sel("bg1")
    check("切回背景显示「无滤镜」", wb.cmb_fx.currentIndex() == 0,
          "idx=%d" % wb.cmb_fx.currentIndex())
    sel("fig1")
    check("切回立绘显示已选的预设", wb.cmb_fx.currentIndex() == 1,
          "idx=%d" % wb.cmb_fx.currentIndex())

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
