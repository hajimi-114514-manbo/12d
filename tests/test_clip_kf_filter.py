# -*- coding: utf-8 -*-
"""回归测试：layout 大小关键帧 + clip 级滤镜，在**导出**里生效。

这两条都曾是「机制有、导出不生效」的静默 bug：
  · layout keyframes 插值正确，但所有导出调用点都不传 t
  · clip["filter"] 数据/UI/预览都有，导出链从不读它
共同特征：不报错、帧数正确、画面里有东西，只是效果没发生。

本测试用**像素级反证**锁住，换回旧实现必须失败。
"""
import io
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, r"D:\scripts\temp\l2d_proto\python")
os.environ.pop("QT_QPA_PLATFORM", None)

FAILS = []


def check(name, ok, detail=""):
    if ok:
        print("  PASS %s" % name)
    else:
        print("  FAIL %s  %s" % (name, detail))
        FAILS.append(name)


def _mk_img(path, rgba):
    import cv2
    import numpy as np
    a = np.zeros((300, 300, 4), np.uint8)
    a[:, :] = rgba
    cv2.imwrite(path, a)


def _proj(img, w=480, h=480, kfs=None, filt=None):
    import video_model as V
    lay = dict(V.default_layout(), scale=1.0)
    if kfs:
        lay["keyframes"] = kfs
    clip = {
        "id": "c1", "start": 0.0, "dur": 10.0, "src_in": 0.0,
        "source": {"kind": "image", "path": img, "w": 300, "h": 300},
        "layout": lay,
    }
    if filt:
        clip["filter"] = dict(filt)
    return {
        "type": "muppet_video", "version": 1,
        "width": w, "height": h, "fps": 30.0, "dialogue": [],
        "tracks": [{"id": "v1", "kind": "video", "name": "视频轨 1",
                    "hidden": False, "locked": False, "clips": [clip]},
                   {"id": "a1", "kind": "audio", "name": "音频轨 1",
                    "hidden": False, "locked": False, "clips": []}],
    }


def main():
    import numpy as np
    import video_model as V

    tmp = tempfile.mkdtemp(prefix="kffx_")
    img = os.path.join(tmp, "fig.png")
    _mk_img(img, (60, 140, 220, 255))

    # ---------- ① layout 关键帧 ----------
    print("== ① layout 大小关键帧 ==")
    clip_kf = {"id": "c1", "start": 2.0, "dur": 10.0,
               "layout": {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0,
                          "keyframes": [{"scale": 0.4, "duration": 0},
                                        {"scale": 2.0, "duration": 8000}]}}
    vals = [V.layout_at_abs(clip_kf, t)["scale"]
            for t in (2.0, 4.0, 6.0, 8.0, 10.0)]
    check("layout_at_abs 单调递增",
          all(vals[i] <= vals[i + 1] + 1e-6 for i in range(len(vals) - 1)),
          "vals=%s" % ["%.2f" % v for v in vals])
    check("首尾比约 5.0", abs(vals[-1] / vals[0] - 5.0) < 0.6,
          "实际 %.2f" % (vals[-1] / vals[0]))
    flat = [V.layout_at_abs(
        {"id": "c1", "start": 0.0, "dur": 10.0,
         "layout": {"x": .5, "y": .5, "scale": 1.0, "rot": 0.0}}, t)["scale"]
        for t in (0.0, 5.0, 9.0)]
    check("无 keyframes 恒定", max(flat) - min(flat) < 1e-9, "vals=%s" % flat)

    # 导出像素级
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    import video_export as VE
    import video_source as VS
    _c = {}

    def src_get(sd):
        k = str(sd.get("path"))
        s = _c.get(k)
        if s is None:
            s = VS.open_source(sd)
            _c[k] = s
        return s

    def red_width(proj, t):
        """立绘在画面中的水平跨度（像素）。

        用**非黑**判定而不是判红：canvas 底色是 0，贴上去的立绘非黑，
        这样与素材颜色无关，换任何颜色的测试图都成立。
        （第一版按「红色通道 > 100 且 G/B < 110」判，而测试图是
          (220,140,60)，G=140 不满足 <110，于是宽度恒为 0 —— 测试自身
          的 bug，不是实现问题。）
        """
        canvas = np.zeros((proj["height"], proj["width"], 3), np.uint8)
        out = VE.compose_frame(proj, t, src_get, canvas=canvas,
                               aid=None, subtitle=False)
        if out is None:
            return 0
        a = np.asarray(out)
        m = a.sum(axis=2) > 12
        cols = np.where(m.any(axis=0))[0]
        return int(cols.max() - cols.min() + 1) if len(cols) else 0

    pk = _proj(img, kfs=[{"scale": 0.3, "duration": 0},
                         {"scale": 1.6, "duration": 8000}])
    w0, w4, w8 = red_width(pk, 0.0), red_width(pk, 4.0), red_width(pk, 8.0)
    check("导出：关键帧让立绘变宽", w0 < w4 < w8,
          "%d -> %d -> %d" % (w0, w4, w8))
    ps = _proj(img)
    ws = [red_width(ps, t) for t in (0.0, 4.0, 8.0)]
    check("导出：无关键帧宽度恒定", max(ws) - min(ws) <= 2, "ws=%s" % ws)

    # ---------- ② clip 级滤镜 ----------
    print("== ② clip 级滤镜 ==")
    def mean_rgb(proj):
        canvas = np.zeros((proj["height"], proj["width"], 3), np.uint8)
        out = VE.compose_frame(proj, 1.0, src_get, canvas=canvas,
                               aid=None, subtitle=False)
        a = np.asarray(out).reshape(-1, 3)
        nz = a[a.sum(axis=1) > 12]
        return nz.mean(axis=0) if len(nz) else np.zeros(3)

    base = mean_rgb(_proj(img))
    dark = mean_rgb(_proj(img, filt={"brightness": 0.35}))
    check("无滤镜时原样输出",
          abs(base.mean() - 140.0) < 3.0, "mean=%.1f" % base.mean())
    # 220,140,60 -> *0.35 = 77,49,21，均值 49
    check("滤镜生效（brightness 0.35）",
          abs(dark.mean() - 49.0) < 6.0, "mean=%.1f（期望约49）" % dark.mean())
    check("滤镜确实改变了像素",
          abs(base.mean() - dark.mean()) > 50,
          "差 %.1f" % abs(base.mean() - dark.mean()))

    # 反证：gamma 也应生效（走另一条 LUT 分支）
    gm = mean_rgb(_proj(img, filt={"gamma": 2.2}))
    check("gamma 滤镜生效", abs(gm.mean() - base.mean()) > 5,
          "base=%.1f gamma=%.1f" % (base.mean(), gm.mean()))

    for s in _c.values():
        try:
            s.close()
        except Exception:
            pass
    try:
        import l2d_renderer as LR
        LR.shutdown()
    except Exception:
        pass

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
