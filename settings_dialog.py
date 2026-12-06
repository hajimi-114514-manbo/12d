# -*- coding: utf-8 -*-
"""设置对话框：快捷键自定义 + 界面主题切换。

入口：「编辑 → 设置…」（木偶工程编辑器和视频工作台各有一个）。
两页：
  · 快捷键 —— 按分组列出当前窗口的快捷键，点键位按钮进入录入态，
    按下新键立即生效并写 shortcuts.json；同窗口内撞键直接拒绝。
  · 外观   —— 浅色（半透明磨砂）/ 深色，选中立即调用 ui_theme.set_mode，
    与「文件 → 界面主题」是同一份配置。

为什么用 MessageBoxBase：项目里其它对话框（导出参数、未保存退出）都是
这个基类，遮罩 + 居中面板 + 底部按钮的行为已经和整体风格一致；
设置面板比它们宽（最小 680），内容多的快捷键页放进 ScrollArea。
"""
import contextlib
import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout,
                               QStackedWidget, QFileDialog)

from qfluentwidgets import (MessageBoxBase, PushButton, RadioButton,
                            CaptionLabel, BodyLabel, StrongBodyLabel,
                            SegmentedWidget, ScrollArea, CheckBox, LineEdit,
                            InfoBar, InfoBarPosition)

import ui_theme as TH
import shortcut_prefs as SP


def _gb():
    """懒导入 glass_backdrop（它依赖 cv2/PIL；导不进来时设置页要能降级）。"""
    try:
        import glass_backdrop
        return glass_backdrop
    except Exception:
        return None


# 只按修饰键时不触发录入（用户可能正按着 Ctrl 准备组合键）
_MODIFIER_KEYS = {
    Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta,
    Qt.Key_AltGr, Qt.Key_CapsLock, Qt.Key_NumLock, Qt.Key_ScrollLock,
    Qt.Key_Super_L, Qt.Key_Super_R,
}


class _KeyButton(PushButton):
    """键位按钮：点一下进入录入态，再按一个键就改键位。"""

    captured = Signal(str)

    _active = None            # 全局只允许一个按钮处于录入态

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self._capturing = False
        self._before = text
        self.setText(text)
        self.setFixedWidth(150)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setToolTip("点击后按下新键（Esc 取消）")
        self.clicked.connect(self.start_capture)

    # ---------- 录入态 ----------
    def start_capture(self):
        if _KeyButton._active is not None and _KeyButton._active is not self:
            with contextlib.suppress(Exception):
                _KeyButton._active._stop_capture()
        _KeyButton._active = self
        self._capturing = True
        self._before = self.text()
        self.setText("按下新键…")
        self.setStyleSheet("PushButton{border:1px solid %s;}" % TH.t("accent"))
        self.setFocus(Qt.MouseFocusReason)
        # 抓键盘：即使焦点被遮罩层抢走，按键也先送到这里
        with contextlib.suppress(Exception):
            self.grabKeyboard()

    def _stop_capture(self, restore=True):
        if not self._capturing:
            return
        self._capturing = False
        with contextlib.suppress(Exception):
            self.releaseKeyboard()
        if restore:
            self.setText(self._before)
        self.setStyleSheet("")
        if _KeyButton._active is self:
            _KeyButton._active = None

    def cancel_capture(self):
        self._stop_capture(restore=True)

    # ---------- 事件 ----------
    def keyPressEvent(self, e):
        if not self._capturing:
            return super().keyPressEvent(e)
        if e.isAutoRepeat():
            return
        k = e.key()
        if k in _MODIFIER_KEYS:
            return                       # 纯修饰键：继续等主键
        if k == Qt.Key_Escape:
            self._stop_capture(restore=True)
            return
        seq = QKeySequence(e.keyCombination()).toString(
            QKeySequence.PortableText)
        if not seq:
            return
        self._stop_capture(restore=False)
        self.captured.emit(seq)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        if self._capturing:
            self._stop_capture(restore=True)


class SettingsDialog(MessageBoxBase):
    """设置面板：快捷键 / 外观。

    v3.8.5（用户：「设置只有完成没有返回，可以把视频编辑的设置整个搬过来，
    允许在外面设置视频快捷键」）：

      · 底部加「返回」按钮（原来只有「完成」，`hideCancelButton()` 把取消
        藏了 —— 用户没法退出去，只能点遮罩）
      · 快捷键页默认展示**所有窗口**的键位（scope=None），不再只显示当前
        窗口那一套。这样在欢迎页/主窗口里就能改视频工作台的快捷键。
        分 scope 分组显示（组标题用 `SP.SCOPE_LABELS`）。
    """

    def __init__(self, parent, scope="rig"):
        super().__init__(parent)
        # scope="all" 表示展示全部 scope；其它值只显示那一套（旧行为保留）
        self.scope = scope
        self._all_scopes = (str(scope).strip().lower() in ("all", "", "none"))
        self._key_buttons = []        # [(ShortcutItem, _KeyButton)]
        self.widget.setMinimumWidth(680)

        self.viewLayout.setSpacing(10)
        self.viewLayout.addWidget(StrongBodyLabel("设置", self))
        self.viewLayout.addWidget(CaptionLabel(
            "快捷键与界面主题会立即生效并记住，下次启动沿用。", self))

        # ---- 分段切换 ----
        self.seg = SegmentedWidget(self)
        self.seg.addItem("keys", "快捷键")
        self.seg.addItem("theme", "外观")
        self.viewLayout.addWidget(self.seg)

        # ---- 内容页 ----
        self.stack = QStackedWidget(self)
        self.page_keys = self._build_keys_page()
        self.page_theme = self._build_theme_page()
        self.stack.addWidget(self.page_keys)
        self.stack.addWidget(self.page_theme)
        self.stack.setMinimumHeight(420)
        self.viewLayout.addWidget(self.stack, 1)

        self.seg.setCurrentItem("keys")
        self.seg.currentItemChanged.connect(self._on_seg_changed)

        # ---- 底部按钮：完成 + 返回 ----
        # v3.8.5：原来只有「完成」且 `hideCancelButton()` 藏掉了取消，
        # 用户唯一的退出方式点遮罩 —— 不好发现。现在显式给「返回」。
        self.yesButton.setText("完成")
        with contextlib.suppress(Exception):
            self.cancelButton.setText("返回")
            self.cancelButton.show()

    # ---------- 快捷键页 ----------
    def _build_keys_page(self):
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        area = ScrollArea(page)
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        inner = QWidget()
        inner.setStyleSheet("background:transparent;")
        ilay = QVBoxLayout(inner)
        ilay.setContentsMargins(2, 2, 10, 2)
        ilay.setSpacing(4)

        # v3.8.5：scope="all" 时展示**所有窗口**的键位（按 scope 分组），
        # 这样在欢迎页/主窗口里就能改视频工作台的快捷键。
        items = (SP.REGISTRY.items(None) if self._all_scopes
                 else SP.REGISTRY.items(self.scope))
        if not items:
            ilay.addWidget(CaptionLabel("当前窗口没有可改键位的快捷键。"))
        last_key = None
        for it in items:
            # 分组键：全部模式按 (scope, group) 分，单 scope 模式按 group 分
            gkey = (it.scope, it.group) if self._all_scopes else it.group
            if gkey != last_key:
                last_key = gkey
                if self._all_scopes:
                    # scope 标题 + 该 scope 内的分组名
                    scope_cn = SP.SCOPE_LABELS.get(it.scope, it.scope)
                    cap = CaptionLabel("%s · %s" % (scope_cn, it.group))
                else:
                    cap = CaptionLabel(it.group)
                cap.setStyleSheet(
                    "color:%s;font-size:11px;background:transparent;"
                    "padding-top:6px;" % TH.t("text_dim"))
                ilay.addWidget(cap)
            row = QWidget(inner)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(4, 2, 4, 2)
            rl.setSpacing(8)
            rl.addWidget(BodyLabel(it.label, row), 1)
            # **必须用 it.scope**：全部模式下每项属于各自 scope，
            # 传 self.scope("all") 会让 key_of/set_key 找不到条目。
            btn = _KeyButton(SP.REGISTRY.key_of(it.scope, it.sid), row)
            btn.captured.connect(
                lambda seq, _it=it: self._on_key_captured(_it, seq))
            rl.addWidget(btn, 0, Qt.AlignRight)
            ilay.addWidget(row)
            self._key_buttons.append((it, btn))
        ilay.addStretch(1)
        area.setWidget(inner)
        lay.addWidget(area, 1)

        # 底部：说明 + 恢复默认
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        self.lbl_tip = CaptionLabel(
            "点击键位后按新键即可修改，Esc 取消录入"
            "（Esc 本身只能通过「恢复默认」还原）。", page)
        self.lbl_tip.setStyleSheet(
            "color:%s;background:transparent;" % TH.t("text_dim"))
        bottom.addWidget(self.lbl_tip, 1)
        self.btn_reset = PushButton("恢复默认", page)
        self.btn_reset.clicked.connect(self._on_reset)
        bottom.addWidget(self.btn_reset, 0, Qt.AlignRight)
        lay.addLayout(bottom)
        return page

    def _on_key_captured(self, item, seq):
        # v3.8.5：用 item 自己的 scope（全部模式下每项属于各自 scope）
        ok, msg = SP.REGISTRY.set_key(item.scope, item.sid, seq)
        if not ok:
            InfoBar.warning(
                "键位冲突",
                "「%s」与「%s」冲突，换一个键位。" % (item.label, msg),
                parent=self, position=InfoBarPosition.TOP, duration=3000)
            self._sync_key_texts()
            return
        self._sync_key_texts()
        InfoBar.success("已改键位", "%s → %s" % (item.label, seq),
                        parent=self, position=InfoBarPosition.TOP,
                        duration=2000)

    def _sync_key_texts(self):
        for it, btn in self._key_buttons:
            if not getattr(btn, "_capturing", False):
                btn.setText(SP.REGISTRY.key_of(it.scope, it.sid))

    def _on_reset(self):
        # v3.8.5：全部模式下要恢复**所有** scope，单 scope 模式恢复那一个
        if self._all_scopes:
            scopes = sorted({it.scope for it, _b in self._key_buttons})
            for sc in scopes:
                SP.REGISTRY.reset(sc)
            msg = "全部窗口的快捷键已回到默认值（%d 组）。" % len(scopes)
        else:
            SP.REGISTRY.reset(self.scope)
            msg = "本窗口的快捷键已全部回到默认值。"
        self._sync_key_texts()
        InfoBar.success("已恢复默认", msg,
                        parent=self, position=InfoBarPosition.TOP,
                        duration=2000)

    # ---------- 外观页 ----------
    def _build_theme_page(self):
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 8, 4, 0)
        lay.setSpacing(10)
        lay.addWidget(BodyLabel("界面主题", page))
        self.rb_light = RadioButton("浅色（半透明磨砂）", page)
        self.rb_dark = RadioButton("深色", page)
        for rb in (self.rb_light, self.rb_dark):
            rb.setMinimumHeight(32)
            lay.addWidget(rb)
        (self.rb_dark if TH.mode() == "dark" else self.rb_light).setChecked(True)
        self.rb_light.clicked.connect(lambda: self._set_theme("light"))
        self.rb_dark.clicked.connect(lambda: self._set_theme("dark"))
        self.lbl_theme_hint = CaptionLabel(
            "主题切换立即生效，与「文件 → 界面主题」是同一份配置。"
            "深色更适合长时间剪辑，浅色磨砂更接近纸面。", page)
        self.lbl_theme_hint.setWordWrap(True)
        self.lbl_theme_hint.setStyleSheet(
            "color:%s;background:transparent;" % TH.t("text_dim"))
        lay.addWidget(self.lbl_theme_hint)

        # ---- 磨砂壁纸（v3.8.2）----
        # 用户 2026-12-05：「壁纸每台机器不同，那就在设置外观里给个选项
        # 让选目录，可以默认来个地址」
        lay.addSpacing(14)
        lay.addWidget(BodyLabel("磨砂壁纸", page))
        self.cb_glass = CheckBox("启用磨砂壁纸背景", page)
        self.cb_glass.setMinimumHeight(30)
        _prefs = _gb().load_prefs() if _gb() is not None else {}
        self.cb_glass.setChecked(bool(_prefs.get("enabled")))
        self.cb_glass.stateChanged.connect(self._on_glass_toggle)
        lay.addWidget(self.cb_glass)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.lbl_glass_path = LineEdit(page)
        self.lbl_glass_path.setReadOnly(True)
        self.lbl_glass_path.setPlaceholderText("未选择（默认用系统桌面壁纸）")
        cur = str(_prefs.get("path") or "")
        if cur:
            self.lbl_glass_path.setText(cur)
        row.addWidget(self.lbl_glass_path, 1)
        self.btn_glass_dir = PushButton("选目录…", page)
        self.btn_glass_dir.clicked.connect(lambda: self._pick_glass(True))
        row.addWidget(self.btn_glass_dir)
        self.btn_glass_file = PushButton("选图片…", page)
        self.btn_glass_file.clicked.connect(lambda: self._pick_glass(False))
        row.addWidget(self.btn_glass_file)
        lay.addLayout(row)

        # ---- 自定义背景（v3.8.4）----
        # 用户 2026-12-06：「外观设置里面可以再给个自定义背景设置，
        # 这个自定义背景就不走高斯模糊了，具体表现的话还是和走桌面背景的
        # 效果一样」
        #
        # 所以「选了图」本身就等于「用自定义背景」——不额外加开关。
        # 区别只有一条：不模糊（保持原图清晰度）。其余（cover-fit、
        # tint、按窗口坐标裁剪、拖动跟随、缓存）完全一致。
        self.cb_noblur = CheckBox("自定义背景不使用高斯模糊（保持原图清晰）",
                                  page)
        self.cb_noblur.setMinimumHeight(30)
        self.cb_noblur.setToolTip(
            "勾选后：选定的图片按原样显示（仅做 cover-fit 与轻微压暗）。\n"
            "不勾选：与桌面壁纸一致 —— 高斯模糊后再叠深色。")
        self.cb_noblur.setChecked(bool(_prefs.get("noblur", True)))
        self.cb_noblur.stateChanged.connect(self._on_glass_toggle)
        lay.addWidget(self.cb_noblur)

        # 一行提示 + 「用默认地址」按钮
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.lbl_glass_hint = CaptionLabel("", page)
        self.lbl_glass_hint.setWordWrap(True)
        self.lbl_glass_hint.setStyleSheet(
            "color:%s;background:transparent;" % TH.t("text_dim"))
        row2.addWidget(self.lbl_glass_hint, 1)
        self.btn_glass_default = PushButton("用默认地址", page)
        self.btn_glass_default.clicked.connect(self._glass_use_default)
        row2.addWidget(self.btn_glass_default)
        lay.addLayout(row2)
        self._sync_glass_hint()

        lay.addStretch(1)
        return page

    # ---------- 磨砂壁纸交互 ----------
    def _on_glass_toggle(self, _state):
        """勾选/取消：写偏好并立即应用（不用重启）。

        v3.8.4：同一个回调也处理「自定义背景不模糊」勾选框。
        两个勾选框变化都走这里，最后都调 `_apply_glass` 重刷背景图。
        """
        on = bool(self.cb_glass.isChecked())
        mod = _gb()
        if mod is None:
            return
        # v3.8.4：noblur 是「自定义背景不模糊」开关，写进偏好
        noblur = bool(getattr(self, "cb_noblur", None)
                      and self.cb_noblur.isChecked())
        mod.save_prefs(enabled=on, noblur=noblur)
        self._apply_glass(on)
        self._sync_glass_hint()

    def _current_blur(self):
        """当前该不该模糊。

        v3.8.4 规则：
          · 用户勾了「自定义背景不模糊」**且**选了自定义图片 -> 不模糊
          · 其余（没选图 = 用桌面壁纸 / 没勾不模糊）-> 走模糊
        """
        mod = _gb()
        if mod is None:
            return True
        has_custom = bool((getattr(self, "lbl_glass_path", None)
                           and self.lbl_glass_path.text().strip()))
        noblur = bool(getattr(self, "cb_noblur", None)
                      and self.cb_noblur.isChecked())
        return not (has_custom and noblur)

    def _apply_glass(self, on):
        """运行时启用/禁用壁纸层。

        启用时挂 backdrop + 清掉遮挡层；禁用时移除层并把窗口恢复不透明。
        """
        mod = _gb()
        if mod is None:
            return
        win = self.window()
        try:
            if on:
                bd = mod.attach(win, enabled=True)
                mod.attach_drag_opacity(win)
                bd.rebuild(force=True)
                # 记住实例，切主题时要重刷
                try:
                    import l2d_rig_qt as _LR
                    # v3.8.5：_GLASS_BD 改成 dict（窗口 -> 层），多窗口各一份
                    if isinstance(_LR._GLASS_BD, dict):
                        _LR._GLASS_BD[id(win)] = bd
                except Exception:
                    pass
                InfoBar.success(
                    "已启用", "磨砂壁纸会在下次重建后生效（约 0.3 秒）。",
                    parent=self, position=InfoBarPosition.TOP, duration=2500)
            else:
                bd = getattr(win, "_glass_backdrop_obj", None)
                try:
                    import l2d_rig_qt as _LR
                    if isinstance(_LR._GLASS_BD, dict):
                        bd = _LR._GLASS_BD.pop(id(win), None) or bd
                except Exception:
                    pass
                if bd is not None:
                    with contextlib.suppress(Exception):
                        bd.set_enabled(False)
                        bd.hide()
                        bd.deleteLater()
                # 关掉后窗口要变回不透明底，否则会露出桌面
                with contextlib.suppress(Exception):
                    win.setWindowOpacity(1.0)
                with contextlib.suppress(Exception):
                    win.update()
        except Exception as e:
            InfoBar.error("操作失败", repr(e), parent=self,
                          position=InfoBarPosition.TOP, duration=3000)

    def _pick_glass(self, want_dir):
        """选目录或选图片，存偏好并重建壁纸。"""
        mod = _gb()
        if mod is None:
            return
        start = self.lbl_glass_path.text().strip() or \
            mod.default_wallpaper_dir()
        if want_dir:
            p = QFileDialog.getExistingDirectory(
                self, "选择壁纸目录（取其中文件名最靠前的一张）", start)
        else:
            p, _f = QFileDialog.getOpenFileName(
                self, "选择壁纸图片", start,
                "图片 (*.jpg *.jpeg *.png *.bmp *.webp)")
        if not p:
            return
        mod.set_pref_path(p)
        self.lbl_glass_path.setText(p)
        if not self.cb_glass.isChecked():
            self.cb_glass.setChecked(True)     # 选了就想看到，默认帮用户勾上
        self._sync_glass_hint()
        self._rebuild_glass()

    def _glass_use_default(self):
        """填上默认地址（不立即启用，由用户点勾选）。"""
        mod = _gb()
        if mod is None:
            return
        d = mod.default_wallpaper_dir()
        self.lbl_glass_path.setText(d)
        mod.set_pref_path(d)
        self._sync_glass_hint()
        if self.cb_glass.isChecked():
            self._rebuild_glass()

    def _rebuild_glass(self):
        mod = _gb()
        if mod is None:
            return
        try:
            png, ok, msg = mod.build(force=True)
            if ok:
                InfoBar.success("壁纸已更新", msg, parent=self,
                                position=InfoBarPosition.TOP, duration=2500)
                self._refresh_glass_layer()
            else:
                InfoBar.warning("壁纸不可用", msg, parent=self,
                                position=InfoBarPosition.TOP, duration=3500)
        except Exception as e:
            InfoBar.error("重建失败", repr(e), parent=self,
                          position=InfoBarPosition.TOP, duration=3000)

    def _refresh_glass_layer(self):
        """让已挂的 backdrop 重新加载新图。"""
        try:
            import l2d_rig_qt as _LR
            # v3.8.5：dict 里有多个窗口的层，全部重刷（换图后各窗口都要更新）
            layers = (list(_LR._GLASS_BD.values())
                      if isinstance(_LR._GLASS_BD, dict)
                      else [])
        except Exception:
            layers = []
        for bd in layers:
            if bd is not None:
                with contextlib.suppress(Exception):
                    bd.rebuild(force=True)

    def _sync_glass_hint(self):
        """刷新那行说明：当前来源是什么、能挑到几张。"""
        mod = _gb()
        if mod is None:
            self.lbl_glass_hint.setText("磨砂壁纸模块不可用。")
            return
        p = self.lbl_glass_path.text().strip()
        if not p:
            # 没选：告诉用户会退到系统壁纸，并给出默认建议地址
            d = mod.default_wallpaper_dir()
            self.lbl_glass_hint.setText(
                "未选择时使用系统当前桌面壁纸。默认建议地址：%s" % d)
            return
        if os.path.isdir(p):
            n = len(mod.list_images(p))
            if n:
                self.lbl_glass_hint.setText(
                    "目录内有 %d 张图片，取文件名最靠前的一张。" % n)
            else:
                self.lbl_glass_hint.setText(
                    "该目录里没有图片（支持 jpg/png/bmp/webp）。")
        elif os.path.isfile(p):
            self.lbl_glass_hint.setText("使用指定图片：%s"
                                        % os.path.basename(p))
        else:
            self.lbl_glass_hint.setText(
                "路径不存在，会退回系统桌面壁纸。")

    def _set_theme(self, mode):
        if mode == TH.mode():
            return
        TH.set_mode(mode)
        self._refresh_colors()

    def _refresh_colors(self):
        """切主题后重设显式指定过颜色的文字（QSS 管不到的 self.styleSheet）。"""
        dim = "color:%s;background:transparent;" % TH.t("text_dim")
        self.lbl_tip.setStyleSheet(dim)
        self.lbl_theme_hint.setStyleSheet(dim)
        with contextlib.suppress(Exception):
            self.lbl_glass_hint.setStyleSheet(dim)
        for cap in self.page_keys.findChildren(CaptionLabel):
            cap.setStyleSheet(
                "color:%s;font-size:11px;background:transparent;"
                "padding-top:6px;" % TH.t("text_dim"))
        for it, btn in self._key_buttons:
            if not getattr(btn, "_capturing", False):
                btn.setStyleSheet("")

    # ---------- 分段切换 ----------
    def _on_seg_changed(self, route):
        if _KeyButton._active is not None:
            _KeyButton._active.cancel_capture()
        self.stack.setCurrentIndex(0 if route == "keys" else 1)

    def reject(self):
        if _KeyButton._active is not None:
            _KeyButton._active.cancel_capture()
        super().reject()


def open_settings(parent, scope="rig"):
    """打开设置对话框（模态）。parent 建议传所在顶层窗口。"""
    dlg = SettingsDialog(parent, scope)
    dlg.exec()
    return dlg