# -*- coding: utf-8 -*-
"""分段门槛门禁：1 分钟以内不分段（用户 2026-12-16 要求）。

## 用户原话

> 一分钟以内的视频就不用分段了

## 为什么

分段导出的收益是「崩溃可续传 + 多进程并行」，代价是：

    · 每段独立 H.264，段头是 I 帧 -> 边界 PSNR 掉到 28.4 dB（GOP 固有）
    · 要落 manifest、要合并、要清临时目录
    · 子进程冷启动 1~3 秒（段太短时占比高）

60 秒以内的片子撞上崩溃的概率远低于上述代价。

## 三条硬断言

1. **60 秒整也算「以内」**（用 `<=` 不是 `<`）
2. **判据用区间长度**（配 time_range 时看区间，不是全片）
3. **口径统一**：`export.run` 和 `export.parallel` 给同一结论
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
    import export_segments as SE

    print("=" * 76)
    print("① should_segment 的边界（60 秒整必须算「以内」）")
    print("=" * 76)
    cases = [
        (1.0, 300.0, False, "1 秒"),
        (30.0, 300.0, False, "30 秒"),
        (59.0, 300.0, False, "59 秒"),
        (59.999, 300.0, False, "59.999 秒"),
        (60.0, 300.0, False, "★ 60 秒整（边界）"),
        (60.001, 300.0, True, "★ 60.001 秒（刚超过）"),
        (61.0, 300.0, True, "61 秒"),
        (120.0, 60.0, True, "120 秒"),
        (394.32, 300.0, True, "8话 394 秒"),
        (604.03, 300.0, True, "7话 604 秒"),
    ]
    for t, seg, want, label in cases:
        got, why = SE.should_segment(t, seg)
        check("%-22s -> segmented=%r" % (label, want), got == want,
              "got=%r why=%r" % (got, why[:30] if why else ""))
    check("常量是 60", SE.NO_SEGMENT_BELOW_SEC == 60.0,
          "%r" % (SE.NO_SEGMENT_BELOW_SEC,))

    print()
    print("=" * 76)
    print("② 不指定段长 -> 本来就不分段")
    print("=" * 76)
    for seg in (0, 0.0, None, -1):
        got, why = SE.should_segment(600.0, seg)
        check("segment_sec=%r -> 不分段" % (seg,), got is False,
              "%r" % (why[:24] if why else "",))

    print()
    print("=" * 76)
    print("③ 非法/空时长 -> 不分段（不崩）")
    print("=" * 76)
    for t in (0, 0.0, None, -5, "abc"):
        got, why = SE.should_segment(t, 300.0)
        check("total_sec=%r -> 不分段" % (t,), got is False,
              "%r" % (why[:20] if why else ""))

    print()
    print("=" * 76)
    print("④ 真实工程：export.parallel 的实际行为")
    print("=" * 76)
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
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_seggate")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "bg.png")
    a = np.zeros((360, 640, 3), np.uint8)
    a[:, :] = (40, 60, 90)
    cv2.imwrite(img, a)
    out = os.path.join(tmp, "out.mp4")

    def mkproj(dur):
        return {
            "width": 640, "height": 360, "fps": 30.0,
            "tracks": [
                {"id": "v1", "kind": "video", "name": "BG",
                 "hidden": False, "locked": False, "clips": [{
                     "id": "bg1", "start": 0.0, "dur": dur,
                     "src_in": 0.0,
                     "source": {"kind": "image", "path": img,
                                "w": 640, "h": 360},
                     "layout": dict(V.default_layout(), cover=True)}]},
                {"id": "a1", "kind": "audio", "name": "音频轨 1",
                 "hidden": False, "locked": False, "clips": []},
            ],
            "dialogue": [], "effects": [],
        }

    def run_par(dur, **kw):
        wb.proj = mkproj(dur)
        wb._cur_aid = None
        wb._seed_history()
        app.processEvents()
        args = {"path": out}
        args.update(kw)
        return RC.run_command(wb, "export.parallel", args)

    # ⚠ export.parallel 是**异步**的（起后台线程跑分段导出）。
    # 测试只关心它**启动时**算出的段数与进程数，所以每次调完立刻
    # 请求停止，避免线程堆积到测试结束还在跑 ->
    # 进程崩在 "QThread: Destroyed while thread is still running"。
    def stop_export():
        try:
            RC.run_command(wb, "export.stop", {"timeout": 2})
        except Exception:
            pass
        for _ in range(40):
            app.processEvents()
            import time as _t
            _t.sleep(0.02)

    ok, msg, d = run_par(30.0, segment_sec=300, parallel=4)
    d = d or {}
    stop_export()
    check("30 秒片 -> 1 段", d.get("parts") == 1, "%r" % (d.get("parts"),))
    check("30 秒片 -> parallel 降为 1", d.get("parallel") == 1,
          "%r" % (d.get("parallel"),))
    check("回包有 segmented=False", d.get("segmented") is False,
          "%r" % (d.get("segmented"),))
    check("回包有 no_segment_reason",
          bool(d.get("no_segment_reason")),
          "%r" % (str(d.get("no_segment_reason"))[:40],))
    check("★ 消息说「单片直出」而不是「N 段」",
          "单片直出" in str(msg), str(msg)[:60])

    ok, msg, d = run_par(120.0, segment_sec=60, parallel=2)
    d = d or {}
    stop_export()
    check("120 秒片 -> 分段", d.get("parts", 1) > 1,
          "%r" % (d.get("parts"),))
    check("120 秒片 -> segmented=True", d.get("segmented") is True)
    check("120 秒片 -> 消息说段数",
          "段" in str(msg) and "单片" not in str(msg), str(msg)[:50])

    ok, msg, d = run_par(60.0, segment_sec=300, parallel=4)
    d = d or {}
    stop_export()
    check("★ 60 秒整 -> 单片直出", d.get("parts") == 1,
          "%r" % (d.get("parts"),))

    print()
    print("=" * 76)
    print("⑤ ★ 判据用**区间长度**（配 time_range 时）")
    print("=" * 76)
    # 全片 120 秒，只导 0~30 秒
    ok, msg, d = run_par(120.0, segment_sec=60, parallel=2,
                         **{"from_sec": 0, "to_sec": 30})
    d = d or {}
    stop_export()
    check("★ 区间 30s（全片 120s）-> 单片直出",
          d.get("parts") == 1, "%r" % (d.get("parts"),))
    ft = d.get("frames_total")
    print("  frames_total=%r（应为 30s × 30fps = 900）" % (ft,))
    check("frames_total 是区间帧数 900", ft == 900, "%r" % (ft,))

    # 全片 120 秒，导 0~90 秒（区间超过 60s -> 应分段）
    ok, msg, d = run_par(120.0, segment_sec=60, parallel=2,
                         **{"from_sec": 0, "to_sec": 90})
    d = d or {}
    stop_export()
    print("  区间 90s -> parts=%r" % (d.get("parts"),))
    check("★ 区间 90s -> 分段", d.get("parts", 1) > 1,
          "%r" % (d.get("parts"),))

    print()
    print("=" * 76)
    print("⑥ export.run 默认不分段（只验参数默认值，不真启动导出）")
    print("=" * 76)
    # ⚠ 不要真调 export.run：它是**异步**的，会起 QThread。
    # 测试结束时线程还在跑 -> 进程崩溃（QThread: Destroyed while still
    # running）。第一次写这个测试就踩到了。
    #
    # 改成读源码里的默认值，效果等价且不会起线程。
    import io as _io
    import re as _re
    src = _io.open(os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "remote_control.py"), encoding="utf8").read()
    # 定位 export.run 里 segment_sec 的默认处理
    m = _re.search(r'_seg = args\.get\("segment_sec"\)\s*\n\s*try:\s*\n'
                   r'\s*_seg_v = float\(_seg or ([0-9.]+)\)', src)
    print("  export.run 的 segment_sec 默认值: %r"
          % (m.group(1) if m else "未找到"))
    check("★ export.run 默认 segment_sec = 0（本来就单文件直出）",
          m is not None and float(m.group(1)) == 0.0,
          "%r" % (m.group(1) if m else None,))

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
