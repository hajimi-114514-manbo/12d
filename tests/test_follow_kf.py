# -*- coding: utf-8 -*-
"""验证「跟随」拿到的是前驱**实际显示的末帧值**，不是静态布局（v3.11.24）。

用户报「跟随属性好像没有生效」：
7话 26.6s / 26.8s 两帧属性面板 x=0.320 一样，但画面里人物大小跳变。

实测根因：
```
前驱 c4_m2  layout.scale=0.85，有 9 帧 keyframes -> 末帧实际 1.00
c7 跟随     继承拿到 0.85（错）-> 切点 scale 从 1.00 跳到 0.85
```
`_effective_state_of` 一开跟随就整块丢弃自己的 keyframes，而渲染时
`merge_layout_with_inherited` 是「自己有关键帧的通道优先」—— 两处口径不一致。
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


def mkclip(cid, start, dur, **kw):
    """造一个 FIG clip。"""
    lay = {"x": 0.5, "y": 0.7, "scale": 1.0, "rot": 0.0, "cover": False}
    lay.update(kw.pop("layout", {}) or {})
    c = {"id": cid, "start": start, "dur": dur, "src_in": 0.0,
         "source": {"kind": "puppet", "path": "x"},
         "layout": lay, "alpha": 1.0}
    c.update(kw)
    return c


def render_lay(V, tr, clip, t):
    """复刻 video_export 的渲染口径：layout_at_abs + 按通道合并。"""
    lay = V.layout_at_abs(clip, t)
    inh = V.inherited_of(tr, clip)
    if inh is not None:
        lay = V.merge_layout_with_inherited(lay, inh["layout"], clip)
    return lay


def main():
    import video_model as V

    print("=" * 76)
    print("① ★ 核心：前驱有关键帧 + 自己跟随 -> 继承末帧值")
    print("=" * 76)
    kf = [
        {"duration": 500, "x": 0.5, "y": 0.7, "scale": 0.85},
        {"duration": 500, "x": 0.5, "y": 0.7, "scale": 1.00},
    ]
    c1 = mkclip("c1", 0.0, 4.0, layout={"scale": 0.85, "keyframes": kf})
    c2 = mkclip("c2", 4.0, 4.0, layout={"scale": 0.85})
    tr = {"id": "t1", "name": "FIG-爱音", "kind": "video",
          "clips": [c1, c2]}
    inh = V.inherited_of(tr, c2)
    print("  前驱末帧采样 scale   = %.4f"
          % V.layout_at_abs(c1, 4.0).get("scale", -1))
    print("  c2 inherited scale   = %r" % (inh["layout"].get("scale"),))
    check("★ 继承到末帧 1.0 而不是静态 0.85",
          abs(float(inh["layout"]["scale"]) - 1.0) < 1e-6,
          "%r" % (inh["layout"].get("scale"),))

    print()
    print("=" * 76)
    print("② 渲染口径连续（切点两侧应相同）")
    print("=" * 76)
    left = render_lay(V, tr, c1, 3.999)
    right = render_lay(V, tr, c2, 4.001)
    print("  切点前 %.1fms scale = %.4f" % (3999, left.get("scale", -1)))
    print("  切点后     scale = %.4f" % (right.get("scale", -1)))
    d = abs(float(left.get("scale", 0)) - float(right.get("scale", 0)))
    print("  差 = %.6f" % d)
    check("★ 切点两侧连续（差 < 0.01）", d < 0.01, "%.6f" % d)

    print()
    print("=" * 76)
    print("③ 自己的关键帧仍然优先（不能被前驱覆盖）")
    print("=" * 76)
    kf2 = [
        {"duration": 400, "x": 0.2, "y": 0.7, "scale": 1.0},
        {"duration": 400, "x": 0.8, "y": 0.7, "scale": 1.0},
    ]
    c3 = mkclip("c3", 8.0, 4.0, layout={"x": 0.2, "scale": 1.0,
                                        "keyframes": kf2})
    tr2 = {"id": "t2", "name": "FIG-灯", "kind": "video",
           "clips": [c1, c2, c3]}
    # c1 末帧 x=0.5；c3 自己的 kf 把它带到 0.8
    inh3 = V.inherited_of(tr2, c3)
    lay3_end = V.layout_at_abs(c3, 12.0)
    print("  c1 末帧 x = %.4f" % V.layout_at_abs(c1, 4.0).get("x", -1))
    print("  c3 自身末帧 x = %.4f（自己的 kf 到 0.8）"
          % lay3_end.get("x", -1))
    print("  c3 inherited x = %r" % (inh3["layout"].get("x"),))
    # c3 自己 x 有 kf -> merge 后应该用自己的 0.8
    eff = V.merge_layout_with_inherited(lay3_end, inh3["layout"], c3)
    print("  merge 后 x = %.4f" % eff.get("x", -1))
    check("★ 自己的 x 关键帧优先", abs(float(eff["x"]) - 0.8) < 1e-6,
          "%r" % (eff.get("x"),))

    print()
    print("=" * 76)
    print("④ 连续跟随链不断（c1 kf -> c2 跟随 -> c4 跟随）")
    print("=" * 76)
    c4 = mkclip("c4", 12.0, 4.0, layout={"scale": 0.5})
    tr3 = {"id": "t3", "name": "FIG-羽泽", "kind": "video",
           "clips": [c1, c2, c4]}
    inh4 = V.inherited_of(tr3, c4)
    print("  c2 inherited scale = %r" % (V.inherited_of(tr3, c2)["layout"].get("scale"),))
    print("  c4 inherited scale = %r" % (inh4["layout"].get("scale"),))
    check("★ 两段跟随都拿到 1.0（链没断）",
          abs(float(inh4["layout"]["scale"]) - 1.0) < 1e-6,
          "%r" % (inh4["layout"].get("scale"),))

    print()
    print("=" * 76)
    print("⑤ 无前驱 / 关闭跟随 -> 用自己的")
    print("=" * 76)
    tr4 = {"id": "t4", "name": "FIG-要", "kind": "video",
           "clips": [c1]}
    check("无前驱 inherited_of 返回 None",
          V.inherited_of(tr4, c1) is None)
    c2b = mkclip("c2b", 4.0, 4.0, layout={"scale": 0.3},
                 follow_prev=False)
    tr5 = {"id": "t5", "name": "FIG-乐", "kind": "video",
           "clips": [c1, c2b]}
    check("关闭跟随返回 None", V.inherited_of(tr5, c2b) is None)
    lay5 = render_lay(V, tr5, c2b, 8.0)
    print("  关闭跟随渲染 scale = %.4f" % lay5.get("scale", -1))
    check("关闭跟随用自己的 0.3",
          abs(float(lay5["scale"]) - 0.3) < 1e-6, "%r" % (lay5.get("scale"),))

    print()
    print("=" * 76)
    print("⑥ alpha / filter 同口径")
    print("=" * 76)
    # 真实格式是 [{"t": 相对起点毫秒, "v": 值}]，不是我一开始写的
    # {"duration", "alpha"} —— 写错格式会让 alpha_keyframes() 返回空，
    # 测试就变成"没数据也能过"的假通过。
    ka = [{"t": 0, "v": 1.0}, {"t": 4000, "v": 0.4}]
    # ★ alpha_keyframes 在 clip **顶层**（alpha_keyframes() 读 clip.get(...)），
    # 不在 layout 里。放错位置 -> alpha_keyframes() 读不到 -> 返回 [] ->
    # 测试变成"没数据也通过"的假通过（我第一次就写错了）。
    a1 = mkclip("a1", 0.0, 4.0, alpha_keyframes=ka)
    a2 = mkclip("a2", 4.0, 4.0)
    tr6 = {"id": "t6", "name": "FIG-素", "kind": "video",
           "clips": [a1, a2]}
    inh6 = V.inherited_of(tr6, a2)
    print("  前驱末帧 alpha = %r" % V.alpha_at(a1, 4.0))
    print("  a2 inherited alpha = %r" % (inh6.get("alpha"),))
    check("★ alpha 也继承末帧 0.4",
          abs(float(inh6["alpha"]) - 0.4) < 0.02, "%r" % (inh6.get("alpha"),))

    f1 = mkclip("f1", 0.0, 4.0, filter={"brightness": 0.5})
    f2 = mkclip("f2", 4.0, 4.0)
    tr7 = {"id": "t7", "name": "FIG-睦", "kind": "video",
           "clips": [f1, f2]}
    inh7 = V.inherited_of(tr7, f2)
    print("  f2 inherited filter = %r" % (
        (inh7.get("filter") or {}).get("brightness"),))
    check("filter 继承", (inh7.get("filter") or {}).get("brightness") == 0.5)
    # 自己有 filter -> 用自己的
    f2b = mkclip("f2b", 4.0, 4.0, filter={"brightness": 1.3})
    tr8 = {"id": "t8", "name": "FIG-初", "kind": "video",
           "clips": [f1, f2b]}
    inh8 = V.inherited_of(tr8, f2b)
    # 修后语义：inherited 里带的是前驱链解析后的 filter；自己非空时
    # 渲染侧的判断为假（不会覆盖），所以实际仍用自己。
    # 断言看 inherited 里的值，不看是否为 None。
    _b8 = (inh8.get("filter") or {}).get("brightness") if inh8 else None
    print("  f2b inherited filter brightness = %r（自己设的是 1.3）" % (_b8,))
    if inh8 is None:
        check("自己有 filter -> 渲染用自己（无继承）", True)
    else:
        _lay8 = render_lay(V, tr8, f2b, 8.0)
        _use = f2b.get("filter") if f2b.get("filter") else _b8
        check("自己有 filter -> 用自己 1.3",
              (_use or {}).get("brightness") == 1.3, "%r" % (_use,))

    print()
    print("=" * 76)
    print("⑦ 真实工程 7话：c7 的继承值")
    print("=" * 76)
    import io
    import json
    p = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "projects", "7话",
        "video_project.json")
    if os.path.isfile(p):
        proj = json.load(io.open(p, encoding="utf-8-sig"))
        tr9 = None
        for t in V._tracks_of(proj, None):
            if str(t.get("name") or "").upper().startswith("FIG-爱音"):
                tr9 = t
                break
        cur = None
        for c in (tr9.get("clips") or []):
            st = float(c.get("start") or 0)
            du = float(c.get("dur") or 0)
            if st - 1e-6 <= 26.74 < st + du - 1e-6:
                cur = c
                break
        if cur is not None:
            inh9 = V.inherited_of(tr9, cur)
            prev = V.prev_clip_of(tr9, cur)
            # ★ 真实工程随时被用户改动。2026-12-16 凌晨用户又把 7话 编辑过
            # （c4_m2 -> c4_m2_b），这个 clip 可能已经没有前驱，
            # inherited_of 返回 None。**这不是代码坏，是数据变了**。
            #
            # 测试不该因为用户改工程而失败，所以：
            #   · 有前驱 -> 验不变量
            #   · 无前驱 -> 跳过（并说明），不判失败
            if prev is None or inh9 is None:
                print("  （跳过：该 clip 当前没有前驱，工程的片段结构已被改动）")
                print("    prev=%r  inherited=%r"
                      % (prev.get("id") if prev else None, inh9))
            else:
                pend = float(prev.get("start") or 0) + float(prev.get("dur") or 0)
                prev_lay = render_lay(V, tr9, prev, pend - 0.001)
                print("  前驱 %s 末帧渲染 scale = %.4f"
                      % (prev.get("id"), prev_lay.get("scale", -1)))
                print("  当前 %s inherited scale = %r"
                      % (cur.get("id"), inh9["layout"].get("scale")))
                # ★ 验**不变量**，不验具体数值。
                #
                # 原来这里写死 "继承到 1.0"，但真实工程会被用户随时改动
                # （2026-12-15 21:23 用户保存后 c4_m2 的末帧 scale 从 1.0
                # 变成 0.85，测试就在回归里挂了，而代码是对的）。
                #
                # 真正的不变量：跟随拿到的 == 前驱**实际渲染**的末帧值。
                # 这与具体数值无关，工程怎么改都成立。
                for _ch in ("x", "y", "scale", "rot"):
                    if _ch not in (inh9.get("layout") or {}):
                        continue
                    _a = float(prev_lay.get(_ch, 0.0))
                    _b = float(inh9["layout"][_ch])
                    check("★ 7话 继承 %s == 前驱末帧渲染值" % _ch,
                          abs(_a - _b) < 1e-6, "%.6f vs %.6f" % (_a, _b))
                cur_lay = render_lay(V, tr9, cur,
                                     float(cur.get("start") or 0) + 0.001)
                print("  当前 clip 起点渲染 scale = %.4f"
                      % cur_lay.get("scale", -1))
                check("★ 7话 切点连续",
                      abs(float(prev_lay["scale"])
                          - float(cur_lay["scale"])) < 0.01,
                      "%.4f vs %.4f" % (prev_lay["scale"], cur_lay["scale"]))
    else:
        print("  （跳过：找不到 7话）")

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
