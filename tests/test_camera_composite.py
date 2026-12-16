# -*- coding: utf-8 -*-
"""组合运镜模板门禁（用户：「各个方向自由移动同时还能放大进行特写」）。

## 为什么需要这组模板

`camera_path.TEMPLATES` 原有 9 个，其中 8 个只动**单个通道**：

```
缓慢推进 / 缓慢拉远   只动 scale
向左/右/上/下取景      只动 position
向左移动              只动 position
人物特写              scale + position.y   ← 唯一组合的
恢复全部运镜           重置
```

而剪辑里「推轨」「摇臂」「甩镜」本质都是**平移+推拉同时**。
`sample_at` 本来就对所有通道同时插值（能力有），缺的只是预设。

## 本测试断言

① 6 个新模板都在 TEMPLATE_NAMES 里
② **每个新模板至少动 2 个通道**（这条是核心 —— 单通道就不算组合）
③ 每个模板都有 ease
④ 首帧与末帧数值确实不同（不是空动作）
⑤ 中间采样平滑（相邻采样差 < 全量程 40%，防跳变）
⑥ 既有 9 个模板没被改动
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []

NEW_NAMES = ("斜向推近", "斜向拉远", "摇臂上升", "甩镜", "推向人物", "侧面特写")
OLD_NAMES = ("缓慢推进", "缓慢拉远", "向左取景", "向右取景", "向上取景",
             "向下取景", "向左移动", "人物特写", "恢复全部运镜")


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name
          + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    import camera_path as CP

    print("=" * 76)
    print("① 模板清单")
    print("=" * 76)
    print("  总数 %d" % len(CP.TEMPLATE_NAMES))
    for n in NEW_NAMES:
        check("新模板 %r 已注册" % n, n in CP.TEMPLATE_NAMES)
    for n in OLD_NAMES:
        check("旧模板 %r 仍在" % n, n in CP.TEMPLATE_NAMES)

    print()
    print("=" * 76)
    print("② ★ 每个新模板至少动 2 个通道（核心：单通道不算组合）")
    print("=" * 76)
    for n in NEW_NAMES:
        t = CP.TEMPLATES.get(n) or {}
        for layer in ("stage", "fig"):
            kfs = t.get(layer)
            if not isinstance(kfs, list) or len(kfs) < 2:
                check("%s.%s 有 ≥2 关键帧" % (n, layer), False, "%r" % (kfs,))
                continue
            chs = set()
            for k in kfs:
                for c in CP.CHANNELS:
                    if c in k:
                        chs.add(c)
            # ease 不算运动通道
            chs.discard("ease")
            print("  %-8s.%-5s 通道=%r" % (n, layer, sorted(chs)))
            check("★ %s.%s 动了 ≥2 通道" % (n, layer), len(chs) >= 2,
                  "%d 个: %r" % (len(chs), sorted(chs)))

    print()
    print("=" * 76)
    print("③ 每个新模板都带 ease")
    print("=" * 76)
    for n in NEW_NAMES:
        t = CP.TEMPLATES.get(n) or {}
        for layer in ("stage", "fig"):
            kfs = t.get(layer) or []
            e = kfs[0].get("ease") if kfs else None
            check("%s.%s 有 ease" % (n, layer), bool(e), "%r" % (e,))

    print()
    print("=" * 76)
    print("④ 首帧与末帧不同（不是空动作）")
    print("=" * 76)
    for n in NEW_NAMES:
        t = CP.TEMPLATES.get(n) or {}
        for layer in ("stage", "fig"):
            kfs = t.get(layer) or []
            if len(kfs) < 2:
                continue
            total = sum(float(k.get("duration") or 0) for k in kfs)
            a = CP.sample_at(kfs, 0)
            b = CP.sample_at(kfs, total)
            diffs = []
            for c in ("position", "scale"):
                va, vb = a.get(c) or {}, b.get(c) or {}
                if isinstance(va, dict):
                    for ax in ("x", "y"):
                        if abs(float(va.get(ax, 0)) - float(vb.get(ax, 0))) > 1e-6:
                            diffs.append(c + "." + ax)
                else:
                    if abs(float(va or 0) - float(vb or 0)) > 1e-6:
                        diffs.append(c)
            for c in ("rotation", "alpha", "blur"):
                if abs(float(a.get(c) or 0) - float(b.get(c) or 0)) > 1e-6:
                    diffs.append(c)
            check("%s.%s 首末帧有差异" % (n, layer), bool(diffs),
                  "%r" % (diffs,))

    print()
    print("=" * 76)
    print("⑤ 中间采样平滑（防跳变）")
    print("=" * 76)
    for n in NEW_NAMES:
        t = CP.TEMPLATES.get(n) or {}
        for layer in ("stage", "fig"):
            kfs = t.get(layer) or []
            if len(kfs) < 2:
                continue
            total = sum(float(k.get("duration") or 0) for k in kfs)
            steps = 8
            xs = []
            for i in range(steps + 1):
                st = CP.sample_at(kfs, total * i / steps)
                xs.append(float((st.get("position") or {}).get("x", 0)))
            # 全量程
            span = max(xs) - min(xs)
            if span < 1e-6:
                print("  %-8s.%-5s 无 x 位移，跳过平滑检查" % (n, layer))
                continue
            jumps = [abs(xs[i + 1] - xs[i]) for i in range(len(xs) - 1)]
            worst = max(jumps)
            ratio = worst / span
            print("  %-8s.%-5s x 全量程=%.1f 最大单步=%.1f (%.0f%%)"
                  % (n, layer, span, worst, ratio * 100))
            check("%s.%s 单步 < 量程 40%%" % (n, layer), ratio < 0.40,
                  "%.0f%%" % (ratio * 100))

    print()
    print("=" * 76)
    print("⑥ 既有 9 个模板未被改动（数值抽查）")
    print("=" * 76)
    # 抽查两个既有模板的首末帧，确认原值
    t = CP.TEMPLATES.get("缓慢推进") or {}
    st = t.get("stage") or []
    check("缓慢推进 stage 首帧 scale=1.0",
          abs(float((st[0].get("scale") or {}).get("x", 0)) - 1.0) < 1e-6)
    check("缓慢推进 stage 末帧 scale=1.15",
          abs(float((st[-1].get("scale") or {}).get("x", 0)) - 1.15) < 1e-6)
    check("缓慢推进 末帧 duration=1500",
          abs(float(st[-1].get("duration") or 0) - 1500) < 1e-6)

    t2 = CP.TEMPLATES.get("向左取景") or {}
    st2 = t2.get("stage") or []
    check("向左取景 stage 末帧 x=180",
          abs(float((st2[-1].get("position") or {}).get("x", 0)) - 180) < 1e-6)

    t3 = CP.TEMPLATES.get("人物特写") or {}
    f3 = t3.get("fig") or []
    check("人物特写 fig 末帧 scale=1.6",
          abs(float((f3[-1].get("scale") or {}).get("x", 0)) - 1.6) < 1e-6)

    print()
    print("=" * 76)
    print("⑦ camera.move 与模板并存（不同入口，都写 proj effects）")
    print("=" * 76)
    import remote_control as RC
    check("camera.move 命令存在", "camera.move" in RC._HANDLERS)
    check("camera.apply 命令存在", "camera.apply" in RC._HANDLERS)
    import command_effects as CE
    check("camera.move 已声明副作用",
          CE.kind_of("camera.move") == CE.SIDE_MEMORY,
          "%r" % (CE.kind_of("camera.move"),))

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
