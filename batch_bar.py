# -*- coding: utf-8 -*-
"""批量操作工具条（batch_bar.py）。

放在剧情编辑器顶部：用户正看着台词表时，一键做批处理。对标对方工具的
「一键 ID 补全 / 批量加 -next / 自动离场 / 批量滤镜 / 预位表情调整」。

**设计取舍**：不做成一个大对话框，而是常驻工具条 + 按钮直点。理由是
这些操作都是「跑完看结果、不满意就撤销」的模式，多一层确认反而烦；
每个动作都走 push_history()，Ctrl+Z 可回退。
"""
from PySide6.QtCore import Qt, Signal, QSize
from PySide6.QtWidgets import QWidget, QHBoxLayout, QVBoxLayout

from qfluentwidgets import (PushButton, PrimaryPushButton, CaptionLabel,
                            ComboBox, ToolTipFilter, ToolButton,
                            TransparentToolButton, ToolTipPosition)
from qfluentwidgets import FluentIcon as FIF

import ui_theme as TH


class BatchBar(QWidget):
    """剧情编辑器顶部的批量操作条。"""

    # 请求执行某个批处理：name + 可选参数
    run_requested = Signal(str, dict)

    # v3.7.19：文字按钮改成「图标 + tooltip」。
    # 剧情编辑器给批量条留的宽度很窄，中文长按钮（一键 ID 补全 / 台词按字数
    # 调时 …）会被压得只剩半个字（截图里是 `I ID ±`、`b加 -r`、`动离`、
    # `安字数` 这种碎片）。图标按钮恒定 28×28，装得下；完整说明移到 tooltip
    # 与 accessibleName，悬停/读屏都拿得到，信息一点没丢。
    # 字段：name, 图标, tooltip（首行即原来的按钮文字）
    ACTIONS = [
        ("fix_ids", FIF.CERTIFICATE,
         "一键 ID 补全\n"
         "给缺失/重复的 clip 与轨道 id 补齐。\n"
         "clip id 全工程唯一、轨道 id 幕内唯一——\n"
         "重复会让「查找 clip」命中错误的幕。"),
        ("add_next", FIF.SEND,
         "批量加 -next\n"
         "给连续台词加「播完自动继续」。\n"
         "只处理句间隔 ≤ 2.5 秒的连续句段；\n"
         "故意等玩家的停顿不会被动。"),
        ("auto_exit", FIF.HIDE,
         "自动离场\n"
         "角色说完最后一句后，把它的立绘 clip\n"
         "收尾到「最后一句 + 0.3 秒」，避免人物\n"
         "一直杵在画面上不动。"),
        ("retime", FIF.DATE_TIME,
         "台词按字数调时\n"
         "按「约 5.5 字/秒」重算每句时长。\n"
         "默认只延长不缩短（已有的长句可能是\n"
         "故意留白），保证读得完。"),
    ]

    def _icon_btn(self, icon, tip, parent):
        """纯图标按钮：固定小尺寸，完整说明进 tooltip/accessibleName。

        与 camera_editor 同款：必须用 TransparentToolButton（纯图标控件），
        不能用 PushButton + setIcon —— PushButton 按「图标+文字」排版，文字
        为空时图标矩形算成 0 宽，整块会空白。
        """
        b = TransparentToolButton(icon, parent)
        b.setIconSize(QSize(18, 18))
        b.setFixedSize(28, 26)
        b.setToolTip(tip)
        b.setAccessibleName(tip)
        b.setCursor(Qt.PointingHandCursor)
        b.installEventFilter(ToolTipFilter(b, 300, ToolTipPosition.TOP))
        return b

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(6)

        title = CaptionLabel("批量", self)
        title.setStyleSheet("color:%s; font-size:11px; font-weight:600;"
                            % TH.t("text_hi"))
        lay.addWidget(title)

        self._btns = {}
        for name, icon, tip in self.ACTIONS:
            b = self._icon_btn(icon, tip, self)
            b.clicked.connect(lambda _=False, n=name: self._fire(n))
            lay.addWidget(b)
            self._btns[name] = b

        lay.addSpacing(10)
        # 滤镜批量：带一个「作用范围」下拉。
        # 下拉本身要显示「全部片段/只立绘/只背景」，必须保留文字，压到 82px
        # 够放 4 个字（qfluentwidgets 会按内容自适应，这里给下限即可）。
        self.cmb_scope = ComboBox(self)
        self.cmb_scope.addItems(["全部片段", "只立绘", "只背景"])
        self.cmb_scope.setFixedHeight(26)
        self.cmb_scope.setMinimumWidth(82)
        self.cmb_scope.setToolTip("批量滤镜的作用范围")
        lay.addWidget(self.cmb_scope)
        self.btn_filter = self._icon_btn(
            FIF.FILTER,
            "批量套当前滤镜\n"
            "把「滤镜」页当前选中的滤镜套到上面范围里的所有片段。\n"
            "没选滤镜时会提示先去滤镜页选一个。", self)
        self.btn_filter.clicked.connect(
            lambda: self._fire("apply_filter",
                               {"scope": self.cmb_scope.currentIndex()}))
        lay.addWidget(self.btn_filter)

        self.btn_clear = self._icon_btn(
            FIF.ERASE_TOOL,
            "清除全部滤镜\n把范围内所有片段上的滤镜参数清空。", self)
        self.btn_clear.clicked.connect(
            lambda: self._fire("clear_filter",
                               {"scope": self.cmb_scope.currentIndex()}))
        lay.addWidget(self.btn_clear)

        lay.addStretch(1)

        # 结果标签：给最小宽度，避免前面按钮占满后被压成 0 宽看不见反馈。
        self.lbl = CaptionLabel("", self)
        self.lbl.setStyleSheet("color:%s; font-size:11px;" % TH.t("text_dim"))
        self.lbl.setMinimumWidth(60)
        lay.addWidget(self.lbl)

    def _fire(self, name, extra=None):
        self.run_requested.emit(name, extra or {})

    def report(self, text, ok=True):
        """显示执行结果（由工作台回填）。"""
        color = TH.t("text_hi") if ok else "#c0563a"
        self.lbl.setStyleSheet("color:%s; font-size:11px;" % color)
        self.lbl.setText(text)