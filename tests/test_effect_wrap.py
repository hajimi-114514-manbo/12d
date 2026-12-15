# -*- coding: utf-8 -*-
"""验证 effect 统一包装（v3.11.12）。

包装给 5 个命令加了 effect：alpha.set / alpha.keyframe / audio.set /
motion.set / expression.set。

重点验：
  ① 有 effect 字段
  ② **改动前**取值正确（不是拿现在和现在比 —— 第一版就错在这）
  ③ 失败命令原样透传（不加 effect）
  ④ shadow 检测（设了静态值但被关键帧覆盖）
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

    tmp = os.path.join(os.environ.get("TEMP", "."), "_ewt")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "b.png")
    a = np.zeros((180, 320, 3), np.uint8)
    a[:, :] = (160, 160, 160)
    cv2.imwrite(img, a)

    proj = V.new_project(640, 360, 30.0)
    proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": [{
             "id": "bg1", "start": 0.0, "dur": 5.0, "src_in": 0.0,
             "source": {"kind": "image", "path": img, "w": 320, "h": 180},
             "layout": dict(V.default_layout(), scale=1.0, cover=True)}]},
        {"id": "a1", "kind": "audio", "name": "音频轨 1", "hidden": False,
         "locked": False, "clips": []},
    ]
    wb.proj = proj
    wb._cur_aid = None
    wb._sel_clip = "bg1"
    wb._t = 1.0
    app.processEvents()

    def run(cmd, args):
        return RC.run_command(wb, cmd, args)

    print("=" * 74)
    print("① alpha.set 的 effect（before 必须拿到真值）")
    print("=" * 74)
    ok, msg, d = run("alpha.set", {"clip_id": "bg1", "v": 0.3})
    check("命令成功", ok, msg)
    eff = (d or {}).get("effect") or {}
    check("有 effect", bool(eff))
    print("  ms:  %s" % msg)
    print("  sample: %r" % (eff.get("sample"),))
    sm = eff.get("sample") or {}
    delta = sm.get("delta") or {}
    check("changed=True", sm.get("changed") is True)
    check("delta.alpha.before == 1.0",
          abs(float((delta.get("alpha") or {}).get("before", -1)) - 1.0) < 1e-6,
          "%r" % ((delta.get("alpha") or {}).get("before"),))
    check("delta.alpha.after == 0.3",
          abs(float((delta.get("alpha") or {}).get("after", -1)) - 0.3) < 1e-6,
          "%r" % ((delta.get("alpha") or {}).get("after"),))
    check("now.alpha == 0.3",
          abs(float((eff.get("now") or {}).get("alpha", -1)) - 0.3) < 1e-6,
          "%r" % ((eff.get("now") or {}).get("alpha"),))
    check("notes 非空", bool(eff.get("notes")), "%r" % (eff.get("notes"),))

    print()
    print("=" * 74)
    print("② 再改成 0.8，before 应该是 0.3（不是 1.0）")
    print("=" * 74)
    ok, msg, d = run("alpha.set", {"clip_id": "bg1", "v": 0.8})
    eff = (d or {}).get("effect") or {}
    dl = (eff.get("sample") or {}).get("delta") or {}
    b = (dl.get("alpha") or {}).get("before")
    print("  before=%r after=%r" % (b, (dl.get("alpha") or {}).get("after")))
    check("before == 0.3（上一轮的值）",
          b is not None and abs(float(b) - 0.3) < 1e-6, "%r" % (b,))

    print()
    print("=" * 74)
    print("③ alpha.keyframe：shadow 检测")
    print("=" * 74)
    run("alpha.set", {"clip_id": "bg1", "clear": True})
    for t, v in ((0.0, 0.2), (2.0, 1.0)):
        ok, msg, d = run("alpha.keyframe", {"clip_id": "bg1", "t": t, "v": v})
        check("加帧 t=%.0f" % t, ok, msg[:50])
    eff = (d or {}).get("effect") or {}
    sh = eff.get("shadow") or {}
    print("  shadow: %r" % (sh,))
    print("  notes: %r" % (eff.get("notes"),))
    check("shadowed=True", sh.get("shadowed") is True)
    check("reason 提到关键帧", "关键帧" in str(sh.get("reason")),
          "%r" % sh.get("reason"))

    print()
    print("=" * 74)
    print("④ 设静态值会清掉关键帧（互斥设计，shadow 因此为 False）")
    print("=" * 74)
    # ⚠ 这里原先假设「有关键帧时设静态值 -> shadowed」，是**错的**。
    # 实际语义：`alpha.set v=` 会**主动清掉 alpha_keyframes**（互斥设计，
    # 见 effective_source 字段）。所以设完静态值后不存在覆盖关系，
    # shadow=False 是正确结果。
    # 真正会 shadow 的是「已有 keyframes 时再设静态值但命令不清」的场景，
    # 而 Muppet 在数据层就避免了这种情况 —— 比"设了没效果"更好。
    ok, msg, d = run("alpha.set", {"clip_id": "bg1", "v": 0.9})
    eff = (d or {}).get("effect") or {}
    sh = eff.get("shadow") or {}
    dl = (eff.get("sample") or {}).get("delta") or {}
    print("  msg: %s" % msg)
    print("  data.effective_source: %r" % ((d or {}).get("effective_source"),))
    print("  data.keyframe_count: %r" % ((d or {}).get("keyframe_count"),))
    print("  effect.data.changed_keys: %r"
          % ((eff.get("data") or {}).get("changed_keys"),))
    check("设静态值后关键帧被清掉（keyframe_count == 0）",
          (d or {}).get("keyframe_count") == 0,
          "%r" % ((d or {}).get("keyframe_count"),))
    check("changed_keys 含 alpha_keyframes（被移除）",
          "alpha_keyframes" in ((eff.get("data") or {}).get("changed_keys")
                                or []),
          "%r" % ((eff.get("data") or {}).get("changed_keys"),))
    check("静态值确实生效（after == 0.9）",
          abs(float((dl.get("alpha") or {}).get("after", -1)) - 0.9) < 1e-6,
          "%r" % ((dl.get("alpha") or {}).get("after"),))
    check("此时 shadow=False 是正确的（互斥，不存在覆盖）",
          sh.get("shadowed") is False)

    print()
    print("=" * 74)
    print("⑤ 失败命令不加 effect（原样透传）")
    print("=" * 74)
    ok, msg, d = run("alpha.set", {"clip_id": "bg1"})   # 缺参数
    check("失败", ok is False, msg[:50])
    check("失败时 data 为 None 或没有 effect",
          not isinstance(d, dict) or "effect" not in d,
          "%r" % (type(d).__name__,))
    ok2, msg2, d2 = run("alpha.set", {"clip_id": "__nope__", "v": 0.5})
    check("找不到 clip 也失败", ok2 is False, msg2[:40])

    print()
    print("=" * 74)
    print("⑥ 包装没有破坏原有返回（data 里的老字段还在）")
    print("=" * 74)
    run("alpha.set", {"clip_id": "bg1", "clear": True})
    ok, msg, d = run("alpha.set", {"clip_id": "bg1", "v": 0.5})
    d = d or {}
    print("  data keys: %r" % (sorted(d.keys()),))
    check("保留老字段（有 effect 之外的键）",
          len([k for k in d if k != "effect"]) >= 1,
          "%r" % (sorted(d.keys()),))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
