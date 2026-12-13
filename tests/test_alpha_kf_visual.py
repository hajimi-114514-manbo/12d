# -*- coding: utf-8 -*-
"""数值化确认不透明度关键帧圆点：空心 vs 实心 确实不同。

我看不到图片（read_image 只回元数据），所以用**客观指标 + ASCII 图**：

  ① 用「选中 vs 未选中」两张图的**差异峰值**精确定位圆心
     （选中只改变那一个圆点的外观，所以差异最大处就是它的中心；
      比按几何公式推算 y 稳得多 —— 之前反复取错行就是这么来的）
  ② 以该点为圆心，量「中心方块」与「周围一圈」的亮度差：
       空心 -> 周围亮(白描边)、中心暗(clip 底色) -> 差值显著为正
       实心 -> 都亮 -> 差值接近 0
  ③ 打印 ASCII 灰度图，人工也能核对形状
  ④ 反向：未选中的其它圆点在选中状态下**仍是空心**

用法：
    python tests/test_alpha_kf_visual.py
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAIL = []
RGB = " .:-=+*#%@"


def chk(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name
          + (("  " + detail) if detail else ""))
    if not cond:
        FAIL.append(name)


def main():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    import video_model as VM
    import clip_timeline as CT

    p = VM.new_project(1920, 1080, 30)
    tr = p["tracks"][0]
    c = VM.new_clip({"kind": "image", "path": "x.png"}, 0.0, 10.0, clip_id="k1")
    c["alpha_keyframes"] = [{"t": 0, "v": 0.2}, {"t": 5000, "v": 1.0},
                            {"t": 10000, "v": 0.4}]
    tr["clips"] = [c]
    p["tracks"] = [tr]

    panel = CT.ClipTimelinePanel(proj=p)
    panel._voice_track_on = False
    panel.resize(1600, 420)
    panel.area.resize(1600, 380)
    panel.refresh()
    a = panel.area

    x0 = panel.t_to_x(0.0)
    wpx = 10.0 * panel.pps
    dots = a._kf_dots_of(c, x0, wpx)
    mid_t, mid_v, mid_x = dots[1]
    left_x = dots[0][2]

    def lum(img, xx, yy):
        px = img.pixel(xx, yy)
        return (((px >> 16) & 0xFF) * 299 + ((px >> 8) & 0xFF) * 587
                + (px & 0xFF) * 114) // 1000

    def shot(sel):
        panel.kf_sel = sel
        a.update()
        img = a.grab().toImage()
        dpr = img.width() / float(max(1, a.width()))
        return img, dpr

    img_off, dpr = shot(None)
    img_on, _ = shot({"clip_id": "k1", "t": mid_t})
    print("grab %dx%d  dpr=%.2f  圆点（逻辑坐标）: x=%.1f, %.1f"
          % (img_off.width(), img_off.height(), dpr, left_x, mid_x))

    rows_geo = panel.row_geometry()
    y0, rh = (rows_geo[0][0], rows_geo[0][1]) if rows_geo else (22.0, 44.0)

    # ---- ① 差异区域的**重心**定位圆心 ----
    #
    # 不能用「差异密度峰值」：选中时多了一圈光晕，密度峰值会落在光晕
    # 上边缘，裁出来的框圆心偏上（实测圆点落在裁剪块最下面几行）。
    # 重心法：把所有差异像素的坐标平均，得到的是整个变化区域的几何中心，
    # 对光晕这种**近似对称**的装饰天然不敏感。
    def diff_centroid(imga, imgb, cx_hint, dpr):
        sx = sy = cnt = 0
        for yy in range(int(y0 * dpr), int((y0 + rh) * dpr)):
            for xx in range(int(cx_hint * dpr) - 12, int(cx_hint * dpr) + 13):
                if not (0 <= xx < imga.width() and 0 <= yy < imga.height()):
                    continue
                if imga.pixel(xx, yy) != imgb.pixel(xx, yy):
                    sx += xx
                    sy += yy
                    cnt += 1
        if not cnt:
            return None, 0
        return (sx / float(cnt), sy / float(cnt)), cnt

    cen, cnt = diff_centroid(img_off, img_on, mid_x, dpr)
    if cen is None:
        chk("选中状态确实改变了画面（有差异像素）", False, "0 个差异像素")
        return 1
    px, py = cen
    print("差异重心：设备像素 (%.1f,%.1f) -> 逻辑 (%.2f, %.2f)，共 %d 个差异像素"
          % (px, py, px / dpr, py / dpr, cnt))
    chk("差异重心落在圆点的 x 上", abs(px / dpr - mid_x) <= 4.0,
        "%.2f vs %.2f" % (px / dpr, mid_x))
    chk("差异重心落在行内", y0 <= py / dpr <= y0 + rh, "y=%.2f" % (py / dpr))
    px, py = int(round(px)), int(round(py))

    # ---- ② 中心 vs 周围 ----
    def crop(img, xc, yc, half):
        m = []
        for yy in range(yc - half, yc + half + 1):
            row = []
            for xx in range(xc - half, xc + half + 1):
                if 0 <= xx < img.width() and 0 <= yy < img.height():
                    row.append(lum(img, xx, yy))
                else:
                    row.append(0)
            m.append(row)
        return m

    def hollow_metric(m, inner=1):
        n_ = len(m)
        H = n_ // 2
        holes, body = [], []
        for y in range(n_):
            for x in range(n_):
                d = max(abs(y - H), abs(x - H))
                if d <= inner:
                    holes.append(m[y][x])
                elif inner < d <= H - 1:
                    body.append(m[y][x])
        h = sum(holes) / float(len(holes)) if holes else -1
        b = sum(body) / float(len(body)) if body else -1
        return h, b, b - h

    def ascii_of(m):
        return ["   " + "".join(RGB[min(9, v // 26)] for v in row) for row in m]

    HALF = 7
    m_off = crop(img_off, px, py, HALF)
    m_on = crop(img_on, px, py, HALF)
    h_off, b_off, hm_off = hollow_metric(m_off)
    h_on, b_on, hm_on = hollow_metric(m_on)

    print()
    print("=" * 78)
    print("圆心 3x3 均值 vs 周围一圈均值")
    print("=" * 78)
    print("  未选中：中心 %6.1f  周围 %6.1f  (周围-中心 = %+7.1f)"
          % (h_off, b_off, hm_off))
    print("  选中  ：中心 %6.1f  周围 %6.1f  (周围-中心 = %+7.1f)"
          % (h_on, b_on, hm_on))
    chk("未选中是空心（周围明显亮于中心，> 20）", hm_off > 20, "%+.1f" % hm_off)
    chk("选中是实心（中心不再暗于周围，< 20）", hm_on < 20, "%+.1f" % hm_on)
    chk("选中后中心变亮（+15 以上）", h_on > h_off + 15,
        "%.1f -> %.1f" % (h_off, h_on))

    print()
    print("未选中的圆点（空心：一圈亮、中间暗）：")
    for ln in ascii_of(m_off):
        print(ln)
    print()
    print("选中的圆点（实心 + 光晕：中间亮块）：")
    for ln in ascii_of(m_on):
        print(ln)

    # ---- ④ 只选中一个时，其它圆点**没有**变成实心 ----
    #
    # 这条断言用「该处有没有亮像素」这个最粗的判据就够：
    # 目的是排除「选中一个把全部点亮了」这种 bug。
    # 不用「周围-中心」指标 —— 端点圆点正好压在 clip 边界上，裁剪窗口
    # 必然混进边界外的底色，那个指标在这里不可靠（实测会得到 -103）。
    def bright_count(img, cx_dev, cy_dev, half):
        n_ = 0
        for yy in range(cy_dev - half, cy_dev + half + 1):
            for xx in range(cx_dev - half, cx_dev + half + 1):
                if 0 <= xx < img.width() and 0 <= yy < img.height():
                    if lum(img, xx, yy) > 200:
                        n_ += 1
        return n_

    cx_end = int(round(left_x * dpr))
    b_on = bright_count(img_on, cx_end, py, HALF)
    b_off = bright_count(img_off, cx_end, py, HALF)
    print()
    print("左端圆点处「亮像素」数：未选中 %d  选中中间那个后 %d" % (b_off, b_on))
    chk("端点圆点确实存在（有亮像素）", b_off > 10, "%d" % b_off)
    # 实心会显著增加亮像素；这里只要求「没被点亮成实心」（增幅有限）
    chk("选中间那个不会把端点也变成实心（亮像素增幅 < 60）",
        b_on - b_off < 60, "%d -> %d" % (b_off, b_on))

    print()
    print("=" * 78)
    print("结果：%s" % ("全部通过 ✅" if not FAIL else "%d 项失败 -> %s"
                      % (len(FAIL), FAIL)))
    print("=" * 78)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
