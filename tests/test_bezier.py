# -*- coding: utf-8 -*-
"""验证三次贝塞尔缓动（cubic-bezier）。

核心验证：与 CSS 标准值一致 + 反解精度 + 极端曲线不崩。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.pop("QT_QPA_PLATFORM", None)

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    import easing as E

    print("=" * 74)
    print("① 与 CSS 标准值对照")
    print("=" * 74)
    # CSS ease = cubic-bezier(0.25, 0.1, 0.25, 1.0)
    # 公认值：x=0.25 -> 0.4085, x=0.5 -> 0.8024, x=0.75 -> 0.9599
    CASES = [
        (0.25, 0.4085), (0.5, 0.8024), (0.75, 0.9599),
    ]
    for x, want in CASES:
        got = E.bezier(0.25, 0.1, 0.25, 1.0, x)
        ok = abs(got - want) < 0.002
        check("CSS ease @ x=%.2f -> %.4f（期望 %.4f）" % (x, got, want), ok,
              "差 %.5f" % abs(got - want))

    print()
    print("=" * 74)
    print("② 退化情形：bezier(0,0,1,1) 必须等于 linear")
    print("=" * 74)
    mx = 0.0
    for i in range(101):
        p = i / 100.0
        d = abs(E.bezier(0, 0, 1, 1, p) - p)
        mx = max(mx, d)
    print("  最大误差 %.3e" % mx)
    check("与 linear 一致（误差 < 1e-6）", mx < 1e-6, "%.3e" % mx)

    print()
    print("=" * 74)
    print("③ 反解精度：x(t) 反算回 t 再算 x 应一致")
    print("=" * 74)
    worst = 0.0
    for x1, x2 in ((0.25, 0.25), (0.42, 0.58), (0.0, 1.0), (0.1, 0.9)):
        for i in range(1, 20):
            p = i / 20.0
            t = E._solve_t_for_x(p, x1, x2)
            back = E._bezier_axis(t, x1, x2)
            worst = max(worst, abs(back - p))
    print("  最坏回代误差 %.3e" % worst)
    check("反解精度 < 1e-5", worst < 1e-5, "%.3e" % worst)

    print()
    print("=" * 74)
    print("④ 极端曲线不能崩（x 导数接近 0）")
    print("=" * 74)
    TRICKY = [(0, 0, 1, 1), (1, 1, 1, 1), (0, 1, 1, 0), (1, 0, 0, 1),
              (0.5, 0, 0.5, 1), (0, 0, 0, 0), (1, 1, 0, 0)]
    all_ok = True
    for t in TRICKY:
        try:
            vals = [E.bezier(t[0], t[1], t[2], t[3], i / 20.0)
                    for i in range(21)]
            finite = all(isinstance(v, float) and v == v for v in vals)
            if not finite:
                all_ok = False
                print("    bezier%r -> 有 NaN" % (t,))
        except Exception as ex:
            all_ok = False
            print("    bezier%r -> 异常 %r" % (t, ex))
    check("%d 条极端曲线全部无异常/无 NaN" % len(TRICKY), all_ok)

    print()
    print("=" * 74)
    print("⑤ x 被夹到 [0,1]，y 不夹（过冲）")
    print("=" * 74)
    # x1=-1 应等价于 x1=0
    a = E.bezier(-1, 0, 2, 1, 0.5)
    b = E.bezier(0, 0, 1, 1, 0.5)
    print("  bezier(-1,0,2,1) @0.5 = %.6f" % a)
    print("  bezier(0,0,1,1)   @0.5 = %.6f" % b)
    check("x 越界被夹到等价曲线", abs(a - b) < 1e-6)
    # y2=2 应产生明显过冲
    vals = [E.bezier(0.2, 0.5, 0.8, 2.0, i / 100.0) for i in range(101)]
    print("  bezier(0.2,0.5,0.8,2) 峰值 %.4f" % max(vals))
    check("y 不夹 -> 真过冲", max(vals) > 1.3, "%.4f" % max(vals))

    print()
    print("=" * 74)
    print("⑥ 字符串规范化（同一条曲线只有一种写法）")
    print("=" * 74)
    s1 = E.custom(0.4, 0, 0.2, 1)
    print("  custom(0.4,0,0.2,1) = %r" % s1)
    check("格式正确", s1 == "bezier(0.4,0,0.2,1)", s1)
    variants = ("bezier(0.40, 0, .2, 1)", "BEZIER(0.4,0,0.2,1)",
                "bezier( 0.4 , 0 , 0.2 , 1 )")
    norms = {E.norm(v) for v in variants} | {s1}
    print("  多种写法的 norm 结果: %r" % (norms,))
    check("全部规范化成同一个", len(norms) == 1, "%r" % (norms,))
    check("非法 bezier 判无效", E.is_valid("bezier(bad)") is False)
    check("缺参数的判无效",
          E.is_valid("bezier(0.4,0,0.2)") is False)

    print()
    print("=" * 74)
    print("⑦ 8 条预设的峰值")
    print("=" * 74)
    presets = E.describe_custom_presets()
    check("8 条预设", len(presets) == 8, "%d" % len(presets))
    for p in presets:
        vals = [E.evaluate(p["name"], i / 200.0) for i in range(201)]
        lo, hi = round(min(vals), 4), round(max(vals), 4)
        print("  %-30s %-20s (%7.3f, %6.3f)"
              % (p["name"], p["cn"], lo, hi))
    # 至少一条有真过冲
    os_ = []
    for p in presets:
        vals = [E.evaluate(p["name"], i / 200.0) for i in range(201)]
        if max(vals) > 1.01 or min(vals) < -0.01:
            os_.append(p["cn"])
    check("有带过冲的预设", len(os_) >= 1, "%r" % (os_,))

    print()
    print("=" * 74)
    print("⑧ 与固定曲线共存（evaluate 统一入口）")
    print("=" * 74)
    check("linear 正常", abs(E.evaluate("linear", 0.5) - 0.5) < 1e-9)
    check("easeIn 正常", abs(E.evaluate("easeIn", 0.5) - 0.25) < 1e-9)
    check("bezier 正常",
          abs(E.evaluate("bezier(0,0,1,1)", 0.5) - 0.5) < 1e-6)
    check("别名仍可用", E.norm("in") == "easeIn")
    check("空值 -> linear", E.norm("") == "linear")
    check("垃圾值 -> linear", E.norm("__x__") == "linear")

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
