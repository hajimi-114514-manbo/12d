# -*- coding: utf-8 -*-
"""验证 clip.rapidcut：三种输入、倒序切分、边界。

核心验证点：切成 N 段后，**每段时长必须与请求的一致**，
且**总长不变**（不能切丢或切重叠）。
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
    import numpy as np
    import cv2

    host = QWidget()
    host.resize(1000, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_rc")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "b.png")
    a = np.zeros((180, 320, 3), np.uint8)
    a[:, :] = (160, 160, 160)
    cv2.imwrite(img, a)

    def make_proj(dur=10.0):
        proj = V.new_project(640, 360, 30.0)
        proj["tracks"] = [
            {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": [{
                 "id": "bg1", "start": 0.0, "dur": dur, "src_in": 0.0,
                 "source": {"kind": "image", "path": img, "w": 320,
                            "h": 180},
                 "layout": dict(V.default_layout(), scale=1.0,
                                cover=True)}]},
            {"id": "a1", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ]
        wb.proj = proj
        wb._cur_aid = None
        app.processEvents()
        return proj

    def run(args):
        return RC.run_command(wb, "clip.rapidcut", args)

    def segs():
        out = []
        for tr in V._tracks_of(wb.proj, None):
            for c in (tr.get("clips") or []):
                out.append((float(c.get("start") or 0),
                            float(c.get("dur") or 0), c.get("id")))
        out.sort()
        return out

    print("=" * 74)
    print("① count 均分")
    print("=" * 74)
    make_proj(10.0)
    ok, msg, d = run({"clip_id": "bg1", "count": 5})
    check("命令成功", ok, msg)
    print("  msg: %s" % msg)
    ss = segs()
    print("  切成 %d 段:" % len(ss))
    for s, du, cid in ss:
        print("    %-12s %.3f ~ %.3f  (%.3fs)" % (cid, s, s + du, du))
    check("段数 = 5", len(ss) == 5, "%d" % len(ss))
    if len(ss) == 5:
        check("每段 2.0s", all(abs(du - 2.0) < 0.01 for _s, du, _c in ss),
              "%r" % ([round(du, 2) for _s, du, _c in ss],))
        check("总长 = 10.0", abs(sum(du for _s, du, _c in ss) - 10.0) < 0.01,
              "%.3f" % sum(du for _s, du, _c in ss))
        # 连续无缝隙无重叠
        ok_cont = True
        for i in range(len(ss) - 1):
            end = ss[i][0] + ss[i][1]
            if abs(end - ss[i + 1][0]) > 0.02:
                ok_cont = False
        check("首尾相接无缝隙", ok_cont)

    print()
    print("=" * 74)
    print("② durations 指定时长（参考片那种 0.6s 快切）")
    print("=" * 74)
    make_proj(5.0)
    # 参考片高潮段节奏：1.0 0.6 0.6 0.3 0.3 0.4 0.8 1.0 = 5.0
    want = [1.0, 0.6, 0.6, 0.3, 0.3, 0.4, 0.8, 1.0]
    ok, msg, d = run({"clip_id": "bg1", "durations": want})
    check("命令成功", ok, msg)
    print("  msg: %s" % msg)
    ss = segs()
    print("  切成 %d 段:" % len(ss))
    for s, du, cid in ss:
        print("    %.3f ~ %.3f  (%.3fs)" % (s, s + du, du))
    check("段数 = %d" % len(want), len(ss) == len(want), "%d" % len(ss))
    got = [round(du, 3) for _s, du, _c in ss]
    check("时长符合请求", all(abs(got[i] - want[i]) < 0.02
                              for i in range(min(len(got), len(want)))),
          "%r vs %r" % (got, want))
    check("总长 = 5.0", abs(sum(got) - 5.0) < 0.02, "%.3f" % sum(got))

    print()
    print("=" * 74)
    print("③ frames 指定帧数（按 fps 换算）")
    print("=" * 74)
    make_proj(2.0)
    # 30fps 下：15帧=0.5s, 15帧=0.5s, 30帧=1.0s => 2.0
    ok, msg, d = run({"clip_id": "bg1", "frames": [15, 15, 30]})
    check("命令成功", ok, msg)
    print("  msg: %s" % msg)
    ss = segs()
    print("  段: %r" % ([round(du, 3) for _s, du, _c in ss],))
    check("3 段", len(ss) == 3, "%d" % len(ss))
    check("时长 0.5/0.5/1.0",
          len(ss) == 3 and all(abs(ss[i][1] - w) < 0.02
                               for i, w in enumerate((0.5, 0.5, 1.0))),
          "%r" % ([round(du, 3) for _s, du, _c in ss],))

    print()
    print("=" * 74)
    print("④ 末段补齐（durations 和小于片段长度）")
    print("=" * 74)
    make_proj(10.0)
    ok, msg, d = run({"clip_id": "bg1", "durations": [1.0, 2.0]})
    check("命令成功", ok, msg)
    print("  msg: %s" % msg)
    ss = segs()
    print("  段: %r" % ([round(du, 3) for _s, du, _c in ss],))
    check("末段补齐到 7.0",
          len(ss) == 3 and abs(ss[2][1] - 7.0) < 0.05,
          "%r" % ([round(du, 3) for _s, du, _c in ss],))
    check("总长仍是 10.0", abs(sum(du for _s, du, _c in ss) - 10.0) < 0.05,
          "%.3f" % sum(du for _s, du, _c in ss))

    print()
    print("=" * 74)
    print("⑤ 超长截断（durations 和大于片段长度）")
    print("=" * 74)
    make_proj(2.0)
    ok, msg, d = run({"clip_id": "bg1",
                      "durations": [1.0, 1.0, 1.0, 1.0]})
    print("  ok=%r msg=%s" % (ok, msg))
    ss = segs()
    print("  段: %r" % ([round(du, 3) for _s, du, _c in ss],))
    check("有截断告警", "截断" in str(msg) or "截" in str(msg), msg[:60])
    check("总长不超过 2.0",
          sum(du for _s, du, _c in ss) <= 2.05,
          "%.3f" % sum(du for _s, du, _c in ss))

    print()
    print("=" * 74)
    print("⑥ 错误路径")
    print("=" * 74)
    make_proj(1.0)
    ok, msg, _ = run({"clip_id": "bg1"})
    check("不给参数报错", ok is False, msg[:50])
    ok, msg, _ = run({"clip_id": "bg1", "count": 1})
    check("count=1 报错", ok is False, msg[:50])
    ok, msg, _ = run({"clip_id": "bg1", "count": 999})
    check("count 过大报错", ok is False, msg[:50])
    make_proj(0.1)
    ok, msg, _ = run({"clip_id": "bg1", "count": 3})
    check("片段太短报错", ok is False, msg[:60])
    make_proj(1.0)
    ok, msg, _ = run({"clip_id": "bg1", "durations": [0.01, 0.99]})
    check("某段短于 2 帧报错", ok is False, msg[:70])
    ok, msg, _ = run({"clip_id": "bg1", "durations": [-1, 2]})
    check("负时长报错", ok is False, msg[:50])

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
