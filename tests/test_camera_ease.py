# -*- coding: utf-8 -*-
"""验证运镜缓动（camera.apply 的 ease）。

核心：camera_at（导出端真正读的那个函数）必须反映缓动。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.pop("QT_QPA_PLATFORM", None)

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
    import video_export as VE
    import camera_path as CP

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    def fresh():
        wb.proj = V.new_project(1920, 1080, 30.0)
        wb.proj["tracks"] = [
            {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": []},
            {"id": "a1", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ]
        wb.proj["effects"] = []
        wb._cur_aid = None
        wb._t = 0.0
        app.processEvents()

    KFS = [{"duration": 0, "scale": {"x": 1.0, "y": 1.0}},
           {"duration": 1000, "scale": {"x": 2.0, "y": 2.0}}]

    def apply(ease=None, kfs=None, target="fig-center"):
        fresh()
        a = {"preset": "", "keyframes": kfs or KFS, "target": target,
             "t": 0.0}
        if ease:
            a["ease"] = ease
        return RC.run_command(wb, "camera.apply", a)

    def sample_xs():
        out = []
        for ms in (0, 250, 500, 750, 1000):
            c = VE.camera_at(wb.proj, ms / 1000.0, None, slot="fig-center")
            out.append(round(c["scale"]["x"], 4) if c else None)
        return out

    print("=" * 74)
    print("① 无 ease（基线，应线性）")
    print("=" * 74)
    ok, msg, d = apply()
    check("apply 成功", ok, msg)
    xs = sample_xs()
    print("  camera_at 采样: %r" % (xs,))
    check("线性 0.25/0.5/0.75", xs == [1.0, 1.25, 1.5, 1.75, 2.0],
          "%r" % (xs,))

    print()
    print("=" * 74)
    print("② easeIn（慢起）")
    print("=" * 74)
    ok, msg, d = apply("easeIn")
    check("apply 成功", ok, msg)
    print("  msg: %s" % msg)
    xs_in = sample_xs()
    print("  camera_at 采样: %r" % (xs_in,))
    check("起点仍 1.0", abs(xs_in[0] - 1.0) < 1e-6)
    check("终点仍 2.0", abs(xs_in[-1] - 2.0) < 1e-6)
    check("中点（250ms）落后于线性", xs_in[1] < 1.25 - 0.1,
          "%.4f" % xs_in[1])
    check("250ms 应约 1.0625", abs(xs_in[1] - 1.0625) < 0.01,
          "%.4f" % xs_in[1])

    print()
    print("=" * 74)
    print("③ easeOut（快起）")
    print("=" * 74)
    ok, msg, d = apply("easeOut")
    xs_out = sample_xs()
    print("  camera_at 采样: %r" % (xs_out,))
    check("250ms 领先于线性", xs_out[1] > 1.25 + 0.1, "%.4f" % xs_out[1])
    check("250ms 应约 1.4375", abs(xs_out[1] - 1.4375) < 0.01,
          "%.4f" % xs_out[1])
    check("easeIn 与 easeOut 不同", xs_in != xs_out)

    print()
    print("=" * 74)
    print("④ 过冲（backOut 峰值超过终点）")
    print("=" * 74)
    ok, msg, d = apply("backOut")
    check("apply 成功", ok, msg)
    peak = 0.0
    for ms in range(0, 1001, 10):
        c = VE.camera_at(wb.proj, ms / 1000.0, None, slot="fig-center")
        if c:
            peak = max(peak, c["scale"]["x"])
    print("  峰值 scale.x = %.4f（终点 2.0）" % peak)
    check("峰值超过终点", peak > 2.0 + 0.05, "%.4f" % peak)
    check("终点仍回到 2.0",
          abs(VE.camera_at(wb.proj, 1.0, None,
                           slot="fig-center")["scale"]["x"] - 2.0) < 0.01)

    print()
    print("=" * 74)
    print("⑤ 自定义贝塞尔")
    print("=" * 74)
    ok, msg, d = apply("bezier(0.4,0,0.2,1)")
    check("apply 成功", ok, msg)
    xs_b = sample_xs()
    print("  camera_at 采样: %r" % (xs_b,))
    check("与线性不同", xs_b != [1.0, 1.25, 1.5, 1.75, 2.0])
    check("250ms 慢于线性", xs_b[1] < 1.25, "%.4f" % xs_b[1])
    check("500ms 快于线性", xs_b[2] > 1.5, "%.4f" % xs_b[2])

    print()
    print("=" * 74)
    print("⑥ 字符串规范化 + 无效 ease 被拒")
    print("=" * 74)
    ok, msg, d = apply("in")   # 别名
    check("别名 in 被接受", ok, msg)
    kfs0 = (d or {}).get("paths", [{}])[0].get("keyframes", [{}])[0]
    print("  写进关键帧的 ease: %r" % kfs0.get("ease"))
    check("已规范化为 easeIn", kfs0.get("ease") == "easeIn")
    ok, msg, d = apply("__bad__")
    check("未知曲线被拒", ok is False, msg[:70])

    print()
    print("=" * 74)
    print("⑦ ease 进了指令字符串（可被 parse_cmd 读回）")
    print("=" * 74)
    ok, msg, d = apply("easeInOut")
    cmd = ((d or {}).get("paths") or [{}])[0].get("cmd", "")
    print("  指令: %s" % cmd[:130])
    check("指令含 ease", "ease" in cmd)
    kfs_back, tgt = CP.parse_cmd(cmd)
    check("parse_cmd 能读回", kfs_back is not None)
    check("读回的帧带 ease",
          bool(kfs_back) and kfs_back[0].get("ease") == "easeInOut",
          "%r" % ((kfs_back or [{}])[0].get("ease"),))
    # 用读回的帧直接采样
    s = CP.sample_at(kfs_back, 250)
    print("  用读回的帧采样 250ms: scale.x=%.4f (_pe=%.4f)"
          % (s["scale"]["x"], s.get("_pe", -1)))
    check("读回后仍生效", abs(s["scale"]["x"] - 1.25) > 0.01,
          "%.4f" % s["scale"]["x"])

    print()
    print("=" * 74)
    print("⑧ 向后兼容：无 ease 的指令行为不变")
    print("=" * 74)
    ok, msg, d = apply()
    cmd_no = ((d or {}).get("paths") or [{}])[0].get("cmd", "")
    print("  无 ease 指令: %s" % cmd_no[:100])
    check("指令不含 ease", "ease" not in cmd_no)
    check("采样仍线性", sample_xs() == [1.0, 1.25, 1.5, 1.75, 2.0])

    print()
    print("=" * 74)
    print("⑨ 多段：只为指定段设缓动")
    print("=" * 74)
    KFS3 = [{"duration": 0, "scale": {"x": 1.0, "y": 1.0}},
            {"duration": 1000, "scale": {"x": 2.0, "y": 2.0}},
            {"duration": 1000, "scale": {"x": 1.0, "y": 1.0}}]
    fresh()
    ok, msg, d = RC.run_command(wb, "camera.apply", {
        "preset": "", "keyframes": KFS3, "target": "fig-center", "t": 0.0,
        "ease": "easeIn", "ease_all": False, "index": 1})
    check("多段 apply 成功", ok, msg)
    kk = ((d or {}).get("paths") or [{}])[0].get("keyframes") or []
    print("  三帧的 ease: %r" % ([k.get("ease") for k in kk],))
    check("只有第 1 段有 ease",
          kk[0].get("ease") is None and kk[1].get("ease") == "easeIn",
          "%r" % ([k.get("ease") for k in kk],))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
