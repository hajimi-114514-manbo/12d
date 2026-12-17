# -*- coding: utf-8 -*-
"""P2-8 门禁：布局关键帧稀疏化（layout_simplify）。

## 用户报的问题

> 布局键帧是 500ms 密轨，改一段就得重算整段。
> `c4_n2_x1` 33 帧、`c2` 85 帧，全是固定 500ms 一格。只改其中六个点
> 会让曲线变成锯齿状（未改的帧还留着旧的爬升值），所以只能整段重算 ——
> 这是「Agent 替工具做本该工具做的事」。

## 本测试的核心断言

**删帧后任意时刻的采样值必须完全不变**（`max_diff == 0`）。

这条比"帧数变少了"重要得多 —— 稀疏化唯一的价值是「不改变画面」。
如果采样变了，压得再狠也是错的。

## 我实现时踩的 5 个坑（全部写进断言，防止回归）

① `_layout_sample(clip, t)` 第一参数是 **clip** 不是 kfs
   -> 传 kfs 返回 None -> 「两边都 None 就跳过」-> 看起来"全等价"，
      实际一个值都没比过（`compared == 0`）
② `t` 是**秒**，`duration` 是**毫秒**
   -> 直接传毫秒会让所有采样落在末帧，同样"看起来全等价"
③ `times` 必须与 `video_model._layout_kf_times` 逐字节一致
   （首帧 duration 被忽略、从第 1 帧起累加）
   -> 写错会系统性错位一格
④ 不能"合并同一时刻的重复帧"
   -> 首帧 `duration=0` 与第 2 帧 times 相同是**合法瞬时跳变**
⑤ 总时长上界是 `times[-1]`，不是 `times[-1] + 末帧duration`
   -> 后者会让 verify 误报「总时长变了」而实际曲线一致
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name
          + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def _ev(old, new, label, samples=64):
    """等价验证 + 断言 compared > 0（防止"空对空"假通过）。"""
    import layout_simplify as LS
    ok, rep = LS.verify_equivalent(old, new, samples=samples)
    check("★ %s 采样等价" % label, ok,
          "max_diff=%r compared=%r %s"
          % (rep.get("max_diff"), rep.get("compared"),
             rep.get("error") or ""))
    check("★ %s 确实比较过（compared>0）" % label,
          (rep.get("compared") or 0) > 0,
          "%r" % (rep.get("compared"),))
    return ok, rep


def main():
    import layout_simplify as LS
    import video_model as V

    print("=" * 78)
    print("① ★ times 必须与官方 _layout_kf_times 一致（坑③）")
    print("=" * 78)
    cases = [
        [{"duration": 0, "x": 0.0}, {"duration": 500, "x": 0.5}],
        [{"duration": 0, "x": 0.0}, {"duration": 500, "x": .25},
         {"duration": 500, "x": .5}, {"duration": 500, "x": 1.0}],
        [{"duration": 350, "x": 0.1}, {"duration": 120, "x": 0.9}],
        [{"duration": 0, "x": 0.0}, {"duration": 0, "x": 0.3},
         {"duration": 800, "x": 1.0}],
    ]
    for i, kfs in enumerate(cases):
        a = LS.times_of(kfs)
        b = V._layout_kf_times(kfs)
        check("case%d times 与官方一致" % i, a == b, "%r vs %r" % (a, b))

    print()
    print("=" * 78)
    print("② ★ 匀速序列必须能压到 2 帧，且采样完全不变")
    print("=" * 78)
    k5 = [{"duration": 0, "x": 0.0},
          {"duration": 500, "x": 0.25},
          {"duration": 500, "x": 0.5},
          {"duration": 500, "x": 0.75},
          {"duration": 500, "x": 1.0}]
    new5, info5 = LS.simplify_keyframes(k5)
    print("  5 帧 -> %d 帧（removed=%r）" % (len(new5), info5["removed"]))
    print("  后: %r" % ([(k.get("x"), k.get("duration")) for k in new5],))
    check("★ 压到 2 帧", len(new5) == 2, "%d" % len(new5))
    _ev(k5, new5, "匀速5帧")

    print()
    print("=" * 78)
    print("③ 100 帧匀速压到 2 帧（真实场景的量级）")
    print("=" * 78)
    k100 = [{"duration": 0 if i == 0 else 500,
             "x": 0.1 + 0.008 * i,
             "scale": {"x": 1.0 + 0.002 * i, "y": 1.0 + 0.002 * i}}
            for i in range(100)]
    new100, info100 = LS.simplify_keyframes(k100)
    print("  100 -> %d 帧（removed=%r）" % (len(new100), info100["removed"]))
    check("★ 100 帧压到 ≤3 帧", len(new100) <= 3, "%d" % len(new100))
    _ev(k100, new100, "100帧匀速")

    print()
    print("=" * 78)
    print("④ ★ 非线性必须完整保留（删了就是改画面）")
    print("=" * 78)
    kzig = [{"duration": 0, "x": 0.0},
            {"duration": 500, "x": 0.8},
            {"duration": 500, "x": 0.0}]
    newz, infoz = LS.simplify_keyframes(kzig)
    print("  3 帧中间偏离 -> %d 帧" % len(newz))
    check("★ 非线性不被删", len(newz) == 3, "%d" % len(newz))
    check("  removed == 0", infoz["removed"] == 0, "%r" % (infoz["removed"],))

    # 折线（有拐点）也不能删
    kkink = [{"duration": 0, "x": 0.0},
             {"duration": 500, "x": 0.5},
             {"duration": 500, "x": 0.5},
             {"duration": 500, "x": 1.0}]
    newk, infok = LS.simplify_keyframes(kkink)
    print("  4 帧带拐点 -> %d 帧" % len(newk))
    _ev(kkink, newk, "带拐点")
    check("★ 拐点被保留（不能压到 2 帧）", len(newk) >= 3, "%d" % len(newk))

    print()
    print("=" * 78)
    print("⑤ ★ 缓动保护：有 ease 的段两端不能删")
    print("=" * 78)
    kease = [{"duration": 0, "x": 0.0, "ease": "easeInOut"},
             {"duration": 500, "x": 0.25},
             {"duration": 500, "x": 0.5},
             {"duration": 500, "x": 1.0}]
    newe, infoe = LS.simplify_keyframes(kease)
    print("  有 ease: removed=%r protected=%r -> %d 帧"
          % (infoe["removed"], infoe.get("protected_idx"), len(newe)))
    check("★ 有 ease 时第 1 帧被保护",
          1 in (infoe.get("protected_idx") or []),
          "%r" % (infoe.get("protected_idx"),))
    _ev(kease, newe, "带缓动")

    # 无 ease 的同一数据应该能压得更狠
    noease = [{k: v for k, v in f.items() if k != "ease"} for f in kease]
    newn, infon = LS.simplify_keyframes(noease)
    print("  去掉 ease: %d 帧 -> %d 帧" % (len(noease), len(newn)))
    check("★ 无 ease 时能压得更多", len(newn) < len(newe),
          "%d vs %d" % (len(newn), len(newe)))

    print()
    print("=" * 78)
    print("⑥ 时长不变（坑⑤：上界是 times[-1]）")
    print("=" * 78)
    for kfs, label in ((k5, "匀速5"), (k100, "100帧"),
                       ([{"duration": 0, "x": 0.0},
                         {"duration": 333, "x": 0.1},
                         {"duration": 333, "x": 0.2},
                         {"duration": 334, "x": 0.3}], "奇数毫秒")):
        new, _info = LS.simplify_keyframes(kfs)
        check("%s 时长不变" % label,
              abs(LS.total_ms(kfs) - LS.total_ms(new)) < 1e-6,
              "%r -> %r" % (LS.total_ms(kfs), LS.total_ms(new)))

    print()
    print("=" * 78)
    print("⑦ 输入不被修改（幂等前提）")
    print("=" * 78)
    import copy as _copy
    orig = _copy.deepcopy(k5)
    LS.simplify_keyframes(k5)
    check("★ 入参未被改动", k5 == orig, "%r" % (k5,))
    # 连跑两次结果一致
    a1, _ = LS.simplify_keyframes(k5)
    a2, _ = LS.simplify_keyframes(k5)
    check("★ 幂等（两次结果相同）", a1 == a2)

    print()
    print("=" * 78)
    print("⑧ 边界情况")
    print("=" * 78)
    for kfs, label, want in (
            ([], "空列表", 0),
            ([{"duration": 0, "x": 0.0}], "单帧", 1),
            ([{"duration": 0, "x": 0.0}, {"duration": 500, "x": 1.0}],
             "两帧", 2)):
        new, info = LS.simplify_keyframes(kfs)
        check("%s 不崩且帧数 %d" % (label, want), len(new) == want,
              "%d" % len(new))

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
