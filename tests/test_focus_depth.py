# -*- coding: utf-8 -*-
"""聚焦 / 3D 深度门禁。

## 用户两条需求

> 目前不是有高斯模糊嘛，可以给镜头弄一个聚焦的功能
> 也可以给不同轨道添加 3d 效果属性（以远近程度确定在镜头下缩放的
> 大小和移动的距离）

这两条是同一套光学模型：**轨道有深度，镜头有焦点**。
深度决定 ①视差强度 ②离焦模糊量。

## 本测试的核心断言

**「没设 depth 的轨道必须逐像素不变」**。

这条比"功能能跑"重要得多 —— 这个项目里「改了但老工程输出变了」
比「功能没做完」严重。所有视差/模糊都必须以 depth 存在为前提。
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
    import numpy as np
    import focus as F

    print("=" * 78)
    print("① ★ depth=None 时视差系数必须是 1.0（老工程零变化）")
    print("=" * 78)
    for axis in ("position", "scale"):
        check("★ depth=None -> %s 系数 1.0" % axis,
              F.parallax_factor(None, axis) == 1.0,
              "%r" % (F.parallax_factor(None, axis),))
    check("depth=None -> blur 0",
          F.blur_for(None, 0.5, 2.0) == 0.0)
    check("depth_of 对空 dict 返回 None", F.depth_of({}) is None)
    check("depth_of 对非 dict 返回 None", F.depth_of(None) is None)
    check("depth_of 对坏值返回 None",
          F.depth_of({"depth": "abc"}) is None)
    check("depth_of 会夹到 0~1",
          F.depth_of({"depth": 5}) == 1.0
          and F.depth_of({"depth": -3}) == 0.0,
          "%r / %r" % (F.depth_of({"depth": 5}),
                       F.depth_of({"depth": -3})))

    print()
    print("=" * 78)
    print("② 视差：近处动得多、远处动得少")
    print("=" * 78)
    far = F.parallax_factor(0.0, "position")
    near = F.parallax_factor(1.0, "position")
    mid = F.parallax_factor(0.5, "position")
    print("  pos: depth0=%.2f  depth0.5=%.2f  depth1=%.2f"
          % (far, mid, near))
    check("★ 近处 > 远处", near > far, "%.2f vs %.2f" % (near, far))
    check("★ 单调递增", far < mid < near)
    sfar = F.parallax_factor(0.0, "scale")
    snear = F.parallax_factor(1.0, "scale")
    print("  scale: depth0=%.2f  depth1=%.2f" % (sfar, snear))
    check("缩放的视差幅度小于位移", (snear - sfar) < (near - far),
          "%.2f vs %.2f" % (snear - sfar, near - far))

    print()
    print("=" * 78)
    print("③ 聚焦模糊：离焦点越远越糊")
    print("=" * 78)
    b_far = F.blur_for(0.0, 0.85, 1.0)
    b_mid = F.blur_for(0.5, 0.85, 1.0)
    b_at = F.blur_for(0.85, 0.85, 1.0)
    print("  focus=0.85 aperture=1.0: depth0=%.2f depth0.5=%.2f depth0.85=%.2f"
          % (b_far, b_mid, b_at))
    check("★ 焦点处不糊", b_at < 0.05, "%.2f" % b_at)
    check("★ 离焦越远越糊", b_far > b_mid > b_at)
    check("aperture=0 -> 全清晰",
          F.blur_for(0.0, 0.85, 0.0) == 0.0)
    check("模糊有上限",
          F.blur_for(0.0, 1.0, 100.0) <= 64.0,
          "%.1f" % F.blur_for(0.0, 1.0, 100.0))

    print()
    print("=" * 78)
    print("④ focus_targets：按轨道算模糊，focus_track 覆盖焦点")
    print("=" * 78)
    tracks = [
        {"name": "BG", "depth": 0.0, "kind": "video"},
        {"name": "FIG-爱音", "depth": 0.85, "kind": "video"},
        {"name": "FIG-灯", "depth": 0.60, "kind": "video"},
        {"name": "NO-DEPTH", "kind": "video"},
    ]
    blurs, info = F.focus_targets(tracks, 0.0, 1.0)
    print("  focus=0(背景) -> focused=%r blurred=%r"
          % (info["focused"], info["blurred"]))
    check("★ 焦点在背景时 BG 清晰",
          "BG" in info["focused"], "%r" % (info["focused"],))
    check("★ 立绘被虚化", len(info["blurred"]) >= 1,
          "%r" % (info["blurred"],))
    check("★ 无 depth 的轨道不出现在结果里",
          "NO-DEPTH" not in info["focused"]
          and "NO-DEPTH" not in info["blurred"])

    blurs2, info2 = F.focus_targets(tracks, 0.0, 1.0,
                                    focus_track="FIG-爱音")
    print("  focus_track=FIG-爱音 -> focus=%.2f focused=%r"
          % (info2["focus"], info2["focused"]))
    check("★ focus_track 覆盖焦点",
          abs(info2["focus"] - 0.85) < 1e-6,
          "%.2f" % info2["focus"])
    check("★ 该轨道变清晰", "FIG-爱音" in info2["focused"],
          "%r" % (info2["focused"],))

    print()
    print("=" * 78)
    print("⑤ 指令 build/parse 往返")
    print("=" * 78)
    c = F.build_cmd(0.75, 1.5, duration=800, ease="easeInOut")
    print("  cmd=%r" % c)
    p = F.parse_cmd(c)
    print("  parsed=%r" % (p,))
    check("★ build/parse 往返一致",
          p and abs(p["focus"] - 0.75) < 1e-6
          and abs(p["aperture"] - 1.5) < 1e-6,
          "%r" % (p,))
    check("duration 保留", p and p.get("duration") == 800,
          "%r" % ((p or {}).get("duration"),))
    check("ease 保留", p and p.get("ease") == "easeInOut")
    check("非 setFocus 返回 None",
          F.parse_cmd("setTempAnimation:[] -target=bg-main") is None)
    check("坏 JSON 返回 None", F.parse_cmd("setFocus:{bad") is None)

    print()
    print("=" * 78)
    print("⑥ 关键帧采样（跟焦）")
    print("=" * 78)
    ks = [{"t": 0, "focus": 0.0, "aperture": 1.0},
          {"t": 1000, "focus": 1.0, "aperture": 1.0}]
    mid = F.sample_at(ks, 500)
    print("  0->1000ms 线性: 中点 focus=%r" % (mid.get("focus"),))
    check("★ 中点约 0.5", abs(mid["focus"] - 0.5) < 0.02,
          "%r" % (mid["focus"],))
    ks2 = [{"t": 0, "focus": 0.0, "aperture": 1.0, "ease": "easeInOut"},
           {"t": 1000, "focus": 1.0, "aperture": 1.0}]
    mid2 = F.sample_at(ks2, 500)
    print("  带 easeInOut: 中点 focus=%r（应仍是 0.5）"
          % (mid2.get("focus"),))
    check("缓动中点仍 0.5", abs(mid2["focus"] - 0.5) < 0.05,
          "%r" % (mid2["focus"],))
    # 25% 处应小于线性
    q = F.sample_at(ks2, 250)
    print("  25%% 处 focus=%r（easeInOut 应 < 0.25）" % (q.get("focus"),))
    check("★ 缓动确实改变了曲线", q["focus"] < 0.24,
          "%r" % (q["focus"],))

    print()
    print("=" * 78)
    print("⑦ ★★ 端到端：聚焦真的让画面变糊，且不设 depth 时零变化")
    print("=" * 78)
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import video_export as VE
    import remote_control as RC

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

    # 2027-01-01：8话工程里的素材路径还写着目录迁移前的 D:\work\puppet\...
    # （素材实际已在 D:\work\muppet\...）。这里只在内存里把「旧根 → 新根」
    # 映射到真实存在的文件，不改工程文件；映射不到就保持原样。
    _old_root = "D:\\work\\puppet\\"
    _new_root = "D:\\work\\muppet\\"
    if not os.path.isdir(_old_root) and os.path.isdir(_new_root):
        for _tr in proj.get("tracks") or []:
            for _c in _tr.get("clips") or []:
                _src = _c.get("source") or {}
                _p = str(_src.get("path") or "")
                if _p.lower().startswith(_old_root.lower()):
                    _np = _new_root + _p[len(_old_root):]
                    if os.path.exists(_np):
                        _src["path"] = _np

    # 2027-01-01：本测试要比较同一 t 两次合成的**逐像素**差异（无 depth 时
    # 加聚焦必须零变化）。实时预览会话会把 L2D 泵打开（逐帧动画，首帧未就绪
    # 时回退静态图），连续两次合成可能差一帧 → 这里显式定格后再比较。
    try:
        import l2d_pump as _LPM
        _LPM.pump().configure(False)
    except Exception:
        pass

    def comp(t=20.0):
        return VE.compose_frame(proj, t, wb._sources.get, aid=aid)

    # 先确认：没有任何 depth/focus 时，加聚焦指令不应改变画面
    for tr in V._tracks_of(proj, aid):
        tr.pop("depth", None)
    proj["effects"] = []
    base0 = comp()
    RC.run_command(wb, "focus.set", {"focus": 0.85, "aperture": 1.0})
    still0 = comp()
    d0 = np.abs(base0.astype(np.float32) - still0.astype(np.float32))
    print("  无 depth 时加聚焦 -> 差异 max=%.2f" % float(d0.max()))
    check("★★ 没设 depth 时聚焦不改变画面（老工程零变化）",
          float(d0.max()) < 1.0, "max=%.2f" % float(d0.max()))

    print()
    print("  设 depth 后：")
    okd, md, dd = RC.run_command(wb, "track.depth", {"auto": True})
    print("    track.depth auto -> ok=%r %s" % (okd, str(md)[:60]))
    print("    depths=%r" % ((dd or {}).get("depths"),))
    check("★ auto 分层可用", okd is True and bool((dd or {}).get("depths")))

    proj["effects"] = []
    plain = comp()
    okf, mf, df = RC.run_command(wb, "focus.set",
                                 {"track": "FIG-爱音", "aperture": 1.2})
    print("    focus.set -> ok=%r %s" % (okf, str(mf)[:70]))
    blurred = comp()
    d = np.abs(plain.astype(np.float32) - blurred.astype(np.float32))
    ratio = 100.0 * float((d.max(axis=2) > 8).mean())
    print("    聚焦前后差异: 均值=%.2f 最大=%.0f 变化>8=%.1f%%"
          % (float(d.mean()), float(d.max()), ratio))
    check("★★ 聚焦真的改变了画面", ratio > 3.0, "%.1f%%" % ratio)
    check("★ 回报里有 blurred 信息", bool((df or {}).get("blurred")),
          "%r" % ((df or {}).get("blurred"),))

    print()
    print("=" * 78)
    print("⑧ 视差：相机运动时近层比远层动得多")
    print("=" * 78)
    proj["effects"] = []
    RC.run_command(wb, "camera.move", {
        "target": "bg-main",
        "from": {"x": 0.0}, "to": {"x": 120.0},
        "dur": 1000})
    cam = VE.camera_at(proj, 2.0, aid, slot="bg-main")
    print("  cam=%r" % ((cam or {}).get("position"),))
    lay_near = VE._camera_lift(cam, {"x": 0.5}, 1920, 1080, depth=1.0)
    lay_far = VE._camera_lift(cam, {"x": 0.5}, 1920, 1080, depth=0.0)
    lay_none = VE._camera_lift(cam, {"x": 0.5}, 1920, 1080, depth=None)
    print("  depth=1.0 -> x=%.6f" % lay_near["x"])
    print("  depth=0.0 -> x=%.6f" % lay_far["x"])
    print("  depth=None-> x=%.6f" % lay_none["x"])
    check("★ 近层位移 > 远层",
          abs(lay_near["x"] - 0.5) > abs(lay_far["x"] - 0.5),
          "%.4f vs %.4f" % (lay_near["x"], lay_far["x"]))
    # depth=None 应与"无视差"完全一致
    lay_ref = VE._camera_lift(cam, {"x": 0.5}, 1920, 1080)
    check("★ depth=None 与彻底不传 depth 完全一致",
          abs(lay_none["x"] - lay_ref["x"]) < 1e-12,
          "%.8f vs %.8f" % (lay_none["x"], lay_ref["x"]))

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
