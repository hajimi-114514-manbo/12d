# -*- coding: utf-8 -*-
"""figure.curves 门禁：角色属性曲线 + 断点检测（用户需求）。

## 需求原话

> 做一个命令，使 Agent 快速获取某个角色的属性曲线，如 x 位置曲线、
> y 位置曲线、size 曲线、alpha 曲线。这样 Agent 能快速发现动画的断点，
> 以便对出现断点的时间点进行检查。

## 要证明什么

① 四条曲线（x/y/size/alpha）都能拿到，值域正确
② 三类断点都能检出：gap（画面消失）/ jump（数值突变）/ flat（长期不变）
③ ★ **不产生噪音**：本来就该恒定的通道（rot/alpha 全程不变）不报 flat
   —— 这是用真实 7话 实测发现的问题（35 个断点里 30+ 是这种噪音）
④ 严重度分级合理：关键帧处跳变 = low（设计如此），镜内无故跳 = high
⑤ SVG 能生成且体积可控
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


def mk(wb, V, clips):
    wb.proj = {
        "width": 640, "height": 360, "fps": 30.0,
        "tracks": [
            {"id": "v1", "kind": "video", "name": "FIG-爱音",
             "hidden": False, "locked": False, "clips": clips},
            {"id": "a1", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ],
        "dialogue": [], "effects": [],
    }
    wb._cur_aid = None
    wb._seed_history()


def clip(cid, start, dur, **kw):
    lay = {"x": 0.5, "y": 0.6, "scale": 1.0, "rot": 0.0}
    lay.update(kw.pop("layout", {}) or {})
    c = {"id": cid, "start": start, "dur": dur, "src_in": 0.0,
         "source": {"kind": "puppet", "path": "anon/x"},
         "layout": lay}
    c.update(kw)
    return c


def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import remote_control as RC
    import figure_curves as FC

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 76)
    print("① 四条曲线都能拿到，值域正确")
    print("=" * 76)
    kf = [
        {"duration": 2000, "x": 0.2, "y": 0.5, "scale": 0.8},
        {"duration": 2000, "x": 0.8, "y": 0.7, "scale": 1.2},
    ]
    makf = [{"t": 0, "v": 1.0}, {"t": 4000, "v": 0.3}]
    mk(wb, V, [clip("c1", 0.0, 4.0, layout={"keyframes": kf},
                    alpha_keyframes=makf)])
    app.processEvents()
    ok, msg, d = run("figure.curves", {"role": "爱音", "step": 0.05})
    print("  ok=%r  %s" % (ok, msg))
    check("命令成功", ok is True, str(d.get("error"))[:50] if not ok else "")
    d = d or {}
    ser = d.get("series") or {}
    for ch in ("x", "y", "size", "alpha"):
        check("有 %s 曲线" % ch, bool((ser.get(ch) or {}).get("v")),
              "count=%r" % ((ser.get(ch) or {}).get("count"),))
    sx = ser.get("x") or {}
    print("  x: %.3f ~ %.3f" % (sx.get("min", -1), sx.get("max", -1)))
    check("★ x 值域接近 0.2~0.8",
          abs(sx.get("min", 0) - 0.2) < 0.02
          and abs(sx.get("max", 0) - 0.8) < 0.02,
          "%.3f ~ %.3f" % (sx.get("min", -1), sx.get("max", -1)))
    ss = ser.get("size") or {}
    print("  size: %.3f ~ %.3f" % (ss.get("min", -1), ss.get("max", -1)))
    check("★ size 值域接近 0.8~1.2",
          abs(ss.get("min", 0) - 0.8) < 0.02
          and abs(ss.get("max", 0) - 1.2) < 0.02,
          "%.3f ~ %.3f" % (ss.get("min", -1), ss.get("max", -1)))
    sa = ser.get("alpha") or {}
    print("  alpha: %.3f ~ %.3f" % (sa.get("min", -1), sa.get("max", -1)))
    check("★ alpha 值域接近 0.3~1.0",
          abs(sa.get("min", 0) - 0.3) < 0.02
          and abs(sa.get("max", 0) - 1.0) < 0.02,
          "%.3f ~ %.3f" % (sa.get("min", -1), sa.get("max", -1)))

    print()
    print("=" * 76)
    print("② ★ gap 检出（角色在一段时间没有 clip）")
    print("=" * 76)
    mk(wb, V, [clip("g1", 0.0, 3.0), clip("g2", 5.0, 3.0)])
    app.processEvents()
    ok, msg, d = run("figure.curves", {"role": "爱音", "step": 0.1})
    d = d or {}
    gaps = [b for b in (d.get("breaks") or []) if b["kind"] == "gap"]
    print("  gap %d 个: %r" % (len(gaps), [b["t"] for b in gaps]))
    check("★ 检出 gap", len(gaps) >= 1)
    if gaps:
        t = gaps[0]["t"]
        check("★ gap 位置接近 3~5s",
              abs(t[0] - 3.0) < 0.3 and abs(t[1] - 5.0) < 0.3, "%r" % (t,))
        check("gap 严重度是 high", gaps[0].get("severity") == "high")

    print()
    print("=" * 76)
    print("③ ★ 噪音治理：全程恒定的 rot/alpha 不报 flat")
    print("=" * 76)
    # 这个工程 rot 和 alpha 全程不变（正常情况），x/y/size 也不变
    mk(wb, V, [clip("n1", 0.0, 30.0)])
    app.processEvents()
    ok, msg, d = run("figure.curves", {"role": "爱音", "step": 0.2})
    d = d or {}
    flats = [b for b in (d.get("breaks") or []) if b["kind"] == "flat"]
    chs = sorted({b.get("channel") for b in flats})
    print("  flat %d 个，涉及通道 %r" % (len(flats), chs))
    check("★ rot 全程不变不报 flat（实测 7话 的噪音源）",
          "rot" not in chs, "%r" % (chs,))
    check("★ alpha 全程不变不报 flat",
          "alpha" not in chs, "%r" % (chs,))
    check("x/y/size 长期不变仍会报（它们本该会动）",
          any(c in chs for c in ("x", "y", "size")), "%r" % (chs,))

    print()
    print("=" * 76)
    print("④ flat 只在「长于区间 30%」时报（短视频的正常停顿不报）")
    print("=" * 76)
    # 40 秒里只有最后 3 秒有变化 -> 前 37 秒 flat 应报
    kf2 = [{"duration": 37000, "x": 0.5, "y": 0.6, "scale": 1.0},
           {"duration": 3000, "x": 0.9, "y": 0.6, "scale": 1.0}]
    mk(wb, V, [clip("f1", 0.0, 40.0, layout={"keyframes": kf2})])
    app.processEvents()
    ok, msg, d = run("figure.curves", {"role": "爱音", "step": 0.2})
    d = d or {}
    fx = [b for b in (d.get("breaks") or [])
          if b["kind"] == "flat" and b.get("channel") == "x"]
    print("  x 的 flat: %d 个" % len(fx))
    check("长区间里的长恒定段会报", len(fx) >= 1, "%d" % len(fx))

    print()
    print("=" * 76)
    print("⑤ 严重度分级")
    print("=" * 76)
    # 关键帧处的大跳变（duration 极短 = 陡降）-> low（设计如此）
    kf3 = [{"duration": 500, "x": 0.1, "y": 0.6, "scale": 1.0},
           {"duration": 20, "x": 0.9, "y": 0.6, "scale": 1.0},
           {"duration": 3000, "x": 0.9, "y": 0.6, "scale": 1.0}]
    mk(wb, V, [clip("s1", 0.0, 4.0, layout={"keyframes": kf3})])
    app.processEvents()
    ok, msg, d = run("figure.curves", {"role": "爱音", "step": 0.02})
    d = d or {}
    jumps = [b for b in (d.get("breaks") or []) if b["kind"] == "jump"]
    print("  jump %d 个" % len(jumps))
    for b in jumps[:4]:
        print("     ch=%-5r sev=%-5s at_kf=%r" % (
            b.get("channel"), b.get("severity"), b.get("at_keyframe")))
    check("关键帧处跳变被降级为 low",
          all(b.get("severity") == "low" for b in jumps
              if b.get("at_keyframe")), 
          "%r" % ([b.get("severity") for b in jumps],))

    print()
    print("=" * 76)
    print("⑥ SVG 生成且体积可控")
    print("=" * 76)
    mk(wb, V, [clip("v1", 0.0, 20.0)])
    app.processEvents()
    ok, msg, d = run("figure.curves", {"role": "爱音", "step": 0.02})
    d = d or {}
    sz = d.get("svg_size")
    print("  svg_size=%r  svg_path=%r" % (sz, d.get("svg_path")))
    check("生成了 SVG", bool(sz))
    check("★ SVG 体积可控（<400KB，实测降采样前是 320KB/4000点）",
          sz is not None and sz < 400000, "%r" % (sz,))
    check("SVG 文件真的落盘",
          os.path.isfile(d.get("svg_path") or ""))
    check("标注 viewable（可给人看）", d.get("viewable") is True)
    svg = d.get("svg") or ""
    check("SVG 是合法开头", svg.startswith("<svg"), "%r" % (svg[:20],))
    check("SVG 含 polyline（曲线）", "<polyline" in svg)

    print()
    print("=" * 76)
    print("⑦ 边界与错误处理")
    print("=" * 76)
    ok, msg, _ = run("figure.curves", {"role": "__没有这个角色__"})
    print("  不存在的角色 -> ok=%r msg=%s" % (ok, str(msg)[:50]))
    check("不存在的角色 -> 明确报错", ok is False)
    check("错误信息提到轨道名可查",
          "track.list" in str(msg) or "找不到" in str(msg), "%r" % (msg[:40],))
    ok, msg, _ = run("figure.curves", {})
    check("缺 role -> 报错", ok is False, "%r" % (str(msg)[:40],))
    mk(wb, V, [clip("e1", 0.0, 4.0)])
    app.processEvents()
    ok, msg, _ = run("figure.curves",
                     {"role": "爱音", "from_sec": 10, "to_sec": 20})
    check("区间超出工程范围 -> 报错", ok is False, "%r" % (str(msg)[:50],))

    print()
    print("=" * 76)
    print("⑧ 通道筛选（只要 x 就只给 x）")
    print("=" * 76)
    mk(wb, V, [clip("q1", 0.0, 6.0)])
    app.processEvents()
    ok, msg, d = run("figure.curves",
                     {"role": "爱音", "channels": ["x", "alpha"]})
    d = d or {}
    chs = list((d.get("series") or {}).keys())
    print("  请求 x,alpha -> 返回 %r" % (chs,))
    check("只返回请求的通道",
          set(chs) <= {"x", "alpha"}, "%r" % (chs,))
    # 逗号分隔也支持
    ok, msg, d = run("figure.curves",
                     {"role": "爱音", "channels": "y,size"})
    d = d or {}
    chs = list((d.get("series") or {}).keys())
    print("  请求 'y,size' -> 返回 %r" % (chs,))
    check("支持逗号分隔字符串", set(chs) <= {"y", "size"}, "%r" % (chs,))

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
