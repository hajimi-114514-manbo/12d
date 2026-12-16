# -*- coding: utf-8 -*-
"""跟随语义门禁：跟随 = 给首帧打关键帧（用户 2026-12-16 定义）。

## 用户原话

> 跟随的逻辑应当是使该 clip 第一帧的属性匹配上一个 clip 的最后一帧，
> 也可以说是默认给所有带跟随的 clip 的第一帧打上了关键帧。

## 旧语义（错的）

`自己有关键帧的通道 -> **整段**用自己的`

实测后果（8话）：前段末帧 scale=0.92，本段 keyframes 全程 0.85
-> 整段 0.85 -> 边界跳变 0.07。8话 共 8 个 high 跳点。

## 新语义（本测试固化）

    ① align_first_frame 把前段末帧值写进首帧关键帧
    ② layout_at_abs 按既有插值采样
    -> 首帧连续，之后平滑过渡到自己的意图

## 三条硬断言

1. **边界连续**：前段末帧与后段首帧的差 < 0.01（旧语义下是 0.07）
2. **后期回到自己**：clip 末尾仍是自己的值（不是死守继承值）
3. **幂等**：导出每帧都调用，不能累积漂移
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


def mkpair(scale_end=0.92, scale_start=0.85, x_end=0.42, x_start=0.32,
           first_ms=0, follow=True):
    """造一对 clip：前段末尾把 scale 抬到 scale_end，后段从 scale_start 开始。"""
    kf_a = [
        {"duration": 0, "x": 0.32, "y": 0.7, "scale": 0.85},
        {"duration": 2000, "x": 0.32, "y": 0.7, "scale": 0.85},
        {"duration": 900, "x": x_end, "y": 0.7, "scale": scale_end},
        {"duration": 751, "x": x_end, "y": 0.7, "scale": scale_end},
    ]
    kf_b = [
        {"duration": first_ms, "x": x_start, "y": 0.7, "scale": scale_start},
        {"duration": 2000, "x": x_start, "y": 0.7, "scale": scale_start},
        {"duration": 700, "x": 0.44, "y": 0.7, "scale": scale_start},
        {"duration": 2000, "x": 0.44, "y": 0.7, "scale": scale_start},
    ]
    a = {"id": "a", "start": 0.0, "dur": 3.651, "src_in": 0.0,
         "source": {"kind": "puppet", "path": "anon/x"},
         "layout": {"x": 0.32, "y": 0.7, "scale": 0.85, "rot": 0.0,
                    "keyframes": kf_a}}
    b = {"id": "b", "start": 3.651, "dur": 5.4, "src_in": 0.0,
         "source": {"kind": "puppet", "path": "anon/x"},
         "layout": {"x": x_start, "y": 0.7, "scale": scale_start,
                    "rot": 0.0, "keyframes": kf_b}}
    if not follow:
        b["follow_prev"] = False
    tr = {"id": "v1", "kind": "video", "name": "FIG-爱音",
          "hidden": False, "locked": False, "clips": [a, b]}
    return tr, a, b


def main():
    import json
    import video_model as V

    print("=" * 76)
    print("① align_first_frame 把继承值写进首帧")
    print("=" * 76)
    tr, a, b = mkpair()
    end_lay = V.layout_at_abs(a, 3.651 - 0.001)
    print("  前段末帧: scale=%.4f x=%.4f"
          % (float(end_lay["scale"]), float(end_lay["x"])))
    original_b = json.dumps(b["layout"]["keyframes"], sort_keys=True)
    aligned, changed = V.align_first_frame(b, end_lay)
    check("返回了对齐结果", aligned is not None)
    check("changed 含 scale", "scale" in (changed or []), "%r" % (changed,))
    if aligned:
        nk = aligned["layout"]["keyframes"]
        print("  对齐后首帧: %r" % (
            {k: v for k, v in nk[0].items()
             if k in ("duration", "scale", "x")},))
        check("★ 首帧 scale = 前段末帧 0.92",
              abs(float(nk[0].get("scale", 0)) - 0.92) < 1e-6,
              "%r" % (nk[0].get("scale"),))
        check("★ 第二帧仍是自己的 0.85",
              abs(float(nk[1].get("scale", 0)) - 0.85) < 1e-6,
              "%r" % (nk[1].get("scale"),))
    check("★ 原 clip 未被修改（无副作用）",
          json.dumps(b["layout"]["keyframes"], sort_keys=True) == original_b)

    print()
    print("=" * 76)
    print("② ★ 边界连续（旧语义下这里跳 0.07）")
    print("=" * 76)
    l_before, _a1, _i1 = V.layout_with_follow(tr, a, 3.651 - 0.001)
    l_after, _a2, _i2 = V.layout_with_follow(tr, b, 3.651 + 0.001)
    dv = abs(float(l_before["scale"]) - float(l_after["scale"]))
    print("  边界前 scale=%.4f  边界后 scale=%.4f  差=%.6f"
          % (float(l_before["scale"]), float(l_after["scale"]), dv))
    check("★ 边界连续（差 < 0.01）", dv < 0.01, "%.6f" % dv)
    check("follow 标记为真", (_i2 or {}).get("follow") is True)
    check("记录了 prev_id", (_i2 or {}).get("prev_id") == "a",
          "%r" % ((_i2 or {}).get("prev_id"),))

    print()
    print("=" * 76)
    print("③ ★ 后期回到自己的值（不是死守继承值）")
    print("=" * 76)
    # b 的末尾（start + dur - 0.01）
    t_end_b = 3.651 + 5.4 - 0.01
    l_end, _a, _i = V.layout_with_follow(tr, b, t_end_b)
    print("  b 末尾 scale=%.4f（自己设的是 0.85）"
          % float(l_end["scale"]))
    check("★ 末尾回到自己的 0.85",
          abs(float(l_end["scale"]) - 0.85) < 0.01,
          "%.4f" % float(l_end["scale"]))
    # 中间应当是过渡值
    l_mid, _a, _i = V.layout_with_follow(tr, b, 3.651 + 1.0)
    mid_v = float(l_mid["scale"])
    print("  b 中间（1.0s）scale=%.4f" % mid_v)
    check("★ 中间是过渡值（严格介于 0.85~0.92）",
          0.85 < mid_v < 0.92, "%.4f" % mid_v)

    print()
    print("=" * 76)
    print("④ ★ 幂等性（导出每帧都调用，不能累积漂移）")
    print("=" * 76)
    r1, c1 = V.align_first_frame(b, end_lay)
    r2, c2 = V.align_first_frame(b, end_lay)
    same = (json.dumps(r1["layout"]["keyframes"], sort_keys=True)
            == json.dumps(r2["layout"]["keyframes"], sort_keys=True))
    print("  两次对齐结果相同: %r" % same)
    check("★ 幂等（同输入同输出）", same)
    # 连续采样同一时刻两次，值必须一致
    v1 = float(V.layout_with_follow(tr, b, 3.651 + 0.5)[0]["scale"])
    v2 = float(V.layout_with_follow(tr, b, 3.651 + 0.5)[0]["scale"])
    check("★ 同一时刻重复采样值一致", abs(v1 - v2) < 1e-9,
          "%.6f vs %.6f" % (v1, v2))

    print()
    print("=" * 76)
    print("⑤ 情况 C：首帧时刻 > 0（起始有空档）-> 插入继承值帧")
    print("=" * 76)
    tr2, a2, b2 = mkpair(first_ms=800)
    end2 = V.layout_at_abs(a2, 3.651 - 0.001)
    n_before = len(b2["layout"]["keyframes"])
    al2, ch2 = V.align_first_frame(b2, end2)
    if al2:
        nk2 = al2["layout"]["keyframes"]
        print("  关键帧 %d -> %d 个" % (n_before, len(nk2)))
        print("  新首帧: %r" % ({k: v for k, v in nk2[0].items()
                                if k in ("duration", "scale")},))
        check("★ 插入了新首帧", len(nk2) == n_before + 1,
              "%d -> %d" % (n_before, len(nk2)))
        check("★ 新首帧值是继承值 0.92",
              abs(float(nk2[0].get("scale", 0)) - 0.92) < 1e-6,
              "%r" % (nk2[0].get("scale"),))
        check("★ 新首帧 duration = 原首帧时刻",
              abs(float(nk2[0].get("duration", 0)) - 800) < 1,
              "%r" % (nk2[0].get("duration"),))
        check("原首帧 duration 归零",
              abs(float(nk2[1].get("duration", -1))) < 1e-6,
              "%r" % (nk2[1].get("duration"),))

    print()
    print("=" * 76)
    print("⑥ 关闭跟随 / 无前驱 -> 不受影响")
    print("=" * 76)
    tr3, a3, b3 = mkpair(follow=False)
    l3, _a, i3 = V.layout_with_follow(tr3, b3, 3.651 + 0.001)
    print("  follow_prev=False 时首帧 scale=%.4f" % float(l3["scale"]))
    check("★ 关闭跟随时用自己的 0.85",
          abs(float(l3["scale"]) - 0.85) < 1e-6,
          "%.4f" % float(l3["scale"]))
    check("info.follow = False", (i3 or {}).get("follow") is False)
    # 无前驱
    solo = {"id": "s", "start": 0.0, "dur": 3.0, "src_in": 0.0,
            "source": {"kind": "puppet", "path": "anon/x"},
            "layout": {"x": 0.5, "y": 0.6, "scale": 1.0, "rot": 0.0}}
    tr4 = {"id": "v1", "kind": "video", "name": "FIG-爱音",
           "hidden": False, "locked": False, "clips": [solo]}
    l4, _a, i4 = V.layout_with_follow(tr4, solo, 1.0)
    check("无前驱时 follow=False", (i4 or {}).get("follow") is False)
    check("无前驱时用自己的值",
          abs(float(l4["scale"]) - 1.0) < 1e-6, "%.4f" % float(l4["scale"]))

    print()
    print("=" * 76)
    print("⑦ 无关键帧的 clip -> 整段用继承值")
    print("=" * 76)
    tr5, a5, b5 = mkpair()
    b5["layout"].pop("keyframes", None)
    l5, _a, i5 = V.layout_with_follow(tr5, b5, 3.651 + 2.0)
    print("  b 无关键帧时 scale=%.4f（应整段继承 0.92）"
          % float(l5["scale"]))
    check("★ 无关键帧 -> 整段用继承值 0.92",
          abs(float(l5["scale"]) - 0.92) < 1e-6,
          "%.4f" % float(l5["scale"]))

    print()
    print("=" * 76)
    print("⑧ alpha 同款对齐")
    print("=" * 76)
    tr6, a6, b6 = mkpair()
    a6["alpha_keyframes"] = [{"t": 0, "v": 1.0}, {"t": 3651, "v": 0.4}]
    b6["alpha_keyframes"] = [{"t": 0, "v": 1.0}, {"t": 5400, "v": 1.0}]
    la, fa_a, _i = V.layout_with_follow(tr6, a6, 3.651 - 0.001)
    lb, fa_b, ib = V.layout_with_follow(tr6, b6, 3.651 + 0.001)
    print("  a 末帧 alpha=%r  b 首帧 alpha=%r" % (fa_a, fa_b))
    check("★ alpha 边界连续（差 < 0.02）",
          fa_a is not None and fa_b is not None
          and abs(float(fa_a) - float(fa_b)) < 0.02,
          "%r vs %r" % (fa_a, fa_b))

    print()
    print("=" * 76)
    print("⑨ 真实数据复刻：8话 c40 -> c41 的结构")
    print("=" * 76)
    tr7, a7, b7 = mkpair(scale_end=0.92, scale_start=0.85,
                         x_end=0.42, x_start=0.32)
    diffs = []
    for ch in ("scale", "x", "y"):
        lb2 = V.layout_with_follow(tr7, a7, 3.651 - 0.001)[0]
        la2 = V.layout_with_follow(tr7, b7, 3.651 + 0.001)[0]
        d = abs(float(lb2.get(ch, 0)) - float(la2.get(ch, 0)))
        diffs.append((ch, d))
        print("  %-6s 差 %.6f" % (ch, d))
    check("★ 所有布局通道边界连续",
          all(d < 0.01 for _c, d in diffs),
          "%r" % ([(c, round(d, 4)) for c, d in diffs],))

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
