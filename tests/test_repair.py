# -*- coding: utf-8 -*-
"""验证 project.repair_plan / repair_apply。

核心验收标准：**自动修复不能改变成片画面**。
所有 AUTO_FIXABLE 项的共同特征就是「这些东西本来就没生效」，
所以修完必须逐像素一致。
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
    import project_repair as PR
    import numpy as np
    import cv2
    import json

    host = QWidget()
    host.resize(1000, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_repair")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "b.png")
    a = np.zeros((180, 320, 3), np.uint8)
    a[:, :] = (140, 140, 140)
    cv2.imwrite(img, a)

    def make_bad():
        """造一个「有一堆可自动修问题」的工程。"""
        kfs_single = [{"duration": 0, "x": 0.3}]
        proj = V.new_project(641, 361, 0.0)      # 奇数宽高 + fps=0
        proj["tracks"] = [
            {"id": "bg", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": [{
                 "id": "bg0", "start": 0.0, "dur": 5.0, "src_in": 0.0,
                 "source": {"kind": "image", "path": img, "w": 320,
                            "h": 180},
                 "layout": dict(V.default_layout(), cover=True)}]},
            {"id": "fv", "kind": "video", "name": "FIG-t",
             "hidden": False, "locked": False, "clips": [{
                 "id": "fig1", "start": 0.0, "dur": 3.0, "src_in": 0.0,
                 "source": {"kind": "image", "path": img, "w": 320,
                            "h": 180},
                 # 单帧关键帧（KF_SINGLE）
                 "layout": {"x": 0.5, "y": 0.5, "scale": 0.5, "rot": 0.0,
                            "keyframes": kfs_single},
                 # 死滤镜键（FILTER_KEY_DEAD）
                 "filter": {"brightness": 1.2, "godrayFilm": True},
                 # 未知动作/表情（MOTION/EXPR_UNKNOWN）
                 "motion": "__nope_motion__",
                 "expression": "__nope_expr__",
                 # 失效口型（LIP_ORPHAN）
                 #
                 # ⚠ 这里必须用**合法格式** vc:99（_sanitize_lip 只收
                 # ^vc:\\d+$），然后用一个不存在的索引制造孤儿。
                 # 第一版我写成 "__no_such_voice__"，被 sanitize 直接
                 # 滤掉 -> lip_bindings 返回空 -> LIP_ORPHAN 永远检不出，
                 # 看起来像「检测坏了」，其实是测试用例不合法。
                 "lip": {"voice": "vc:99"},
             },
             # 零时长片段（CLIP_ZERO_DUR）
             {"id": "zero", "start": 10.0, "dur": 0.0, "src_in": 0.0,
              "source": {"kind": "image", "path": img, "w": 320,
                         "h": 180},
              "layout": dict(V.default_layout())}]},
            {"id": "au", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ]
        proj["effects"] = []
        wb.proj = proj
        wb.proj_dir = tmp
        wb._cur_aid = None
        app.processEvents()
        return proj

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 74)
    print("① repair_plan：能修什么、需确认什么、什么不修")
    print("=" * 74)
    make_bad()
    ok, msg, d = run("project.repair_plan", {"render": False})
    check("命令成功", ok, msg)
    print("  msg: %s" % msg)
    print("  可自动修（%d 项）:" % len(d.get("repairable") or []))
    for r in (d.get("repairable") or []):
        print("    %-22s ×%-2d %s" % (r["code"], r.get("count", 1),
                                      r.get("action", "")[:36]))
    print("  需确认（%d 项）:" % len(d.get("need_confirm") or []))
    for r in (d.get("need_confirm") or [])[:5]:
        print("    %-22s ×%-2d %s" % (r["code"], r.get("count", 1),
                                      str(r.get("reason"))[:30]))
    codes = {r["code"] for r in (d.get("repairable") or [])}
    # ★ v3.11.23：MOTION_UNKNOWN / EXPR_UNKNOWN 不再是无条件可修的。
    #
    # 现在要读 clip 所引用模型的 model.json 才能判「真的不存在」。
    # 本测试的片段是 image 源（没有 model.json）-> 降级成
    # MOTION_UNVERIFIED / EXPR_UNVERIFIED（INFO）-> **不该进 repairable**。
    #
    # 这是变正确：全局 motion_table 覆盖不到次角色（实测漏 18% 动作），
    # 只按它判会删掉真实存在的动作（剧本创作 #504 报的数据丢失）。
    for want in ("EXPORT_NO_MULTIPLE", "EXPORT_FPS", "CLIP_ZERO_DUR",
                 "KF_SINGLE", "FILTER_KEY_DEAD", "LIP_ORPHAN"):
        check("计划含 %s" % want, want in codes, "%r" % (sorted(codes),))
    check("image 源的未知动作不进可修列表（读不到模型）",
          "MOTION_UNKNOWN" not in codes, "%r" % (sorted(codes),))
    check("image 源的未知表情不进可修列表（读不到模型）",
          "EXPR_UNKNOWN" not in codes, "%r" % (sorted(codes),))

    print()
    print("=" * 74)
    print("② ★ plan 不能改工程")
    print("=" * 74)
    before = json.dumps(wb.proj, sort_keys=True, ensure_ascii=False)
    run("project.repair_plan", {"render": False})
    after = json.dumps(wb.proj, sort_keys=True, ensure_ascii=False)
    check("工程一字节未变", before == after)

    print()
    print("=" * 74)
    print("③ ★ 修复前后**画面必须逐像素一致**（核心安全标准）")
    print("=" * 74)
    make_bad()
    import video_export as VE

    def frame(t=1.0):
        c = np.zeros((wb.proj["height"], wb.proj["width"], 3), np.uint8)
        out = VE.compose_frame(V.clone_project(wb.proj), t, wb._sources.get,
                               canvas=c, aid=None, subtitle=False)
        return np.asarray(out, np.float32) if out is not None else None

    f_before = frame(1.0)
    check("修复前能渲染", f_before is not None)
    ok, msg, d = run("project.repair_apply", {"render": False})
    check("repair_apply 成功", ok, msg)
    print("  msg: %s" % msg)
    f_after = frame(1.0)
    check("修复后能渲染", f_after is not None)
    if f_before is not None and f_after is not None:
        if f_before.shape != f_after.shape:
            print("  ⚠ 尺寸变了 %r -> %r（分辨率修复导致，符合预期）"
                  % (f_before.shape, f_after.shape))
            check("尺寸变化仅因取偶（差 ≤1 像素）",
                  abs(f_before.shape[1] - f_after.shape[1]) <= 1
                  and abs(f_before.shape[0] - f_after.shape[0]) <= 1,
                  "%r -> %r" % (f_before.shape, f_after.shape))
        else:
            diff = float(np.abs(f_before - f_after).mean())
            print("  修复前后 mean diff = %.6f" % diff)
            check("画面逐像素一致", diff < 1e-6, "%.6f" % diff)

    print()
    print("=" * 74)
    print("④ 逐项确认真的修好了")
    print("=" * 74)
    for a in (d.get("applied") or []):
        print("  %-22s ok=%-5r %s" % (a["code"], a.get("ok"),
                                      str(a.get("detail"))[:46]))
    p = wb.proj
    check("宽高已取偶", p["width"] % 2 == 0 and p["height"] % 2 == 0,
          "%dx%d" % (p["width"], p["height"]))
    check("fps 已合法", 1.0 <= float(p.get("fps") or 0) <= 120.0,
          "%r" % p.get("fps"))
    fig = None
    for tr in p["tracks"]:
        for c in (tr.get("clips") or []):
            if c.get("id") == "fig1":
                fig = c
    check("fig1 还在", fig is not None)
    if fig:
        check("单帧 keyframes 已删",
              "keyframes" not in (fig.get("layout") or {}),
              "%r" % ((fig.get("layout") or {}).get("keyframes"),))
        check("死滤镜键已删（godrayFilm）",
              "godrayFilm" not in (fig.get("filter") or {}),
              "%r" % (fig.get("filter"),))
        check("有效滤镜键保留（brightness）",
              abs(float((fig.get("filter") or {}).get("brightness", 0))
                  - 1.2) < 1e-6,
              "%r" % (fig.get("filter"),))
        # ★ v3.11.23：image 源读不到 model.json -> 无从判断 -> **不删**。
        # 宁可留着（可能只是全局表没收录），也不误删真实存在的东西。
        check("image 源的未知动作**保留**（读不到模型，无从判断）",
              fig.get("motion") == "__nope_motion__",
              "%r" % fig.get("motion"))
        check("image 源的未知表情**保留**（读不到模型，无从判断）",
              fig.get("expression") == "__nope_expr__",
              "%r" % fig.get("expression"))
        check("失效口型已解绑", "lip" not in fig, "%r" % fig.get("lip"))
    n_zero = sum(1 for tr in p["tracks"] for c in (tr.get("clips") or [])
                 if not isinstance(c, dict) or float(c.get("dur") or 0) <= 0.001)
    check("零时长片段已删", n_zero == 0, "%d" % n_zero)

    print()
    print("=" * 74)
    print("⑤ 修完复检：可修项应为 0")
    print("=" * 74)
    print("  status_before=%r  status_after=%r"
          % (d.get("status_before"), d.get("status_after")))
    print("  remaining: %s" % str(d.get("remaining"))[:100])
    ok2, msg2, d2 = run("project.repair_plan", {"render": False})
    still = {r["code"] for r in (d2.get("repairable") or [])}
    check("可自动修的项已清零", not still, "%r" % (sorted(still),))
    # 剩下的应该都是需确认/不可修
    print("  剩余需确认: %r" % ([r["code"] for r in
                                (d2.get("need_confirm") or [])],))

    print()
    print("=" * 74)
    print("⑥ 幂等：重复修不应继续改动")
    print("=" * 74)
    snap = json.dumps(wb.proj, sort_keys=True, ensure_ascii=False)
    ok3, msg3, d3 = run("project.repair_apply", {"render": False})
    snap2 = json.dumps(wb.proj, sort_keys=True, ensure_ascii=False)
    print("  第二次 msg: %s" % msg3)
    check("第二次不再改动", snap == snap2)

    print()
    print("=" * 74)
    print("⑦ dry_run 等价于 plan（不改工程）")
    print("=" * 74)
    make_bad()
    b0 = json.dumps(wb.proj, sort_keys=True, ensure_ascii=False)
    ok4, msg4, d4 = run("project.repair_apply",
                        {"render": False, "dry_run": True})
    b1 = json.dumps(wb.proj, sort_keys=True, ensure_ascii=False)
    check("dry_run 成功", ok4, msg4[:50])
    check("dry_run 不改工程", b0 == b1)
    check("dry_run 返回方案", bool(d4.get("repairable")))

    print()
    print("=" * 74)
    print("⑧ 事务模式（失败可回滚）")
    print("=" * 74)
    make_bad()
    ok5, msg5, d5 = run("project.repair_apply",
                        {"render": False, "in_transaction": True})
    check("事务模式成功", ok5, msg5[:60])
    print("  operation_id: %r" % (d5 or {}).get("operation_id"))
    ok6, msg6, d6 = run("edit.status")
    check("事务已收尾（不在事务里）",
          (d6 or {}).get("in_transaction") is False,
          "%r" % ((d6 or {}).get("depth"),))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
