# -*- coding: utf-8 -*-
"""验证动作/表情校验不误报（v3.11.23）。

修的 bug（剧本创作 #504 报的）：
`project_validate` 只用全局 motion_table，而它覆盖不到次角色
（实测漏 18% 动作 / 24% 表情）-> `tsugumi/idle` 等真实存在的动作被报
MOTION_UNKNOWN -> `repair_apply` 删掉 -> 数据丢失。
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


LIB = r"D:\work\puppet\webgal_games\asset_library\figure"


def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import project_validate as PV
    import project_repair as PR
    import motion_table as MT
    import json

    host = QWidget()
    host.resize(800, 600)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    print("=" * 74)
    print("① 两种 model.json 结构都要认")
    print("=" * 74)
    for who, sub in (("tsugumi", "school_winter-2023"),
                     ("anon", "school_winter-2023")):
        mp = os.path.join(LIB, who, sub)
        mots, exps, ok = PV.read_model_assets(mp)
        print("  %-8s 动作 %3d  表情 %3d  ok=%r" % (who, len(mots),
                                                   len(exps), ok))
        check("%s 能读到动作" % who, ok and len(mots) > 0,
              "%d" % len(mots))
        check("%s 能读到表情" % who, len(exps) > 0, "%d" % len(exps))
    # 扁平结构的具体证据
    mp = os.path.join(LIB, "tsugumi", "school_winter-2023")
    mots, _e, _ok = PV.read_model_assets(mp)
    check("tsugumi/idle 在模型动作里", "tsugumi/idle" in mots)

    print()
    print("=" * 74)
    print("② ★ tsugumi/idle 不再被判 MOTION_UNKNOWN")
    print("=" * 74)
    proj = {
        "tracks": [{
            "id": "v1", "kind": "video", "name": "FIG-tsugumi",
            "hidden": False, "locked": False,
            "clips": [{
                "id": "c1", "start": 0.0, "dur": 2.0, "src_in": 0.0,
                "source": {"kind": "puppet",
                           "path": os.path.join(LIB, "tsugumi",
                                                "school_winter-2023")},
                "layout": dict(V.default_layout()),
                "motion": "tsugumi/idle",
            }],
        }, {"id": "a1", "kind": "audio", "name": "音频轨 1",
            "hidden": False, "locked": False, "clips": []}],
        "dialogue": [], "effects": [],
    }
    # 前提：全局表确实没有它
    mids = set(MT.motion_ids() or [])
    check("全局表确实没有 tsugumi/idle（前提）",
          "tsugumi/idle" not in mids)
    bag = PV._Bag()
    PV.check_animation(V, proj, None, bag)
    codes = [i["code"] for i in bag.items]
    print("  检出: %r" % (codes,))
    check("★ 不再报 MOTION_UNKNOWN", "MOTION_UNKNOWN" not in codes,
          "%r" % (codes,))

    print()
    print("=" * 74)
    print("③ ★ repair_apply 不删模型里存在的动作")
    print("=" * 74)
    before = json.dumps(proj, sort_keys=True, ensure_ascii=False)
    res = PR.apply(wb, proj, None, codes="MOTION_UNKNOWN", render=False)
    print("  执行: %r" % ([a.get("detail") for a in res.get("applied") or []],))
    mv = proj["tracks"][0]["clips"][0].get("motion")
    print("  修复后 motion = %r" % (mv,))
    check("★ 动作没被删", mv == "tsugumi/idle", "%r" % (mv,))
    check("数据未变", before == json.dumps(proj, sort_keys=True,
                                          ensure_ascii=False))

    print()
    print("=" * 74)
    print("④ 真不存在的动作才会被删")
    print("=" * 74)
    proj2 = json.loads(json.dumps(proj))
    proj2["tracks"][0]["clips"][0]["motion"] = "__definitely_not_exist__"
    res2 = PR.apply(wb, proj2, None, codes="MOTION_UNKNOWN", render=False)
    mv2 = proj2["tracks"][0]["clips"][0].get("motion")
    print("  修复后 motion = %r" % (mv2,))
    print("  detail: %r" % ([a.get("detail") for a in res2.get("applied") or []],))
    check("真的不存在 -> 删掉", mv2 is None, "%r" % (mv2,))

    print()
    print("=" * 74)
    print("⑤ EXPR_IS_MOTION 是准确警告，且**不自动删**")
    print("=" * 74)
    proj3 = json.loads(json.dumps(proj))
    c = proj3["tracks"][0]["clips"][0]
    c.pop("motion", None)
    # anon/nf01 是动作名，写进 expression
    c["source"]["path"] = os.path.join(LIB, "anon", "school_winter-2023")
    c["expression"] = "anon/nf01"
    bag3 = PV._Bag()
    PV.check_animation(V, proj3, None, bag3)
    codes3 = [i["code"] for i in bag3.items]
    print("  检出: %r" % (codes3,))
    check("报 EXPR_IS_MOTION", "EXPR_IS_MOTION" in codes3, "%r" % (codes3,))
    check("不再报 EXPR_UNKNOWN", "EXPR_UNKNOWN" not in codes3,
          "%r" % (codes3,))
    check("EXPR_IS_MOTION 不在可自动修列表",
          "EXPR_IS_MOTION" not in PR.AUTO_FIXABLE)
    res3 = PR.apply(wb, proj3, None, codes="EXPR_IS_MOTION", render=False)
    ex3 = proj3["tracks"][0]["clips"][0].get("expression")
    print("  尝试修 EXPR_IS_MOTION 后 expression = %r" % (ex3,))
    check("★ 字段写错的没被删", ex3 == "anon/nf01", "%r" % (ex3,))

    print()
    print("=" * 74)
    print("⑥ 模型读不到时不报 UNKNOWN（无从判断）")
    print("=" * 74)
    proj4 = json.loads(json.dumps(proj))
    proj4["tracks"][0]["clips"][0]["source"]["path"] = \
        r"D:\__no_such_model__"
    bag4 = PV._Bag()
    PV.check_animation(V, proj4, None, bag4)
    codes4 = [i["code"] for i in bag4.items]
    sev4 = {i["code"]: i["severity"] for i in bag4.items}
    print("  检出: %r  严重度: %r" % (codes4, sev4))
    check("报 MOTION_UNVERIFIED（INFO）",
          "MOTION_UNVERIFIED" in codes4, "%r" % (codes4,))
    check("不报 MOTION_UNKNOWN", "MOTION_UNKNOWN" not in codes4)
    res4 = PR.apply(wb, proj4, None, codes="MOTION_UNKNOWN", render=False)
    mv4 = proj4["tracks"][0]["clips"][0].get("motion")
    check("★ 读不到模型时不删", mv4 == "tsugumi/idle", "%r" % (mv4,))

    print()
    print("=" * 74)
    print("⑦ 真实工程不再误报")
    print("=" * 74)
    import io
    for name in ("7话", "8话"):
        p = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "projects", name,
            "video_project.json")
        if not os.path.isfile(p):
            continue
        d = json.load(io.open(p, encoding="utf-8-sig"))
        b = PV._Bag()
        PV.check_animation(V, d, None, b)
        from collections import Counter
        cnt = Counter(i["code"] for i in b.items)
        print("  %-4s -> %s" % (name, dict(cnt)))
        check("%s 无 MOTION_UNKNOWN" % name,
              cnt.get("MOTION_UNKNOWN", 0) == 0,
              "%d" % cnt.get("MOTION_UNKNOWN", 0))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
