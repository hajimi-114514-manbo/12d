# -*- coding: utf-8 -*-
"""回归：镜头 3D 视差（近处移动多、远处移动少）。

## 这个测试守的是什么

用户要求「给镜头做 3D 位置模拟，镜头移动时近处的物体移动多、
远处的物体移动少，可以根据景深来」。

两个真实缺陷（2026-12-23 实测）：

① `camera.move/apply target=both` 只写 bg-main + fig-center 两个槽位，
   而立绘是**按自己的位置**解析槽位的（x<0.4 -> fig-left，
   x>0.6 -> fig-right）。于是站在左右的立绘 camera_at(slot=fig-left)
   永远返 None -> **完全不随镜头移动**，只有中间的立绘在动。

② 深度为 None（没设 depth）的层，视差系数是 1.0（全量位移），
   比设了深度的近景还动得多 -> 「近的多、远的少」关系反了。

修复：both 写全部立绘槽位；depth=None 用中性深度 0.55 参与视差。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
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
    import video_export as VE
    import remote_control as RC
    import focus as FOC

    BG = r"D:\work\puppet\webgal_games\asset_library\figure\anon\school_winter-2023"

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    def mkproj():
        return {
            "width": 1920, "height": 1080, "fps": 30.0,
            "tracks": [
                {"id": "bg", "kind": "video", "name": "BG", "hidden": False,
                 "locked": False, "depth": 0.0, "clips": [{
                     "id": "bgc", "start": 0.0, "dur": 20.0, "src_in": 0.0,
                     "source": {"kind": "puppet", "path": BG},
                     "layout": dict(V.default_layout(), x=0.5, y=0.6,
                                    scale=1.0, cover=True)}]},
                {"id": "fl", "kind": "video", "name": "FIG-左",
                 "hidden": False, "locked": False, "depth": 0.2, "clips": [{
                     "id": "flc", "start": 0.0, "dur": 20.0, "src_in": 0.0,
                     "source": {"kind": "puppet", "path": BG},
                     "layout": dict(V.default_layout(), x=0.25, y=0.6,
                                    scale=1.0)}]},
                {"id": "fr", "kind": "video", "name": "FIG-右",
                 "hidden": False, "locked": False, "depth": 0.9, "clips": [{
                     "id": "frc", "start": 0.0, "dur": 20.0, "src_in": 0.0,
                     "source": {"kind": "puppet", "path": BG},
                     "layout": dict(V.default_layout(), x=0.75, y=0.6,
                                    scale=1.0)}]},
            ],
            "dialogue": [], "effects": [],
        }

    proj = mkproj()
    wb.proj = proj
    wb._cur_aid = None

    print("=" * 70)
    print("① target=both 必须写入全部立绘槽位")
    print("=" * 70)
    ok, msg, _ = RC.run_command(wb, "camera.move", {
        "from": {"x": 0, "y": 0, "scale": 1.0},
        "to": {"x": 300, "y": 0, "scale": 1.0},
        "dur": 1000, "t": 0.0, "target": "both"})
    check("运镜写入成功", ok, str(msg)[:70])
    targets = []
    for e in (proj.get("effects") or []):
        cmd = str(e.get("cmd") or "")
        if "-target=" in cmd:
            targets.append(cmd.split("-target=")[1].split(";")[0])
    print("   槽位: %s" % targets)
    check("含 fig-left", "fig-left" in targets)
    check("含 fig-right", "fig-right" in targets)
    check("含 fig-center", "fig-center" in targets)
    check("含 bg-main", "bg-main" in targets)

    print()
    print("=" * 70)
    print("② 位移量：近 > 远 > 背景")
    print("=" * 70)
    t = 1.0
    got = {}
    for tr in proj["tracks"]:
        lay = tr["clips"][0]["layout"]
        is_fig = str(tr.get("name") or "").startswith("FIG")
        depth = tr.get("depth")
        if is_fig:
            slot = VE._fig_slot_of_track(tr, lay)
            cam = VE.camera_at(proj, t, None, slot=slot)
        else:
            cam = VE._bg_cam_of(proj, t, None)
        check("%s 取到运镜" % tr["name"], cam is not None)
        out = VE._camera_lift(cam, lay, 1920, 1080, depth=depth)
        got[tr["name"]] = (out["x"] - lay["x"]) * 1920
        print("   %-8s depth=%-4s 位移 %+8.2f px"
              % (tr["name"], depth, got[tr["name"]]))
    check("近景位移 > 远景位移",
          got["FIG-右"] > got["FIG-左"],
          "%r vs %r" % (got["FIG-右"], got["FIG-左"]))
    check("远景位移 > 背景位移",
          got["FIG-左"] > got["BG"],
          "%r vs %r" % (got["FIG-左"], got["BG"]))

    print()
    print("=" * 70)
    print("③ 没设深度的层按中性深度参与视差（不反向超车）")
    print("=" * 70)
    lay = {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0}
    cam = {"position": {"x": 100, "y": 0}, "scale": {"x": 1.0, "y": 1.0}}
    out_none = VE._camera_lift(cam, lay, 1920, 1080, depth=None)
    out_near = VE._camera_lift(cam, lay, 1920, 1080, depth=0.9)
    out_far = VE._camera_lift(cam, lay, 1920, 1080, depth=0.0)
    d_none = out_none["x"] - lay["x"]
    d_near = out_near["x"] - lay["x"]
    d_far = out_far["x"] - lay["x"]
    print("   近(0.9)=%+.5f  中(None)=%+.5f  远(0.0)=%+.5f"
          % (d_near, d_none, d_far))
    check("未设深度不超近景", d_near > d_none, "%r vs %r" % (d_near, d_none))
    check("未设深度不超远景", d_none > d_far, "%r vs %r" % (d_none, d_far))

    print()
    print("=" * 70)
    print("④ 景深近大远小（depth_scale 开关，默认关）")
    print("=" * 70)
    p = mkproj()
    tr_far, tr_near = p["tracks"][1], p["tracks"][2]
    s_far = FOC.perspective_layout(
        tr_far, tr_far["clips"][0]["layout"])["scale"]
    s_near = FOC.perspective_layout(
        tr_near, tr_near["clips"][0]["layout"])["scale"]
    check("未开开关不改缩放",
          s_far == 1.0 and s_near == 1.0, "%r %r" % (s_far, s_near))
    tr_far["depth_scale"] = True
    tr_near["depth_scale"] = True
    s_far = FOC.perspective_layout(
        tr_far, tr_far["clips"][0]["layout"])["scale"]
    s_near = FOC.perspective_layout(
        tr_near, tr_near["clips"][0]["layout"])["scale"]
    print("   远 scale=%.3f  近 scale=%.3f" % (s_far, s_near))
    check("近景比远景大", s_near > s_far, "%r vs %r" % (s_near, s_far))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
