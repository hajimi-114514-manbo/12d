# -*- coding: utf-8 -*-
"""P1 视觉能力门禁：preview.frame / preview.compare / preview.range。

## 要证明什么

GPT 审计的核心判断：

> Agent 能理解缩略图的量化信息，不等于它真的看见了缩略图。

这条对，但只说了一半。更关键的是：

> 它应该说**「放大了 20%，实际画面是不是确实放大了？有没有出界？」**

这个问题的答案是**结构化的**，不需要多模态就能答。本测试证明这一点。

## 三条硬断言

① compare 能**定量**检出已知的缩放（我放大 1.2 倍 -> 检出 ~1.2）
② compare 能检出**出界**（把人物推到边缘 -> touches_edge）
③ range 能检出**切镜**（已知在 3.5s 换背景 -> 检出 cut）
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


def mkproj(V, bg, fig):
    return {
        "width": 640, "height": 360, "fps": 30.0,
        "tracks": [
            {"id": "bg", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": [{
                 "id": "bg1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                 "source": {"kind": "image", "path": bg,
                            "w": 640, "h": 360},
                 "layout": dict(V.default_layout(), cover=True)}]},
            {"id": "fg", "kind": "video", "name": "FIG-爱音",
             "hidden": False, "locked": False, "clips": [{
                 "id": "f1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                 "source": {"kind": "image", "path": fig,
                            "w": 300, "h": 400},
                 "layout": {"x": 0.5, "y": 0.6, "scale": 0.8,
                            "rot": 0.0}}]},
            {"id": "a1", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ],
        "dialogue": [], "effects": [],
    }


def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import remote_control as RC
    import preview_vision as PV
    import numpy as np
    import cv2

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_p1gate")
    os.makedirs(tmp, exist_ok=True)
    bg = os.path.join(tmp, "bg.png")
    a = np.zeros((360, 640, 3), np.uint8)
    a[:, :] = (40, 60, 90)
    cv2.imwrite(bg, a)
    fig = os.path.join(tmp, "fig.png")
    b = np.zeros((400, 300, 3), np.uint8)
    b[:, :] = (230, 200, 190)
    cv2.imwrite(fig, b)

    wb.proj = mkproj(V, bg, fig)
    wb._cur_aid = None
    wb._seed_history()
    wb._t = 2.0
    app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    def set_layout(**kw):
        lay = wb.proj["tracks"][1]["clips"][0]["layout"]
        lay.update(kw)
        app.processEvents()

    print("=" * 76)
    print("① preview.frame：产出可看的图 + 结构化分析")
    print("=" * 76)
    ok, msg, d = run("preview.frame", {"t": 2.0, "width": 640})
    dd = d or {}
    print("  ok=%r  %s" % (ok, msg))
    check("命令成功", ok is True, msg[:50] if not ok else "")
    check("返回 image_path", bool(dd.get("image_path")),
          "%r" % (dd.get("image_path"),))
    check("★ 文件真的存在",
          os.path.isfile(dd.get("image_path") or ""))
    check("★ 标注 viewable=True（调用方据此知道这是图）",
          dd.get("viewable") is True)
    check("带 media_type", dd.get("media_type") == "image/png")
    check("带 hint（告诉调用方能给视觉模型看）",
          "视觉" in str(dd.get("hint")), "%r" % (dd.get("hint"),)[:60])
    an = dd.get("analysis") or {}
    check("有结构化分析", bool(an.get("mean") is not None))
    check("分析里有前景面积", an.get("fg_area_pct") is not None,
          "%r" % (an.get("fg_area_pct"),))
    check("分析里有 bbox", an.get("fg_bbox_norm") is not None)
    check("分析里有出界判定", "touches_edge" in an)
    check("尺寸按 width 参数生效",
          (dd.get("image_size") or [0])[0] == 640,
          "%r" % (dd.get("image_size"),))

    print()
    print("=" * 76)
    print("② ★ compare 能定量检出已知的缩放")
    print("=" * 76)
    okb, _mb, db = run("preview.frame", {"t": 2.0, "width": 640})
    before = (db or {}).get("image_path")
    check("先存 before 帧", os.path.isfile(before or ""))
    # 放大到 1.2 倍
    set_layout(scale=0.8 * 1.2)
    okc, msgc, dc = run("preview.compare",
                        {"before": before, "t2": 2.0, "width": 640})
    dc = dc or {}
    print("  ok=%r  summary: %s" % (okc, msgc))
    check("compare 成功", okc is True)
    da = dc.get("delta") or {}
    wr = da.get("fg_w_ratio")
    print("  fg_w_ratio=%r（期望 ≈1.2）  fg_h_ratio=%r"
          % (wr, da.get("fg_h_ratio")))
    check("★ 检出宽度放大（1.15~1.25）",
          wr is not None and 1.15 <= float(wr) <= 1.25, "%r" % (wr,))
    check("★ 判定为放大", "scaled_up" in (dc.get("verdict_kinds") or []),
          "%r" % (dc.get("verdict_kinds"),))
    check("changed=True", dc.get("changed") is True)
    check("有 before/after 分析", bool(dc.get("before")) and
          bool(dc.get("after")))
    check("有 images（两张图都能看）",
          bool((dc.get("images") or {}).get("viewable")))

    print()
    print("=" * 76)
    print("③ ★ compare 能检出「出界」")
    print("=" * 76)
    # 先把人物挪到左上角并放大，使其触边
    okb2, _m, db2 = run("preview.frame", {"t": 2.0, "width": 640})
    before2 = (db2 or {}).get("image_path")
    set_layout(x=0.02, y=0.02, scale=1.8)
    okc2, msgc2, dc2 = run("preview.compare",
                           {"before": before2, "t2": 2.0, "width": 640})
    dc2 = dc2 or {}
    print("  summary: %s" % msgc2)
    te = (dc2.get("after") or {}).get("touches_edge") or {}
    print("  after touches_edge: %r" % (te,))
    check("★ 检出触边（出界）",
          any(bool(v) for v in te.values()), "%r" % (te,))
    check("★ verdict 里有 out_of_frame",
          "out_of_frame" in (dc2.get("verdict_kinds") or []),
          "%r" % (dc2.get("verdict_kinds"),))

    print()
    print("=" * 76)
    print("④ ★ range 能检出已知切镜")
    print("=" * 76)
    set_layout(x=0.5, y=0.6, scale=0.8)
    bg2 = os.path.join(tmp, "bg2.png")
    a2 = np.zeros((360, 640, 3), np.uint8)
    a2[:, :] = (200, 180, 40)
    cv2.imwrite(bg2, a2)
    wb.proj["tracks"][0]["clips"] = [
        {"id": "bg1", "start": 0.0, "dur": 3.5, "src_in": 0.0,
         "source": {"kind": "image", "path": bg, "w": 640, "h": 360},
         "layout": dict(V.default_layout(), cover=True)},
        {"id": "bg2", "start": 3.5, "dur": 2.5, "src_in": 0.0,
         "source": {"kind": "image", "path": bg2, "w": 640, "h": 360},
         "layout": dict(V.default_layout(), cover=True)},
    ]
    app.processEvents()
    okr, msgr, dr = run("preview.range",
                        {"from_sec": 2.0, "to_sec": 5.0, "samples": 6,
                         "width": 320})
    dr = dr or {}
    print("  ok=%r  %s" % (okr, msgr))
    check("range 成功", okr is True)
    check("★ 检出 cut 事件",
          "cut" in (dr.get("event_kinds") or []),
          "%r" % (dr.get("event_kinds"),))
    cuts = [e for e in (dr.get("events") or [])
            if e.get("kind") == "cut"]
    if cuts:
        tcut = cuts[0].get("t")
        print("  切镜检出在 t=%r（真实 3.5s）" % (tcut,))
        check("★ 切镜时刻接近真实 3.5s（±0.8）",
              abs(float(tcut) - 3.5) <= 0.8, "%r" % (tcut,))
    check("有 frames 列表", len(dr.get("frames") or []) == 6,
          "%d" % len(dr.get("frames") or []))
    check("有拼图", os.path.isfile(dr.get("sheet_path") or ""))

    print()
    print("=" * 76)
    print("⑤ 边界与错误处理")
    print("=" * 76)
    ok, msg, _ = run("preview.range", {"from_sec": 5.0, "to_sec": 2.0})
    check("range 区间反了 -> 明确报错", ok is False, "%r" % (msg[:50],))
    ok, msg, _ = run("preview.range", {"samples": 1})
    check("range samples 越界 -> 报错", ok is False, "%r" % (msg[:50],))
    ok, msg, _ = run("preview.compare", {"before": "C:\\__nope__.png"})
    check("compare 图片不存在 -> 报错", ok is False, "%r" % (msg[:50],))
    ok, msg, _ = run("preview.frame", {"t": -1})
    check("frame t 为负 -> 报错", ok is False, "%r" % (msg[:50],))
    # 默认 width
    ok, msg, d = run("preview.frame", {"t": 2.0})
    check("不给 width 时默认 960 级",
          (d or {}).get("image_size", [0])[0] <= 960,
          "%r" % ((d or {}).get("image_size"),))

    print()
    print("=" * 76)
    print("⑥ 文件名唯一（同一秒连续调用不覆盖）")
    print("=" * 76)
    paths = []
    for _ in range(6):
        _ok, _m, dd2 = run("preview.frame", {"t": 2.0, "width": 200})
        paths.append((dd2 or {}).get("image_path"))
    print("  6 次调用产生 %d 个不同路径"
          % len(set(p for p in paths if p)))
    check("★ 无路径重复（防覆盖）",
          len(set(p for p in paths if p)) == len([p for p in paths if p]),
          "%r" % (paths[:3],))

    print()
    print("=" * 76)
    print("⑦ analyze_frame 的退化行为（空帧不崩）")
    print("=" * 76)
    r = PV.analyze_frame(np.zeros((0, 0, 3), np.uint8))
    check("空帧返回 error 而不是崩", "error" in r, "%r" % (r,))
    r2 = PV.analyze_frame(np.zeros((100, 100, 3), np.uint8))
    check("全黑帧 mean=0", r2.get("mean") == 0.0, "%r" % (r2.get("mean"),))
    check("全黑帧 black_pct=100", r2.get("black_pct") == 100.0,
          "%r" % (r2.get("black_pct"),))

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
