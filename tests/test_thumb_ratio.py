# -*- coding: utf-8 -*-
"""验证 model_thumb.crop_png_bytes 现在产出**精确** dst_ratio 画幅。

回归点：tests/test_render_thumb.py 断言 `im.width*4 == im.height*3`。
修复前实测内容块 200x470 -> 输出 360x481（1440 != 1443）。
本脚本扫描大量输入，断言 100% 精确；并确认「只补透明边、不拉伸内容」。

见记忆卡 bug #12。用法：
    python tests/test_thumb_ratio.py
"""
import io
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAIL = []


def chk(name, cond, detail=""):
    if cond:
        print("  PASS  %s %s" % (name, detail))
    else:
        print("  FAIL  %s %s" % (name, detail))
        FAIL.append(name)


def main():
    from PIL import Image
    import model_thumb as MT

    print("被测文件:", MT.__file__)
    print()

    # ---------- 扫描：比例必须精确 ----------
    bad = []
    total = 0
    for cw in range(120, 520, 13):
        for ch in range(160, 760, 17):
            W, H = cw + 40, ch + 40
            im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            blk = Image.new("RGBA", (cw, ch), (200, 120, 60, 255))
            im.paste(blk, (20, 20))
            buf = io.BytesIO()
            im.save(buf, "PNG")
            total += 1
            out = MT.crop_png_bytes(buf.getvalue())
            got = Image.open(io.BytesIO(out))
            if got.width * 4 != got.height * 3:
                bad.append((cw, ch, got.size))
    print("扫描 %d 个内容块尺寸" % total)
    chk("全部输出精确 3:4", not bad,
        "" if not bad else "违规 %d 例，前 5: %s"
        % (len(bad), ["%dx%d->%dx%d" % (a, b, s[0], s[1])
                      for (a, b, s) in bad[:5]]))
    print()

    # ---------- 尺寸仍落在合理区间 ----------
    sizes = []
    for cw, ch in [(200, 470), (300, 300), (500, 200), (150, 700), (51, 68)]:
        W, H = cw + 40, ch + 40
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        im.paste(Image.new("RGBA", (cw, ch), (200, 120, 60, 255)), (20, 20))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        got = Image.open(io.BytesIO(MT.crop_png_bytes(buf.getvalue())))
        sizes.append((cw, ch, got.size))
        print("  内容块 %-9s -> %-9s  精确 3:4: %s"
              % ("%dx%d" % (cw, ch), "%dx%d" % got.size,
                 "是" if got.width * 4 == got.height * 3 else "否"))
    # 因为现在强制成 3 的倍数，宽度可能比 360 多出 2px（363），属正常
    chk("输出宽度落在 300~366", all(300 <= s[2][0] <= 366 for s in sizes),
        "%s" % [s[2][0] for s in sizes])
    print()

    # ---------- 只补透明边，不拉伸内容 ----------
    # 造一个已知内容块，检查输出里内容的宽高比与输入一致（允许 1% 误差，
    # 因为整体 resize 是等比缩放，不会改变比例）。
    cw, ch = 200, 470
    W, H = cw + 40, ch + 40
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    im.paste(Image.new("RGBA", (cw, ch), (200, 120, 60, 255)), (20, 20))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    got = Image.open(io.BytesIO(MT.crop_png_bytes(buf.getvalue())))
    bb = got.getbbox()
    gw, gh = bb[2] - bb[0], bb[3] - bb[1]
    in_ratio = cw / float(ch)
    out_ratio = gw / float(gh)
    print("  内容比例：输入 %.5f  输出 %.5f  偏差 %.2f%%"
          % (in_ratio, out_ratio, abs(out_ratio - in_ratio) / in_ratio * 100))
    chk("内容宽高比未被拉伸（偏差 < 1.5%）",
        abs(out_ratio - in_ratio) / in_ratio < 0.015,
        "偏差 %.3f%%" % (abs(out_ratio - in_ratio) / in_ratio * 100))
    chk("画幅 360x481 类问题已消失", got.width * 4 == got.height * 3,
        "size=%dx%d" % got.size)
    print()

    print("=" * 70)
    print("结果：%s" % ("全部通过 ✅" if not FAIL else "%d 项失败 -> %s"
                      % (len(FAIL), FAIL)))
    print("=" * 70)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
