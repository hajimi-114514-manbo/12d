# -*- coding: utf-8 -*-
"""端到端验证「跟随前一个片段」。

用户需求：「给人物 clip 添加一个'跟随'的开关，默认开启，开启时该 clip
自动应用前面一个 clip 最后一帧时的位置和大小和 alpha 和滤镜属性。
若该 clip 前面没有 clip，则默认属性」

验证要点：
  ① 默认开启（缺键 = True）
  ② 前驱有关键帧时，取的是**末帧采样值**而非它的静态 layout
  ③ 前驱没有 clip -> 默认属性
  ④ 关闭跟随 -> 用自己的静态值
  ⑤ 导出像素级：跟随开启时，两个 clip 的画面位置一致（无缝接上）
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
    import numpy as np
    import cv2
    import video_model as V

    print("== ① 默认开启 ==")
    c_plain = {"id": "c1"}
    check("缺键 = 开启", V.follow_enabled(c_plain) is True)
    check("显式 False = 关闭",
          V.follow_enabled({"id": "c1", "follow_prev": False}) is False)
    check("显式 True = 开启",
          V.follow_enabled({"id": "c1", "follow_prev": True}) is True)

    print()
    print("== ② 前驱有关键帧：取末帧采样值 ==")
    tr = {"name": "FIG-灯", "clips": [
        {"id": "c1", "start": 0.0, "dur": 5.0,
         "layout": {"x": 0.2, "y": 0.4, "scale": 0.5, "rot": 0.0,
                    "keyframes": [{"scale": 0.5, "duration": 0},
                                  {"scale": 2.0, "duration": 3000},
                                  {"x": 0.9, "duration": 1000}]},
         "alpha": 0.35,
         "filter": {"brightness": 0.55, "bevel": 1.0}},
        {"id": "c2", "start": 5.0, "dur": 5.0,
         "layout": {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0}},
    ]}
    c1, c2 = tr["clips"]
    end_lay = V.layout_at_abs(c1, 5.0)
    print("  c1 静态 layout : x=0.2  y=0.4  scale=0.5")
    print("  c1 末帧 layout : x=%.2f y=%.2f scale=%.2f"
          % (end_lay["x"], end_lay["y"], end_lay["scale"]))
    inh = V.inherited_of(tr, c2)
    check("继承到前驱末帧（不是静态值）",
          abs(inh["layout"]["x"] - end_lay["x"]) < 1e-6
          and abs(inh["layout"]["scale"] - end_lay["scale"]) < 1e-6,
          "得到 x=%.2f scale=%.2f" % (inh["layout"]["x"],
                                      inh["layout"]["scale"]))
    check("与静态值确实不同",
          abs(inh["layout"]["x"] - 0.2) > 0.1,
          "x=%.2f vs 静态 0.2" % inh["layout"]["x"])
    check("alpha 继承", abs(inh["alpha"] - 0.35) < 1e-6,
          "%.3f" % inh["alpha"])
    check("filter 继承", inh["filter"] == {"brightness": 0.55, "bevel": 1.0},
          "%r" % (inh["filter"],))
    check("不继承 keyframes（否则会重播动画）",
          "keyframes" not in inh["layout"])

    print()
    print("== ③ 前驱没有 clip -> 保持自己的属性（跟随无目标）==")
    tr2 = {"name": "FIG-灯", "clips": [
        {"id": "d1", "start": 0.0, "dur": 5.0,
         "layout": {"x": 0.9, "y": 0.1, "scale": 3.0, "rot": 45.0}},
    ]}
    inh2 = V.inherited_of(tr2, tr2["clips"][0])
    # 用户确认的语义：无前驱 = 跟随无事可做，**保持自己的属性**，
    # 不是把 layout 强制重置成默认值（那会毁掉用户拖好的构图）。
    check("无前驱返回 None（不覆盖）", inh2 is None, "%r" % (inh2,))
    lay_own = V.layout_at_abs(tr2["clips"][0], 1.0)
    check("自己的 layout 未被改动",
          abs(lay_own["x"] - 0.9) < 1e-9 and abs(lay_own["scale"] - 3.0) < 1e-9,
          "x=%.3f scale=%.3f" % (lay_own["x"], lay_own["scale"]))

    print()
    print("== ④ 关闭跟随 -> 用自己的值 ==")
    tr3 = {"name": "FIG-灯", "clips": [
        {"id": "e1", "start": 0.0, "dur": 5.0,
         "layout": {"x": 0.1, "y": 0.1, "scale": 0.3, "rot": 0.0}},
        {"id": "e2", "start": 5.0, "dur": 5.0, "follow_prev": False,
         "layout": {"x": 0.8, "y": 0.8, "scale": 2.5, "rot": 0.0}},
    ]}
    check("关闭时 inherited_of 返回 None",
          V.inherited_of(tr3, tr3["clips"][1]) is None)

    print()
    print("== ⑤ 导出像素级：跟随开启后两个 clip 位置一致 ==")
    tmp = os.path.join(os.environ.get("TEMP", "."), "_followtest")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "fig.png")
    a = np.zeros((200, 200, 4), np.uint8)
    a[:, :] = (60, 140, 220, 255)
    cv2.imwrite(img, a)

    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    import video_export as VE
    import video_source as VS

    def mkproj(follow_on):
        # 注意：source 用 **image** 而不是 puppet ——
        # puppet 源需要真实 Live2D 模型，测试里用 png 冒充会渲染成全黑
        # （那是测试素材问题，不是跟随功能问题）。跟随的判定只看轨名
        # 是否 FIG 开头，与 source.kind 无关，所以 image 同样能验证。
        c1 = {"id": "f1", "start": 0.0, "dur": 2.0, "src_in": 0.0,
              "source": {"kind": "image", "path": img, "w": 200, "h": 200},
              "layout": dict(V.default_layout(), x=0.25, y=0.5, scale=0.5)}
        c2 = {"id": "f2", "start": 2.0, "dur": 2.0, "src_in": 0.0,
              "source": {"kind": "image", "path": img, "w": 200, "h": 200},
              "layout": dict(V.default_layout(), x=0.75, y=0.5, scale=1.5)}
        if not follow_on:
            c2["follow_prev"] = False
        return {
            "type": "muppet_video", "version": 1,
            "width": 640, "height": 360, "fps": 30.0, "dialogue": [],
            "tracks": [
                {"id": "v1", "kind": "video", "name": "FIG-灯",
                 "hidden": False, "locked": False, "clips": [c1, c2]},
                {"id": "a1", "kind": "audio", "name": "音频轨 1",
                 "hidden": False, "locked": False, "clips": []},
            ],
        }

    _cache = {}

    def src_get(sd):
        k = str(sd.get("path"))
        s = _cache.get(k)
        if s is None:
            s = VS.open_source(sd)
            _cache[k] = s
        return s

    def bbox_center(proj, t):
        canvas = np.zeros((360, 640, 3), np.uint8)
        out = VE.compose_frame(proj, t, src_get, canvas=canvas,
                               aid=None, subtitle=False)
        if out is None:
            return None
        aa = np.asarray(out)
        m = aa.sum(axis=2) > 12
        cols = np.where(m.any(axis=0))[0]
        rows = np.where(m.any(axis=1))[0]
        if not len(cols):
            return None
        return (float(cols.mean()), float(cols.max() - cols.min() + 1),
                float(rows.max() - rows.min() + 1))

    # 跟随开启：c2 应该和 c1 同位置同大小
    p_on = mkproj(True)
    b1 = bbox_center(p_on, 1.0)     # c1 内
    b2 = bbox_center(p_on, 3.0)     # c2 内（跟随）
    print("  跟随开启：c1 中心x=%.1f 宽=%.0f | c2 中心x=%.1f 宽=%.0f"
          % (b1[0], b1[1], b2[0], b2[1]))
    check("c2 与 c1 位置一致（差 < 3px）", abs(b1[0] - b2[0]) < 3.0,
          "差 %.1f" % abs(b1[0] - b2[0]))
    check("c2 与 c1 宽度一致（差 < 5px）", abs(b1[1] - b2[1]) < 5.0,
          "差 %.1f" % abs(b1[1] - b2[1]))

    # 跟随关闭：c2 用自己更大的 x=0.75 / scale=1.5，应明显更靠右更大
    p_off = mkproj(False)
    b1o = bbox_center(p_off, 1.0)
    b2o = bbox_center(p_off, 3.0)
    print("  跟随关闭：c1 中心x=%.1f 宽=%.0f | c2 中心x=%.1f 宽=%.0f"
          % (b1o[0], b1o[1], b2o[0], b2o[1]))
    check("关闭时 c2 明显更靠右", b2o[0] > b1o[0] + 30,
          "%.1f vs %.1f" % (b2o[0], b1o[0]))
    check("关闭时 c2 明显更大", b2o[1] > b1o[1] * 1.5,
          "%.0f vs %.0f" % (b2o[1], b1o[1]))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
