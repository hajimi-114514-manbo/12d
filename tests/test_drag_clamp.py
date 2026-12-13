# -*- coding: utf-8 -*-
"""真鼠标事件驱动的磁吸钳制验证。

目的：_update_preview 的「重叠 -> 贴到最近合法位置」逻辑此前只在
隔离模拟里对过数，没走过 _ClipArea 的真实 press/move/release 路径。
本脚本构造带空隙的工程，用 QMouseEvent 真发事件，断言：

  ① 往前拖撞到前一个 clip -> pv 钳到它的末尾（不是拖动失败）
  ② 继续往前拖 -> 仍然贴住，不会越过
  ③ 往回拖到空位 -> 不钳制，跟随鼠标
  ④ 往后拖撞到后一个 clip -> 钳到「它的开头 - 本 clip 时长」
  ⑤ release 后 move_clip 成功（数据真的落盘），且不与任何 clip 重叠
  ⑥ d["bad"] 全程为 False（钳制后一定合法）

附加：场景 F 专测 id 重名（历史上会让钳制静默失效）——见记忆卡 bug #10。

用法：
    python tests/test_drag_clamp.py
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
TOL = 2.0e-3


def chk(name, cond, detail=""):
    if cond:
        print("  PASS  %s %s" % (name, detail))
    else:
        print("  FAIL  %s %s" % (name, detail))
        FAIL.append(name)


def main():
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QPointF, QEvent, Qt
    app = QApplication.instance() or QApplication(sys.argv)

    import video_model as VM
    import clip_timeline as CT

    def mk(clips, dup_ids=False):
        """单视频轨工程。clips = [(start,dur), ...]，id 默认唯一。"""
        p = VM.new_project(1920, 1080, 30)
        tr = p["tracks"][0]
        for i, (s, d) in enumerate(clips):
            cid = "c1" if dup_ids else ("k%d" % (i + 1))
            tr["clips"].append(VM.new_clip(
                {"kind": "image", "path": "x.png"},
                float(s), float(d), clip_id=cid))
        p["tracks"] = [tr]        # 只留视频轨，行号好算
        return p

    def mk_panel(proj):
        p = CT.ClipTimelinePanel(proj=proj)
        p._voice_track_on = False
        p.resize(1600, 420)
        p.area.resize(1600, 380)
        p.refresh()
        return p

    def row_y(p, tid):
        for y0, h, tr in p.row_geometry():
            if tr.get("id") == tid:
                return y0 + h / 2.0
        raise RuntimeError("row not found %r" % tid)

    def ev(kind, x, y, btn=Qt.LeftButton, btns=Qt.LeftButton):
        return QMouseEvent(kind, QPointF(x, y), QPointF(x, y),
                           btn, btns, Qt.NoModifier)

    def drag(p, t_from, t_steps, expect):
        """在 t_from 处按下（命中该处 clip），依次移到 t_steps，逐点断言 pv。"""
        a = p.area
        y = row_y(p, "v1")
        a.mousePressEvent(ev(QEvent.MouseButtonPress, p.t_to_x(t_from), y))
        chk("press 进入 MOVE 拖拽", a._drag is not None
            and a._drag["kind"] == a.EDGE_MOVE,
            "kind=%r" % (a._drag or {}).get("kind"))
        if a._drag is None:
            return None
        print("    start0=%.3f dur0=%.3f" % (a._drag["start0"], a._drag["dur0"]))
        rows = []
        for (tt, exp) in zip(t_steps, expect):
            x = p.t_to_x(tt)
            a.mouseMoveEvent(ev(QEvent.MouseMove, x, y,
                                Qt.NoButton, Qt.LeftButton))
            d = a._drag
            raw = round(d["start0"] + (p.x_to_t(x) - d["t0"]), 3)
            rows.append((tt, raw, d["pv"], d["bad"], exp))
            mark = "" if abs(d["pv"] - exp) < TOL else "   <<< 不符"
            print("    t=%-6.2f raw=%-8.3f pv=%-8.3f bad=%-5s 期望%-6.3f%s"
                  % (tt, raw, d["pv"], d["bad"], exp, mark))
        bad = [r for r in rows if abs(r[2] - r[4]) >= TOL]
        chk("pv 全部符合期望", not bad,
            "" if not bad else "实际=%s" % [r[2] for r in rows])
        chk("bad 全程 False", not any(r[3] for r in rows))
        a.mouseReleaseEvent(ev(QEvent.MouseButtonRelease,
                               p.t_to_x(t_steps[-1]), y,
                               Qt.LeftButton, Qt.NoButton))
        return rows[-1][2]

    # ---------------------------------------------------------------- A
    print("=" * 94)
    print("场景 A：ca(k1) 0~2s, cb(k2) 5~7s。把 cb 往前拖撞 ca")
    print("=" * 94)
    proj = mk([(0, 2), (5, 2)])
    ca, cb = proj["tracks"][0]["clips"]
    p = mk_panel(proj)
    drag(p, 6.0,
         [5.0, 4.0, 3.2, 2.9, 2.0, 1.5, 1.0, 0.5],
         [4.0, 3.0, 2.2, 2.0, 2.0, 2.0, 2.0, 2.0])
    print()
    print("  release 后 cb.start = %.3f（期望 2.000）" % float(cb["start"]))
    chk("release 后落在前 clip 末尾", abs(float(cb["start"]) - 2.0) < TOL,
        "start=%.3f" % float(cb["start"]))
    chk("ca 未被移动", abs(float(ca["start"])) < 1e-9,
        "ca.start=%.3f" % float(ca["start"]))
    cl = VM._clash(proj, proj["tracks"][0], float(cb["start"]),
                   float(cb["dur"]), exclude_obj=cb)
    chk("最终位置无重叠", cl is None, "clash=%r" % (cl,))
    print()

    # ---------------------------------------------------------------- B
    print("=" * 94)
    print("场景 B：k2 已贴在 2~4s，再往后拖撞 k3 9~11s")
    print("=" * 94)
    proj2 = mk([(0, 2), (2, 2), (9, 2)])
    b2 = proj2["tracks"][0]["clips"][1]
    p2 = mk_panel(proj2)
    drag(p2, 3.0,
         [4.0, 6.0, 7.5, 8.0, 8.5, 8.8],
         [3.0, 5.0, 6.5, 7.0, 7.0, 7.0])
    print()
    print("  release 后 k2.start = %.3f（期望 7.000）" % float(b2["start"]))
    chk("release 后贴在后 clip 开头前", abs(float(b2["start"]) - 7.0) < TOL,
        "start=%.3f" % float(b2["start"]))
    cl2 = VM._clash(proj2, proj2["tracks"][0], float(b2["start"]),
                    float(b2["dur"]), exclude_obj=b2)
    chk("最终位置无重叠", cl2 is None, "clash=%r" % (cl2,))
    print()

    # ---------------------------------------------------------------- C
    print("=" * 94)
    print("场景 C：k1 0~3, k2 5~8(拖), k3 10~13（k2 时长 3）")
    print("=" * 94)
    proj3 = mk([(0, 3), (5, 3), (10, 3)])
    c3 = proj3["tracks"][0]["clips"][1]
    p3 = mk_panel(proj3)
    print("  往前撞 k1(0~3) 末尾 -> 期望 3.0：")
    drag(p3, 6.0, [5.0, 4.0, 3.5, 3.0], [4.0, 3.0, 3.0, 3.0])
    print()
    print("  再往后撞 k3(10~13) -> 期望钳到 7.0（=10-3）：")
    drag(p3, 4.0, [5.5, 7.0, 8.3, 8.9], [4.5, 6.0, 7.0, 7.0])
    print("  最终 k2.start = %.3f（期望 7.000）" % float(c3["start"]))
    chk("C 最终位置正确", abs(float(c3["start"]) - 7.0) < TOL,
        "start=%.3f" % float(c3["start"]))
    print()

    # ---------------------------------------------------------------- D
    print("=" * 94)
    print("场景 D：孤立 clip（20~22s），附近 3~5s 之外无邻居 —— 不应钳制")
    print("=" * 94)
    proj4 = mk([(0, 2), (20, 2)])
    c4 = proj4["tracks"][0]["clips"][1]
    p4 = mk_panel(proj4)
    a4 = p4.area
    y4 = row_y(p4, "v1")
    a4.mousePressEvent(ev(QEvent.MouseButtonPress, p4.t_to_x(21.0), y4))
    d4 = a4._drag
    print("    start0=%.3f dur0=%.3f  t0=%.3f"
          % (d4["start0"], d4["dur0"], d4["t0"]))
    notclamped = True
    for tt in (18.0, 15.0, 12.0, 11.0):
        x = p4.t_to_x(tt)
        a4.mouseMoveEvent(ev(QEvent.MouseMove, x, y4,
                             Qt.NoButton, Qt.LeftButton))
        raw = round(d4["start0"] + (p4.x_to_t(x) - d4["t0"]), 3)
        pv = d4["pv"]
        same = abs(pv - raw) < TOL
        notclamped = notclamped and same
        print("    t=%-6.2f raw=%-8.3f pv=%-8.3f %s"
              % (tt, raw, pv, "跟随（未钳制）" if same else "<<< 被钳制了"))
    chk("无邻居时不介入（pv 恒等于 raw）", notclamped)
    a4.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, p4.t_to_x(11.0), y4,
                            Qt.LeftButton, Qt.NoButton))
    print("  落盘 start=%.3f" % float(c4["start"]))
    chk("D 落盘 start≈10.000（最后一次移到的 raw）",
        abs(float(c4["start"]) - 10.0) < 0.03,
        "start=%.3f" % float(c4["start"]))
    print()

    # ---------------------------------------------------------------- E
    print("=" * 94)
    print("场景 E：trim 路径（EDGE_START / EDGE_END）不受钳制影响")
    print("=" * 94)
    print("  说明：trim 的位移基准是**按下点**（与 move 同语义），")
    print("        所以目标位置 = 按下时刻 + (鼠标时刻 - 按下时刻)。")
    p5 = mk_panel(mk([(0, 2), (5, 2)]))
    c5 = p5.proj["tracks"][0]["clips"][1]
    y = row_y(p5, "v1")
    a = p5.area
    xr = p5.t_to_x(7.0) - 2.0            # 边缘内 2px 命中 EDGE_END
    a.mousePressEvent(ev(QEvent.MouseButtonPress, xr, y))
    chk("press 进入 END trim", (a._drag or {}).get("kind") == a.EDGE_END,
        "kind=%r" % (a._drag or {}).get("kind"))
    d5 = a._drag
    press_t = d5["t0"]
    print("    press_t=%.4f  start0=%.3f dur0=%.3f"
          % (press_t, d5["start0"], d5["dur0"]))
    # 想让最终 pv 正好 6.0：mouse_t = press_t + (6.0 - 7.0)
    tgt = press_t + (6.0 - 7.0)
    for frac in (0.5, 0.85, 1.0):
        tt = press_t + (tgt - press_t) * frac
        a.mouseMoveEvent(ev(QEvent.MouseMove, p5.t_to_x(tt), y,
                            Qt.NoButton, Qt.LeftButton))
        exp = 7.0 + (tt - press_t)
        print("    mouse_t=%-7.4f pv=%-7.4f 期望%-7.4f"
              % (tt, d5["pv"], exp))
    print("    END trim 最终 pv=%.4f（期望 6.0000）" % d5["pv"])
    chk("END trim pv 正确", abs(d5["pv"] - 6.0) < TOL, "pv=%.4f" % d5["pv"])
    a.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, p5.t_to_x(tgt), y,
                           Qt.LeftButton, Qt.NoButton))
    chk("END trim 落盘 dur=1.000", abs(float(c5["dur"]) - 1.0) < TOL,
        "start=%.3f dur=%.4f" % (float(c5["start"]), float(c5["dur"])))
    print()

    # ---------------------------------------------------------------- F
    print("=" * 94)
    print("场景 F（回归）：clip id 重名（都是 c1）时钳制仍然生效")
    print("=" * 94)
    proj6 = mk([(0, 2), (5, 2)], dup_ids=True)
    f1, f2 = proj6["tracks"][0]["clips"]
    print("  id: %r / %r  （重名）" % (f1["id"], f2["id"]))
    p6 = mk_panel(proj6)
    drag(p6, 6.0, [4.0, 2.5, 1.0], [3.0, 2.0, 2.0])
    print()
    print("  release 后第一个 clip start=%.3f  第二个 start=%.3f"
          % (float(f1["start"]), float(f2["start"])))
    chk("重名时移动的是被拖的那个（第二个）",
        abs(float(f2["start"]) - 2.0) < TOL,
        "second.start=%.3f" % float(f2["start"]))
    chk("重名时未误移第一个", abs(float(f1["start"])) < 1e-9,
        "first.start=%.3f" % float(f1["start"]))
    print()

    print("=" * 94)
    if FAIL:
        print("结果：%d 项失败 -> %s" % (len(FAIL), FAIL))
    else:
        print("结果：全部通过 ✅")
    print("=" * 94)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
