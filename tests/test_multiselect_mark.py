# -*- coding: utf-8 -*-
"""多选标识回归：主选中用白框，多选非主选中用「蓝紫蒙层 + 粗描边」。

背景（用户 2026-12-13 反馈）：
  「目前只有选中单个 clip 的白框标识，没有选中多个 clip 的标识」

原实现：多选只是把单选白描边调成 alpha=130、宽 1.2。
实测左边缘只有 1~2 物理像素宽，抗锯齿后峰值对比仅 +5，
再乘 0.51 透明度 —— 肉眼确实看不出。

现在：多选 = 25% 蓝紫蒙层（整块）+ 2.4px 蓝紫描边（靠**色相**而非透明度区分）。

断言：
  ① 无选中：clip 内部是原始底色（橙 201,123,61）
  ② 单选：内部不变（不加蒙层），但左边界出现白色描边
  ③ 多选非主选中：内部**变色**（蒙层），左边界是**蓝紫**描边
  ④ 多选主选中：内部保持橙（不加蒙层），边界仍是白框
  ⑤ 三种状态的左边界像素颜色两两可区分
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
    clips = [VM.new_clip({"kind": "image", "path": "x%d.png" % i},
                         i * 3.0, 2.5, clip_id="c%d" % (i + 1))
             for i in range(3)]
    tr["clips"] = clips
    p["tracks"] = [tr]

    panel = CT.ClipTimelinePanel(proj=p)
    panel._voice_track_on = False
    panel.resize(1600, 420)
    panel.area.resize(1600, 380)
    panel.refresh()
    a = panel.area
    y0, h, _t = panel.row_geometry()[0]
    yc = y0 + h / 2.0

    def shot():
        a.update()
        img = a.grab().toImage()
        return img, img.width() / float(max(1, a.width()))

    def rgb_at(img, xl, yl, dpr):
        x, y = int(xl * dpr), int(yl * dpr)
        if not (0 <= x < img.width() and 0 <= y < img.height()):
            return None
        px = img.pixel(x, y)
        return ((px >> 16) & 0xFF, (px >> 8) & 0xFF, px & 0xFF)

    def inner(img, dpr, clip):
        """clip 内部远离边界的像素（+40px 处）。"""
        return rgb_at(img, panel.t_to_x(float(clip["start"])) + 40.0, yc, dpr)

    def edge(img, dpr, clip):
        """左边界附近的像素样本（返回整条扫描带，供断言自己挑）。

        实测量到的边界结构（ASCII 直看，dpr=1.5）：
            左边界: |DDD BBBBB OOOOOOO|
                    D = 深描边 C_CLIP_EDGE (20,25,33)
                    BBBBB = 蓝紫描边（约 5 设备像素）
                    O = 橙底
        **不能**用「离底色最远」挑像素：深描边 (20,25,33) 与橙底的
        曼哈顿距离 (291) 比蓝紫 (77,136,255) 的距离 (236) 更大，
        于是永远挑到深色，误判「没有蓝描边」（这里栽过一次）。
        改为返回整条带子，断言按**色相**自己找。
        """
        x0 = panel.t_to_x(float(clip["start"]))
        out = []
        for k in range(-6, 10):
            c = rgb_at(img, x0 + k / dpr, yc, dpr)
            if c is not None:
                out.append(c)
        return out

    def bluish(band):
        """带子里第一个「蓝紫」像素（B 明显大于 R）。"""
        for c in band:
            if c[2] > c[0] + 60 and c[2] > 120:
                return c
        return None

    def whitish(band):
        """带子里第一个「亮白」像素。"""
        for c in band:
            if min(c) > 180:
                return c
        return None

    BASE = (201, 123, 61)

    # ★ 用 c2（start=3.0s）当主体，**不要用 c1**：
    # c1 的 start=0，左边界正好压在时间轴原点那条装饰/播放头竖线上，
    # 扫描边界时会取到那条线（实测 (77,136,255) = accent 色），
    # 于是「无选中」也被测出有边界色 —— 与被测功能无关的干扰。
    probe_clip = clips[1]

    def edge_of(img, dpr, clip=None):
        clip = clip or probe_clip
        return edge(img, dpr, clip)

    # ---------- ① 无选中 ----------
    print("=" * 74)
    print("① 无选中（用 c2 避免贴在时间轴原点）")
    print("=" * 74)
    panel.set_selection([], None)
    img0, dpr = shot()
    i0 = inner(img0, dpr, probe_clip)
    band0 = edge_of(img0, dpr)
    print("   c2 内部 = %s" % (i0,))
    print("   边界带（x0-6..x0+9）: %s" % (band0,))
    chk("内部是原始橙底", i0 == BASE, "%s" % (i0,))
    chk("无选中时没有蓝紫描边", bluish(band0) is None, "%s" % (bluish(band0),))
    chk("无选中时没有亮白描边", whitish(band0) is None, "%s" % (whitish(band0),))

    # ---------- ② 单选 ----------
    print()
    print("=" * 74)
    print("② 单选 c2")
    print("=" * 74)
    panel.set_selection(["c2"], "c2")
    img1, dpr = shot()
    i1 = inner(img1, dpr, probe_clip)
    band1 = edge_of(img1, dpr)
    w1 = whitish(band1)
    print("   c2 内部 = %s" % (i1,))
    print("   边界带: %s" % (band1,))
    print("   找到亮白像素: %s" % (w1,))
    chk("单选不加蒙层（内部仍是橙底）", i1 == BASE, "%s" % (i1,))
    chk("单选边界出现亮白描边", w1 is not None, "%s" % (w1,))
    chk("单选**不是**蓝紫（与多选可区分）", bluish(band1) is None,
        "%s" % (bluish(band1),))

    # ---------- ③ 多选非主选中 ----------
    print()
    print("=" * 74)
    print("③ 多选 c1+c2+c3，主选中 c1 -> 看 c2（非主选中）")
    print("=" * 74)
    panel.set_selection(["c1", "c2", "c3"], "c1")
    img2, dpr = shot()
    i2 = inner(img2, dpr, probe_clip)
    band2 = edge_of(img2, dpr)
    b2 = bluish(band2)
    print("   c2 内部 = %s" % (i2,))
    print("   边界带: %s" % (band2,))
    print("   找到蓝紫像素: %s" % (b2,))
    chk("多选非主选中：内部被蒙层改变", i2 != BASE, "%s vs %s" % (i2, BASE))
    chk("多选非主选中：内部蓝色分量明显上升（蒙层是蓝紫）",
        i2 is not None and i2[2] > i0[2] + 30,
        "B: %d -> %d" % (i0[2], i2[2] if i2 else -1))
    chk("多选非主选中：边界出现蓝紫描边", b2 is not None, "%s" % (b2,))
    chk("多选非主选中：边界**不是**亮白（与单选可区分）",
        whitish(band2) is None, "%s" % (whitish(band2),))

    # ---------- ④ 多选主选中 ----------
    print()
    print("=" * 74)
    print("④ 多选中的主选中：不加蒙层；白框用中间 clip 验")
    print("=" * 74)
    i4 = inner(img2, dpr, clips[0])
    print("   c1 内部 = %s" % (i4,))
    chk("主选中不加蒙层（c1 内部仍是橙底）", i4 == BASE, "%s" % (i4,))
    # 白框不在 c1 上验：c1.start=0，左边界正好压在时间轴原点的装饰竖线上，
    # 那里被别的绘制覆盖（实测取不到白）。改把主选中换成 c2 来验。
    panel.set_selection(["c1", "c2", "c3"], "c2")
    img4b, dpr = shot()
    band_main = edge(img4b, dpr, clips[1])
    i_main = inner(img4b, dpr, clips[1])
    w_main = whitish(band_main)
    print("   主选中改为 c2：内部 = %s  边界白框 = %s" % (i_main, w_main))
    chk("多选中主选中仍有亮白框", w_main is not None, "%s" % (w_main,))
    chk("主选中不加蒙层（c2 内部回到橙底）", i_main == BASE, "%s" % (i_main,))

    # ---------- ⑤ 三者可区分 ----------
    print()
    print("=" * 74)
    print("⑤ 三种状态的边界像素两两可区分")
    print("=" * 74)
    w_sel = whitish(band1)
    b_multi = bluish(band2)
    print("   单选中边界 = %s（白）" % (w_sel,))
    print("   多选中(非主)边界 = %s（蓝紫）" % (b_multi,))
    print("   无选中边界带前 4 个 = %s" % (band0[:4],))

    def dist(x, y):
        return sum(abs(x[i] - y[i]) for i in range(3)) if x and y else -1

    dd = dist(w_sel, b_multi)
    print("   白 vs 蓝紫 距离 = %d" % dd)
    chk("单选白框与多选蓝框颜色差异显著（>= 60）", dd >= 60, "%d" % dd)
    # 无选中状态的判定在 ① 已覆盖（无蓝无白）。这里不能断言「全暗」：
    # 扫描带里必然包含 clip 内部的橙底 (201,123,61)，max 自然很高。
    # 只补一条：带里除底色与深描边外，不该出现第三种显著颜色。
    ok_colors = all(
        c == BASE or max(c) < 100                      # 橙底 或 深描边
        for c in band0)
    chk("无选中时带里只有「橙底 + 深描边」两种，无选中色",
        ok_colors, "%s" % (band0,))

    print()
    print("=" * 74)
    print("结果：%s" % ("全部通过 ✅" if not FAIL else "%d 项失败 -> %s"
                      % (len(FAIL), FAIL)))
    print("=" * 74)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
