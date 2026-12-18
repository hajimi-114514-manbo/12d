# -*- coding: utf-8 -*-
"""淡出 / alpha 持久化与渲染门禁（BUG 报告 2026-12-19）。

## 两个叠加 bug

**BUG1（数据层，`video_model._sanitize_clip`）**
`_sanitize_clip` 构造 `out` 时漏了 `fade_in_ms` / `fade_out_ms` /
`alpha` / `alpha_keyframes` 四个字段 -> 磁盘上写好的 fade_out_ms 一经过
`sanitize_project`（load_dir / open_project / 重启）就被抹掉。

**BUG2（渲染层，`video_export._fig_pass` 的带滤镜分支）**
构造 `_lay_small` 时只复制 x/y/scale/rot/cover，丢了 `alpha` 和
`focus_blur` -> 带滤镜的立绘淡出无效。

## 本测试

① `_sanitize_clip` 保留四个字段（含脏值处理）
② 真实工程 `8话` 经过 load_dir 后 `c69_x2_n1_n2.fade_out_ms` 仍在
③ 端到端：t=364 vs t=366.4 画面确实有差异（淡出生效）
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
    import video_model as V

    print("=" * 76)
    print("① ★ BUG1：_sanitize_clip 保留 fade/alpha 四字段")
    print("=" * 76)
    base = {"id": "c1", "start": 0.0, "dur": 7.053, "src_in": 0.0,
            "source": {"kind": "image", "path": "x.png",
                       "w": 800, "h": 900},
            "layout": {}}
    c = dict(base, fade_in_ms=300, fade_out_ms=1200, alpha=0.8,
             alpha_keyframes=[{"t": 0, "v": 1.0}, {"t": 5000, "v": 0.0}])
    out = V._sanitize_clip(c, set())
    print("  out keys:", sorted(out.keys()))
    check("fade_in_ms 保留", out.get("fade_in_ms") == 300.0,
          "%r" % (out.get("fade_in_ms"),))
    check("fade_out_ms 保留", out.get("fade_out_ms") == 1200.0,
          "%r" % (out.get("fade_out_ms"),))
    check("alpha 保留", out.get("alpha") == 0.8,
          "%r" % (out.get("alpha"),))
    check("alpha_keyframes 保留",
          isinstance(out.get("alpha_keyframes"), list)
          and len(out.get("alpha_keyframes")) == 2,
          "%r" % (out.get("alpha_keyframes"),))
    check("alpha_at 结果一致",
          abs(V.alpha_at(c, 6.571) - V.alpha_at(out, 6.571)) < 1e-9,
          "%.4f vs %.4f" % (V.alpha_at(c, 6.571),
                            V.alpha_at(out, 6.571)))

    print()
    print("② 脏值 / 缺省")
    print("=" * 76)
    out0 = V._sanitize_clip(base, set())
    check("缺字段时不凭空写键",
          "fade_out_ms" not in out0 and "alpha" not in out0
          and "alpha_keyframes" not in out0,
          "%r" % (sorted(out0.keys()),))
    bad = dict(base, fade_out_ms="oops", alpha="bad",
               alpha_keyframes=[{"t": "x"}])
    outb = V._sanitize_clip(bad, set())
    check("脏 fade 丢键不丢 clip",
          "fade_out_ms" not in outb and "clip 还在" == "clip 还在",
          "%r" % (outb.get("fade_out_ms"),))
    check("脏 alpha 丢键", "alpha" not in outb)
    check("脏 alpha_keyframes 丢键", "alpha_keyframes" not in outb)
    # alpha=0.0 是合法值（不能 `alpha or 1.0` 丢掉）
    outz = V._sanitize_clip(dict(base, alpha=0.0), set())
    check("★ alpha=0.0 保留（不能误当缺省）",
          outz.get("alpha") == 0.0, "%r" % (outz.get("alpha"),))

    print()
    print("=" * 76)
    print("③ ★ 真实工程 load_dir 后 fade 仍在（BUG1 端到端）")
    print("=" * 76)
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_export as VE

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not wb.load_dir(os.path.join(root, "projects", "8话")):
        print("  跳过（没有 8话 工程）")
        return 0
    proj = wb.proj
    aid = getattr(wb, "_cur_aid", None)
    clip = None
    for tr in V._tracks_of(proj, aid):
        for cc in (tr.get("clips") or []):
            if cc.get("id") == "c69_x2_n1_n2":
                clip = cc
    check("load 后找到 c69_x2_n1_n2", clip is not None)
    if clip is None:
        return 1
    print("  fade_out_ms=%r  filter=%r"
          % (clip.get("fade_out_ms"),
             list((clip.get("filter") or {}).keys())[:3]))
    check("★ load 后 fade_out_ms 仍在",
          clip.get("fade_out_ms") == 1200.0,
          "%r" % (clip.get("fade_out_ms"),))
    st = float(clip.get("start") or 0)
    print("  alpha_at(364.0)=%.4f  alpha_at(366.4)=%.4f"
          % (V.alpha_at(clip, 364.0 - st),
             V.alpha_at(clip, 366.4 - st)))
    check("alpha 淡出计算正确（366.4 约 0.40）",
          abs(V.alpha_at(clip, 366.4 - st) - 0.4017) < 0.01,
          "%.4f" % V.alpha_at(clip, 366.4 - st))

    print()
    print("=" * 76)
    print("④ ★ BUG2 端到端：两帧画面确实有差异")
    print("=" * 76)

    def comp(t_abs):
        return VE.compose_frame(proj, t_abs, wb._sources.get, aid=aid,
                                subtitle=False)

    import numpy as np
    f1 = comp(364.0)
    f2 = comp(366.4)
    check("两帧都出图", f1 is not None and f2 is not None)
    d = np.abs(np.asarray(f1, np.float32) - np.asarray(f2, np.float32))
    ratio = 100.0 * float((d.max(axis=2) > 8).mean())
    print("  两帧差: 均值=%.2f 最大=%.0f 变化>8占比=%.2f%%"
          % (float(d.mean()), float(d.max()), ratio))
    check("★ 淡出真的改变了画面（>1% 像素）", ratio > 1.0,
          "%.2f%%" % ratio)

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