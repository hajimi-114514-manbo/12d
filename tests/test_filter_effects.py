# -*- coding: utf-8 -*-
"""回归测试：每个滤镜参数都必须真的改变画面。

## 为什么需要这个测试

2026-12-14 用户反馈「滤镜效果没有还原文档中示例的效果」。查下来是三个
叠加的静默失效：

  ① **白名单缺键**：`_sanitize_filter` 只放行 24 个键，而 `_fx_chain`
     能读 27 个 —— `noise`/`pixelSize`/`sepia`/`vignetting`/
     `vignettingAlpha` 五个键**写进工程时就被丢弃**，用户设了等于没设。
  ② **`dotFilm` 声明未实现**：在白名单里躺了很久，`video_export.py`
     里出现 0 次。
  ③ **`bevel` 只给颜色键时恒被跳过**：`_fx_bevel` 开头
     `if bevel<=0 and thickness<=0: return`，而文档里 `火光/爆炸`、
     `室内暖光` 两条 bg 配方**只给 bevelRed/Green/Blue**，于是永远不生效;
     加上立绘层的 bevel 依赖 alpha 轮廓，而背景满幅不透明被直接跳过。

这三条的共同点：**参数能存、代码有函数、但画面不变**。光看代码发现不了，
必须逐项量像素。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, r"D:\scripts\temp\l2d_proto\python")
os.environ.pop("QT_QPA_PLATFORM", None)

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    import numpy as np
    import video_export as VE
    import video_model as V

    # ---- ① 白名单必须覆盖 _fx_chain 能读的全部键 ----
    print("== ① 白名单 vs 实际消费 ==")
    declared = set(V._FILTER_KEYS) | set(V._FILTER_BOOL_KEYS)
    # 逐项探针：给每个键一个"应该出效果"的值，看 _sanitize_filter 留不留
    probes = {
        "sepia": 0.6, "noise": 0.4, "pixelSize": 6, "vignette": 1.0,
        "vignettingAlpha": 0.6, "vignetting": True, "dotFilm": True,
    }
    got = V._sanitize_filter(dict(probes)) or {}
    lost = sorted(set(probes) - set(got))
    check("此前被丢弃的 6 个键现已保留", not lost, "仍丢: %r" % (lost,))

    # ---- ② 每个参数都要改变像素 ----
    print()
    print("== ② 逐项：参数是否真的改变画面 ==")
    rng = np.random.default_rng(42)
    h, w = 200, 280
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    base = np.stack([
        60 + 120 * (xx / w),
        80 + 100 * (yy / h),
        100 + 60 * ((xx + yy) / (w + h)),
    ], axis=-1).astype(np.float32)
    base[30:66, 50:96] = 250          # 亮斑：给 bloom
    base[120:165, 150:225] = 28       # 暗块：给 bevel 亮度梯度
    base += rng.normal(0, 4, base.shape).astype(np.float32)
    base = np.clip(base, 0, 255)
    ctx = {"t": 1.0, "seed": 7}

    CASES = [
        ("brightness", {"brightness": 0.5}),
        ("contrast", {"contrast": 1.6}),
        ("saturation", {"saturation": 0.2}),
        ("gamma", {"gamma": 2.2}),
        ("colorRed", {"colorRed": 128}),
        ("sepia", {"sepia": 0.8}),
        ("blur", {"blur": 4}),
        ("bloom", {"bloom": 1.0, "bloomBrightness": 1.5,
                   "bloomBlur": 8, "bloomThreshold": 0.5}),
        ("bevel", {"bevel": 1.5, "bevelThickness": 16,
                   "bevelRotation": 30, "bevelRed": 255,
                   "bevelGreen": 200, "bevelBlue": 120}),
        ("noise", {"noise": 0.5}),
        ("pixelSize", {"pixelSize": 8}),
        ("vignetting", {"vignetting": True, "vignette": 1.2}),
        ("glitchFilm", {"glitchFilm": True}),
        ("rgbFilm", {"rgbFilm": True}),
        ("oldFilm", {"oldFilm": True}),
        ("dotFilm", {"dotFilm": True, "pixelSize": 4}),
    ]
    for name, params in CASES:
        # 先过白名单（模拟真实写入路径），再渲染
        clean = V._sanitize_filter(dict(params))
        if not clean:
            check(name, False, "白名单把它全丢了")
            continue
        arr = base.copy()
        try:
            VE._fx_chain(arr, clean, ctx)
        except Exception as e:
            check(name, False, "异常 %r" % (e,))
            continue
        d = np.abs(arr - base)
        ok = float(d.mean()) > 0.3 and float((d > 2).mean() * 100) > 0.5
        check(name, ok, "mean diff %.2f  变化 %.1f%%"
              % (float(d.mean()), float((d > 2).mean() * 100)))

    # ---- ③ bevel 只给颜色也要生效（文档里两条 bg 配方就是这样）----
    print()
    print("== ③ bevel 只给颜色键 ==")
    arr = base.copy()
    VE._fx_chain(arr, {"bevelRed": 255, "bevelGreen": 194,
                       "bevelBlue": 125}, ctx)
    d = np.abs(arr - base)
    check("只给 bevelRGB 也出效果", float(d.mean()) > 0.05,
          "mean diff %.3f" % float(d.mean()))

    # ---- ④ 文档预设整体必须改变画面 ----
    print()
    print("== ④ 文档预设整体效果 ==")
    import film_filters as FF
    for nm in ("火光/爆炸", "面光·黄昏", "黑夜微光", "室内暖光"):
        f = FF.by_name(nm)
        if not f:
            check(nm, False, "库里没有")
            continue
        for layer in ("bg", "fig"):
            prm = f.get(layer)
            if not isinstance(prm, dict) or not prm:
                continue
            arr = base.copy()
            VE._fx_chain(arr, prm, ctx)
            d = np.abs(arr - base)
            check("%s/%s" % (nm, layer), float(d.mean()) > 0.5,
                  "mean diff %.2f" % float(d.mean()))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
