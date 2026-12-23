# -*- coding: utf-8 -*-
"""工作台预览出真立绘（不再是灰剪影）门禁。

## 现象（用户截图 2026-12-19）

工作台「实时预览/普通预览」里立绘是**灰色人形剪影**，背景正常。

## 根因

`wb._sources` 是启动时建的 SourceManager —— 那时没预渲染没泵，
`PuppetSource` 构造时定死成 `_atlas` 剪影。`SourceManager` 按路径永久
缓存，后面开泵也改不掉。`preview.frame` 之前已用 `l2d_session` 修过；
工作台预览 `_render_preview_with_fx` 仍用 `self._sources.get`。

## 修法

`_render_preview_with_fx` 改用 `_pv_l2d_ensure(w,h)` 给的会话
（l2d_session：预渲染 + 泵 + 新 SourceManager）。会话按工程/尺寸缓存，
换工程关闭重建。导出前 `_start_export` 会先关预览会话（否则导出会
借用预览的小尺寸泵）。

## 断言

① 预览后存在 L2D 会话，cert.animate=True、prefetch>0
② 预览帧拉普拉斯能量显著高于旧路径（wb._sources，剪影）
③ 换工程/close 后会话被关掉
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
    import numpy as np
    import cv2
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    proj_dir = os.path.join(root, "projects", "8话")
    if not os.path.isdir(proj_dir):
        print("  跳过（没有 8话 工程）")
        return 0

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    if not wb.load_dir(proj_dir):
        print("load 失败")
        return 1
    app.processEvents()

    print("=" * 76)
    print("① ★ 预览会话存在且 animate=True（出真立绘）")
    print("=" * 76)
    arr = wb._render_preview_with_fx(0.0)
    check("预览渲染出帧", arr is not None and getattr(arr, "size", 0) > 0)
    sess = getattr(wb, "_pv_l2d_sess", None)
    cert = (sess or {}).get("cert") or {}
    print("  cert: animate=%r prefetch=%r want=%r owned=%r"
          % (cert.get("animate"), cert.get("prefetch"),
             cert.get("want"), cert.get("owned")))
    check("★ 会话已创建", sess is not None)
    check("★ animate=True（泵在跑）", cert.get("animate") is True)
    check("★ 有预渲染（prefetch>0）",
          int(cert.get("prefetch") or 0) > 0,
          "%r" % (cert.get("prefetch"),))
    check("会话 sm 是 SourceManager",
          sess is not None and type(sess.get("sm")).__name__ == "SourceManager",
          "%r" % (type((sess or {}).get("sm")).__name__,))

    print()
    print("=" * 76)
    print("② ★ 画面细节量 >> 旧路径剪影")
    print("=" * 76)
    import video_export as VE

    def old_comp(t):
        return VE.compose_frame(wb.proj, t, wb._sources.get,
                                aid=getattr(wb, "_cur_aid", None),
                                subtitle=False)

    def lap(a):
        g = cv2.cvtColor(np.asarray(a, np.uint8),
                         cv2.COLOR_RGB2GRAY).astype(np.float32)
        return float(np.abs(cv2.Laplacian(g, cv2.CV_32F)).mean())

    old = old_comp(0.0)
    e_new = lap(arr) if arr is not None else 0.0
    e_old = lap(old) if old is not None else 0.0
    print("  新预览拉普拉斯能量=%.2f  旧路径=%.2f" % (e_new, e_old))
    check("★ 新预览有明显细节（不是纯色剪影）", e_new > 8.0,
          "%.2f" % e_new)
    check("★ 新预览细节量高于旧剪影路径", e_new > e_old * 1.5,
          "%.2f vs %.2f" % (e_new, e_old))

    print()
    print("=" * 76)
    print("③ 换工程/关闭 会话被清")
    print("=" * 76)
    wb._pv_l2d_close()
    check("close 后无会话", getattr(wb, "_pv_l2d_sess", None) is None)
    # 再渲染会重新建
    arr2 = wb._render_preview_with_fx(20.0)
    check("再渲染会重建会话",
          getattr(wb, "_pv_l2d_sess", None) is not None)
    # 连续两次用同一个会话（不重建）
    s1 = getattr(wb, "_pv_l2d_sess", None)
    wb._render_preview_with_fx(21.0)
    s2 = getattr(wb, "_pv_l2d_sess", None)
    check("★ 同工程同尺寸复用会话", s1 is s2)
    # 换工程会关掉重建
    old_sess = wb._pv_l2d_sess
    wb.load_dir(proj_dir)
    app.processEvents()
    # v4.0.2：暂停定位若命中磁盘分段会直接读盘、不建 L2D 会话；这里显式
    # 走一次预览渲染，验证「换工程后重建会话」这条逻辑本身。
    if getattr(wb, "_pv_l2d_sess", None) is None:
        wb._render_preview_with_fx(0.0)
    new_sess = getattr(wb, "_pv_l2d_sess", None)
    check("load_dir 后会重建会话（不沿用旧对象）",
          new_sess is not old_sess,
          "old=%s new=%s" % (id(old_sess), id(new_sess)))
    # 新会话必须绑定新工程对象
    check("新会话绑定新 proj",
          new_sess is not None and new_sess.get("_proj") is wb.proj)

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
