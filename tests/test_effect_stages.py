# -*- coding: utf-8 -*-
"""P0-5 门禁：写命令效果验证的五阶段语义（GPT 审计 P0-5）。

## 要证明的事

原来只有 `level` + `changed`。Agent 看到 `ok=True, changed=True`
会以为「效果达到了」—— 但那可能只是**参数写进工程了**。

典型反例（本测试的核心场景）：

    filter.set {"__nokey__": 1}  ->  ok=True, changed=True
    但 __nokey__ 被 _sanitize_filter 丢弃 -> 画面毫无变化

五阶段要能区分：
    applied=True   （写进去了？其实也没写进去 —— accepted=False）
    observed=False （画面变了吗？没变）
    verified=None  （达到预期了吗？无从判定）

## 五阶段定义

    requested  意图被记录
    accepted   参数通过校验（没被丢弃/夹值）
    applied    写进工程数据后确实变了
    observed   从工程重采样/渲染确有差异
    verified   差异符合预期（None = 没给预期，无法判定）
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
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import remote_control as RC
    import effect_verify as EV

    print("=" * 76)
    print("① 五阶段常量齐全")
    print("=" * 76)
    for k in ("REQUESTED", "ACCEPTED", "APPLIED", "OBSERVED", "VERIFIED"):
        name = "STAGE_" + k
        check("有 %s" % name, hasattr(EV, name),
              getattr(EV, name, "缺失"))
    check("STAGES 是 5 元组", len(EV.STAGES) == 5, "%d" % len(EV.STAGES))

    print()
    print("=" * 76)
    print("② highest_stage 的连续性保证")
    print("=" * 76)
    ok_chain = {"requested": True, "accepted": True, "applied": True,
                "observed": True, "verified": None}
    check("连续到 observed", EV.highest_stage(ok_chain) == "observed",
          "%r" % EV.highest_stage(ok_chain))
    # verified=True 但 applied=False 是自相矛盾 -> 退回
    bad = {"requested": True, "accepted": True, "applied": False,
           "observed": True, "verified": True}
    check("★ 不连续时退回（verified=True 但 applied=False）",
          EV.highest_stage(bad) == "accepted",
          "%r" % EV.highest_stage(bad))
    # None 不阻断
    skip = {"requested": True, "accepted": None, "applied": True,
            "observed": False, "verified": None}
    check("None 不阻断（ascent 到 applied）",
          EV.highest_stage(skip) == "applied",
          "%r" % EV.highest_stage(skip))

    print()
    print("=" * 76)
    print("③ ★ 核心：已丢弃的键不能被报成『生效』")
    print("=" * 76)
    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    wb.proj = V.new_project(640, 360, 30.0)
    wb.proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": [{
             "id": "bg1", "start": 0.0, "dur": 4.0, "src_in": 0.0,
             "source": {"kind": "image", "path": "x.png",
                        "w": 640, "h": 360},
             "layout": dict(V.default_layout(), cover=True)}]},
        {"id": "a1", "kind": "audio", "name": "音频轨 1",
         "hidden": False, "locked": False, "clips": []},
    ]
    wb._cur_aid = None
    wb._sel_clip = "bg1"
    wb._seed_history()
    app.processEvents()

    # ① 正常写入
    ok, msg, d = RC.run_command(wb, "filter.set",
                                {"clip_id": "bg1",
                                 "set": {"brightness": 0.7}})
    eff = (d or {}).get("effect") or {}
    st = eff.get("stages") or {}
    print("  正常写入 brightness=0.7:")
    print("     ok=%r reached=%r" % (ok, eff.get("stage_reached")))
    print("     stages=%r" % (st,))
    check("★ 正常写入 accepted=True", st.get("accepted") is True,
          "%r" % (st.get("accepted"),))
    check("★ 正常写入 applied=True", st.get("applied") is True,
          "%r" % (st.get("applied"),))
    check("★ 没做像素观测时 observed=False",
          st.get("observed") is False, "%r" % (st.get("observed"),))
    check("★ 没给预期时 verified=None（不是 False）",
          st.get("verified") is None, "%r" % (st.get("verified"),))
    check("reached = applied", eff.get("stage_reached") == "applied",
          "%r" % (eff.get("stage_reached"),))
    check("有 stage_summary", bool(eff.get("stage_summary")),
          "%r" % (eff.get("stage_summary"),))
    check("有 stage_hint（告诉 Agent 怎么更进一步）",
          bool(eff.get("stage_hint")), "%r" % (eff.get("stage_hint"),))

    # ② 写入无效键（核心场景）
    ok2, msg2, d2 = RC.run_command(
        wb, "filter.set", {"clip_id": "bg1", "set": {"__nokey__": 1}})
    eff2 = (d2 or {}).get("effect") or {}
    st2 = eff2.get("stages") or {}
    print()
    print("  写入无效键 __nokey__=1:")
    print("     ok=%r reached=%r" % (ok2, eff2.get("stage_reached")))
    print("     stages=%r" % (st2,))
    check("★ 无效键 accepted=False", st2.get("accepted") is False,
          "%r" % (st2.get("accepted"),))
    check("★ 无效键 reached 只有 requested",
          eff2.get("stage_reached") == "requested",
          "%r" % (eff2.get("stage_reached"),))
    check("★ 无效键不会被报成 verified",
          st2.get("verified") is not True, "%r" % (st2.get("verified"),))
    check("summary 说明是「仅记录了请求」",
          "仅记录" in str(eff2.get("stage_summary")),
          "%r" % (eff2.get("stage_summary"),))

    print()
    print("=" * 76)
    print("④ 向后兼容：旧的 ok / changed / level 都还在")
    print("=" * 76)
    for k in ("level", "changed"):
        check("effect 里还有 %r" % k, k in eff, "%r" % (sorted(eff),))
    check("旧的 verified=True 仍保留（既有测试依赖）",
          eff.get("verified") is True, "%r" % (eff.get("verified"),))
    check("但新增的 stage_verified 是 unknown",
          eff.get("stage_verified") == "unknown",
          "%r" % (eff.get("stage_verified"),))

    print()
    print("=" * 76)
    print("⑤ 嵌套结构不被破坏（data/sample/pixel 子块还在）")
    print("=" * 76)
    for k in ("data", "sample"):
        check("保留子块 %r" % k, k in eff, "%r" % (sorted(eff),))
    check("★ 第一版用 clear() 会把子块清掉（已修）",
          "data" in eff and "sample" in eff)

    print()
    print("=" * 76)
    print("⑥ attach_stages 对三种输入都不崩")
    print("=" * 76)
    # 扁平 data
    r1 = EV.attach_stages({"level": "data", "ok": True, "changed": True})
    check("扁平 data -> 有 stages", "stages" in r1,
          "%r" % (sorted(r1),))
    # 扁平 sample
    r2 = EV.attach_stages({"level": "sample", "ok": True, "changed": True,
                           "changed_keys": ["alpha"]})
    check("扁平 sample -> reached=observed",
          r2.get("stage_reached") == "observed",
          "%r" % (r2.get("stage_reached"),))
    # 嵌套无 stages（模拟老数据）
    r3 = EV.attach_stages({"level": "data", "data": {"changed": True},
                           "sample": {"changed": True}})
    check("嵌套老数据 -> 有 stages", "stages" in r3,
          "%r" % (sorted(r3),))
    # 已有 stages 不覆盖
    r4 = EV.attach_stages({"stages": {"x": 1}, "stage_reached": "verified"})
    check("已有 stages 不覆盖",
          r4.get("stage_reached") == "verified",
          "%r" % (r4.get("stage_reached"),))

    print()
    print("=" * 76)
    print("⑦ pixel 级 + 预期 -> verified 能被判定")
    print("=" * 76)
    px_true = {"level": "pixel", "ok": True, "changed": True,
               "mean_diff": 3.5, "changed_pct": 12.0}
    s1 = EV.stages_from_pixel(px_true, expect={"changed": True})
    check("期望变了且确实变了 -> verified=True",
          s1["stages"]["verified"] is True,
          "%r" % (s1["stages"]["verified"],))
    s2 = EV.stages_from_pixel(px_true, expect={"changed": False})
    check("期望没变但确实变了 -> verified=False",
          s2["stages"]["verified"] is False,
          "%r" % (s2["stages"]["verified"],))
    s3 = EV.stages_from_pixel(px_true, expect={"min_diff": 10.0})
    check("期望差异 ≥10 但只有 3.5 -> verified=False",
          s3["stages"]["verified"] is False,
          "%r" % (s3["stages"]["verified"],))
    s4 = EV.stages_from_pixel(px_true)     # 不给预期
    check("★ 不给预期 -> verified=None",
          s4["stages"]["verified"] is None,
          "%r" % (s4["stages"]["verified"],))
    check("不给预期时 reached=observed",
          s4["reached"] == "observed", "%r" % (s4["reached"],))

    print()
    print("=" * 76)
    print("⑧ 渲染失败时不能报 verified")
    print("=" * 76)
    px_fail = {"level": "pixel", "ok": False, "changed": False,
               "error": "渲染失败"}
    s5 = EV.stages_from_pixel(px_fail, expect={"changed": True})
    check("渲染失败 -> verified=False（不是 None）",
          s5["stages"]["verified"] is False,
          "%r" % (s5["stages"]["verified"],))
    check("渲染失败 -> observed=False",
          s5["stages"]["observed"] is False,
          "%r" % (s5["stages"]["observed"],))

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
