# -*- coding: utf-8 -*-
"""验证欢迎页分页：每页 5 行，最多 5 页（25 条）。"""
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
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import welcome_window as WW

    print("=" * 72)
    print("① 常量")
    print("=" * 72)
    check("PAGE_SIZE = 5", WW.PAGE_SIZE == 5, str(WW.PAGE_SIZE))
    check("PAGE_SIZE_MAX = 25", WW.PAGE_SIZE_MAX == 25, str(WW.PAGE_SIZE_MAX))
    check("5 页 × 5 行 = 25", WW.PAGE_SIZE_MAX == WW.PAGE_SIZE * 5)

    print()
    print("=" * 72)
    print("② 用真实工程列表起欢迎页")
    print("=" * 72)
    import l2d_rig_qt as R
    items = R.load_recent()
    print("  load_recent() 返回 %d 条" % len(items))
    wel = WW.WelcomeWindow(items=items, version="test", icon_path="")
    app.processEvents()
    print("  _filtered() = %d 条" % len(wel._filtered()))

    rows = wel._filtered()
    pages = max(1, (len(rows) + WW.PAGE_SIZE - 1) // WW.PAGE_SIZE)
    print("  可见 %d 条 -> %d 页" % (len(rows), pages))
    check("页数不超过 5", pages <= 5, "%d 页" % pages)

    print()
    print("=" * 72)
    print("③ 每页行数")
    print("=" * 72)
    # 首页
    wel._page = 0
    wel._refresh_view()
    app.processEvents()
    n0 = wel.table.rowCount()
    print("  第 1 页 table.rowCount() = %d" % n0)
    check("首页 5 行（或不足 5 行时是全部）",
          n0 == min(WW.PAGE_SIZE, len(rows)), "%d" % n0)
    check("页码文字正确",
          wel.page_lbl.text() == "第 1 / %d 页" % pages,
          wel.page_lbl.text())

    if pages > 1:
        wel._page = pages - 1
        wel._refresh_view()
        app.processEvents()
        n_last = wel.table.rowCount()
        print("  末页 table.rowCount() = %d" % n_last)
        check("末页行数 = 总数 - (页数-1)*每页",
              n_last == len(rows) - (pages - 1) * WW.PAGE_SIZE,
              "%d" % n_last)
        check("末页「下一页」禁用", wel.btn_next.isEnabled() is False)
        check("末页「上一页」可用", wel.btn_prev.isEnabled() is True)
    else:
        print("  （只有 1 页，跳过末页检查）")

    # 首页「上一页」应禁用
    wel._page = 0
    wel._refresh_view()
    app.processEvents()
    check("首页「上一页」禁用", wel.btn_prev.isEnabled() is False)

    print()
    print("=" * 72)
    print("④ 超量条目被截断到 25")
    print("=" * 72)
    # 造假 items（指向 projects 下真实目录，重复 40 次不同 name）
    base = os.path.join(r"D:\work\puppet\muppet_studio", "projects", "8话")
    if os.path.isdir(base):
        fake = [{"dir": base, "name": "假工程%02d" % i} for i in range(40)]
        wel2 = WW.WelcomeWindow(items=fake, version="test", icon_path="")
        app.processEvents()
        got = len(wel2._filtered())
        print("  给 40 条 -> _filtered() %d 条" % got)
        check("截断到 25", got == 25, "%d" % got)
        p2 = max(1, (got + WW.PAGE_SIZE - 1) // WW.PAGE_SIZE)
        check("正好 5 页", p2 == 5, "%d 页" % p2)
    else:
        print("  跳过（找不到 %s）" % base)

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
