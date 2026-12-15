# -*- coding: utf-8 -*-
"""验证缓动的 UI：下拉、回填、清除。"""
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
    host.resize(1200, 800)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_easeui")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "b.png")
    a = np.zeros((100, 100, 3), np.uint8)
    a[:, :] = (255, 60, 60)
    cv2.imwrite(img, a)

    def make(kfs):
        proj = V.new_project(640, 360, 30.0)
        proj["tracks"] = [
            {"id": "bg", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": [{
                 "id": "bg0", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                 "source": {"kind": "color", "path": "color:#000",
                            "color": "#000", "w": 640, "h": 360},
                 "layout": dict(V.default_layout(), cover=True)}]},
            {"id": "fv", "kind": "video", "name": "FIG-t",
             "hidden": False, "locked": False, "clips": [{
                 "id": "fig1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                 "source": {"kind": "image", "path": img, "w": 100,
                            "h": 100},
                 "layout": {"x": 0.1, "y": 0.5, "scale": 0.5, "rot": 0.0,
                            "keyframes": kfs}}]},
            {"id": "au", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ]
        wb.proj = proj
        wb._cur_aid = None
        wb._sel_clip = "fig1"
        app.processEvents()
        return proj

    KFS = [{"duration": 0, "x": 0.1, "y": 0.5, "scale": 0.5},
           {"duration": 1500, "x": 0.5, "y": 0.5, "scale": 0.5},
           {"duration": 1500, "x": 0.9, "y": 0.5, "scale": 0.5}]

    print("=" * 74)
    print("① 面板存在 + 下拉项")
    print("=" * 74)
    make(KFS)
    check("cmb_ease 存在", hasattr(wb, "cmb_ease"))
    check("btn_ease_clear 存在", hasattr(wb, "btn_ease_clear"))
    n = wb.cmb_ease.count()
    print("  下拉 %d 项（1 个「不设」+ 14 条曲线）" % n)
    check("15 项", n == 15, "%d" % n)
    print("  _ease_items[:4] = %r" % (wb._ease_items[:4],))
    check("首项是 None（不设）", wb._ease_items[0] is None)

    print()
    print("=" * 74)
    print("② 有 3 帧（2 段）时的回填")
    print("=" * 74)
    wb._fill_clip_props()
    app.processEvents()
    print("  hint: %s" % wb.ease_hint.text())
    check("hint 报 2 段", "2 段" in wb.ease_hint.text(),
          wb.ease_hint.text()[:50])
    check("清除按钮可用", wb.btn_ease_clear.isEnabled())

    print()
    print("=" * 74)
    print("③ 选一条曲线 -> 写进所有段")
    print("=" * 74)
    # 找 easeInOut 的索引
    idx = next(i for i, nm in enumerate(wb._ease_items)
               if nm == "easeInOut")
    wb.cmb_ease.setCurrentIndex(idx)
    app.processEvents()
    kfs = wb.proj["tracks"][1]["clips"][0]["layout"]["keyframes"]
    print("  keyframes ease: %r" % ([k.get("ease") for k in kfs],))
    check("两段都设了 easeInOut",
          kfs[0].get("ease") == "easeInOut"
          and kfs[1].get("ease") == "easeInOut")
    print("  hint: %s" % wb.ease_hint.text())
    check("hint 报 2 段有缓动", "2 段有缓动" in wb.ease_hint.text(),
          wb.ease_hint.text()[:60])

    print()
    print("=" * 74)
    print("④ 清除")
    print("=" * 74)
    wb._ease_clear()
    app.processEvents()
    kfs = wb.proj["tracks"][1]["clips"][0]["layout"]["keyframes"]
    print("  清除后: %r" % ([k.get("ease") for k in kfs],))
    check("全清掉了", all("ease" not in k for k in kfs))

    print()
    print("=" * 74)
    print("⑤ 没有关键帧时面板的表现")
    print("=" * 74)
    make([{"duration": 0, "x": 0.1, "y": 0.5, "scale": 0.5}])
    wb._fill_clip_props()
    app.processEvents()
    print("  hint: %s" % wb.ease_hint.text())
    check("提示没有关键帧", "没有布局关键帧" in wb.ease_hint.text(),
          wb.ease_hint.text()[:50])
    check("清除按钮禁用", not wb.btn_ease_clear.isEnabled())
    # 尝试选曲线应被拒绝
    before = wb.proj["tracks"][1]["clips"][0]["layout"]["keyframes"][0].copy()
    wb.cmb_ease.setCurrentIndex(2)
    app.processEvents()
    after = wb.proj["tracks"][1]["clips"][0]["layout"]["keyframes"][0]
    check("无关键帧时选曲线不改数据", before == after)

    print()
    print("=" * 74)
    print("⑥ 缓动真的影响渲染位置")
    print("=" * 74)
    make(KFS)
    clip = wb.proj["tracks"][1]["clips"][0]
    x_lin = V.layout_at_abs(clip, 0.75)["x"]
    idx = next(i for i, nm in enumerate(wb._ease_items) if nm == "easeIn")
    wb.cmb_ease.setCurrentIndex(idx)
    app.processEvents()
    clip = wb.proj["tracks"][1]["clips"][0]
    x_ein = V.layout_at_abs(clip, 0.75)["x"]
    print("  t=0.75s（第一段中点）: linear=%.4f  easeIn=%.4f"
          % (x_lin, x_ein))
    check("easeIn 落后（慢起）", x_ein < x_lin - 0.03,
          "%.4f vs %.4f" % (x_ein, x_lin))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
