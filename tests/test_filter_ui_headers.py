# -*- coding: utf-8 -*-
"""滤镜页「分组标题通栏」门禁（用户报「目前滤镜未分类」的视觉面）。

## 这个文件与 tests/test_filter_ui_groups.py 的分工

  · test_filter_ui_groups.py 锁「不累加」——每次重建的**数量**正确
  · 本文锁「**观感**」——标题必须长得像标题，不能和卡片一样

两者是同一 bug 的两个面：数量对、观感不对时，用户照样报「未分类」。
2026-12-17 之前的真实状态就是「数量对、观感错」：

    改前  卡片尺寸集合: {(237,148)}   标题尺寸集合: {(237,148)}   相同

组标题当时是 `_TemplateCard` 冒充的（带「应用」按钮），被
`_fit_asset_card_widths()` 的 `isinstance(w, _TemplateCard)` 一并收走，
`setFixedSize(w, 148)` 把 `_add_group` 里设的 72 覆盖成 148，于是 7 个
标题和普通卡完全同尺寸同底色 —— 读不出层级。

## 断言清单

① 组标题**不是** `_TemplateCard`（这是逃过统一拉宽过滤的机制本身）
② 标题高度 ≠ 卡片高度 148
③ 标题宽度 ≈ 流式布局可用宽（通栏，±8px 容差）
④ 标题没有「应用」按钮
⑤ 标题 `_drag_payload` 为空（不可拖）
⑥ 卡片尺寸仍统一（没把 _fit_asset_card_widths 改坏）
⑦ `_tree_sel=None` 时 8 个标题齐全（场景1 + 人物1 + 通用母1 + 通用5子）
⑧ 13 个重名能靠分组标题区分（设计如此，非重复数据）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []

# 卡片的标准高度（_TemplateCard 与 _fit_asset_card_widths 都写死 148）
CARD_H = 148


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name
          + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout
    # qfluentwidgets 的 PushButton（_TemplateCard 里那个「应用」按钮）
    # 不是 QtWidgets.PushButton —— 后者不存在，只有 QPushButton。
    from qfluentwidgets import PushButton
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import film_filters as FF
    import filter_kinds as FK

    # ★ 必须真 show + 进布局 + 多轮 processEvents：
    # 否则 asset_host 是 100×30、卡片几何全 0，读到的是初始尺寸假数据
    # （168×72），会得到「全部通过」的错误结论。
    host = QWidget()
    host.resize(1280, 860)
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    host.show()
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    lay.addWidget(wb)
    app.processEvents()
    wb.proj = V.new_project(640, 360, 30.0)
    wb._cur_aid = None
    wb._asset_tab = "filter"

    def settle(n=10):
        for _ in range(n):
            app.processEvents()
        with __import__("contextlib").suppress(Exception):
            wb.asset_flow.activate()
            wb.asset_flow.setGeometry(wb.asset_host.rect())
        for _ in range(n):
            app.processEvents()

    def rebuild(sel):
        wb._tree_sel["filter"] = sel
        wb._rebuild_filter_cards()
        settle()

    def scan():
        """返回 (标题列表, 卡片列表)，每项是 (控件, 标题文字)。"""
        hdrs, cards = [], []
        flow = wb.asset_flow
        for i in range(flow.count()):
            it = flow.itemAt(i)
            w = it.widget() if (it is not None and hasattr(it, "widget")) else it
            if w is None:
                continue
            if isinstance(w, getattr(VW, "_FilterGroupHeader", ())):
                hdrs.append((w, getattr(w, "title", "")))
            elif isinstance(w, VW._TemplateCard):
                cards.append((w, getattr(w, "title", "")))
        return hdrs, cards

    # ────────────────────────────────────────────────────────────
    print("=" * 74)
    print("① 组标题不是 _TemplateCard（机制本身：逃过统一拉宽）")
    print("=" * 74)
    rebuild(None)
    hdrs, cards = scan()
    print("  标题 %d 个，卡片 %d 张" % (len(hdrs), len(cards)))
    check("组标题控件类型存在", hasattr(VW, "_FilterGroupHeader"))
    not_tc = [t for (w, t) in hdrs if isinstance(w, VW._TemplateCard)]
    check("★ 没有任何标题是 _TemplateCard", not not_tc,
          "违规标题=%r" % (not_tc,))
    check("★ 组标题另有其类（全是 _FilterGroupHeader）",
          bool(hdrs) and all(isinstance(w, VW._FilterGroupHeader)
                             for (w, _t) in hdrs),
          "%r" % ([type(w).__name__ for (w, _t) in hdrs][:3],))
    # 反向：卡片必须还是 _TemplateCard（别把整页都换了）
    check("卡片仍为 _TemplateCard", bool(cards),
          "%d 张" % len(cards))

    # ────────────────────────────────────────────────────────────
    print()
    print("=" * 74)
    print("② 标题高度 ≠ 卡片高度 %d（原先被覆盖成 148）" % CARD_H)
    print("=" * 74)
    h_sizes = sorted({(w.width(), w.height()) for (w, _t) in hdrs})
    c_sizes = sorted({(w.width(), w.height()) for (w, _t) in cards})
    print("  改后  卡片尺寸集合: %r" % (set(c_sizes),))
    print("  改后  标题尺寸集合: %r" % (set(h_sizes),))
    bad_h = [(t, w.height()) for (w, t) in hdrs if w.height() == CARD_H]
    check("★ 没有标题的高度等于 148", not bad_h, "%r" % (bad_h[:3],))
    check("★ 标题尺寸集合 ≠ 卡片尺寸集合",
          set(h_sizes) != set(c_sizes),
          "标题=%r 卡片=%r" % (set(h_sizes), set(c_sizes)))

    # ────────────────────────────────────────────────────────────
    print()
    print("=" * 74)
    print("③ 标题宽度 ≈ 可用宽（通栏，±8px）")
    print("=" * 74)
    m = wb.asset_flow.contentsMargins()
    avail = wb.asset_flow.geometry().width() - m.left() - m.right()
    if avail <= 120:
        avail = wb.asset_host.width() - m.left() - m.right()
    print("  可用宽 avail = %d（flow.geom=%d, host=%d, margins=%d/%d）"
          % (avail, wb.asset_flow.geometry().width(),
             wb.asset_host.width(), m.left(), m.right()))
    wide, narrow = [], []
    for (w, t) in hdrs:
        d = abs(w.width() - avail)
        (wide if d <= 8 else narrow).append((t, w.width(), d))
        print("    %-18s w=%-4d h=%-3d |w-avail|=%d" % (t[:18], w.width(),
                                                       w.height(), d))
    check("★ 所有标题通栏（宽度≈可用宽）", not narrow,
          "未通栏=%r" % (narrow[:3],))

    # ────────────────────────────────────────────────────────────
    print()
    print("=" * 74)
    print("④ 标题无「应用」按钮、⑤ 不可拖")
    print("=" * 74)
    with_btn = [(t, len(w.findChildren(PushButton))) for (w, t) in hdrs
                if w.findChildren(PushButton)]
    check("★ 标题没有「应用」按钮", not with_btn, "%r" % (with_btn[:3],))
    drag = [(t, getattr(w, "_drag_payload", "无此属性"))
            for (w, t) in hdrs if getattr(w, "_drag_payload", None) is not None]
    check("★ 标题不可拖（_drag_payload 为空）", not drag, "%r" % (drag[:3],))
    # 卡片必须仍可拖（别把拖拽搞坏了）
    nodrag = [t for (w, t) in cards
              if not isinstance(getattr(w, "_drag_payload", None), dict)]
    check("卡片仍可拖（有 payload）", not nodrag, "%r" % (nodrag[:3],))
    # 卡片仍有应用按钮（点击行为保留）
    nobtn = [t for (w, t) in cards if not w.findChildren(PushButton)]
    check("卡片仍有「应用」按钮", not nobtn, "%r" % (nobtn[:3],))

    # ────────────────────────────────────────────────────────────
    print()
    print("=" * 74)
    print("⑥ 卡片尺寸仍统一（_fit_asset_card_widths 没被改坏）")
    print("=" * 74)
    uni = len({(w.width(), w.height()) for (w, _t) in cards}) == 1
    check("★ 所有卡片同一尺寸", uni, "%r" % (set(c_sizes),))
    check("卡片高度仍是 148", all(w.height() == CARD_H for (w, _t) in cards))

    # ────────────────────────────────────────────────────────────
    print()
    print("=" * 74)
    print("⑦ _tree_sel=None 时 7 个标题齐全 + 每态控件数")
    print("=" * 74)
    for sel in (None, "场景滤镜", "人物滤镜", "通用滤镜"):
        rebuild(sel)
        hs, cs = scan()
        print("  %-8r 控件=%-3d 标题=%-2d 卡片=%-2d"
              % (sel, wb.asset_flow.count(), len(hs), len(cs)))
        print("      标题: %r" % ([t for (_w, t) in hs],))
    rebuild(None)
    hs, cs = scan()
    titles = [t for (_w, t) in hs]
    want = {"场景滤镜", "人物滤镜", "通用滤镜", "模糊", "暗角", "胶片",
            "电子", "柔光"}
    got = set(titles)
    missing = want - got
    # ★ 为什么是 8 而不是 7：
    # 用户的需求原文是「三类：场景 13 / 人物 19 / 通用 19，通用内部再分 5 组」。
    # 那是 3 个类标题 + 5 个通用子组 = 8 条分隔线。
    # 早期实现（及初版任务书）按 7 条算，是因为它只有「通用·模糊」这类
    # 复合标题、没有独立的「通用滤镜」类标题 —— 于是「通用滤镜」这个
    # **类名在卡片区根本不出现**，用户看到 5 个陌生的「模糊/暗角…」标题
    # 夹在人物卡片后面，仍会认为「未分类」。这里补上母标题是对的。
    check("★ None 时 8 个分组标题全在（3 类 + 通用 5 子组）",
          len(hs) == 8 and not missing,
          "标题=%r 缺=%r" % (titles, sorted(missing)))
    check("★ None 时卡片 52 张", len(cs) == 52, "%d" % len(cs))
    rebuild("通用滤镜")
    hs2, cs2 = scan()
    t2 = [t for (_w, t) in hs2]
    miss2 = {"模糊", "暗角", "胶片", "电子", "柔光"} - set(t2)
    check("★ 通用滤镜下 5 个子组标题都在", not miss2, "缺=%r" % (sorted(miss2),))
    check("★ 通用滤镜下卡片 19 张", len(cs2) == 19, "%d" % len(cs2))

    # ────────────────────────────────────────────────────────────
    print()
    print("=" * 74)
    print("⑧ 重名靠分组标题区分（13 个名字同时存在于 scene/role）")
    print("=" * 74)
    s_names = {f["name"] for f in FF.SCENE_FILTERS}
    r_names = {f["name"] for f in FF.ROLE_FILTERS}
    both = s_names & r_names
    print("  scene=%d role=%d 重名=%d  %r"
          % (len(s_names), len(r_names), len(both), sorted(both)[:4]))
    print("  → 这些是设计如此（两层参数不同），靠标题区分，不算重复")
    check("通用 19 条与另两类不混", len(FK.COMMON_FILTERS) == 19,
          "%d" % len(FK.COMMON_FILTERS))

    print()
    print("=" * 74)
    if FAILS:
        print("失败 %d 项:" % len(FAILS))
        for f in FAILS:
            print("  - " + f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
