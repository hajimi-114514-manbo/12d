# -*- coding: utf-8 -*-
"""验证 timeline.sample 在真实工程上的输出。

重点看：它能不能回答「第 35.5 秒画面里有什么、素世在什么位置、
有没有台词」—— 这是我在回应文里给阶段 1 定的验收标准。
"""
import json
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
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import remote_control as RC

    host = __import__("PySide6.QtWidgets", fromlist=["QWidget"]).QWidget()
    host.resize(1200, 800)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    P = r"D:\work\puppet\muppet_studio\projects\8话"
    ok = wb.load_dir(P)
    print("  加载 8话: %s" % ok)
    if not ok:
        print("  跳过（加载失败）")
        return 1
    app.processEvents()

    def run(args):
        return RC.run_command(wb, "timeline.sample", args)

    print()
    print("=" * 74)
    print("① 验收标准：第 35.5 秒画面里有什么")
    print("=" * 74)
    ok, msg, d = run({"time": 35.5})
    check("命令成功", ok, msg)
    if not ok:
        return 1
    print("  msg: %s" % msg)
    print("  canvas: %r" % (d["canvas"],))
    print("  duration: %.2f" % d["duration"])
    bg = d.get("background")
    if bg:
        print("  背景: %s  layout=%r  filter=%d 键"
              % (bg["file"], bg.get("layout"), len(bg.get("filter") or {})))
    check("有背景层", bg is not None)
    figs = d.get("figures") or []
    print("  人物 %d 位:" % len(figs))
    for f in figs:
        print("    %s (%s)  clip=%s" % (f.get("who") or "?", f["track"],
                                       f["clip_id"]))
        print("       layout=%r  alpha=%.3f" % (f.get("layout"), f["alpha"]))
        if f.get("follow"):
            print("       follow=%r" % (f["follow"],))
        if f.get("layout_keyframes"):
            print("       kf=%r" % (f["layout_keyframes"],))
        if f.get("slot"):
            print("       slot=%s" % f["slot"])
    check("有立绘", len(figs) > 0, "%d 位" % len(figs))
    check("每个立绘都有 layout", all("layout" in f for f in figs))
    check("每个立绘都有 alpha", all("alpha" in f for f in figs))

    dlg = (d.get("audio") or {}).get("dialogue") or []
    print("  台词 %d 句:" % len(dlg))
    for x in dlg[:3]:
        print("    [%s] %s" % (x.get("who"), str(x.get("text"))[:50]))
    at = (d.get("audio") or {}).get("tracks") or []
    print("  音频轨 %d 条: %s" % (len(at), [a.get("track") for a in at]))
    check("音频轨能读到", len(at) > 0, "%d 条" % len(at))

    print()
    print("  notes:")
    for n in d.get("notes") or []:
        print("    · %s" % n)

    print()
    print("=" * 74)
    print("② 关键帧时刻的采样（挑一个带 kf 的片段）")
    print("=" * 74)
    import video_model as V
    proj = wb.proj
    kfclips = []
    for tr in V._tracks_of(proj, None):
        for c in (tr.get("clips") or []):
            lay = c.get("layout") or {}
            if isinstance(lay.get("keyframes"), list) and len(lay["keyframes"]) >= 2:
                kfclips.append((tr, c))
    if kfclips:
        tr, c = kfclips[0]
        st = float(c.get("start") or 0)
        du = float(c.get("dur") or 0)
        print("  用 %s (%s) start=%.2f dur=%.2f" % (c.get("id"),
                                                  tr.get("name"), st, du))
        xs = []
        for frac in (0.05, 0.5, 0.95):
            t = st + du * frac
            ok2, _m, d2 = run({"time": t, "clip_id": c.get("id")})
            if ok2 and d2.get("figures"):
                x = d2["figures"][0]["layout"]["x"]
            elif ok2 and d2.get("background"):
                x = d2["background"]["layout"]["x"]
            else:
                x = None
            xs.append(x)
            print("    t=%.2f (%.0f%%)  x=%s" % (t, frac * 100, x))
        # 有 kf 的片段位置应当随时刻变化
        valid = [x for x in xs if x is not None]
        check("采样随时刻变化（kf 生效）",
              len(valid) >= 2 and max(valid) - min(valid) > 1e-4,
              "%r" % (xs,))
    else:
        print("  （工程里没有带 kf 的片段）")

    print()
    print("=" * 74)
    print("③ 边界与错误路径")
    print("=" * 74)
    ok, msg, _ = run({"time": 99999})
    check("超范围报错", ok is False, msg)
    ok, msg, d = run({"time": 0})
    check("t=0 可用", ok is True, msg)
    ok, msg, d = run({"time": 35.5, "detail": "brief"})
    check("brief 模式可用", ok is True, msg)
    if ok:
        has_filter = any(f.get("filter") for f in (d.get("figures") or []))
        check("brief 去掉了 filter 明细", not has_filter)

    # 播放头缺省
    wb._t = 100.0
    ok, msg, d = run({})
    check("不给 time 时用播放头", ok and abs(d["time"] - 100.0) < 0.01,
          "t=%r" % (d.get("time") if ok else None))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
