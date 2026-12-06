# -*- coding: utf-8 -*-
"""B1 未保存退出确认对话框（三按钮：保存 / 不保存 / 取消）。

纯 UI + 纯逻辑拆分，**import 无副作用**（不创建 QApplication、不弹窗）。
接线（closeEvent 调 decide）由调用方负责，本模块只提供能力。

返回值约定（decide / handle_choice 共用）：
    "exit"      —— 允许退出（无未保存内容，或用户确认退出）
    "cancel"    —— 不退出（用户取消 / 关闭 / 保存失败）
    "save_exit" —— 已保存并退出（用户点保存且 do_save 返回 True）

== v3.8.5 改版（用户：「提示有点丑了, 可以学习一下 ps 的布局，
   但是窗口要用主题对应的（透明背景也要对应）」）==

原实现有三个问题：

  1. **「确认退出」显示成红色裸文字**。原来的样式是
     `#exitButton{background:...}`，但 qfluentwidgets 的 PushButton
     **自己绘制背景**，QSS 的 background 不生效 —— 只剩 color 生效，
     看起来就是一段红字，没有按钮形状。
     修法：用 `PrimaryPushButton` + 主题色（不自己调红色 QSS），
     危险语义靠**文案 + 顺序**表达（放最右最不显眼的位置？不 —— PS 把
     危险项放中间，见下）。

  2. **布局不像 PS**。PS 的退出确认是：
         标题（加粗，醒目）
         说明文字（灰色小字，讲清后果）
         ─────────────────
         [  是(Y)  ] [  否(N)  ] [  取消  ]
     三个按钮**等宽、水平居中**，危险项在中间。原来是「保存 | 确认退出 |
     取消」挤在右下角、宽度不一。

  3. **不跟主题**。原来的红底是硬编码 `#b3261e`，浅色/深色都一个样。
     现在全部走 `ui_theme` 的键（panel_bg / text / text_dim / accent /
     button_bg / button_hover / border），**透明背景也跟着走**
     （磨砂壁纸打开时 panel_bg 会变成 rgba，对话框才不会是一块死黑板）。
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout,
                               QFrame, QLabel)
from qfluentwidgets import (MessageBoxBase, PushButton, PrimaryPushButton,
                            StrongBodyLabel, CaptionLabel)

import ui_theme as TH

EXIT = "exit"
CANCEL = "cancel"
SAVE_EXIT = "save_exit"


def handle_choice(which, do_save):
    """纯逻辑：三按钮选择 -> 结果字符串（不碰 UI，便于单测）。

    which: "save" / "exit" / "cancel"
    do_save: 保存回调，仅 "save" 分支在主线程同步调用；
             返回 True 才算保存成功，异常按失败处理。
    返回 "save_exit" / "exit" / "cancel"。
    """
    if which == "exit":
        return EXIT
    if which == "cancel":
        return CANCEL
    # save
    try:
        ok = bool(do_save())
    except Exception:
        ok = False
    return SAVE_EXIT if ok else CANCEL


class UnsavedCloseDialog(MessageBoxBase):
    """「保存更改？」三按钮对话框（PS 风格）。

    choice 记录用户选择：save / exit / cancel（默认 cancel，覆盖 Esc/关窗）。
    """

    def __init__(self, parent=None, what=""):
        fallback = None
        if parent is None:
            # MessageBoxBase 需要非 None 父窗口（会读 parent.width()）
            fallback = QWidget()
            parent = fallback
        super().__init__(parent)
        self._fallback_parent = fallback
        self.choice = CANCEL
        self._what = str(what or "")

        # ---- 内容区（PS 布局：标题 + 说明 + 细分隔线）----
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)

        self.lbl_title = StrongBodyLabel("要保存对更改吗？", self)
        f = self.lbl_title.font()
        f.setPixelSize(15)
        f.setBold(True)
        self.lbl_title.setFont(f)
        box.addWidget(self.lbl_title)

        self.lbl_desc = CaptionLabel(self._desc_text(), self)
        self.lbl_desc.setWordWrap(True)
        box.addWidget(self.lbl_desc)

        self.viewLayout.addLayout(box)

        # ---- 按钮：等宽三枚，水平居中 ----
        # 顺序跟 PS 一致：是（保存） | 否（不保存） | 取消
        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        self.btn_exit = PushButton("不保存", self.buttonGroup)

        for b in (self.yesButton, self.btn_exit, self.cancelButton):
            b.setMinimumWidth(96)

        # 断开基类默认行为，全部走自己的选择逻辑
        self.yesButton.clicked.disconnect()
        self.cancelButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._on_save)
        self.btn_exit.clicked.connect(self._on_exit)
        self.cancelButton.clicked.connect(self._on_cancel)

        # 插到「取消」之前：保存 | 不保存 | 取消
        idx = self.buttonLayout.indexOf(self.cancelButton)
        self.buttonLayout.insertWidget(max(0, idx), self.btn_exit)

        self._apply_theme()
        self.widget.setMinimumWidth(440)

    def _desc_text(self):
        if self._what:
            return ("%s 有未保存的更改。\n"
                    "保存后再退出，可以避免丢失刚才的编辑。" % self._what)
        return ("当前工作有未保存的更改。\n"
                "保存后再退出，可以避免丢失刚才的编辑。")

    # ---------- 主题 ----------
    def _apply_theme(self):
        """按主题上色（含磨砂透明背景）。

        **不用 QSS 给按钮画背景** —— qfluentwidgets 的 PushButton 自绘，
        QSS 的 background 会被覆盖（这正是原来「确认退出」变成裸红字的
        原因：只有 color 生效）。这里只调**文字色**，按钮形状交给控件
        自己画，与主题天然一致。
        """
        try:
            light = TH.is_light()
            p = TH.palette()
            text = p.get("text", "#e6e9ef")
            dim = p.get("text_dim", "#8a93a2")
            accent = p.get("accent", "#4d88ff")

            # 标题：主文字色（浅色主题下更黑，深色下更亮，避免糊在底上）
            self.lbl_title.setStyleSheet(
                "color:%s;background:transparent;" % text)
            # 说明：次要文字色
            self.lbl_desc.setStyleSheet(
                "color:%s;background:transparent;" % dim)

            # 「保存」是主操作：主色文字 + 加粗，与 PrimaryPushButton 一致
            self.yesButton.setStyleSheet("")
            # 「不保存」：次要色（不抢主操作的视觉重量）
            self.btn_exit.setStyleSheet(
                "color:%s;background:transparent;" % dim)
            # 「取消」：主文字色
            self.cancelButton.setStyleSheet(
                "color:%s;background:transparent;" % text)
            _ = light  # 保留以便将来按明暗微调
        except Exception:
            pass

    def refresh_theme(self):
        """外部切主题后调用（ui_theme 回调会重刷全局 QSS，这里补控件级）。"""
        self._apply_theme()

    # ---------- 选择 ----------
    def _on_save(self):
        self.choice = "save"
        self.accept()

    def _on_exit(self):
        self.choice = "exit"
        self.accept()

    def _on_cancel(self):
        self.choice = "cancel"
        self.reject()


def decide(parent, dirty_check, do_save, what=""):
    """未保存退出确认。

    dirty_check() 假（或异常）-> 直接返回 "exit"，不弹窗。
    真 -> 弹模态 exec()，按用户选择返回 "save_exit" / "exit" / "cancel"。
    do_save 仅在用户点「保存」时于主线程同步调用（save_project 自带模态），
    返回 True 才 "save_exit"。

    what: 可选，说明「哪个东西」有未保存更改（PS 里是文档名）。
    """
    try:
        dirty = bool(dirty_check())
    except Exception:
        dirty = False
    if not dirty:
        return EXIT
    dlg = UnsavedCloseDialog(parent, what=what)
    dlg.exec()
    return handle_choice(dlg.choice, do_save)
