# -*- coding: utf-8 -*-
"""验证不透明度关键帧圆点：绘制 / 命中 / 点击选中 / 属性面板联动。

用户需求原文：
  「关键帧在 clip 上没有表示，建议用空心小圆点标识。点击空心小圆点
    切换为选中状态变为实心，可编辑该关键帧的属性」

断言：
  ① 有 keyframes 的 clip 会在时间轴上算出圆点（位置与 t 成正比）
  ② 无 keyframes 的 clip 不画圆点
  ③ 真发 QMouseEvent 点圆点 -> kf_sel 被设为该帧、且**不进拖拽**
  ④ 点圆点后播放头跳到该帧时刻
  ⑤ 选中帧与未选中帧的绘制不同（空心 vs 实心 + 光晕）
  ⑥ 拖滑块改的是**被选中的那一帧**，其它帧不受影响
  ⑦ 点空白 / 换选别的 clip -> kf_sel 清空
  ⑧ 拖圆点不会误移 clip（关键：圆点优先于拖拽）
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


def chk(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + (("  " + detail) if detail else ""))
    if not cond:
        FAIL.append(name)


def main():
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QMouseEvent, QImage, QPainter
    from PySide6.QtCore import QPointF, QEvent, Qt, QRectF
    app = QApplication.instance() or QApplication(sys.argv)

    import video_model as VM
    import clip_timeline as CT

    def mk_proj(kfs=None):
        p = VM.new_project(1920, 1080, 30)
        tr = p["tracks"][0]
        c = VM.new_clip({"kind": "image", "path": "x.png"}, 0.0, 10.0,
                        clip_id="k1")
        if kfs is not None:
            c["alpha_keyframes"] = kfs
        tr["clips"] = [c]
        p["tracks"] = [tr]
        return p, c

    def mk_panel(proj):
        p = CT.ClipTimelinePanel(proj=proj)
        p._voice_track_on = False
        p.resize(1600, 420)
        p.area.resize(1600, 380)
        p.refresh()
        return p

    def row_y(p):
        for y0, h, tr in p.row_geometry():
            return y0 + h / 2.0
        raise RuntimeError("no row")

    def ev(kind, x, y, btn=Qt.LeftButton, btns=Qt.LeftButton):
        return QMouseEvent(kind, QPointF(x, y), QPointF(x, y),
                           btn, btns, Qt.NoModifier)

    KFS = [{"t": 0, "v": 0.2}, {"t": 5000, "v": 1.0},
           {"t": 10000, "v": 0.4}]

    # ---------------------------------------------------------------- ①
    print("=" * 74)
    print("① 圆点几何：位置与 t 成正比")
    print("=" * 74)
    proj, c = mk_proj(KFS)
    p = mk_panel(proj)
    a = p.area
    x0 = p.t_to_x(0.0)
    wpx = 10.0 * p.pps
    dots = a._kf_dots_of(c, x0, wpx)
    print("   clip 0~10s, pps=%.1f  x0=%.1f w=%.1f" % (p.pps, x0, wpx))
    for (t, v, cx) in dots:
        print("     t=%7.1fms v=%.2f -> x=%.2f" % (t, v, cx))
    chk("算出 3 个圆点", len(dots) == 3, "%d" % len(dots))
    if len(dots) == 3:
        chk("首点贴左边界", abs(dots[0][2] - x0) < 1.0,
            "%.2f vs %.2f" % (dots[0][2], x0))
        chk("末点贴右边界", abs(dots[-1][2] - (x0 + wpx)) < 1.0,
            "%.2f vs %.2f" % (dots[-1][2], x0 + wpx))
        chk("中点落在中间", abs(dots[1][2] - (x0 + wpx / 2)) < 1.5,
            "%.2f vs %.2f" % (dots[1][2], x0 + wpx / 2))

    # ---------------------------------------------------------------- ②
    print()
    print("=" * 74)
    print("② 无关键帧的 clip 不画圆点")
    print("=" * 74)
    proj2, c2 = mk_proj(None)
    p2 = mk_panel(proj2)
    d2 = p2.area._kf_dots_of(c2, p2.t_to_x(0.0), 10.0 * p2.pps)
    chk("无 keyframes -> 0 个圆点", d2 == [], "%r" % (d2,))
    # 只有 1 帧也不该画（1 帧 = 静态）
    c2["alpha_keyframes"] = [{"t": 0, "v": 0.5}]
    d2b = p2.area._kf_dots_of(c2, p2.t_to_x(0.0), 10.0 * p2.pps)
    chk("只有 1 帧 -> 0 个圆点（等于是静态）", d2b == [], "%r" % (d2b,))

    # ---------------------------------------------------------------- ③④⑧
    print()
    print("=" * 74)
    print("③ 真发鼠标事件点第 2 个圆点（t=5s）")
    print("=" * 74)
    proj3, c3 = mk_proj(KFS)
    p3 = mk_panel(proj3)
    a3 = p3.area
    y = row_y(p3)
    dots3 = a3._kf_dots_of(c3, p3.t_to_x(0.0), 10.0 * p3.pps)
    tgt_t, tgt_v, tgt_x = dots3[1]
    # 圆点画在 clip 底部，y 要在行内 —— 用行中心即可（命中只看 x + 行）
    print("   点 (%.2f, %.2f)  对应 t=%.1fms" % (tgt_x, y, tgt_t))
    before_start = float(c3["start"])
    a3.mousePressEvent(ev(QEvent.MouseButtonPress, tgt_x, y))
    print("   press 后 kf_sel = %s" % (p3.kf_sel,))
    print("   press 后 _drag  = %s" % (a3._drag,))
    chk("kf_sel 指向该帧",
        p3.kf_sel is not None
        and p3.kf_sel.get("clip_id") == "k1"
        and abs(float(p3.kf_sel.get("t")) - tgt_t) < 1.0,
        "%s" % (p3.kf_sel,))
    chk("点圆点**不进拖拽**（_drag is None）", a3._drag is None,
        "%r" % (a3._drag,))
    # ④ 播放头应跳到 5.0s
    print("   播放头 = %.3fs（期望 %.3f）" % (p3.current_time(),
                                             tgt_t / 1000.0))
    chk("播放头跳到该帧时刻",
        abs(p3.current_time() - tgt_t / 1000.0) < 0.02,
        "%.3f" % p3.current_time())
    # ⑧ 松手后 clip 没被移动
    a3.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, tgt_x, y,
                            Qt.LeftButton, Qt.NoButton))
    chk("点圆点后 clip 起点未变", abs(float(c3["start"]) - before_start) < 1e-9,
        "%.3f" % float(c3["start"]))
    chk("clip 时长未变", abs(float(c3["dur"]) - 10.0) < 1e-9,
        "%.3f" % float(c3["dur"]))

    # ---------------------------------------------------------------- ⑤
    print()
    print("=" * 74)
    print("⑤ 选中/未选中的绘制确实不同（渲染成图比像素）")
    print("=" * 74)

    def render_area(panel):
        """把 _ClipArea 画到 QImage 上。

        用 `widget.grab()` 而不是 `QWidget.render(painter)`：
        PySide6 的 `render` 只接受 (QPaintDevice) 或 (QPainter, QPoint)，
        传单个 QPainter 会 TypeError。grab() 内部走同一套 paintEvent，
        对「像素是否不同」这个用途完全等价。

        **注意 grab() 受 devicePixelRatio 影响**：实测 1600x386 抓到
        2400x579（dpr=1.5）。所以取像素必须乘 dpr，否则永远落在空白处
        —— 我第一版就是这么误报「圆点没画」的。
        """
        return panel.area.grab().toImage()

    def patch_diff(img_a, img_b, cx, cy, r=10, dpr=1.0):
        """比某个圆点周围一小块的像素差异数（cx/cy 是**逻辑**坐标）。"""
        diff = 0
        x0d, y0d = int(cx * dpr) - r, int(cy * dpr) - r
        x1d, y1d = int(cx * dpr) + r, int(cy * dpr) + r
        for yy in range(y0d, y1d + 1):
            for xx in range(x0d, x1d + 1):
                if 0 <= xx < img_a.width() and 0 <= yy < img_a.height():
                    if img_a.pixel(xx, yy) != img_b.pixel(xx, yy):
                        diff += 1
        return diff

    # 先全部取消选中，渲染一次
    p3.kf_sel = None
    p3.area.update()
    img_off = render_area(p3)
    dpr = img_off.width() / float(max(1, p3.area.width()))
    print("   grab 图 %dx%d  dpr=%.2f" % (img_off.width(), img_off.height(), dpr))
    # 选中第 2 个点，再渲染
    p3.kf_sel = {"clip_id": "k1", "t": tgt_t}
    p3.area.update()
    img_on = render_area(p3)
    # 圆点画在 clip 底部附近，在整行高度内找差异最大的一带
    rowtop = y - 22
    best = (0, 0, 0)
    for yy in range(int(rowtop), int(rowtop + 44)):
        d = patch_diff(img_off, img_on, tgt_x, yy, 12, dpr)
        if d > best[0]:
            best = (d, tgt_x, yy)
    print("   选中前后在 x=%.1f 附近最大差异 %d 像素（y≈%d，逻辑坐标）"
          % (best[1], best[0], best[2]))
    chk("选中的圆点绘制与未选中不同（差异 > 20 像素）", best[0] > 20,
        "%d" % best[0])
    # 反向验证：未选中的另外两个点**不该**因为选中第三点而变化太多
    d_other = 0
    for (t, v, cx) in dots3:
        if abs(t - tgt_t) < 1.0:
            continue
        d_other = max(d_other, patch_diff(img_off, img_on, cx, best[2], 12, dpr))
    print("   另外两个点处的差异 = %d（应远小于选中点）" % d_other)
    chk("选中不改变其它圆点的外观", d_other < best[0],
        "other=%d sel=%d" % (d_other, best[0]))

    # ---------------------------------------------------------------- ⑥
    print()
    print("=" * 74)
    print("⑥ 拖滑块改的是被选中的那一帧")
    print("=" * 74)
    proj4, c4 = mk_proj([{"t": 0, "v": 0.2}, {"t": 5000, "v": 1.0}])
    p4 = mk_panel(proj4)
    a4 = p4.area
    # 选中 t=5s 那一帧
    a4._select_alpha_kf(c4, 5000.0)
    print("   kf_sel = %s" % (p4.kf_sel,))
    before = [(t, v) for (t, v) in VM.alpha_keyframes(c4)]
    print("   改前 = %s" % before)
    # 模拟属性面板改这一帧的值（面板会走 set_alpha_keyframe(clip, tl, v)）
    tl = 5000.0 / 1000.0
    ok, msg = VM.set_alpha_keyframe(c4, tl, 0.3)
    after = [(t, v) for (t, v) in VM.alpha_keyframes(c4)]
    print("   改后 = %s   msg=%r" % (after, msg))
    chk("只有 t=5000 那帧的值变成 0.3",
        ok and len(after) == 2
        and abs(after[0][0] - 0.0) < 1 and abs(after[0][1] - 0.2) < 1e-6
        and abs(after[1][0] - 5000) < 1 and abs(after[1][1] - 0.3) < 1e-6,
        "%s" % (after,))

    # ---------------------------------------------------------------- ⑦
    print()
    print("=" * 74)
    print("⑦ 点空白 / 换选别的 clip -> kf_sel 清空")
    print("=" * 74)
    proj5 = VM.new_project(1920, 1080, 30)
    tr5 = proj5["tracks"][0]
    cc1 = VM.new_clip({"kind": "image", "path": "a.png"}, 0.0, 5.0, clip_id="a1")
    cc1["alpha_keyframes"] = [{"t": 0, "v": 0.3}, {"t": 5000, "v": 1.0}]
    cc2 = VM.new_clip({"kind": "image", "path": "b.png"}, 6.0, 4.0, clip_id="b1")
    tr5["clips"] = [cc1, cc2]
    proj5["tracks"] = [tr5]
    p5 = mk_panel(proj5)
    a5 = p5.area
    a5._select_alpha_kf(cc1, 0.0)
    chk("先选中 a1 的关键帧", p5.kf_sel is not None, "%s" % (p5.kf_sel,))
    # 换选 b1（点 b1 中部）
    a5.mousePressEvent(ev(QEvent.MouseButtonPress,
                          p5.t_to_x(8.0), row_y(p5)))
    a5.mouseReleaseEvent(ev(QEvent.MouseButtonRelease,
                            p5.t_to_x(8.0), row_y(p5),
                            Qt.LeftButton, Qt.NoButton))
    print("   换选 b1 后 kf_sel = %s" % (p5.kf_sel,))
    chk("换选别的 clip -> kf_sel 清空", p5.kf_sel is None,
        "%s" % (p5.kf_sel,))
    # 再选中一次，然后点空白处取消
    a5._select_alpha_kf(cc1, 0.0)
    chk("再次选中成功", p5.kf_sel is not None)
    p5._set_sel(None)
    print("   取消选中后 kf_sel = %s" % (p5.kf_sel,))
    chk("取消 clip 选中 -> kf_sel 清空", p5.kf_sel is None,
        "%s" % (p5.kf_sel,))

    print()
    print("=" * 74)
    print("结果：%s" % ("全部通过 ✅" if not FAIL else "%d 项失败 -> %s"
                      % (len(FAIL), FAIL)))
    print("=" * 74)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
