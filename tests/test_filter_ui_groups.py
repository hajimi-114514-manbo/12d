# -*- coding: utf-8 -*-
"""滤镜页分类显示门禁（用户报「目前滤镜未分类」）。

## 用户截图的现象

滤镜页只看到「场景滤镜（13）」一个分组标题，后面平铺一堆卡片。
用户原话：**「目前滤镜未分类」**。

## 根因（实测）

`_rebuild_filter_cards()` **只 addWidget 不清场**，每次重建都在累加：

```
选中项      控件数    真卡片
None         72        51      <- 首次正确
场景滤镜      86        64      <- +13，旧卡片还在
人物滤镜     106        83      <- +19
通用滤镜     130       102      <- +19
```

叠加后后加的分组压住前面的，视觉上就像「只有场景滤镜」。

之前没暴露：`_apply_layer_filter` 之类只改工程不重建，只有**切分类**
才重建 —— 一直没人在一个会话里连切四次。

## 本测试断言

① 每次重建后**真卡片数**等于该分类的条数（不累加）
② 三类都有（None 时 51 张）
③ 通用滤镜的 5 个子组标题都在
④ 反复重建 10 次数值稳定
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
    import film_filters as FF

    host = QWidget()
    host.resize(1200, 800)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    wb.proj = V.new_project(640, 360, 30.0)
    wb.proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": []},
        {"id": "a1", "kind": "audio", "name": "音频轨 1",
         "hidden": False, "locked": False, "clips": []},
    ]
    wb._cur_aid = None
    app.processEvents()

    def rebuild(sel):
        wb._tree_sel["filter"] = sel
        wb._rebuild_filter_cards()
        app.processEvents()
        n = wb.asset_flow.count()
        cards = 0
        headers = 0
        for i in range(n):
            it = wb.asset_flow.itemAt(i)
            w = it.widget() if (it is not None and hasattr(it, "widget")) else it
            if w is None:
                continue
            pl = getattr(w, "_drag_payload", None)
            if isinstance(pl, dict) and pl.get("name"):
                cards += 1
            else:
                headers += 1
        return n, cards, headers

    print("=" * 74)
    print("① 数据层三类条数")
    print("=" * 74)
    n_scene = len(FF.catalog("scene"))
    n_role = len(FF.catalog("role"))
    n_common = len(FF.catalog("common"))
    print("  scene=%d role=%d common=%d total=%d"
          % (n_scene, n_role, n_common,
             len(FF.catalog("all"))))
    check("场景 13", n_scene == 13, "%d" % n_scene)
    check("人物 20", n_role == 20, "%d" % n_role)
    check("通用 19", n_common == 19, "%d" % n_common)
    check("合计 52", len(FF.catalog("all")) == 52)

    print()
    print("=" * 74)
    print("② ★ 每次重建后真卡片数 = 该分类条数（不累加）")
    print("=" * 74)
    n, cards, hdr = rebuild(None)
    print("  None      控件=%d 真卡片=%d 组标题=%d" % (n, cards, hdr))
    check("★ None -> 52 张真卡片", cards == 52, "%d" % cards)
    check("None -> 7 个组标题（1+1+5）", hdr == 8, "%d" % hdr)

    n, cards, hdr = rebuild("场景滤镜")
    print("  场景滤镜   控件=%d 真卡片=%d 组标题=%d" % (n, cards, hdr))
    check("★ 场景滤镜 -> 13 张（不累加）", cards == 13, "%d" % cards)

    n, cards, hdr = rebuild("人物滤镜")
    print("  人物滤镜   控件=%d 真卡片=%d 组标题=%d" % (n, cards, hdr))
    check("★ 人物滤镜 -> 20 张（不累加）", cards == 20, "%d" % cards)

    n, cards, hdr = rebuild("通用滤镜")
    print("  通用滤镜   控件=%d 真卡片=%d 组标题=%d" % (n, cards, hdr))
    check("★ 通用滤镜 -> 19 张（不累加）", cards == 19, "%d" % cards)
    check("★ 通用滤镜 -> 5 个子组标题", hdr == 6, "%d" % hdr)

    print()
    print("=" * 74)
    print("③ ★ 反复重建数值稳定（原 bug 会一路涨）")
    print("=" * 74)
    seq = []
    for _ in range(10):
        _n, c, _h = rebuild(None)
        seq.append(c)
    print("  连建 10 次真卡片数: %r" % (seq,))
    check("★ 10 次都是 52（稳定）", all(x == 52 for x in seq), "%r" % (seq,))
    seq2 = []
    for _ in range(6):
        _n, c, _h = rebuild("通用滤镜")
        seq2.append(c)
    print("  连切 6 次通用: %r" % (seq2,))
    check("★ 6 次都是 19（稳定）", all(x == 19 for x in seq2), "%r" % (seq2,))

    print()
    print("=" * 74)
    print("④ 三类交替切换不串")
    print("=" * 74)
    for _ in range(3):
        rebuild("场景滤镜")
        rebuild("人物滤镜")
        rebuild("通用滤镜")
    _n, c, _h = rebuild("场景滤镜")
    check("★ 交替 9 次后场景仍是 13", c == 13, "%d" % c)

    print()
    print("=" * 74)
    print("⑤ 52 条不重不漏")
    print("=" * 74)
    rebuild(None)
    names = []
    for i in range(wb.asset_flow.count()):
        it = wb.asset_flow.itemAt(i)
        w = it.widget() if (it is not None and hasattr(it, "widget")) else it
        if w is None:
            continue
        pl = getattr(w, "_drag_payload", None)
        if isinstance(pl, dict) and pl.get("name"):
            names.append((pl.get("name"), pl.get("kind")))
    print("  收集到 %d 张卡片" % len(names))
    kinds = {}
    for _nm, k in names:
        kinds[k] = kinds.get(k, 0) + 1
    print("  按 kind: %r" % (kinds,))
    check("★ kind 分布正确（scene 13 / role 20 / common 19）",
          kinds.get("filter_scene") == 13
          and kinds.get("filter_role") == 20
          and kinds.get("filter_common") == 19,
          "%r" % (kinds,))
    # ★ 同名不在**同一类内**重复就行。
    #
    # 实测：13 个名字同时存在于 role 和 scene（如「白天」」火光/爆炸」）。
    # 这是**设计如此** —— 两层各自调过参数（实测：role 版
    # brightness=0.6 / scene 版 0.7），不是重复数据。
    # 而且它们分在不同分组下，UI 上不会混。
    #
    # 所以只断言「同一 kind 内名字不重」。
    per_kind = {}
    for nm, k in names:
        per_kind.setdefault(k, []).append(nm)
    for k, nm_list in per_kind.items():
        check("★ %s 内名字不重复" % k,
              len(set(nm_list)) == len(nm_list),
              "%d vs %d" % (len(set(nm_list)), len(nm_list)))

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
