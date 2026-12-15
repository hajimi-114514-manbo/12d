# -*- coding: utf-8 -*-
"""验证 preview.contact_sheet。

验收重点：
  ① 能生成、速度合理、图真存在
  ② 结构化数据正确（黑场/无背景/硬切都能识别）
  ③ 采样取「格中心」而不是从 0 开始
  ④ 文件名不撞（照 snapshot 的教训）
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
    import contact_sheet as CS
    import numpy as np
    import cv2
    import time

    host = QWidget()
    host.resize(1000, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_sheet")
    os.makedirs(tmp, exist_ok=True)
    # 三个明显不同的素材：白 / 灰 / 黑
    for nm, val in (("white.png", 240), ("gray.png", 120), ("dark.png", 2)):
        a = np.zeros((180, 320, 3), np.uint8)
        a[:, :] = (val, val, val)
        cv2.imwrite(os.path.join(tmp, nm), a)

    def make():
        """3 段时间：白(0-3) -> 灰(3-6) -> 黑(6-9)。"""
        proj = V.new_project(320, 180, 30.0)
        clips = []
        for i, (nm, st) in enumerate((("white.png", 0.0),
                                      ("gray.png", 3.0),
                                      ("dark.png", 6.0))):
            clips.append({
                "id": "bg%d" % i, "start": st, "dur": 3.0, "src_in": 0.0,
                "source": {"kind": "image", "path": os.path.join(tmp, nm),
                           "w": 320, "h": 180},
                "layout": dict(V.default_layout(), cover=True)})
        proj["tracks"] = [
            {"id": "bg", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": clips},
            {"id": "au", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ]
        proj["effects"] = []
        wb.proj = proj
        wb.proj_dir = tmp
        wb._cur_aid = None
        app.processEvents()
        return proj

    def run(args=None):
        return RC.run_command(wb, "preview.contact_sheet", args or {})

    print("=" * 74)
    print("① 基本生成")
    print("=" * 74)
    make()
    t0 = time.time()
    ok, msg, d = run({"samples": 12, "cols": 4})
    el = time.time() - t0
    check("命令成功", ok, msg)
    print("  msg: %s" % msg)
    print("  用时 %.3fs" % el)
    check("速度快（<3s）", el < 3.0, "%.2fs" % el)
    check("返回 grid", len(d.get("grid") or []) == 12,
          "%d 格" % len(d.get("grid") or []))
    check("cols/rows 正确", d.get("cols") == 4 and d.get("rows") == 3,
          "%rx%r" % (d.get("cols"), d.get("rows")))
    ip = d.get("image_path") or ""
    print("  图: %s" % (os.path.basename(ip) or "-"))
    print("  尺寸: %r" % (d.get("image_size"),))
    check("图片文件存在", bool(ip) and os.path.isfile(ip))
    if os.path.isfile(ip):
        check("图片非空（> 1KB）", os.path.getsize(ip) > 1024,
              "%d B" % os.path.getsize(ip))

    print()
    print("=" * 74)
    print("② 采样取「格中心」（不从 t=0 开始）")
    print("=" * 74)
    ts = [g["t"] for g in d["grid"]]
    print("  采样时刻: %r" % ([round(t, 2) for t in ts],))
    check("第一个点不是 0", abs(ts[0]) > 0.1, "%.3f" % ts[0])
    check("时刻递增", all(ts[i] < ts[i + 1] for i in range(len(ts) - 1)))
    step = d.get("step_sec") or 0
    check("首点约半个步长", abs(ts[0] - step / 2.0) < 0.2,
          "%.3f vs %.3f" % (ts[0], step / 2.0))

    print()
    print("=" * 74)
    print("③ 亮度识别正确（白/灰/黑三段）")
    print("=" * 74)
    for g in d["grid"]:
        st = g.get("stats") or {}
        print("  t=%-6.2f mean=%-7.1f black%%=%-6.1f bg=%r"
              % (g["t"], st.get("mean", -1), st.get("black_pct", -1),
                 g.get("has_bg")))
    means = [(g["t"], (g.get("stats") or {}).get("mean", -1))
             for g in d["grid"]]
    first = [m for t, m in means if t < 3.0]
    mid = [m for t, m in means if 3.0 <= t < 6.0]
    last = [m for t, m in means if t >= 6.0]
    print()
    print("  白段均值 %r  灰段 %r  黑段 %r"
          % ([round(x, 0) for x in first], [round(x, 0) for x in mid],
             [round(x, 0) for x in last]))
    check("白段最亮", first and all(x > 200 for x in first),
          "%r" % ([round(x) for x in first],))
    check("灰段居中", mid and all(80 < x < 170 for x in mid),
          "%r" % ([round(x) for x in mid],))
    check("黑段最暗", last and all(x < 40 for x in last),
          "%r" % ([round(x) for x in last],))
    check("黑段 black% 高",
          all((g.get("stats") or {}).get("black_pct", 0) > 95
              for g in d["grid"] if g["t"] >= 6.0))

    print()
    print("=" * 74)
    print("④ 硬切能被识别（diff_prev 大）")
    print("=" * 74)
    diffs = [(round(g["t"], 2), g.get("diff_prev")) for g in d["grid"]]
    print("  %r" % (diffs,))
    big = [t for t, dv in diffs
           if isinstance(dv, (int, float)) and dv > 40]
    print("  大跳变点: %r" % (big,))
    check("相邻大跳变被标出", len(big) >= 1, "%r" % (big,))

    print()
    print("=" * 74)
    print("⑤ span 只做局部")
    print("=" * 74)
    ok, msg, d2 = run({"samples": 6, "cols": 3, "span": [3.0, 6.0]})
    check("span 成功", ok, msg)
    print("  summary: %s" % d2.get("summary"))
    check("区间正确", d2.get("span") == [3.0, 6.0], "%r" % (d2.get("span"),))
    ts2 = [g["t"] for g in d2["grid"]]
    print("  时刻: %r" % ([round(t, 2) for t in ts2],))
    check("全落在区间内", all(3.0 <= t <= 6.0 for t in ts2), "%r" % (ts2,))

    print()
    print("=" * 74)
    print("⑥ 文件名不撞（照 snapshot 的教训）")
    print("=" * 74)
    paths = set()
    for i in range(5):
        ok, msg, di = run({"samples": 4, "cols": 2})
        p = di.get("image_path")
        check("第 %d 次生成成功" % (i + 1), bool(p))
        paths.add(p)
    print("  5 次生成，不同文件名 %d 个" % len(paths))
    check("5 次全部不同名", len(paths) == 5, "%d" % len(paths))

    print()
    print("=" * 74)
    print("⑦ 无背景能报出来")
    print("=" * 74)
    proj = make()
    # ⚠ 不能直接清空 clips —— 工程时长是由背景 clip 决定的，
    # 清空后 duration=0，整个命令会先报"时长太短"。
    # 改成把 bg 轨标记为 hidden（时长还在，但 has_bg 会变 False）。
    proj["tracks"][0]["hidden"] = True
    app.processEvents()
    ok, msg, d3 = run({"samples": 6, "cols": 3})
    check("命令仍成功", ok, msg)
    warn = d3.get("warnings") or []
    print("  warnings: %r" % ([w[:60] for w in warn],))
    check("报出没有背景", any("没有背景" in w for w in warn), "%r" % (warn,))
    check("每格 has_bg 都是 False",
          all(g.get("has_bg") is False for g in d3["grid"]))

    print()
    print("=" * 74)
    print("⑧ 参数边界")
    print("=" * 74)
    make()
    ok, msg, d4 = run({"samples": 1})
    check("samples=1 被夹到 2", ok and d4.get("samples") == 2,
          "%r" % (d4.get("samples"),))
    # ⚠ 原断言写死 240，但加了"每格至少 0.1s"的规则后，9 秒区间
    # 最多只能放 90 格 —— 会被**自动降格**，这是正确行为。
    ok, msg, d5 = run({"samples": 999})
    got = (d5 or {}).get("samples")
    cap = int(9.0 / 0.1)     # 该工程时长 9s
    check("samples 被夹到上限并降格", ok and 2 <= got <= cap,
          "%r（上限 %d）" % (got, cap))
    ok, msg, d6 = run({"samples": 4, "cols": 99})
    check("cols 被夹到 20", ok and d6.get("cols") == 20,
          "%r" % (d6.get("cols"),))
    # 边界：每格至少 0.1s -> 2 格至少要 0.2s 区间。
    #   0.30s 区间 + 请 4 格 -> 降格到 3 格
    #   0.10s 区间 + 请 4 格 -> 连 2 格都放不下，报错
    ok, msg, d7 = run({"samples": 4, "span": [8.6, 8.9]})
    print("  0.30s span -> ok=%r samples=%r" % (ok, (d7 or {}).get("samples")))
    check("0.3s 区间降格到 3 格",
          ok is True and (d7 or {}).get("samples") == 3,
          "samples=%r" % ((d7 or {}).get("samples"),))
    check("降格有说明",
          any("降为" in w for w in ((d7 or {}).get("warnings") or [])),
          "%r" % (((d7 or {}).get("warnings") or [])[:2],))
    ok2, msg2, _ = run({"samples": 4, "span": [8.9, 9.0]})
    check("0.1s 区间（放不下 2 格）报错", ok2 is False, str(msg2)[:60])
    # 真正太短（< 0.2s）才报错
    ok, msg, _ = run({"samples": 4, "span": [8.92, 8.98]})
    check("极窄区间（<0.2s）报错", ok is False, str(msg)[:60])

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
