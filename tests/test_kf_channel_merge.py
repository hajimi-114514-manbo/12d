# -*- coding: utf-8 -*-
"""验证「按通道合并」的两面性：
   ① 有关键帧的通道 -> 用自己的（不被跟随吞）
   ② 没关键帧的通道 -> 仍能用继承值（跟随本来的用途）
"""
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
    import video_model as V

    print("=" * 74)
    print("① _clip_has_kf_channel 判定")
    print("=" * 74)
    c = {"layout": {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0,
                    "keyframes": [{"duration": 0, "x": 0.2},
                                  {"duration": 1000, "x": 0.8}]}}
    check("x 有关键帧", V._clip_has_kf_channel(c, "x") is True)
    check("y 无关键帧", V._clip_has_kf_channel(c, "y") is False)
    check("scale 无关键帧", V._clip_has_kf_channel(c, "scale") is False)
    # 只 1 帧不算动画
    c1 = {"layout": {"keyframes": [{"duration": 0, "x": 0.2}]}}
    check("单帧不算", V._clip_has_kf_channel(c1, "x") is False)
    # 无 keyframes
    check("无 kf", V._clip_has_kf_channel({"layout": {}}, "x") is False)

    print()
    print("=" * 74)
    print("② merge_layout_with_inherited 按通道合并")
    print("=" * 74)
    own = {"x": 0.70, "y": 0.30, "scale": 0.9, "rot": 0.0}
    inh = {"x": 0.10, "y": 0.80, "scale": 0.5, "rot": 15.0}
    clip = {"layout": {"keyframes": [{"duration": 0, "x": 0.3},
                                     {"duration": 1000, "x": 0.9}]}}
    got = V.merge_layout_with_inherited(own, inh, clip)
    print("  自己: %r" % (own,))
    print("  继承: %r" % (inh,))
    print("  合并: %r" % (got,))
    check("x 用自己的 0.70（有关键帧）", got["x"] == 0.70, "%r" % got["x"])
    check("y 用继承的 0.80", got["y"] == 0.80, "%r" % got["y"])
    check("scale 用继承的 0.5", got["scale"] == 0.5, "%r" % got["scale"])
    check("rot 用继承的 15.0", got["rot"] == 15.0, "%r" % got["rot"])
    check("不污染入参", own["x"] == 0.70 and inh["x"] == 0.10)

    print()
    print("=" * 74)
    print("③ 没有 keyframes 的 clip -> 全部用继承值（跟随原语义）")
    print("=" * 74)
    clip_nokf = {"layout": {}}
    got2 = V.merge_layout_with_inherited(own, inh, clip_nokf)
    check("全部继承", got2 == inh, "%r" % (got2,))

    print()
    print("=" * 74)
    print("④ 导出端到端：只动 x、y 靠继承")
    print("=" * 74)
    import numpy as np
    import cv2
    import video_export as VE

    tmp = os.path.join(os.environ.get("TEMP", "."), "_kfch")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "f.png")
    a = np.zeros((200, 200, 4), np.uint8)
    a[:, :] = (60, 140, 220, 255)
    cv2.imwrite(img, a)

    # c1 静态 x=0.5 y=0.20；c2 只有 x 关键帧，y 未指定 -> 应继承 0.20
    c1 = {"id": "c1", "start": 0.0, "dur": 2.0, "src_in": 0.0,
          "source": {"kind": "image", "path": img, "w": 200, "h": 200},
          "layout": dict(V.default_layout(), x=0.5, y=0.20, scale=0.5)}
    c2 = {"id": "c2", "start": 2.0, "dur": 4.0, "src_in": 0.0,
          "source": {"kind": "image", "path": img, "w": 200, "h": 200},
          "layout": dict(V.default_layout(), x=0.30, y=0.90, scale=0.5,
                         keyframes=[{"duration": 0, "x": 0.30},
                                    {"duration": 2000, "x": 0.90}])}
    proj = {"type": "muppet_video", "version": 1,
            "width": 640, "height": 360, "fps": 30.0, "dialogue": [],
            "tracks": [
                {"id": "v1", "kind": "video", "name": "FIG-灯",
                 "hidden": False, "locked": False, "clips": [c1, c2]},
                {"id": "a1", "kind": "audio", "name": "音频轨 1",
                 "hidden": False, "locked": False, "clips": []}]}

    from PySide6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    import video_source as VS
    cache = {}

    def src_get(sd):
        k = str(sd.get("path"))
        s = cache.get(k)
        if s is None:
            s = VS.open_source(sd)
            cache[k] = s
        return s

    def bbox(proj_, t):
        canvas = np.zeros((360, 640, 3), np.uint8)
        out = VE.compose_frame(proj_, t, src_get, canvas=canvas, aid=None,
                               subtitle=False)
        if out is None:
            return None, None
        aa = np.asarray(out)
        m = aa.sum(axis=2) > 12
        cols = np.where(m.any(axis=0))[0]
        rows = np.where(m.any(axis=1))[0]
        if not len(cols):
            return None, None
        return float(cols.mean()), float(rows.mean())

    cx1, cy1 = bbox(proj, 1.0)      # c1
    cx2a, cy2a = bbox(proj, 2.4)    # c2 早期
    cx2b, cy2b = bbox(proj, 5.5)    # c2 后期
    print("  c1  中心 (%.1f, %.1f)" % (cx1, cy1))
    print("  c2 早期 (%.1f, %.1f)" % (cx2a, cy2a))
    print("  c2 后期 (%.1f, %.1f)" % (cx2b, cy2b))
    check("c2 x 有动画（水平移动 > 100px）",
          abs(cx2b - cx2a) > 100, "%.1f px" % abs(cx2b - cx2a))
    check("c2 y 继承 c1 的 0.20（与 c1 的 y 接近，差 < 20px）",
          abs(cy2a - cy1) < 20, "c2y=%.1f c1y=%.1f" % (cy2a, cy1))
    check("c2 y 不是自己的 0.90（否则会明显偏低）",
          abs(cy2a - cy1) < abs(cy2a - 360 * 0.90),
          "c2y=%.1f  自己应是 %.0f" % (cy2a, 360 * 0.90))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
