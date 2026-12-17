# -*- coding: utf-8 -*-
"""P0-1 / P1-4 / P1-5 门禁（用户给的评审清单）。

## P0-1 事务在 3.11.1 上必然失败

用户实测：

    edit.begin(rev=1)  -> ok, rev0=1
    figure.move(...)   -> ok, revision 1 -> 2
    edit.commit        -> revision_conflict (expected 1 / current 2)

根因：写命令自己会推进 revision（正确），但 commit 要求「事务期间
revision 没变」，于是事务自己的写入被当成了「别人改过」。

★ 双向都要测：
    事务自己的写入 -> 能提交
    用户在事务期间改 -> 仍必须拒绝（原来的保护不能拆）

## P1-4 fg_w_ratio 语义误导

`delta.fg_w_ratio = 1.001` 是「两帧间前景宽度变化 0.1%」，
不是「前景占画面 100.1%」。用户照名字写错过文档。

## P1-5 touches_edge 恒为四边全 true

满幅复杂背景时前景掩膜把背景也算进去，bbox 撑满全屏。
Agent 按它一票否决会把所有镜头判不合格。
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
    import preview_vision as PV

    print("=" * 76)
    print("① ★ P1-4：*_change_ratio 语义（变化倍数，不是占画面比例）")
    print("=" * 76)
    # 造两帧：after 的前景块比 before 宽 10%
    a = np.zeros((300, 400, 3), np.uint8)
    a[:, :] = (20, 20, 24)
    a[100:200, 150:250] = (220, 180, 160)      # 100 宽

    b = a.copy()
    b[100:200, 145:255] = (220, 180, 160)      # 110 宽（+10%）

    d = PV.compare_frames(a, b)
    delta = d.get("delta") or {}
    print("  delta 键: %r" % (sorted(k for k in delta if not k.startswith("_")),))
    check("★ 有 fg_w_change_ratio", "fg_w_change_ratio" in delta,
          "%r" % (delta.get("fg_w_change_ratio"),))
    check("★ 有 fg_area_change_ratio", "fg_area_change_ratio" in delta)
    check("旧名 fg_w_ratio 仍保留（兼容）", "fg_w_ratio" in delta)
    check("新旧值相同",
          delta.get("fg_w_ratio") == delta.get("fg_w_change_ratio"),
          "%r vs %r" % (delta.get("fg_w_ratio"),
                        delta.get("fg_w_change_ratio")))
    w = delta.get("fg_w_change_ratio")
    print("  fg_w_change_ratio = %r（期望 ≈ 1.1，即宽了 10%%）" % (w,))
    check("★ 值在 1.0~1.3 之间（变化倍数，不是占比）",
          isinstance(w, (int, float)) and 1.0 < w < 1.3,
          "%r" % (w,))
    check("★ 有 _note 说明语义", bool(delta.get("_note")),
          "%r" % (str(delta.get("_note"))[:50],))

    print()
    print("=" * 76)
    print("② ★ P1-5：复杂背景时 touches_edge 标 reliable=False")
    print("=" * 76)
    rng = np.random.default_rng(7)
    # 满幅繁复背景（无人物）
    busy = np.zeros((360, 640, 3), np.uint8)
    busy[:, :] = (60, 90, 40)
    busy = np.clip(busy + rng.integers(-30, 30, busy.shape),
                   0, 255).astype(np.uint8)
    st_busy = PV.analyze_frame(busy)
    te_busy = st_busy.get("touches_edge") or {}
    print("  满幅繁复背景: cover=%r%% reliable=%r touches=%r"
          % (st_busy.get("fg_bbox_cover_pct"),
             st_busy.get("fg_bbox_reliable"),
             {k: v for k, v in te_busy.items() if k != "reliable"}))
    check("★ 复杂背景 -> fg_bbox_reliable=False",
          st_busy.get("fg_bbox_reliable") is False,
          "%r" % (st_busy.get("fg_bbox_reliable"),))
    check("★ touches_edge 带 reliable 字段",
          "reliable" in te_busy, "%r" % (sorted(te_busy),))
    check("★ touches_edge.reliable 与 fg_bbox_reliable 一致",
          te_busy.get("reliable") == st_busy.get("fg_bbox_reliable"))

    # 干净背景 + 中间前景块 -> 应该可信
    clean = np.zeros((360, 640, 3), np.uint8)
    clean[:, :] = (20, 20, 24)
    clean[100:300, 260:400] = (220, 180, 160)
    st_clean = PV.analyze_frame(clean)
    te_clean = st_clean.get("touches_edge") or {}
    print("  纯背景+前景块: cover=%r%% reliable=%r touches=%r"
          % (st_clean.get("fg_bbox_cover_pct"),
             st_clean.get("fg_bbox_reliable"),
             {k: v for k, v in te_clean.items() if k != "reliable"}))
    check("★ 干净背景 -> reliable=True",
          st_clean.get("fg_bbox_reliable") is True,
          "%r" % (st_clean.get("fg_bbox_reliable"),))
    check("★ 干净背景四边都不触",
          not any(te_clean.get(k) for k in ("left", "right", "top", "bottom")),
          "%r" % ({k: v for k, v in te_clean.items() if k != "reliable"},))

    print()
    print("=" * 76)
    print("③ ★ P1-5 补救：帧间差分版 analyze_motion_edges")
    print("=" * 76)
    # 背景完全不动，人物右移 60px
    f1 = np.zeros((300, 400, 3), np.uint8)
    f1[:, :] = (30, 30, 34)
    f1[100:220, 120:220] = (220, 180, 160)
    f2 = f1.copy()
    f2[100:220, 120:220] = (30, 30, 34)
    f2[100:220, 180:280] = (220, 180, 160)
    mo = PV.analyze_motion_edges(f1, f2)
    print("  moving_pct=%r moved=%r bbox=%r"
          % (mo.get("moving_pct"), mo.get("moved"),
             mo.get("moving_bbox_norm")))
    check("★ 检出移动", mo.get("moved") is True, "%r" % (mo.get("moved"),))
    check("★ 有 moving_bbox_norm", bool(mo.get("moving_bbox_norm")))
    check("★ 有 note", bool(mo.get("note")))
    te_mo = mo.get("touches_edge") or {}
    check("★ motion 的 touches_edge 也带 reliable",
          "reliable" in te_mo, "%r" % (sorted(te_mo),))
    check("★ 人物在画面内 -> 不触边",
          not any(te_mo.get(k) for k in ("left", "right", "top", "bottom")),
          "%r" % ({k: v for k, v in te_mo.items() if k != "reliable"},))

    # 两帧完全一致
    mo2 = PV.analyze_motion_edges(f1, f1)
    check("★ 相同两帧 -> moved=False", mo2.get("moved") is False,
          "%r" % (mo2.get("moved"),))
    check("★ 相同两帧 -> note 说明", "一致" in str(mo2.get("note")),
          str(mo2.get("note"))[:30])

    # 尺寸不同
    mo3 = PV.analyze_motion_edges(f1, np.zeros((100, 100, 3), np.uint8))
    check("★ 尺寸不同 -> 返回 error", "error" in mo3, "%r" % (list(mo3),))

    print()
    print("=" * 76)
    print("④ compare 里带上了 motion 段")
    print("=" * 76)
    d2 = PV.compare_frames(f1, f2)
    delta2 = d2.get("delta") or {}
    check("★ delta.motion 存在", "motion" in delta2,
          "%r" % (sorted(delta2.keys()),))
    if "motion" in delta2:
        check("motion.moved 为真", (delta2["motion"] or {}).get("moved") is True)

    print()
    print("=" * 76)
    print("⑤ ★★ P0-1：事务自己的写入能提交 + 外部修改仍被拒")
    print("=" * 76)
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import remote_control as RC
    import edit_txn as ET

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    def mk(tag):
        wb.proj_dir = os.path.join(os.environ.get("TEMP", "."), "_p0gate_" + tag)
        os.makedirs(wb.proj_dir, exist_ok=True)
        wb.proj = V.new_project(1280, 720, 30.0)
        wb.proj["tracks"] = [
            {"id": "f1", "kind": "figure", "name": "立绘", "hidden": False,
             "locked": False, "clips": [{
                 "id": "fg1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                 "who": "FIG-爱音",
                 "source": {"kind": "image", "path": "y.png",
                            "w": 400, "h": 900},
                 "layout": dict(V.default_layout())}]},
            {"id": "a1", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ]
        wb._cur_aid = None
        wb._sel_clip = "fg1"
        wb._seed_history()
        ET.reset_for_tests()
        app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    mk("ok")
    r0 = ET.revision(wb)
    run("edit.begin", {"label": "ok", "owner": "A", "expected_revision": r0})
    run("figure.move", {"clip_id": "fg1", "x": 0.42})
    run("figure.move", {"clip_id": "fg1", "y": 0.46})
    okc, mc, _ = run("edit.commit", {"owner": "A"})
    print("  正常路径: begin -> 2 次写入 -> commit => ok=%r %s"
          % (okc, str(mc)[:36]))
    check("★★ 事务自己的写入后 commit 成功（P0-1 本体）", okc is True,
          str(mc)[:40])

    mk("conflict")
    r0 = ET.revision(wb)
    run("edit.begin", {"label": "cf", "owner": "A", "expected_revision": r0})
    run("figure.move", {"clip_id": "fg1", "x": 0.44})
    # 外部修改：不经 run_command
    wb.proj["dialogue"] = [{"t": 0.0, "who": "user", "text": "用户改动"}]
    wb.push_history()
    app.processEvents()
    okd, md, _ = run("edit.commit", {"owner": "A"})
    print("  外部修改: commit => ok=%r %s" % (okd, str(md)[:36]))
    check("★★ 外部修改后 commit 仍被拒绝（保护没被拆）", okd is False,
          str(md)[:40])
    check("★ 用户改动保留",
          (wb.proj.get("dialogue") or [{}])[0].get("who") == "user")
    ET.reset_for_tests()

    print()
    print("=" * 76)
    print("⑥ mark_cmd 不泄漏（失败命令也复位）")
    print("=" * 76)
    check("初始深度 0", ET._TXN_CMD_DEPTH[0] == 0,
          "%r" % (ET._TXN_CMD_DEPTH[0],))
    run("figure.move", {"clip_id": "__nonexistent__", "x": 0.1})
    check("★ 命令失败后深度复位", ET._TXN_CMD_DEPTH[0] == 0,
          "%r" % (ET._TXN_CMD_DEPTH[0],))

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
