# -*- coding: utf-8 -*-
"""镜头放大时人物/背景抖动 —— 亚像素定位回归。

## 现象（用户 2026-12-20）

镜头放大（setTempAnimation scale 1.0→1.06 等）时人物和背景「抖」。

## 根因（渲染层 bug，不是工程数据）

`layer_rect` 的 `ox = round(cx - nw/2)` + `nw = round(w*s)`：
s 连续变化时 nw 每帧变 1~3px，ox 的 round 让图层中心在
960 / 959.5 / 960.5 之间来回摆。实测 8话 t=44.0~46.5（easeOut
放大 1.0→1.06）75 帧里中心位移方向翻转 46 次。

## 修法

`_paste_prep` / `paste_layer` 改用 `layer_bounds`（浮点几何）+
`_affine_place_resized`（浮点缩放 + 亚像素平移 + 旋转）。
无亚像素偏移时走整数快速路径（与旧实现逐像素相同）。

## 断言

① 浮点几何中心恒定（scale-only 放大时 center 不摆）
② 旧 `layer_rect` 确实会摆（证明 bug 真实存在）
③ 渲染帧相位相关 dx 方向不翻转（抖动消失）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name
          + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    import math
    import numpy as np
    import cv2
    import video_export as VE
    import video_model as VM

    print("=" * 76)
    print("① 浮点几何中心恒定（scale-only 放大）")
    print("=" * 76)
    W, H = 1920, 1080
    lay0 = {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0}
    centers = []
    for i in range(76):
        s = 1.0 + 0.06 * (i / 75.0)
        lay = dict(lay0, scale=s)
        b = VE.layer_bounds(1920, 1080, W, H, lay)
        centers.append((b[0] + b[2]) / 2.0)
    print("  center 范围: %.4f .. %.4f" % (min(centers), max(centers)))
    check("★ 中心恒定（不随缩放摆）", max(centers) - min(centers) < 1e-6,
          "span=%.6f" % (max(centers) - min(centers)))

    print()
    print("=" * 76)
    print("② 旧 layer_rect 确实会摆（bug 存在性）")
    print("=" * 76)
    old_centers = []
    for i in range(76):
        s = 1.0 + 0.06 * (i / 75.0)
        lay = dict(lay0, scale=s)
        ox, oy, nw, nh = VE.layer_rect(1920, 1080, W, H, lay)
        old_centers.append(ox + nw / 2.0)
    span = max(old_centers) - min(old_centers)
    print("  旧 center 范围: %.2f .. %.2f (span=%.2f)"
          % (min(old_centers), max(old_centers), span))
    check("★ 旧实现中心在 ±0.5px 间摆（span≈1）", span > 0.5,
          "span=%.2f" % span)

    print()
    print("=" * 76)
    print("③ 渲染帧：放大时 dx 方向不翻转")
    print("=" * 76)
    # 造一张有纹理的图当背景（相位相关需要纹理）
    tmpdir = os.path.join(os.environ.get("TEMP", r"D:\scripts\temp"),
                          "cam_jitter")
    os.makedirs(tmpdir, exist_ok=True)
    png = os.path.join(tmpdir, "bg.png")
    rng = np.random.default_rng(7)
    img = (rng.integers(0, 255, (540, 960, 3), dtype=np.uint8))
    img = cv2.GaussianBlur(img, (3, 3), 0)
    cv2.imwrite(png, img)

    proj = VM.new_project(960, 540, 30.0)
    tr = proj["tracks"][0]
    tr["name"] = "BG"
    c = VM.new_clip({"kind": "image", "path": png, "src_dur": 100.0},
                    0.0, 10.0, clip_id="bg1")
    c["layout"] = {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0,
                   "cover": True}
    tr["clips"] = [c]
    proj["tracks"] = [tr]
    proj["effects"] = [{
        "t": 0.0,
        "cmd": ('setTempAnimation:[{"duration":0.0,"scale":{"x":1.0,"y":1.0},'
                '"position":{"x":0.0,"y":0.0},"ease":"easeOut"},'
                '{"duration":2500.0,"scale":{"x":1.06,"y":1.06},'
                '"position":{"x":0.0,"y":0.0}}] -target=bg-main')}]

    class SM:
        def __init__(self):
            self.c = {}

        def get(self, sd):
            k = str((sd or {}).get("path"))
            s = self.c.get(k)
            if s is None:
                import video_source as VS
                s = VS.open_source(sd)
                self.c[k] = s
            return s

    sm = SM()
    frames = []
    for k in range(76):
        t = k / 30.0
        arr = VE.compose_frame(proj, t, sm.get, subtitle=False)
        frames.append(arr)
    print("  渲染帧数:", len(frames))
    dxs = []
    for i in range(1, len(frames)):
        ga = cv2.cvtColor(frames[i - 1], cv2.COLOR_RGB2GRAY).astype(np.float32)
        gb = cv2.cvtColor(frames[i], cv2.COLOR_RGB2GRAY).astype(np.float32)
        h, w = ga.shape
        y0, y1 = int(h * 0.2), int(h * 0.8)
        x0, x1 = int(w * 0.2), int(w * 0.8)
        win = cv2.createHanningWindow((x1 - x0, y1 - y0), cv2.CV_32F)
        (dx, dy), resp = cv2.phaseCorrelate(ga[y0:y1, x0:x1],
                                            gb[y0:y1, x0:x1], win)
        dxs.append(dx)
    signs = [1 if x > 0.02 else (-1 if x < -0.02 else 0) for x in dxs]
    alt = sum(1 for i in range(1, len(signs))
              if signs[i] != 0 and signs[i - 1] != 0
              and signs[i] != signs[i - 1])
    print("  dx 前 12:", ["%.2f" % x for x in dxs[:12]])
    print("  方向翻转 %d / %d, |dx| 均值 %.3f"
          % (alt, len(signs), float(np.mean(np.abs(dxs)))))
    check("★ dx 方向不翻转（无来回抖）", alt <= 2, "翻转 %d 次" % alt)
    check("★ |dx| 小（平滑缩放）", float(np.mean(np.abs(dxs))) < 0.35,
          "%.3f" % float(np.mean(np.abs(dxs))))

    print()
    print("=" * 76)
    print("④ 静态默认布局：与旧行为逐像素相同（快速路径）")
    print("=" * 76)
    # 造一张 960x540 的图铺满画布：默认 layout → 直贴，应逐像素等于原图
    src = (rng.integers(0, 255, (540, 960, 3), dtype=np.uint8))
    canvas = np.zeros((540, 960, 3), np.uint8)
    lay_def = {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0}
    VE.paste_layer(canvas, src, lay_def)
    diff = int(np.abs(canvas.astype(np.int16)
                      - src.astype(np.int16)).max())
    check("★ 默认布局直贴逐像素一致", diff == 0, "maxdiff=%d" % diff)

    print()
    if FAILS:
        print("失败 %d 项:" % len(FAILS))
        for f in FAILS:
            print("  - " + f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())