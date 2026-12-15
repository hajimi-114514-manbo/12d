# -*- coding: utf-8 -*-
"""验证缓动：数据层 + 命令 + **导出像素真的不同**。

核心验证：同一组关键帧，linear 和 easeIn 在中途时刻的画面位置必须不同。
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
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import remote_control as RC
    import easing as EZ
    import numpy as np
    import cv2

    host = QWidget()
    host.resize(1000, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_ease")
    os.makedirs(tmp, exist_ok=True)
    # 一个明显的小方块，便于测位置
    img = os.path.join(tmp, "box.png")
    a = np.zeros((100, 100, 3), np.uint8)
    a[:, :] = (255, 60, 60)
    cv2.imwrite(img, a)

    def make_proj(ease=None):
        kfs = [{"duration": 0, "x": 0.1, "y": 0.5, "scale": 0.5},
               {"duration": 3000, "x": 0.9, "y": 0.5, "scale": 0.5}]
        if ease:
            kfs[0]["ease"] = ease
        proj = V.new_project(640, 360, 30.0)
        proj["tracks"] = [
            {"id": "bg", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": [{
                 "id": "bg0", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                 "source": {"kind": "color", "path": "color:#202020",
                            "color": "#202020", "w": 640, "h": 360},
                 "layout": dict(V.default_layout(), cover=True)}]},
            {"id": "fv", "kind": "video", "name": "FIG-test",
             "hidden": False, "locked": False, "clips": [{
                 "id": "fig1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                 "source": {"kind": "image", "path": img, "w": 100,
                            "h": 100},
                 "layout": {"x": 0.1, "y": 0.5, "scale": 0.5, "rot": 0.0,
                            "keyframes": kfs}}]},
            {"id": "au", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ]
        wb.proj = proj
        wb._cur_aid = None
        app.processEvents()
        return proj

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 74)
    print("① easing.list")
    print("=" * 74)
    ok, msg, d = run("ease.list")
    check("命令成功", ok, msg)
    curves = (d or {}).get("curves") or []
    print("  msg: %s" % msg)
    print("  曲线 %d 条:" % len(curves))
    for c in curves[:6]:
        print("    %-16s %-10s peak=(%.2f, %.2f)%s"
              % (c["name"], c["cn"], c["peak_min"], c["peak_max"],
                 " 过冲" if c["overshoot"] else ""))
    check("14 条曲线", len(curves) == 14, "%d" % len(curves))
    check("有过冲曲线", any(c["overshoot"] for c in curves))
    back = next((c for c in curves if c["name"] == "backOut"), None)
    check("backOut 峰值 > 1", back and back["peak_max"] > 1.0,
          "%r" % (back and back["peak_max"]))

    print()
    print("=" * 74)
    print("② 数据层：三种曲线在 t=1.5s（段中点）的位置")
    print("=" * 74)
    vals = {}
    for ez in (None, "easeIn", "easeOut", "backOut"):
        proj = make_proj(ez)
        clip = proj["tracks"][1]["clips"][0]
        x = V.layout_at_abs(clip, 1.5)["x"]
        vals[ez] = round(x, 4)
        print("    %-10s x=%.4f" % (ez or "linear", x))
    check("linear 在中点约 0.5", abs(vals[None] - 0.5) < 0.01,
          "%.4f" % vals[None])
    check("easeIn 落后于 linear", vals["easeIn"] < vals[None] - 0.05,
          "%.4f" % vals["easeIn"])
    check("easeOut 领先于 linear", vals["easeOut"] > vals[None] + 0.05,
          "%.4f" % vals["easeOut"])
    check("三种曲线互不相同",
          len({vals[None], vals["easeIn"], vals["easeOut"]}) == 3)

    print()
    print("=" * 74)
    print("③ 过冲：backOut 真的超过终点")
    print("=" * 74)
    proj = make_proj("backOut")
    clip = proj["tracks"][1]["clips"][0]
    samples = [V.layout_at_abs(clip, t / 100.0)["x"]
               for t in range(0, 301)]
    print("    峰值 x = %.4f（终点 0.9）" % max(samples))
    check("峰值超过终点 0.9", max(samples) > 0.9 + 0.02,
          "%.4f" % max(samples))
    check("终点仍回到 0.9",
          abs(V.layout_at_abs(clip, 3.0)["x"] - 0.9) < 0.01)

    print()
    print("=" * 74)
    print("④ figure.ease 命令")
    print("=" * 74)
    proj = make_proj()
    wb._sel_clip = "fig1"
    app.processEvents()
    ok, msg, d = run("figure.ease", {"clip_id": "fig1", "ease": "easeInOut",
                                     "all": True})
    check("全设成功", ok, msg)
    print("  msg: %s" % msg)
    kf = wb.proj["tracks"][1]["clips"][0]["layout"]["keyframes"]
    print("  keyframes[0].ease = %r" % kf[0].get("ease"))
    check("写进数据了", kf[0].get("ease") == "easeInOut")
    # 生效验证
    x_eio = V.layout_at_abs(wb.proj["tracks"][1]["clips"][0], 1.5)["x"]
    print("  t=1.5s 的 x = %.4f（easeInOut 在中点应接近 0.5）" % x_eio)
    check("easeInOut 中点约 0.5", abs(x_eio - 0.5) < 0.02, "%.4f" % x_eio)

    print()
    print("=" * 74)
    print("⑤ 单段设置 + 别名 + reset")
    print("=" * 74)
    proj = make_proj()
    wb._sel_clip = "fig1"
    ok, msg, d = run("figure.ease", {"clip_id": "fig1", "index": 0,
                                     "ease": "in"})
    check("别名 in 可用", ok, msg)
    kf = wb.proj["tracks"][1]["clips"][0]["layout"]["keyframes"]
    print("  ease = %r（应为 easeIn）" % kf[0].get("ease"))
    check("别名规范化", kf[0].get("ease") == "easeIn")
    ok, msg, d = run("figure.ease", {"clip_id": "fig1", "reset": True})
    check("reset 成功", ok, msg)
    kf = wb.proj["tracks"][1]["clips"][0]["layout"]["keyframes"]
    print("  reset 后 ease = %r" % kf[0].get("ease"))
    check("reset 清掉了", "ease" not in kf[0])

    print()
    print("=" * 74)
    print("⑥ ★ 导出像素真的不同（linear vs easeIn）")
    print("=" * 74)
    import video_export as VE

    def frame_at(ease, t):
        make_proj(ease)
        canvas = np.zeros((360, 640, 3), np.uint8)
        out = VE.compose_frame(wb.proj, t, wb._sources.get, canvas=canvas,
                               aid=None, subtitle=False)
        return np.asarray(out, np.float32) if out is not None else None

    f_lin = frame_at(None, 1.5)
    f_ein = frame_at("easeIn", 1.5)
    check("两次都渲染成功", f_lin is not None and f_ein is not None)
    if f_lin is not None and f_ein is not None:
        diff = float(np.abs(f_lin - f_ein).mean())
        pct = float((np.abs(f_lin - f_ein) > 2).mean() * 100)
        print("    linear vs easeIn @ t=1.5s: mean=%.3f  差异像素=%.2f%%"
              % (diff, pct))
        check("画面确实不同", diff > 1.0 and pct > 0.5,
              "mean=%.2f pct=%.1f%%" % (diff, pct))
    # 与无关键帧对照：终点时刻三者应一致
    f_lin_end = frame_at(None, 3.0)
    f_ein_end = frame_at("easeIn", 3.0)
    if f_lin_end is not None and f_ein_end is not None:
        d_end = float(np.abs(f_lin_end - f_ein_end).mean())
        print("    终点 t=3.0s 差异: mean=%.4f（应为 0，曲线只影响过程）"
              % d_end)
        check("终点一致", d_end < 0.01, "%.4f" % d_end)

    print()
    print("=" * 74)
    print("⑦ 向后兼容：没有 ease 的老工程逐像素不变")
    print("=" * 74)
    make_proj(None)
    c1 = VE.compose_frame(V.clone_project(wb.proj), 1.5, wb._sources.get,
                          canvas=np.zeros((360, 640, 3), np.uint8),
                          aid=None, subtitle=False)
    # 显式 linear 应完全等价
    make_proj("linear")
    c2 = VE.compose_frame(V.clone_project(wb.proj), 1.5, wb._sources.get,
                          canvas=np.zeros((360, 640, 3), np.uint8),
                          aid=None, subtitle=False)
    d_lin = float(np.abs(np.asarray(c1, np.float32)
                         - np.asarray(c2, np.float32)).mean())
    print("    无 ease vs ease=linear: mean=%.6f" % d_lin)
    check("linear 与无 ease 完全一致", d_lin < 1e-6, "%.6f" % d_lin)

    print()
    print("=" * 74)
    print("⑧ 错误路径")
    print("=" * 74)
    proj = make_proj()
    ok, msg, _ = run("figure.ease", {"clip_id": "fig1", "ease": "__bad__"})
    check("未知曲线报错", ok is False, msg[:70])
    ok, msg, _ = run("figure.ease", {"clip_id": "fig1", "index": 99,
                                     "ease": "easeIn"})
    check("index 超范围报错", ok is False, msg[:70])
    ok, msg, _ = run("figure.ease", {"clip_id": "bg0", "ease": "easeIn"})
    check("无关键帧时报错", ok is False, msg[:70])
    ok, msg, _ = run("figure.ease", {"clip_id": "fig1"})
    check("缺 ease 报错", ok is False, msg[:60])

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
