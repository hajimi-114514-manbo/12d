# -*- coding: utf-8 -*-
"""视频工作台（v3.0.0）：剪映式布局壳。

    ┌─ Pivot：媒体 | 音频 | 文本* | 滤镜 | 转场* | 模板*（*=敬请期待）─┐
    │ 左素材库      │  中预览 + 播放条            │ 右属性面板        │
    │ [添加素材]    │  ┌────────────────┐        │ 工程：分辨率/帧率  │
    │ 卡片流式网格  │  │   画面 fit      │        │ 时长(只读)        │
    │               │  └────────────────┘        │ 选中 clip：        │
    │               │  [▶] 00:01.2/00:04.0 ─●──  │  起/入/时长 spin  │
    ├───────────────┴────────────────────────────┴──────────────────┤
    │ ClipTimelinePanel（clip 多轨时间轴，clip_timeline.py）          │
    └───────────────────────────────────────────────────────────────┘

第一阶段范围（与用户拍板一致）：
  - 单视频轨 + 单音频轨（可加轨），素材：图片 / mp4 / 音频 / 木偶工程
  - clip 移动/trim/切分/删除/吸附；撤销重做（工程快照栈）
  - 预览**无声**（画面逐帧合成）；导出 mp4 含混音
  - 工程存 projects/<名>/video_project.json
"""
import contextlib
import json
import math
import os
import threading
import time

import numpy as np

from PySide6.QtCore import (Qt, QTimer, QSize, QSettings, QEvent, QThread,
                            Signal, QPropertyAnimation, QEasingCurve)
from PySide6.QtGui import (QImage, QPixmap, QIcon, QKeySequence, QShortcut,
                           QPainter, QFont)
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QLabel,
                               QFileDialog, QStackedLayout, QFrame, QSplitter,
                               QMessageBox, QApplication, QCheckBox)
from qfluentwidgets import (Pivot, CardWidget, PrimaryPushButton, PushButton,
                            ToolButton, ComboBox, SpinBox, DoubleSpinBox,
                            StrongBodyLabel, BodyLabel, CaptionLabel,
                            LineEdit, ScrollArea, InfoBar, InfoBarPosition,
                            MessageBoxBase, ProgressBar, FluentIcon,
                            FlowLayout, PillPushButton, Slider)

import video_model as V
import video_export as VE
import ui_theme as TH
import shortcut_prefs as SP
import audio_library as AL
import character_library as CL
import model_thumb as MT
from stage_view import StageView
from script_editor import ScriptEditor
import ui_toast as TOAST

_HERE = os.path.dirname(os.path.abspath(__file__))
PROJ_BASE = os.path.join(_HERE, "projects")


def _recent_file():
    """最近工程文件：写 `.runtime/`，读时新位置优先、回退旧位置。

    与 l2d_rig_qt._runtime_file 同语义，但这里**不能 import 主模块**
    （video_workbench 会被主模块 import，反向依赖成环），故就地实现一份。
    """
    d = os.path.join(_HERE, ".runtime")
    new = os.path.join(d, "recent_projects.json")
    old = os.path.join(_HERE, "recent_projects.json")
    try:
        os.makedirs(d, exist_ok=True)
        return new
    except Exception:
        return old                      # 只读目录等异常时退回根目录


def _recent_read():
    """最近工程读取路径：RECENT_FILE 存在就读它（测试注入优先），
    否则回退根目录旧位置。现算，不预存——预存副本不会跟着 RECENT_FILE 变。"""
    with contextlib.suppress(Exception):
        if os.path.isfile(RECENT_FILE):
            return RECENT_FILE
    new = os.path.join(_HERE, ".runtime", "recent_projects.json")
    old = os.path.join(_HERE, "recent_projects.json")
    if os.path.isfile(new):
        return new
    if os.path.isfile(old):
        return old
    return RECENT_FILE


RECENT_FILE = _recent_file()
META_NAME = "video_project.json"

DEFAULT_DUR = {"image": 3.0, "video": 0, "puppet": 0, "audio": 0}  # 0=用素材全长

# ---------- 面板 splitter（可拖拽调宽高）----------
SETTINGS_NAME = "muppet_workbench.ini"
# 三栏：素材库 | 预览 | 属性
# （v3.6.2 背景改成素材库里的页签，不再是独立栏 —— 用户要求「背景放
#   这个分类里面」，指的是和角色/音频/特效并列的页签）
SPLIT_H_DEFAULT = [300, 880, 260]
SPLIT_H_MIN = [180, 420, 180]
SPLIT_V_DEFAULT = [560, 340]         # 上方区域 | 时间轴（约 38%）
SPLIT_V_MIN_TIMELINE = 120

# handle 颜色跟随主题：idle split_handle / hover+drag accent。
# 用 objectName 限定作用域，避免污染子控件里的其它 QSplitter。
def _inner_bg():
    """内层容器底色。

    浅色主题：transparent —— 半透明白只在最外层面板叠一层，否则
    三层 0.72 alpha 会叠成死白，磨砂渐变全被盖掉。
    深色主题：panel_bg —— 深色面板近不透明，叠多层也不会发白，
    但绝不能透明（透明会露出 Qt 默认白底，深色主题会瞎）。

    v3.8.2（用户：「这些可以做半透明」，指左素材库/右属性/底时间轴）：
    **开了磨砂壁纸后深色也返回 transparent** —— 此时底下有 GlassBackdrop
    铺着，不存在"露出 Qt 默认白底"的问题；而且必须透明，否则
    panel_bg(0.70) 叠两层 = 0.91，壁纸又透不上来了（实测左侧素材库
    只变了 2.39，右侧/时间轴变了 12.65 —— 就是差在左栏多叠了一层）。
    """
    if TH.glass_backdrop_on():
        return "transparent"
    return "transparent" if TH.is_light() else TH.t("panel_bg")


def _split_qss():
    h = TH.t("split_handle")
    a = TH.t("accent")
    return (
        "QSplitter#wbHSplit::handle { background: %s; }"
        "QSplitter#wbHSplit::handle:hover, QSplitter#wbHSplit::handle:active"
        " { background: %s; }"
        "QSplitter#wbVSplit::handle { background: %s; }"
        "QSplitter#wbVSplit::handle:hover, QSplitter#wbVSplit::handle:active"
        " { background: %s; }" % (h, a, h, a)
    )


_SPLIT_QSS = _split_qss()

# 存活的 VideoWorkbench 实例，切主题时逐个重刷
_WORKBENCHES = []


def _refresh_all():
    """ui_theme 切主题时回调：重算 SPLIT_QSS 并重刷每个工作台。"""
    global _SPLIT_QSS
    _SPLIT_QSS = _split_qss()
    for wb in list(_WORKBENCHES):
        with contextlib.suppress(Exception): wb._apply_theme()


TH.register(_refresh_all)


def fmt_time(t):
    t = max(0.0, float(t))
    return "%02d:%04.1f" % (int(t // 60), t % 60)


def unique_video_name(base="视频工程"):
    os.makedirs(PROJ_BASE, exist_ok=True)
    n, name = 1, base
    while os.path.exists(os.path.join(PROJ_BASE, name)):
        n += 1
        name = "%s%d" % (base, n)
    return name


class _AssetCard(CardWidget):
    """素材库卡片：缩略图 + 名称 + 时长；双击=加到时间轴。"""

    activated = None  # 用回调即可，不做信号

    def __init__(self, source, thumb_qpixmap=None, on_add=None, parent=None):
        super().__init__(parent)
        self.source = source
        self.on_add = on_add
        self.setFixedSize(112, 132)
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(3)
        self.img_lbl = QLabel(self)
        self.img_lbl.setFixedSize(100, 58)
        self.img_lbl.setAlignment(Qt.AlignCenter)
        self.img_lbl.setStyleSheet("background:%s;border-radius:4px;"
                                   "color:%s;" % (TH.t("thumb_bg"),
                                                  TH.t("text_dim")))
        if thumb_qpixmap is not None and not thumb_qpixmap.isNull():
            self.img_lbl.setPixmap(thumb_qpixmap.scaled(
                self.img_lbl.size(), Qt.KeepAspectRatio,
                Qt.SmoothTransformation))
        else:
            self.img_lbl.setText(source["kind"][:4])
        lay.addWidget(self.img_lbl)
        nm = os.path.basename(str(source["path"]).rstrip("\\/")) or "工程"
        t = BodyLabel(nm[:14], self)
        t.setStyleSheet("color:%s;" % TH.t("text"))
        f = t.font()
        f.setPixelSize(11)
        t.setFont(f)
        lay.addWidget(t)
        d = source.get("src_dur") or 0.0
        cap = CaptionLabel("图片" if source["kind"] == "image"
                           else fmt_time(d), self)
        cap.setStyleSheet("color:%s;" % TH.t("text_dim"))
        lay.addWidget(cap)
        lay.addStretch(1)

    def mouseDoubleClickEvent(self, ev):
        if self.on_add:
            self.on_add(self.source)
        super().mouseDoubleClickEvent(ev)


class _AudioCard(CardWidget):
    """素材库音频卡片：名称 + 时长 + 试听按钮；双击上轨。

    用户要求「直接引用包中的，供用户试听和拖入时间轴」：
      · 卡片数据来自 audio_library（读 asset_index.json），不复制文件；
      · 单击 ▶ 原地试听（再点停止），不打断时间轴播放；
      · 双击 / 点「+」把这条音频作为 source 加到音频轨。
    """

    def __init__(self, item, on_add=None, on_preview=None, parent=None):
        super().__init__(parent)
        self.item = item
        self.on_add = on_add
        self.on_preview = on_preview
        self.setFixedSize(158, 76)
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(2)

        row = QHBoxLayout()
        row.setSpacing(4)
        nm = BodyLabel(str(item.get("name") or "")[:16], self)
        nm.setStyleSheet("color:%s;" % TH.t("text"))
        f = nm.font()
        f.setPixelSize(11)
        nm.setFont(f)
        nm.setToolTip(str(item.get("file") or ""))
        row.addWidget(nm, 1)
        self.btn_play = ToolButton(self)
        self.btn_play.setIcon(FluentIcon.PLAY.icon())
        self.btn_play.setFixedSize(24, 22)
        self.btn_play.setToolTip("试听")
        self.btn_play.clicked.connect(self._preview)
        row.addWidget(self.btn_play)
        lay.addLayout(row)

        # 第二行：时长 + 类型徽标 + 上轨按钮
        row2 = QHBoxLayout()
        row2.setSpacing(4)
        dur = float(item.get("dur") or 0.0)
        d = CaptionLabel(fmt_time(dur) if dur > 0 else "—", self)
        d.setStyleSheet("color:%s;" % TH.t("text_dim"))
        row2.addWidget(d)
        kind = "BGM" if item.get("kind") == "bgm" else "SFX"
        k = CaptionLabel(kind, self)
        k.setStyleSheet("color:%s;" % TH.t("accent"))
        row2.addWidget(k)
        row2.addStretch(1)
        btn_add = ToolButton(self)
        btn_add.setIcon(FluentIcon.ADD.icon())
        btn_add.setFixedSize(24, 22)
        btn_add.setToolTip("加入音频轨")
        btn_add.clicked.connect(self._add)
        row2.addWidget(btn_add)
        lay.addLayout(row2)

    def _preview(self):
        if self.on_preview:
            self.on_preview(self)

    def _add(self):
        if self.on_add:
            self.on_add(self)

    def set_playing(self, playing):
        """试听状态换个图标，用户能看出哪条在响。"""
        self.btn_play.setIcon(
            (FluentIcon.PAUSE if playing else FluentIcon.PLAY).icon())

    def mouseDoubleClickEvent(self, ev):
        if self.on_add:
            self.on_add(self)
        super().mouseDoubleClickEvent(ev)


class _FitScroll(ScrollArea):
    """把内部面板高度贴合视口的滚动容器。

    为什么需要：qfluentwidgets 的 ScrollArea 即便设了 widgetResizable=True，
    也不会把内部 widget 从它自己的 sizeHint 往下压（实测面板 465px、视口
    368px 时仍保持 465px，直接出滚动条），于是窗口够高时本可整屏显示的
    面板也白留一条滚动条。这里在 resize 时按「视口高 vs 布局最小高取大」
    主动 resize 内部 widget：够高就压到视口（不出滚动条），不够高就保持
    最小高（出滚动条）——两种情况都不会出现控件互相压叠。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fitting = False

    def resizeEvent(self, e):
        super().resizeEvent(e)
        w = self.widget()
        if self._fitting or w is None or not self.widgetResizable():
            return
        self._fitting = True
        try:
            vp = self.viewport().size()
            need = 0
            lay = w.layout()
            if lay is not None:
                with contextlib.suppress(Exception):
                    need = lay.minimumSize().height()
            w.resize(vp.width(), max(vp.height(), need))
        finally:
            self._fitting = False


class _FlowHost(QWidget):
    """FlowLayout 的宿主：尺寸变化时把「铺满宽度」的分组卡重新拉齐。

    为什么需要：分组标题卡（角色/作者/音频组/背景分类/特效分类）原来
    写死 300px 宽，左边加了来源树后内容区只剩 ~250px，卡片溢出，
    右边的「91 套」被滚动条压住（用户实报）。

    FlowLayout 不会拉伸子控件，所以得在 resize 时主动 setFixedWidth。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cards = []

    def register_card(self, card):
        """登记一张需要跟随宽度的卡。"""
        if card is None:
            return
        self._cards.append(card)
        with contextlib.suppress(Exception):
            card.attach_host(self)
        self.sync_cards()

    def clear_cards(self):
        self._cards = []

    def sync_cards(self):
        w = self.width()
        if w <= 0:
            return
        for c in self._cards:
            with contextlib.suppress(Exception):
                c.sync_width()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.sync_cards()


class _FullWidthCard(CardWidget):
    """铺满内容区宽度的分组标题卡（角色/作者/音频组/背景分类/特效分类）。

    v3.6.6：以前这些卡是**写死 300px** 的（那时候左栏就是 300 宽）。
    左边加了来源树之后内容区只剩 ~250px，写死的宽度就溢出去，
    右边的「91 套」被滚动条压住（用户实报）。
    现在改成跟随内容区宽度自适应。

    实现：FlowLayout 不会给子控件拉伸，所以要在 host 的 resizeEvent
    里统一把这类卡的宽度设成 host 的可用宽度。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._host = None

    def attach_host(self, host):
        """记住承载它的 FlowLayout host（用于算可用宽度）。"""
        self._host = host

    def sync_width(self):
        """把宽度同步成 host 的可用宽度（由 host 的 resizeEvent 驱动）。"""
        h = self._host
        if h is None:
            return
        try:
            w = h.width()
            if w <= 0:
                return
            # 留 2px 余量，避免正好顶到滚动条
            self.setFixedWidth(max(120, w - 2))
        except Exception:
            pass


class _FullWidthRow(QFrame):
    """铺满内容区宽度的一行控件（转场页顶部的「转场时长」）。

    v3.7.11：原来这一行是 `QFrame` + `setFixedWidth(348)` 塞进 FlowLayout 的
    （宽度按「跨两张 168px 卡片」硬算）。滤镜/转场页去掉左侧分类列表后卡片
    区变宽，写死的 348 会独占一行、右边留半行空槽。改成和 `_FullWidthCard`
    同款：宽度跟随 host，整行由 label + 输入框 + 提示组成，不留空位。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._host = None

    def attach_host(self, host):
        self._host = host

    def sync_width(self):
        h = self._host
        if h is None:
            return
        try:
            w = h.width()
            if w <= 0:
                return
            self.setFixedWidth(max(120, w - 2))
        except Exception:
            pass


class _FilterGroupHeader(_FullWidthCard):
    """滤镜页的分组标题条：整行宽、薄、不可点不可拖。

    ## 为什么必须新造一个控件（用户报「目前滤镜未分类」的直接原因）

    原来 `_add_group()` 是拿 `_TemplateCard` 冒充标题的：先
    `setFixedSize(168, 72)`，指望「矮一点就当分隔条」。但
    `_rebuild_filter_cards()` 末尾会调 `_fit_asset_card_widths()`，那里用
    `isinstance(w, _TemplateCard)` 把布局里**所有**卡片收进来统一
    `setFixedSize(w, 148)` —— 标题被一并同化，实测变成和普通卡完全一样的
    237×148（见 tests/test_filter_ui_groups.py 的几何断言）。

    于是 7 个分组标题看起来就是 7 张卡：同尺寸、同底色、还各带一个
    「应用」按钮。用户的观感自然是「一堆卡平铺，没有分类」。

    这个控件不是 `_TemplateCard`，所以：
      · `_fit_asset_card_widths()` 不会收它 → 高度保住 34/28，不被拉成 148；
      · 没有「应用」按钮、没有 `_drag_payload` → 不会被误当成可拖卡片。
    宽度靠 `_FullWidthCard.sync_width()` + `asset_host.register_card()`
    跟随内容区宽（和 `_RoleHeaderCard` / `_FullWidthRow` 同一套机制），
    实测在 495px 的内容区里占满 493px，真正「通栏不占卡片位」。
    """

    #: 一级（场景/人物/通用）与二级（通用内部的模糊/暗角/…）用不同的
    #: 缩进与字号，让人一眼看出「通用滤镜」下面还有一层。
    INDENT = {1: 12, 2: 30}
    HEIGHT = {1: 34, 2: 28}

    def __init__(self, title, count, hint="", level=1, parent=None):
        super().__init__(parent)
        self.level = int(level)
        self.title = str(title)
        self.count = int(count)
        self.setFixedHeight(self.HEIGHT.get(self.level, 28))
        # 标题只承担「分段」，不该出现手型光标暗示可点
        self.setCursor(Qt.ArrowCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(self.INDENT.get(self.level, 12), 2, 12, 2)
        lay.setSpacing(8)
        name = ("◆ %s（%d）" % (title, count) if self.level == 1
                else "· %s（%d）" % (title, count))
        if self.level == 1:
            self.lbl = StrongBodyLabel(name, self)
            self.lbl.setStyleSheet(
                "color:%s; font-size:13px; border:none;" % TH.t("text_hi"))
        else:
            self.lbl = BodyLabel(name, self)
            self.lbl.setStyleSheet(
                "color:%s; font-size:12px; border:none;" % TH.t("text_dim"))
        lay.addWidget(self.lbl, 1)
        if hint:
            cap = CaptionLabel(hint, self)
            cap.setStyleSheet(
                "color:%s; font-size:11px; border:none;" % TH.t("text_dim"))
            lay.addWidget(cap)
        if self.level == 1:
            # 一级标题下压一条细线，把「上一组的卡片」和「这一组的标题」
            # 在视觉上切开 —— 只靠加粗字形，在满屏卡片里还是不够明显。
            # ★ 不要写死 rgba(255,255,255,0.10)：那是深色主题下才可见的
            # 白线，浅色主题（text_bg 是白的）上等于透明，分隔效果直接消失。
            # 用主题的 panel_border，两套主题下都是「比底色深一点」的线。
            self.setStyleSheet(
                "_FilterGroupHeader{border:none;"
                "border-bottom:1px solid %s;}" % TH.t("panel_border"))


class _RoleHeaderCard(_FullWidthCard):
    """角色页的角色标题卡：中文名 + 模型数，点击展开/收起该角色的模型。"""

    def __init__(self, role, expanded=False, on_toggle=None, parent=None):
        super().__init__(parent)
        self.role = role
        self.on_toggle = on_toggle
        self.setFixedHeight(52)
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(6)
        arrow = "▾" if expanded else "▸"
        self.lbl = StrongBodyLabel("%s %s" % (arrow, role["cn"]), self)
        self.lbl.setStyleSheet("color:%s;" % TH.t("text_hi"))
        lay.addWidget(self.lbl, 1)
        cap = CaptionLabel("%d 套" % role["count"], self)
        cap.setStyleSheet("color:%s;" % TH.t("text_dim"))
        lay.addWidget(cap)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.on_toggle:
            self.on_toggle(self.role["slug"])
        super().mousePressEvent(e)


class _AuthorHeaderCard(_FullWidthCard):
    """角色页的第二级标题卡：改模作者 + 该作者在本角色下的模型数。

    用户要求「父分类用角色名，子分类用改模作者」——角色展开后先看到作者
    分组，再点作者展开它的模型。比角色标题卡缩进一级，层级一眼看得出来。
    """

    INDENT = 18

    def __init__(self, author, count, expanded=False, on_toggle=None,
                 parent=None):
        super().__init__(parent)
        self.author = author
        self.on_toggle = on_toggle
        self.setFixedHeight(40)
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10 + self.INDENT, 4, 10, 4)
        lay.setSpacing(6)
        arrow = "▾" if expanded else "▸"
        self.lbl = BodyLabel("%s %s" % (arrow, CL.author_label(author)), self)
        self.lbl.setStyleSheet("color:%s; font-size:12px;" % TH.t("text_hi"))
        lay.addWidget(self.lbl, 1)
        cap = CaptionLabel("%d 套" % count, self)
        cap.setStyleSheet("color:%s; font-size:11px;" % TH.t("text_dim"))
        lay.addWidget(cap)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.on_toggle:
            self.on_toggle(self.author)
        super().mousePressEvent(e)


class _AudioGroupCard(_FullWidthCard):
    """音频页的分组标题卡：组名 + 条数，点击展开/收起该组。"""

    def __init__(self, group, expanded=False, on_toggle=None, parent=None):
        super().__init__(parent)
        self.group = group
        self.on_toggle = on_toggle
        self.setFixedHeight(46)
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 5, 10, 5)
        lay.setSpacing(6)
        arrow = "▾" if expanded else "▸"
        self.lbl = StrongBodyLabel("%s %s" % (arrow, group["name"]), self)
        self.lbl.setStyleSheet("color:%s;" % TH.t("text_hi"))
        lay.addWidget(self.lbl, 1)
        cap = CaptionLabel("%d 条" % len(group["items"]), self)
        cap.setStyleSheet("color:%s;" % TH.t("text_dim"))
        lay.addWidget(cap)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.on_toggle:
            self.on_toggle(self.group["id"])
        super().mousePressEvent(e)


class _MarqueeLabel(QWidget):
    """单行文字：放得下就静态显示；放不下且鼠标悬停时横向滚动。

    需求池第3条：「这个改模人信息显示不全，改成鼠标挪上去时文字滚动展示，
    鼠标移开停止动效」。
    """

    SPEED = 2          # 每次步进像素
    INTERVAL = 50      # 步进间隔 ms
    PAUSE_MS = 900     # 到尾部停一下再回卷

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self._text = str(text or "")
        self._offset = 0
        self._timer = None
        self._hover = False
        self._pause_left = 0
        f = self.font()
        f.setPixelSize(10)
        self.setFont(f)
        self.setMouseTracking(True)
        self.setMinimumHeight(16)
        self.setToolTip(self._text)

    def setText(self, text):
        self._text = str(text or "")
        self._offset = 0
        self.setToolTip(self._text)
        self.update()

    def text(self):
        return self._text

    def _text_w(self):
        fm = self.fontMetrics()
        return fm.horizontalAdvance(self._text)

    def _needs_scroll(self):
        return self._text_w() > self.width() - 2

    def enterEvent(self, e):
        self._hover = True
        if self._needs_scroll():
            self._start()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self._stop()
        self._offset = 0
        self.update()
        super().leaveEvent(e)

    def _start(self):
        if self._timer is None:
            from PySide6.QtCore import QTimer
            self._timer = QTimer(self)
            self._timer.timeout.connect(self._tick)
        self._pause_left = self.PAUSE_MS
        self._timer.start(self.INTERVAL)

    def _stop(self):
        if self._timer is not None:
            self._timer.stop()

    def _tick(self):
        if not self._hover:
            self._stop()
            return
        gap = 24                      # 尾部留白，回卷更自然
        limit = self._text_w() - max(1, self.width() - 2) + gap
        if limit <= 0:
            self._stop()
            return
        if self._offset >= limit:
            if self._pause_left > 0:
                self._pause_left -= self.INTERVAL
            else:
                self._offset = 0
                self._pause_left = self.PAUSE_MS
        else:
            self._offset += self.SPEED
        self.update()

    def resizeEvent(self, e):
        if not self._needs_scroll():
            self._stop()
            self._offset = 0
        super().resizeEvent(e)

    def paintEvent(self, e):
        from PySide6.QtGui import QPainter
        from PySide6.QtCore import Qt as _Qt
        p = QPainter(self)
        p.setPen(self.palette().color(self.foregroundRole()))
        p.setFont(self.font())
        fm = p.fontMetrics()
        y = (self.height() + fm.ascent() - fm.descent()) // 2
        if self._needs_scroll() and self._offset > 0:
            p.drawText(-self._offset, y, self._text)
        else:
            avail = self.width() - 2
            txt = fm.elidedText(self._text, _Qt.ElideRight, avail)
            p.drawText(0, y, txt)
        p.end()


class _ModelCard(CardWidget):
    """角色页的单个模型卡：缩略图 + 服装名 + 上轨。

    作者已经作为上一级分组标题显示，这里名字只留服装名，避免
    「长崎素世·Mujica演出服（北极暖水港）」在作者组里重复一遍。
    """

    def __init__(self, model, thumb_qpixmap=None, on_add=None, parent=None,
                 show_author=False, on_add_persona=None):
        super().__init__(parent)
        self.model = model
        self.on_add = on_add
        self.on_add_persona = on_add_persona
        self.setFixedSize(124, 150)
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(5, 5, 5, 5)
        lay.setSpacing(3)
        self.img = QLabel(self)
        self.img.setFixedSize(112, 96)
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setStyleSheet("background:%s;border-radius:4px;"
                               % TH.t("thumb_bg"))
        if thumb_qpixmap is not None and not thumb_qpixmap.isNull():
            self.img.setPixmap(thumb_qpixmap.scaled(
                self.img.size(), Qt.KeepAspectRatio,
                Qt.SmoothTransformation))
        else:
            self.img.setText(model["slug"][:4])
        lay.addWidget(self.img)
        # 作者已在上一级分组标题里显示，默认只留服装名
        if show_author:
            txt = CL.display_name(model)
        else:
            txt = str(model.get("costume") or model.get("name") or "")
        # 需求池第3条：名字太长显示不全 -> 悬停时横向滚动
        t = _MarqueeLabel(txt, self)
        t.setStyleSheet("color:%s;background:transparent;" % TH.t("text"))
        lay.addWidget(t)
        self.name_lbl = t
        # 两个上轨按钮：+ 加入默认轨（既有行为），人格 加入独立新轨
        btn_row = QWidget(self)
        br = QHBoxLayout(btn_row)
        br.setContentsMargins(0, 0, 0, 0)
        br.setSpacing(2)
        self.btn_add = ToolButton(self)
        self.btn_add.setIcon(FluentIcon.ADD.icon())
        self.btn_add.setFixedSize(22, 18)
        self.btn_add.setToolTip("加入时间轴（默认轨）")
        self.btn_add.clicked.connect(self._add)
        br.addWidget(self.btn_add)
        self.btn_persona = ToolButton(self)
        self.btn_persona.setIcon(FluentIcon.COPY.icon())
        self.btn_persona.setFixedSize(22, 18)
        self.btn_persona.setToolTip("作为新人格加入（新建独立时间轴）")
        self.btn_persona.clicked.connect(self._add_persona)
        br.addWidget(self.btn_persona)
        lay.addWidget(btn_row, 0, Qt.AlignRight)

    def _add(self):
        if self.on_add:
            self.on_add(self)

    def _add_persona(self):
        if getattr(self, "on_add_persona", None):
            self.on_add_persona(self)

    def mouseDoubleClickEvent(self, ev):
        if self.on_add:
            self.on_add(self)
        super().mouseDoubleClickEvent(ev)


class _TemplateCard(CardWidget):
    """模板页卡片：标题 + 说明 + 点击触发（A4 模板页）。

    v3.10.3（用户：「使过渡卡片能够拖动，拖动到 clip 上应用于这个 clip」）：
    **支持拖拽**。传 `drag_payload` 后可以按住拖到时间轴的某个 clip 上，
    只作用于那个 clip；不拖而是点「应用」的话仍是老的工程级行为。

    为什么保留点击：点一下作用于全部是既有的、用户已经习惯的行为；
    拖拽是新增的**精细控制**入口，两者并存不冲突。
    """

    # 拖拽用的 MIME 类型（自定义，避免和文件拖放混淆）
    MIME = "application/x-muppet-fx"

    def __init__(self, title, desc, on_click, parent=None,
                 drag_payload=None):
        super().__init__(parent)
        self.on_click = on_click
        self.title = str(title)
        # 非 None 时可拖：payload 是一个 dict（见模块注释）
        self._drag_payload = drag_payload
        self._drag_start = None
        self.setFixedSize(168, 148)
        self.setCursor(Qt.PointingHandCursor)
        if drag_payload is not None:
            self.setToolTip("按住拖到时间轴的某个片段上，只作用于那一段；\n"
                            "直接点「应用」则作用于全部")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)
        t = BodyLabel(title, self)
        t.setStyleSheet("color:%s; font-size:13px;" % TH.t("text_hi"))
        lay.addWidget(t)
        d = CaptionLabel(desc, self)
        d.setWordWrap(True)
        d.setStyleSheet("color:%s; font-size:11px;" % TH.t("text_dim"))
        lay.addWidget(d, 1)
        b = PushButton("应用", self)
        b.setFixedHeight(26)
        b.clicked.connect(self._click)
        lay.addWidget(b)

    def _click(self):
        if self.on_click:
            self.on_click()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            # 有 payload 时先只记起点，等移动超过阈值才判定为拖拽，
            # 否则一次点击会同时触发「应用」和「拖拽」。
            if self._drag_payload is not None:
                self._drag_start = e.position().toPoint()
            else:
                self._click()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        """移动超过 8px 才起拖（避免手一抖就发拖拽）。"""
        if self._drag_payload is None or self._drag_start is None:
            return super().mouseMoveEvent(e)
        if not (e.buttons() & Qt.LeftButton):
            return super().mouseMoveEvent(e)
        d = (e.position().toPoint() - self._drag_start)
        if d.manhattanLength() < 8:
            return super().mouseMoveEvent(e)
        # 起拖
        from PySide6.QtCore import QMimeData
        from PySide6.QtGui import QDrag, QPixmap
        import json as _json
        drag = QDrag(self)
        md = QMimeData()
        md.setData(self.MIME,
                   _json.dumps(self._drag_payload,
                               ensure_ascii=False).encode("utf-8"))
        md.setText(self.title)
        drag.setMimeData(md)
        # 拖影用卡片截图（比默认箭头直观）
        with __import__("contextlib").suppress(Exception):
            pm = self.grab()
            drag.setPixmap(pm.scaled(120, 106,
                                     Qt.KeepAspectRatio,
                                     Qt.SmoothTransformation))
            drag.setHotSpot(pm.rect().center())
        self._drag_start = None
        drag.exec(Qt.CopyAction)

    def mouseReleaseEvent(self, e):
        """没拖动（只是点击）时，释放即应用。"""
        if (self._drag_payload is not None
                and self._drag_start is not None
                and e.button() == Qt.LeftButton):
            self._drag_start = None
            self._click()
        super().mouseReleaseEvent(e)


class _FxRow(CardWidget):
    """已应用效果的一行：名称 + 时刻 + 删除按钮。

    用在工程属性面板的「已应用的滤镜 / 特效」区。
    kind: "effect"（proj["effects"] 里一条指令）/ "filter"（clip 上的滤镜）
    """

    def __init__(self, text, sub="", on_remove=None, parent=None,
                 tooltip="", on_click=None):
        super().__init__(parent)
        self.on_remove = on_remove
        self.on_click = on_click
        if on_click is not None:
            self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(38)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 4, 4)
        lay.setSpacing(4)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        t = CaptionLabel(str(text or ""), self)
        t.setStyleSheet("color:%s;font-size:11px;" % TH.t("text"))
        col.addWidget(t)
        if sub:
            s = CaptionLabel(str(sub), self)
            s.setStyleSheet("color:%s;font-size:9px;" % TH.t("text_dim"))
            col.addWidget(s)
        lay.addLayout(col, 1)
        self.btn_del = ToolButton(self)
        self.btn_del.setIcon(FluentIcon.DELETE.icon())
        self.btn_del.setFixedSize(20, 20)
        self.btn_del.setToolTip("删除这一条")
        self.btn_del.clicked.connect(self._remove)
        lay.addWidget(self.btn_del)
        if tooltip:
            self.setToolTip(tooltip)

    def mousePressEvent(self, ev):
        if self.on_click is not None and ev.button() == Qt.LeftButton:
            pos = ev.position().toPoint() if hasattr(ev, "position") else ev.pos()
            if not self.btn_del.geometry().contains(pos):
                self.on_click()
                ev.accept()
                return
        super().mousePressEvent(ev)

    def _remove(self):
        if self.on_remove:
            self.on_remove()


class _IconPivotItem(QWidget):
    """顶部标签栏的一项：**图标在上、文字在下**（参考产品的媒体面板排版）。

    qfluentwidgets 自带的 Pivot 是纯文字横排、字号 18，没有图标位；
    参考产品那种「图标 + 下方小字」的竖排标签更紧凑、辨识度更高，
    所以自己画一个（点击区 = 整块）。

    图标用 QLabel 承载而不是 ToolButton：ToolButton 的 disabled 态会把
    图标自动灰掉，而这里只需要「图标不吃点击」这一件事。
    """

    clicked = Signal(str)

    def __init__(self, key, text, icon=None, parent=None):
        super().__init__(parent)
        self.key = key
        self.text = text
        self._selected = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedWidth(58)
        self.setFixedHeight(50)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(1)
        lay.setAlignment(Qt.AlignCenter)
        self.icon_lbl = QLabel(self)
        self.icon_lbl.setFixedSize(20, 20)
        self.icon_lbl.setAlignment(Qt.AlignCenter)
        if icon is not None:
            # FluentIcon 是枚举，不是 QIcon —— 要先 .icon() 再取 pixmap
            try:
                qico = icon.icon() if hasattr(icon, "icon") else icon
                pm = qico.pixmap(20, 20)
                if not pm.isNull():
                    self.icon_lbl.setPixmap(pm)
            except Exception:
                pass
        lay.addWidget(self.icon_lbl, 0, Qt.AlignCenter)
        self.lbl = BodyLabel(text, self)
        self.lbl.setAlignment(Qt.AlignCenter)
        self.lbl.setStyleSheet("color:%s; font-size:11px;" % TH.t("text_dim"))
        lay.addWidget(self.lbl)
        self._restyle()

    def _restyle(self):
        c = TH.t("accent") if self._selected else TH.t("text_dim")
        self.lbl.setStyleSheet("color:%s; font-size:11px;" % c)
        # 选中项的图标换成强调色（未选中用原始图标色）
        try:
            self.icon_lbl.setPixmap(self.icon_lbl.pixmap())
        except Exception:
            pass

    def setSelected(self, sel):
        if self._selected == sel:
            return
        self._selected = sel
        self._restyle()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit(self.key)
        super().mousePressEvent(e)


class _IconPivot(QWidget):
    """顶部图标标签栏：等宽平铺，当前项高亮。

    替代 qfluentwidgets 的 Pivot —— 那个不支持图标，且不能与顶部的
    「保存工程 / 导出」按钮并排时保持紧凑。
    """

    currentItemChanged = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = {}
        self._order = []
        self._current = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self._lay = lay

    def addItem(self, key, text, icon=None):
        it = _IconPivotItem(key, text, icon, self)
        it.clicked.connect(self._on_click)
        self._items[key] = it
        self._order.append(key)
        self._lay.addWidget(it)
        return it

    def _on_click(self, key):
        if key == self._current:
            return
        self.setCurrentItem(key)
        self.currentItemChanged.emit(key)

    def setCurrentItem(self, key):
        if key not in self._items:
            return
        if self._current is not None:
            self._items[self._current].setSelected(False)
        self._current = key
        self._items[key].setSelected(True)

    def currentItem(self):
        return self._current


class _TreeItem(QWidget):
    """左侧来源树的一行：名称 + 右侧数量。

    对标参考产品的「媒体」面板左列（本地 / 导入 / 我的预设 / 云素材 /
    素材库 + 其下的分类项）。那条树的语义是**分类导航**：点一项，右边
    内容区只显示这一类的素材。

    这里不做成 QTreeWidget：qfluentwidgets 的树样式要自己写 QSS，
    而分类项要跟右侧卡片同款的圆角/悬停反馈，用自绘的一行更省事也更好看。

    **不画展开箭头**（用户要求去掉）：树项是「切换选中」而不是「展开
    子级」，箭头会让人以为点一下能展开下一层 —— 实际点了只是筛选右边
    的内容，箭头是误导。
    """

    def __init__(self, text, count=None, expanded=False, has_children=False,
                 selected=False, on_click=None, parent=None):
        super().__init__(parent)
        self.text = text
        self.on_click = on_click
        self._selected = selected
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(34)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 2, 8, 2)
        lay.setSpacing(6)
        self.lbl = BodyLabel(str(text), self)
        self.lbl.setStyleSheet(
            "color:%s; font-size:13px; font-weight:%s;"
            % (TH.t("text_hi") if selected else TH.t("text"),
               "600" if selected else "400"))
        lay.addWidget(self.lbl, 1)
        if count is not None:
            cap = CaptionLabel(str(count), self)
            cap.setStyleSheet("color:%s; font-size:11px;" % TH.t("text_dim"))
            lay.addWidget(cap)
        self._restyle()

    def _restyle(self):
        """选中态：淡强调色底 + 圆角（参考产品里选中项是整块高亮）。"""
        if self._selected:
            self.setStyleSheet(
                "QWidget{background:%s;border-radius:6px;}" % TH.t("accent_soft"))
        else:
            self.setStyleSheet("QWidget{background:transparent;}")

    def setSelected(self, sel):
        if self._selected == sel:
            return
        self._selected = sel
        self.lbl.setStyleSheet(
            "color:%s; font-size:13px; font-weight:%s;"
            % (TH.t("text_hi") if sel else TH.t("text"),
               "600" if sel else "400"))
        self._restyle()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.on_click:
            self.on_click(self)
        super().mousePressEvent(e)


class _BgCateCard(_FullWidthCard):
    """背景页的分类标题卡：分类名 + 张数，点击展开/收起（同一时刻一个）。

    与 _FxCateCard 同款交互（用户要求背景「和角色一样分类」）——首屏只
    建分类标题（39 个），点开才解码缩略图，避免一次建 400 张卡卡顿。
    """

    def __init__(self, cat, count, expanded=False, on_toggle=None,
                 parent=None):
        super().__init__(parent)
        self.cat = cat
        self.on_toggle = on_toggle
        self.setFixedHeight(46)
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 5, 10, 5)
        lay.setSpacing(6)
        arrow = "▾" if expanded else "▸"
        lbl = StrongBodyLabel("%s %s" % (arrow, cat), self)
        lbl.setStyleSheet("color:%s;" % TH.t("text_hi"))
        lay.addWidget(lbl, 1)
        cap = CaptionLabel("%d 张" % count, self)
        cap.setStyleSheet("color:%s;" % TH.t("text_dim"))
        lay.addWidget(cap)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.on_toggle:
            self.on_toggle(self.cat)
        super().mousePressEvent(e)


class _BgCard(CardWidget):
    """背景栏的缩略图卡片：点一下=设为当前时刻的背景。

    比素材卡小（背景栏窄）：缩略图 96x54（16:9），名字单行省略。
    """

    def __init__(self, bg, thumb_qpixmap=None, on_click=None, parent=None):
        super().__init__(parent)
        self.bg = bg
        self.on_click = on_click
        self.setFixedSize(108, 92)
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(5, 5, 5, 5)
        lay.setSpacing(2)
        self.img = QLabel(self)
        self.img.setFixedSize(96, 54)
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setStyleSheet("background:%s;border-radius:3px;"
                               % TH.t("thumb_bg"))
        if thumb_qpixmap is not None and not thumb_qpixmap.isNull():
            self.img.setPixmap(thumb_qpixmap)
        else:
            self.img.setText("无图")
        lay.addWidget(self.img)
        name = str(bg.get("name") or os.path.basename(bg.get("full") or ""))
        lbl = CaptionLabel(name, self)
        lbl.setStyleSheet("color:%s;font-size:9px;" % TH.t("text"))
        lbl.setToolTip("%s\n%s" % (name, bg.get("cat") or ""))
        # 单行省略（背景名可能很长）
        with contextlib.suppress(Exception):
            lbl.setText(lbl.fontMetrics().elidedText(
                name, Qt.ElideRight, 96))
        lay.addWidget(lbl)
        self.setToolTip("%s\n分类：%s" % (name, bg.get("cat") or "-"))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.on_click:
            self.on_click(self.bg)
        super().mousePressEvent(e)


class _FxCateCard(_FullWidthCard):
    """特效页的分类标题卡：分类名 + 条数，点击展开/收起（默认收起）。

    206 个特效全展开会建 206 个卡片（实测明显卡顿），所以按分类折叠，
    首屏只建 6 个标题卡。
    """

    def __init__(self, cat, count, expanded=False, on_toggle=None,
                 parent=None):
        super().__init__(parent)
        self.cat = cat
        self.on_toggle = on_toggle
        self.setFixedHeight(46)
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 5, 10, 5)
        lay.setSpacing(6)
        arrow = "▾" if expanded else "▸"
        lbl = StrongBodyLabel("%s %s" % (arrow, cat), self)
        lbl.setStyleSheet("color:%s;" % TH.t("text_hi"))
        lay.addWidget(lbl, 1)
        cap = CaptionLabel("%d 个" % count, self)
        cap.setStyleSheet("color:%s;" % TH.t("text_dim"))
        lay.addWidget(cap)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.on_toggle:
            self.on_toggle(self.cat)
        super().mousePressEvent(e)


class _FxCard(CardWidget):
    """特效卡片：名字 + 一句说明 + 点击插入当前时刻。

    比模板卡窄一点、矮一点（206 个），名字过长用省略号（tooltip 给全文）。
    """

    def __init__(self, eff, on_apply=None, parent=None):
        super().__init__(parent)
        self.eff = eff
        self.on_apply = on_apply
        self.setFixedSize(220, 84)
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(3)
        name = str(eff.get("name") or "")
        # v3.7.12：类型小标原来单独占卡片最底一行，卡片固定高 84、说明文字
        # 又吃 stretch，窄卡/换 DPI 时最后那行只剩几个像素高，「滤镜」被裁成
        # 「滤」。改成和名称同排右对齐：省一行高度，也不会再被压扁。
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(4)
        t = BodyLabel(name, self)
        t.setStyleSheet("color:%s; font-size:12px; font-weight:600;"
                        % TH.t("text_hi"))
        t.setToolTip(name)
        head.addWidget(t, 1)
        # 类型小标（滤镜/镜头/复合），让人一眼知道会改什么
        kind = str(eff.get("kind") or "")
        ktxt = {"transform": "滤镜", "animation": "镜头",
                "combo": "复合"}.get(kind, "")
        if ktxt:
            k = CaptionLabel(ktxt, self)
            k.setStyleSheet("color:%s; font-size:9px;" % TH.t("text_dim"))
            k.setMinimumHeight(14)
            head.addWidget(k, 0, Qt.AlignRight | Qt.AlignVCenter)
        lay.addLayout(head)
        desc = str(eff.get("desc") or "")
        d = CaptionLabel(desc, self)
        d.setWordWrap(True)
        d.setStyleSheet("color:%s; font-size:10px;" % TH.t("text_dim"))
        d.setToolTip(desc)
        lay.addWidget(d, 1)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.on_apply:
            self.on_apply(self.eff)
        super().mousePressEvent(e)


class _RuntimeCard(CardWidget):
    """E2 模板页「WebGAL 运行时」状态卡：状态行 + 在线获取 / 导入压缩包。"""

    def __init__(self, on_online, on_import, parent=None):
        super().__init__(parent)
        self.on_online = on_online
        self.on_import = on_import
        self.setFixedSize(168, 196)
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)
        t = BodyLabel("WebGAL 运行时", self)
        t.setStyleSheet("color:%s; font-size:13px;" % TH.t("text_hi"))
        lay.addWidget(t)
        self.status_lbl = CaptionLabel("检测中…", self)
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color:%s; font-size:11px;" % TH.t("text_dim"))
        lay.addWidget(self.status_lbl, 1)
        b1 = PushButton("在线获取", self)
        b1.setFixedHeight(26)
        b1.clicked.connect(self.on_online)
        lay.addWidget(b1)
        b2 = PushButton("导入压缩包…", self)
        b2.setFixedHeight(26)
        b2.clicked.connect(self.on_import)
        lay.addWidget(b2)
        self.refresh()

    def refresh(self):
        """读 runtime_pack.status() 刷新状态文案（未安装/已装 vX.Y.Z+文件数）。"""
        try:
            import runtime_pack as RP
            st = RP.status()
        except Exception:
            self.status_lbl.setText("运行时不可用")
            return
        if st.get("installed"):
            self.status_lbl.setText("已装 %s\n%d 文件" % (
                st.get("version") or "未知版本", st.get("files", 0)))
        else:
            self.status_lbl.setText("未安装\n导入 zip 即用")


class _FrostBackground(QWidget):
    """磨砂底色层：画主题的窗口渐变（深色主题是纯色）。

    存在的理由：FluentWindow 的 stackedWidget 会把子控件的 QSS 背景
    盖住（实测设了 background 也看不见），自绘 paintEvent 才可靠。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self._grad = None
        self.refresh()

    def refresh(self):
        """按当前主题重建渐变（切主题时调用）。"""
        from PySide6.QtGui import QLinearGradient, QColor
        g = QLinearGradient(0, 0, 1, 1)
        g.setCoordinateMode(QLinearGradient.ObjectBoundingMode)
        if TH.is_light():
            # 冷蓝 → 暖白 → 冷蓝：制造可见的明暗起伏，面板透上来才有层次
            g.setColorAt(0.0, QColor("#a8bcd8"))
            g.setColorAt(0.28, QColor("#d9e4f2"))
            g.setColorAt(0.55, QColor("#c2d1e6"))
            g.setColorAt(0.78, QColor("#e3ebf6"))
            g.setColorAt(1.0, QColor("#b4c6de"))
        else:
            c = TH.qcolor("window_bg")
            g.setColorAt(0.0, c)
            g.setColorAt(1.0, c)
        self._grad = g
        self.update()

    def paintEvent(self, e):
        if self._grad is None:
            self.refresh()
        p = QPainter(self)
        p.fillRect(self.rect(), self._grad)


class _FrostBackground(QWidget):
    """磨砂底色层（保留类名供外部兼容；实际绘制已并入 VideoWorkbench）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self._grad = None
        self.refresh()

    def refresh(self):
        from PySide6.QtGui import QLinearGradient, QColor
        g = QLinearGradient(0, 0, 1, 1)
        g.setCoordinateMode(QLinearGradient.ObjectBoundingMode)
        if TH.is_light():
            g.setColorAt(0.0, QColor("#c9d6e8"))
            g.setColorAt(0.35, QColor("#e2eaf4"))
            g.setColorAt(0.62, QColor("#d6e2f0"))
            g.setColorAt(1.0, QColor("#cfdcee"))
        else:
            c = TH.qcolor("window_bg")
            g.setColorAt(0.0, c)
            g.setColorAt(1.0, c)
        self._grad = g
        self.update()

    def paintEvent(self, e):
        if self._grad is None:
            self.refresh()
        p = QPainter(self)
        p.fillRect(self.rect(), self._grad)


class VideoWorkbench(QWidget):
    """视频编辑工作台。project_dirty_changed(str) 通知外层改标题。"""

    def _frost_tile(self):
        """生成磨砂噪点纹理（64x64，±6 的极轻抖动），缓存复用。

        磨砂质感来自细微噪点，不是渐变 —— 纯渐变看起来只是渐变。
        面板半透明叠上去、噪点透出来，才有磨砂玻璃的观感。
        """
        tile = getattr(self, "_frost_pm", None)
        if (tile is not None
                and getattr(self, "_frost_pm_light", None) == TH.is_light()):
            return tile
        import random
        from PySide6.QtGui import QPixmap, QImage, QColor
        n = 64
        img = QImage(n, n, QImage.Format_ARGB32)
        rnd = random.Random(20261118)      # 固定种子：每次一致，不会闪
        base = 205 if TH.is_light() else 30
        for y in range(n):
            for x in range(n):
                d = rnd.randint(-5, 5)
                v = max(0, min(255, base + d))
                a = 15 if TH.is_light() else 12
                img.setPixelColor(x, y, QColor(v, v, v, a))
        tile = QPixmap.fromImage(img)
        self._frost_pm = tile
        self._frost_pm_light = TH.is_light()
        return tile

    def paintEvent(self, e):
        """自绘磨砂底：主题渐变 + 细微噪点纹理。

        深色主题退化成纯色 + 噪点（暗色下噪点几乎不可见，无副作用）。

        v3.8.2（用户：「这些可以做半透明」，指左素材库/右属性/底时间轴）：
        **开了磨砂壁纸后这层必须是半透明的**，否则它整块铺满窗口、
        把底下 GlassBackdrop 的壁纸全盖掉 —— 面板 QSS 再怎么设 rgba
        也没用（实测三块面板开磨砂后只变 0.84，就是被这一层压住）。
        没开磨砂时保持原样（不透明，零感知）。
        """
        from PySide6.QtGui import QLinearGradient, QColor
        p = QPainter(self)
        glass = TH.glass_backdrop_on()
        # 壁纸可见时的叠加不透明度（与 l2d_rig_qt.Workbench 的 tint 同量级）
        A = 70 if glass else 255
        g = QLinearGradient(0, 0, self.width(), self.height())
        if TH.is_light():
            # 冷白 → 微冷 → 冷白：幅度小但够看见起伏（太深会透成灰玻璃）
            g.setColorAt(0.0, QColor(207, 220, 236, A))
            g.setColorAt(0.28, QColor(238, 243, 249, A))
            g.setColorAt(0.55, QColor(222, 232, 244, A))
            g.setColorAt(0.78, QColor(242, 246, 251, A))
            g.setColorAt(1.0, QColor(213, 225, 239, A))
        else:
            c = TH.qcolor("window_bg")
            c.setAlpha(A)
            g.setColorAt(0.0, c)
            g.setColorAt(1.0, c)
        p.fillRect(self.rect(), g)
        # 噪点纹理平铺：磨砂的"颗粒感"。开了壁纸要按 A 衰减，否则遮回去
        if glass:
            p.setOpacity(A / 255.0)
        p.drawTiledPixmap(self.rect(), self._frost_tile())
        if glass:
            p.setOpacity(1.0)

    def _apply_theme(self):
        """切主题时重刷那些在 setStyleSheet 里写死颜色的部件。"""
        self._frost_pm = None       # 噪点纹理按主题重生成
        with contextlib.suppress(Exception): self.update()
        with contextlib.suppress(Exception):
            global _SPLIT_QSS
            _SPLIT_QSS = _split_qss()
            for sp in (getattr(self, "_hsplit", None),
                       getattr(self, "_vsplit", None)):
                if sp is not None:
                    sp.setStyleSheet(_SPLIT_QSS)
        try:
            # 只让最外层面板带半透明白（磨砂卡片），内层 viewport/host
            # 必须透明：三层都上 0.66 alpha 会叠成纯白，层次全没了。
            qss = ("#assetPanel{background:%s;border-radius:8px;}"
                   "QWidget#videoWorkbenchRoot{background:transparent;}"
                   % TH.t("panel_bg"))
            self._left_panel.setStyleSheet(qss)
            ib = _inner_bg()
            self.asset_scroll.setStyleSheet(
                "QScrollArea{background:%s;border:none;}"
                "QScrollArea::viewport{background:%s;}"
                "QScrollArea > QWidget > QWidget{background:%s;}"
                "QWidget#assetHost{background:%s;}" % (ib, ib, ib, ib))
            self.stage.setStyleSheet("background:%s;border-radius:6px;"
                                     % TH.t("canvas_bg"))
        except Exception:
            pass
        try:
            ib = _inner_bg()
            self._right_panel.setStyleSheet(
                "#propPanel{background:%s;border-radius:8px;}"
                "#propHost{background:%s;}"
                "QScrollArea::viewport{background:%s;}"
                % (TH.t("panel_bg"), ib, ib))
            self._prop_scroll.setStyleSheet(
                "QScrollArea{background:%s;border:none;}"
                "QScrollArea::viewport{background:%s;}"
                "QScrollArea > QWidget > QWidget{background:%s;}"
                % (ib, ib, ib))
        except Exception:
            pass
        for attr, extra in (("workers_hint", " font-size:11px;"),
                            ("anim_hint", " font-size:11px;"),
                            ("est_lbl", " font-size:11px;")):
            w = getattr(self, attr, None)
            if w is not None:
                with contextlib.suppress(Exception):
                    w.setStyleSheet("color:%s;%s" % (TH.t("text_dim"), extra))
        with contextlib.suppress(Exception): self.update()

    def __init__(self, parent=None, proj=None, proj_dir=None):
        super().__init__(parent)
        self.proj = proj or V.new_project()
        self.proj_dir = proj_dir
        with contextlib.suppress(Exception):
            self.timeline.set_proj_dir(self.proj_dir or "")
        with contextlib.suppress(Exception):
            # 2026-12-25（踩坑记录 1.7）：相对 voice.path 的解析基准
            V.set_proj_context(self.proj_dir)
        self.assets = []            # source dict 列表
        self._sel_clip = None       # 选中 clip id
        self._sources = VE.SourceManager()
        self._hist = []
        self._hist_i = -1
        # v3.7.21：未保存脏状态基线。保存/载入后记下工程快照，
        # project_dirty() 用「当前 proj 是否与基线一致」判断，供退出守卫读取。
        self._saved_snapshot = None
        self._t = 0.0
        self._playing = False
        self._tick_busy = False
        self._loading = False       # spin 回填防回环
        self._role_open = None      # 角色页：当前展开的角色 slug（None=全部收起）
        self._author_open = set()   # 角色页：当前展开的作者名集合
        self._author_open_role = None   # 上面这组作者属于哪个角色
        self._audio_open = None     # 音频页：当前展开的分组 id（None=全部收起）
        # v3.6.6：左侧来源树的当前选中项（按页签各记一个）。
        # None = 「全部」，内容区显示该页签的所有分类。
        self._tree_sel = {"media": None, "audio": None, "bg": None,
                          "filter": None, "transition": None, "template": None}
        self._tree_items = {}       # 树项 key -> _TreeItem（用于高亮同步）
        self._audio_player = None   # 素材库试听播放器（QMediaPlayer，懒创建）
        self._audio_out = None      # QAudioOutput
        self._previewing = None     # 正在试听的 _AudioCard（停止时复位图标）
        # 预览混音（用户要求「播放视频预览时要有声音」）
        self._mix_player = None     # 预览音轨播放器
        self._mix_out = None        # 预览音轨输出
        self._mix_file = None       # 混音 wav 路径（缓存）
        self._mix_key = None        # 缓存对应工程指纹
        self._mix_busy = False      # 后台混音中
        self._mix_pending = False   # 混音期间被要求播放（完成后自动起播）
        self._mix_result = None      # 后台混音结果 ("path", fp)

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self._advance)

        # 磨砂底：工作台自己画主题渐变，三栏半透明白面板叠在上面。
        # 不能用 QSS 铺底（FluentWindow 的容器会盖住子控件的 QSS 背景），
        # 自绘 paintEvent 才可靠；也顺带避免 alpha 叠三层变纯白。
        self.setAttribute(Qt.WA_StyledBackground, True)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        # ---------- 顶部 Pivot ----------
        # 磨砂底：整页铺一层主题渐变，三栏面板都是半透明白叠在上面，
        # 渐变从面板底下透出来 → 层次感（纯 Qt 绘制，不依赖 DWM 模糊）
        self.setObjectName("videoWorkbenchRoot")
        self.setStyleSheet(
            "QWidget#videoWorkbenchRoot{background:%s;}" % TH.t("window_bg"))
        self.pivot = _IconPivot(self)
        # 页签：图标 + 文字（参考产品的媒体面板排版）。
        # v3.6.2：去掉「贴纸」（用户要求），「特效」改名并另开页。
        for key, text, ic in [
                ("media", "角色", FluentIcon.PEOPLE),
                ("audio", "音频", FluentIcon.MUSIC),
                ("text", "文本", FluentIcon.DOCUMENT),
                ("bg", "背景", FluentIcon.PHOTO),
                ("filter", "滤镜", FluentIcon.FILTER),
                ("transition", "转场", FluentIcon.PLAY),
                ("template", "特效", FluentIcon.BRUSH)]:
            self.pivot.addItem(key, text, ic)
        self.pivot.setCurrentItem("media")
        self._asset_tab = "media"   # 页签切换记录
        self.pivot.currentItemChanged.connect(self._filter_assets)
        pv = QWidget(self)
        pl = QHBoxLayout(pv)
        pl.setContentsMargins(12, 6, 12, 2)
        pl.addWidget(self.pivot)
        pl.addStretch(1)
        self.act_save = PushButton("保存工程", pv)
        self.act_save.setFixedHeight(30)
        self.act_save.clicked.connect(lambda: self.save_project())
        self.act_export = PrimaryPushButton("导出", pv)
        self.act_export.setIcon(FluentIcon.SEND.icon())
        self.act_export.setFixedHeight(30)
        self.act_export.clicked.connect(self._open_export_dialog)
        pl.addWidget(self.act_save)
        pl.addWidget(self.act_export)

        # ---------- F2-L5（v3.5）：幕 TabBar ----------
        # 多幕工程（v2）才出现；单幕工程（v1）**整行不建**（零 diff）。
        # 一幕一条独立时间轴，切 tab = 切当前幕游标。
        self._act_bar = None
        self._act_tabs = None
        self._cur_aid = None
        self._act_buttons = {}

        # ---------- 中部三列（QSplitter 可拖拽调宽）----------
        hsplit = QSplitter(Qt.Horizontal, self)
        hsplit.setObjectName("wbHSplit")
        hsplit.setChildrenCollapsible(False)
        hsplit.setHandleWidth(6)
        hsplit.setStyleSheet(_SPLIT_QSS)

        # 左：素材库
        left = QFrame(self)
        self._left_panel = left
        left.setObjectName("assetPanel")
        left.setMinimumWidth(SPLIT_H_MIN[0])
        left.setStyleSheet("#assetPanel{background:%s;border-radius:8px;}"
                           % TH.t("panel_bg"))
        ll = QVBoxLayout(left)
        ll.setContentsMargins(10, 10, 10, 10)
        ll.setSpacing(8)
        # v3.6.1：左栏不再放「添加素材文件 / 导入木偶工程」按钮
        # （用户要求去掉）。功能入口移到「文件」菜单，见
        # l2d_rig_qt._build_video_menus。这里保留占位属性，避免
        # _show_script_editor 等旧调用点报 AttributeError。
        self.btn_add_file = None
        self.btn_add_puppet = None

        # ---- v3.6.6：左栏改成「左树 + 右内容」（参考产品媒体面板排版）----
        # 原来是一个滚动流：分类标题卡和素材卡混在一起（角色页先看到
        # 一列「高松灯 91套 / 千早爱音 84套 …」，点开才出模型卡）。
        # 参考产品是**左列分类导航 + 右侧内容**：左树列分类（带数量），
        # 右边只显示选中分类的内容。当前页签不同，左树的分类来源不同
        # （角色页=角色，音频页=音频分组，背景页=背景分类…）。
        self._tree_cols = QWidget(left)
        self._tree_cols.setObjectName("assetCols")
        _cols = QHBoxLayout(self._tree_cols)
        _cols.setContentsMargins(0, 0, 0, 0)
        _cols.setSpacing(0)

        # 左：分类导航树
        self.tree_host = QWidget(self._tree_cols)
        self.tree_host.setObjectName("assetTree")
        self.tree_host.setMinimumWidth(132)
        self.tree_host.setMaximumWidth(190)
        _th = QVBoxLayout(self.tree_host)
        _th.setContentsMargins(0, 0, 0, 0)
        _th.setSpacing(2)
        self.tree_scroll = ScrollArea(self.tree_host)
        self.tree_scroll.setWidgetResizable(True)
        self.tree_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tree_content = QWidget()
        self.tree_content.setObjectName("assetTreeContent")
        self.tree_layout = QVBoxLayout(self.tree_content)
        self.tree_layout.setContentsMargins(4, 2, 4, 2)
        self.tree_layout.setSpacing(1)
        self.tree_layout.addStretch(1)
        _tb = _inner_bg()
        self.tree_scroll.setStyleSheet(
            "QScrollArea{background:transparent;border:none;}"
            "QScrollArea::viewport{background:transparent;}"
            "QScrollArea > QWidget > QWidget{background:transparent;}"
            "QWidget#assetTreeContent{background:transparent;}")
        self.tree_scroll.setWidget(self.tree_content)
        _th.addWidget(self.tree_scroll, 1)
        _cols.addWidget(self.tree_host)

        # 右：内容区（承载原有滚动流 / 剧情编辑器 / 背景面板）
        self._content_host = QWidget(self._tree_cols)
        self._content_host.setObjectName("assetContent")
        _ch = QVBoxLayout(self._content_host)
        _ch.setContentsMargins(8, 0, 0, 0)
        _ch.setSpacing(8)
        # v3.7.11：树列隐藏时（滤镜/转场页）要把左侧 8px 内边距归零，
        # 否则卡片区看着「贴不满」素材面板（见 _rebuild_tree）。
        self._content_lay = _ch
        self._content_margins = (8, 0, 0, 0)
        # 内容区标题行：左边标题、右边「导入模型」（角色页才出现）。
        # 参考产品里标题和动作按钮都在**内容区**，左树只有分类项。
        lh = QHBoxLayout()
        self.asset_header = StrongBodyLabel("素材库", self._content_host)
        lh.addWidget(self.asset_header)
        lh.addStretch(1)
        self.btn_import_model = PushButton("导入模型", self._content_host)
        self.btn_import_model.setToolTip("把模型复制进素材库（分类 / 改模人 / 缩略图）")
        self.btn_import_model.clicked.connect(self._import_model)
        self.btn_import_model.setVisible(False)
        lh.addWidget(self.btn_import_model)
        # v3.8.2：从 Bestdori 一键导入（补角色/动作不再靠手写脚本）
        self.btn_bestdori = PushButton("从 Bestdori 导入", self._content_host)
        self.btn_bestdori.setToolTip(
            "从 Bestdori 拉取角色模型与全部动作/表情（自动补共享包）\n"
            "邦邦 Live2D 素材的非官方来源；需要联网")
        self.btn_bestdori.clicked.connect(self._import_from_bestdori)
        self.btn_bestdori.setVisible(False)
        lh.addWidget(self.btn_bestdori)
        _ch.addLayout(lh)
        _cols.addWidget(self._content_host, 1)
        ll.addWidget(self._tree_cols, 1)

        self.asset_scroll = ScrollArea(self._content_host)
        # v3.6.2：运镜编辑器常驻在特效页左栏顶部（整宽，不流动布局）。
        # 放在 ScrollArea 之前，避免被 FlowLayout 当卡片挤扁；
        # 只在特效页可见，其他页隐藏（_switch_asset_page 里控制）。
        try:
            import camera_editor as CE
            self._cam_panel = CE.CameraPathPanel(self._content_host)
            self._cam_panel.applied.connect(self._apply_camera_path)
            self._cam_panel.preview_sampled.connect(self._on_camera_preview)
            self._cam_panel.preview_reset.connect(self._on_camera_reset)
            # v3.7.12：面板自身最小高（表 150 + 6 个输入 + 两排按钮）在窗口
            # 偏矮时超过左栏可用高度，Qt 会把输入行与按钮行压叠在一起（用户
            # 截图里的重叠就是这么来的）。套一层 ScrollArea：面板保持自然
            # 高度、高度不够时出竖向滚动条，几何上不可能再压叠。
            self._cam_scroll = _FitScroll(self._content_host)
            self._cam_scroll.setWidgetResizable(True)
            self._cam_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self._cam_scroll.setFrameShape(ScrollArea.NoFrame)
            _cb = _inner_bg()
            self._cam_scroll.setStyleSheet(
                "QScrollArea{background:%s;border:none;}"
                "QScrollArea::viewport{background:%s;}"
                "QScrollArea > QWidget > QWidget{background:%s;}"
                % (_cb, _cb, _cb))
            self._cam_scroll.setWidget(self._cam_panel)
            self._cam_scroll.setVisible(False)     # 默认不在特效页
            _ch.addWidget(self._cam_scroll)
        except Exception:
            self._cam_panel = None
            self._cam_scroll = None
        self.asset_scroll.setWidgetResizable(True)
        self.asset_host = _FlowHost()
        # v3.4.7：viewport 默认浅底，深色面板中间露一整块白（属性面板
        # pscroll 修过同款问题，素材库这里漏了）；host 用 objectName 限定，
        # 不用通配选择器，避免盖掉 CardWidget 卡片自绘底色。
        self.asset_host.setObjectName("assetHost")
        # 内层底色按主题：浅色=transparent（避免三层白叠成死白），
        # 深色=panel_bg（深色下透明会露出 Qt 默认白底）
        _ib = _inner_bg()
        self.asset_scroll.setStyleSheet(
            "QScrollArea{background:%s;border:none;}"
            "QScrollArea::viewport{background:%s;}"
            "QScrollArea > QWidget > QWidget{background:%s;}"
            "QWidget#assetHost{background:%s;}" % (_ib, _ib, _ib, _ib))
        self.asset_flow = FlowLayout(self.asset_host, needAni=False)
        self.asset_flow.setContentsMargins(0, 0, 0, 0)
        self.asset_scroll.setWidget(self.asset_host)
        _ch.addWidget(self.asset_scroll, 1)
        self.asset_empty = CaptionLabel("还没有素材\n点上方按钮导入，或双击卡片上轨",
                                        self._content_host)
        self.asset_empty.setAlignment(Qt.AlignCenter)
        _ch.addWidget(self.asset_empty)
        # F1：文本页剧情编辑器常驻（tab 切换只 show/hide，表单内容不丢）
        self.script_editor = ScriptEditor(self, self._content_host)
        _ch.addWidget(self.script_editor, 1)

        # v3.6.2：批量操作工具条（对标对方工具的「批量操作」）。
        # 挂在剧情编辑器**下方**：用户正看着台词表时，一键做批处理。
        # 做成常驻条而不是对话框——这些操作是「跑完看结果、不满意撤销」
        # 的模式，多一层确认反而烦；每次执行都 push_history 可回退。
        try:
            import batch_bar as BB
            self._batch_bar = BB.BatchBar(self._content_host)
            self._batch_bar.run_requested.connect(self._run_batch)
            self._batch_bar.setVisible(False)     # 仅在文本页显示
            _ch.addWidget(self._batch_bar)
        except Exception:
            self._batch_bar = None

        # ---- v3.6.2：背景页签（用户要求「背景放这个分类里面」）----
        # 和其它素材页签并列（角色/音频/背景/特效），切到「背景」页时
        # 显示这个面板、隐藏素材卡片区。不是独立栏——用户明确要页签。
        # 数据 = 素材库 kind=bg（1053 张），点缩略图=换当前时刻的背景。
        self.bg_panel = QWidget(self._content_host)
        self.bg_panel.setObjectName("bgPanel")
        self.bg_panel.setStyleSheet(
            "QWidget#bgPanel{background:transparent;}")
        bl = QVBoxLayout(self.bg_panel)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(6)
        _bgr = QHBoxLayout()
        self.bg_count = CaptionLabel("", self.bg_panel)
        self.bg_count.setStyleSheet("color:%s;" % TH.t("text_dim"))
        _bgr.addWidget(self.bg_count)
        _bgr.addStretch(1)
        bl.addLayout(_bgr)
        # 分类下拉（按目录分组：商店/路边/学校、工作·羽丘/…）
        from qfluentwidgets import ComboBox as _CB
        self.bg_combo = _CB(self.bg_panel)
        self.bg_combo.addItem("全部")
        self.bg_combo.currentIndexChanged.connect(self._rebuild_bg_cards)
        bl.addWidget(self.bg_combo)
        self.bg_scroll = ScrollArea(self.bg_panel)
        self.bg_scroll.setWidgetResizable(True)
        self.bg_host = _FlowHost()
        self.bg_host.setObjectName("bgHost")
        _ibg = _inner_bg()
        self.bg_scroll.setStyleSheet(
            "QScrollArea{background:%s;border:none;}"
            "QScrollArea::viewport{background:%s;}"
            "QScrollArea > QWidget > QWidget{background:%s;}"
            "QWidget#bgHost{background:%s;}" % (_ibg, _ibg, _ibg, _ibg))
        self.bg_flow = FlowLayout(self.bg_host, needAni=False)
        self.bg_flow.setContentsMargins(0, 0, 0, 0)
        self.bg_scroll.setWidget(self.bg_host)
        bl.addWidget(self.bg_scroll, 1)
        self.bg_empty = CaptionLabel(
            "素材库里没有背景图\n（资产管理里确认素材库位置）", self.bg_panel)
        self.bg_empty.setAlignment(Qt.AlignCenter)
        bl.addWidget(self.bg_empty)
        _ch.addWidget(self.bg_panel, 1)
        self.bg_panel.setVisible(False)     # 默认在「角色」页，背景面板隐藏
        self._bg_items = []          # 背景条目缓存（首次展开时读索引）

        hsplit.addWidget(left)

        # 中：预览
        center = QWidget(self)
        self._center_widget = center            # 中央预览容器（供布局恢复引用）
        cl = QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(6)
        # A2：预览画布换成 StageView（可拖拽布置 + 选中联动），最小尺寸不变
        self.stage = StageView(center)
        self.stage.setMinimumSize(320, 180)
        self.stage.setStyleSheet("background:%s;border-radius:6px;"
                                 % TH.t("canvas_bg"))
        self.stage.clip_selected.connect(self._on_stage_select)
        self.stage.layout_changed.connect(self._on_stage_layout_changed)
        self.preview = self.stage          # 兼容旧引用
        # ---- H3（v3.5）：实时预览与 StageView 共存（设计 §5）----
        # QStackedLayout 同位切换：page0=StageView（永远在场，承担全部交互），
        # page1=WebPreviewView（懒创建，W A_TransparentForMouseEvents）。
        # available()==False 时**连开关都不创建**（设计 §2 硬规则 1、3），
        # 既有 UI 测试零 diff。
        self._webview = None
        self._preview_real = False
        self._stack = QStackedLayout()
        self._stack.setContentsMargins(0, 0, 0, 0)
        stack_host = QWidget(center)
        stack_host.setLayout(self._stack)
        self._stack_host = stack_host          # 全屏预览要拿它做宿主
        self._stack.addWidget(self.stage)
        cl.addWidget(stack_host, 1)
        self._preview_badge = None
        self._fs_on = False                    # 全屏预览状态
        self._fs_snapshot = {}                 # 全屏前的可见性快照
        try:
            import webgal_preview as WP
            self._wp = WP
            # v3.5：角标创建条件 = WebEngine 可用 **且** WebGAL 运行时已就位。
            # 只查 available() 会出现「开关常亮但页面空白」（装了 WebEngine
            # 可选件但运行时素材没下载 -> 点开只有 no_runtime 错误页）。
            if self._preview_runtime_ready():
                self._make_preview_badge(stack_host)
        except Exception:
            self._wp = None
        pb = QHBoxLayout()
        self.btn_play = ToolButton(center)
        self.btn_play.setIcon(FluentIcon.PLAY.icon())
        self.btn_play.clicked.connect(self.toggle_play)
        pb.addWidget(self.btn_play)
        self.time_lbl = CaptionLabel("00:00.0 / 00:00.0", center)
        self.time_lbl.setMinimumWidth(120)
        pb.addWidget(self.time_lbl)
        self.sld_pos = ProgressBar(center)      # 兼当进度显示（不可拖）
        self.sld_pos.setFixedHeight(6)
        self.sld_pos.setTextVisible(False)
        self.sld_pos.setRange(0, 1000)
        pb.addWidget(self.sld_pos, 1)
        # 全屏预览按钮（剪映风格）：进入后**主窗口全屏 + 只留预览区**，
        # 左右面板与时间轴隐藏。不做 reparent —— 之前用 setCentralWidget
        # 把宿主搬进独立窗口，QMainWindow 会夺走 stage 的 C++ 所有权，
        # 退出时访问已析构的对象直接崩（实测 libshiboken: already deleted）。
        self.btn_fullscreen = ToolButton(center)
        self.btn_fullscreen.setIcon(FluentIcon.FULL_SCREEN.icon())
        self.btn_fullscreen.setToolTip("全屏预览（ESC 退出）")
        self.btn_fullscreen.clicked.connect(self._toggle_fullscreen_preview)
        pb.addWidget(self.btn_fullscreen)
        cl.addLayout(pb)
        self._transport_bar = pb
        center.setMinimumWidth(SPLIT_H_MIN[1])
        hsplit.addWidget(center)

        # 右：属性
        right = QFrame(self)
        self._right_panel = right
        right.setObjectName("propPanel")
        right.setMinimumWidth(SPLIT_H_MIN[2])
        # F1 修复：内层 host 裸 QWidget 无背景 -> 暗主题下近白底浅灰字对比崩。
        # 给 host 定 objectName + 深色背景，ScrollArea viewport 同色，标签才可见。
        # 半透明白只上最外层 propPanel 一层（内层按主题，见 _inner_bg）
        _pib = _inner_bg()
        right.setStyleSheet(
            "#propPanel{background:%s;border-radius:8px;}"
            "#propHost{background:%s;}"
            "QScrollArea::viewport{background:%s;}"
            % (TH.t("panel_bg"), _pib, _pib))
        # 属性内容放进滚动容器：内容多时面板可被压缩，不把时间轴饿死
        host = QWidget(right)
        host.setObjectName("propHost")
        rl = QVBoxLayout(host)
        _root_rl = rl                # v3.11.9：记住最外层，供分段容器回切用
        rl.setContentsMargins(12, 12, 12, 12)
        rl.setSpacing(8)
        # ★ v3.11.9：右上角属性面板改成「二选一显示」
        #
        # 用户要求：「点击某个 clip 时不再显示全局属性，而是显示这个 clip
        # 的单独属性；点击空白处或未选择任何 clip 时才显示整体属性」
        #
        # 做法：把「工程属性」整段包进 self.proj_props_host，
        #       把「选中片段属性」整段包进 self.clip_props_host，
        #       由 _fill_clip_props() 按是否有选中 clip 切换显隐。
        self.proj_props_host = QWidget(right)
        _pl = QVBoxLayout(self.proj_props_host)
        _pl.setContentsMargins(0, 0, 0, 0)
        _pl.setSpacing(8)
        rl.addWidget(self.proj_props_host)
        rl = _pl                     # 后续 addWidget 全部进容器
        rl.addWidget(StrongBodyLabel("工程属性", right))
        # v3.7.20：分辨率与帧率合并到一行（原来各占一行，右侧面板太高）。
        # 数字控件字体略缩小，让「1920×1080」「30」在一行里不显得拥挤。
        prop_row = QHBoxLayout()
        prop_row.setSpacing(6)
        prop_row.addWidget(CaptionLabel("分辨率", right))
        self.cmb_res = ComboBox(right)
        for r in ("1920×1080", "1080×1920", "1280×720", "720×1280",
                  "1080×1080"):
            self.cmb_res.addItem(r)
        self.cmb_res.currentIndexChanged.connect(self._res_changed)
        # 数字/档位控件字号收小（11px），标签仍是 CaptionLabel 默认大小
        _res_font = QFont(self.cmb_res.font())
        _res_font.setPixelSize(11)
        self.cmb_res.setFont(_res_font)
        self.cmb_res.setFixedHeight(26)   # 与帧率控件等高，保证一行竖直对齐
        prop_row.addWidget(self.cmb_res, 1)
        prop_row.addWidget(CaptionLabel("帧率", right))
        self.spin_fps = TH.fix_spinbox(SpinBox(right))
        self.spin_fps.setRange(1, 120)
        self.spin_fps.setValue(30)
        self.spin_fps.valueChanged.connect(self._fps_changed)
        _fps_font = QFont(self.spin_fps.font())
        _fps_font.setPixelSize(11)
        self.spin_fps.setFont(_fps_font)
        # fix_spinbox 默认 minimumHeight=33，会比 ComboBox 高 4px；
        # 统一压到 26 与分辨率控件等高。
        self.spin_fps.setFixedHeight(26)
        prop_row.addWidget(self.spin_fps, 1)
        rl.addLayout(prop_row)
        self.dur_lbl = CaptionLabel("总时长：00:00.0", right)
        rl.addWidget(self.dur_lbl)

        # ---- v3.6.2：已应用的滤镜 / 特效管理（用户要求「能删除」）----
        # 分两块：
        #   · 特效（proj["effects"]）：按时刻的 setTransform / setTempAnimation，
        #     一个工程可能堆几十条，逐条列出来删
        #   · 滤镜（clip["filter"]）：挂在片段上的调色参数，列「哪个片段带了
        #     滤镜」+ 一键清除
        # 原来只能覆盖不能删：点了滤镜/特效后再想取消，只能撤销，撤销栈一长
        # 就找不回来了。
        _fx_title = QHBoxLayout()
        _fx_title.addWidget(StrongBodyLabel("已应用的滤镜 / 特效", right))
        _fx_title.addStretch(1)
        self.fx_count_lbl = CaptionLabel("", right)
        self.fx_count_lbl.setStyleSheet("color:%s;" % TH.t("text_dim"))
        _fx_title.addWidget(self.fx_count_lbl)
        rl.addLayout(_fx_title)

        self.fx_filter_cb = ComboBox(right)
        self.fx_filter_cb.addItems(["全部", "镜头动画", "滤镜", "聚焦", "虚化", "其他"])
        self.fx_filter_cb.setCurrentIndex(0)
        self.fx_filter_cb.setToolTip("按类型筛选已应用的特效；点击条目可跳转到对应时间")
        self.fx_filter_cb.currentIndexChanged.connect(self._on_fx_filter_changed)
        rl.addWidget(self.fx_filter_cb)

        self.fx_empty_lbl = CaptionLabel("当前工程没有特效，也没有片段带滤镜",
                                         right)
        self.fx_empty_lbl.setStyleSheet("color:%s;font-size:11px;"
                                        % TH.t("text_dim"))
        self.fx_empty_lbl.setWordWrap(True)
        rl.addWidget(self.fx_empty_lbl)

        # 特效列表容器（动态填 _FxRow）
        self.fx_rows_host = QWidget(right)
        self.fx_rows_lay = QVBoxLayout(self.fx_rows_host)
        self.fx_rows_lay.setContentsMargins(0, 0, 0, 0)
        self.fx_rows_lay.setSpacing(3)
        rl.addWidget(self.fx_rows_host)

        # 滤镜列表容器
        self.flt_rows_host = QWidget(right)
        self.flt_rows_lay = QVBoxLayout(self.flt_rows_host)
        self.flt_rows_lay.setContentsMargins(0, 0, 0, 0)
        self.flt_rows_lay.setSpacing(3)
        rl.addWidget(self.flt_rows_host)

        # 批量删除按钮
        _fx_btns = QHBoxLayout()
        self.btn_clear_effects = PushButton("清空所有特效", right)
        # v3.8.0（UI 审计 S4）：setFixedHeight(26) 压扁了自然高度 31px 的按钮，
        # 改最小高度让布局按 sizeHint 分配，空间不足时才回落。
        self.btn_clear_effects.setMinimumHeight(26)
        self.btn_clear_effects.setToolTip(
            "删除当前幕里全部 setTransform / setTempAnimation 特效指令")
        self.btn_clear_effects.clicked.connect(self._clear_all_effects)
        _fx_btns.addWidget(self.btn_clear_effects)
        self.btn_clear_filters = PushButton("清空所有滤镜", right)
        # v3.8.0（UI 审计 S4）：同上，改最小高度避免压扁
        self.btn_clear_filters.setMinimumHeight(26)
        self.btn_clear_filters.setToolTip("删除所有片段上挂的滤镜参数")
        self.btn_clear_filters.clicked.connect(self._clear_all_filters)
        _fx_btns.addWidget(self.btn_clear_filters)
        rl.addLayout(_fx_btns)

        # ── 工程属性容器结束，开始 clip 属性容器 ──
        rl = _root_rl                # 回到最外层布局
        self.clip_props_host = QWidget(right)
        _cl = QVBoxLayout(self.clip_props_host)
        _cl.setContentsMargins(0, 0, 0, 0)
        _cl.setSpacing(8)
        rl.addWidget(self.clip_props_host)
        rl = _cl                     # 后续 addWidget 全部进 clip 容器
        rl.addSpacing(10)
        self.clip_title = StrongBodyLabel("选中片段属性", right)
        rl.addWidget(self.clip_title)
        self.clip_info = CaptionLabel("未选中", right)
        self.clip_info.setWordWrap(True)
        rl.addWidget(self.clip_info)
        for lab in ("start", "in", "dur"):
            row = QHBoxLayout()
            row.addWidget(CaptionLabel({"start": "起点", "in": "素材入点",
                                        "dur": "时长"}[lab], right))
            sp = TH.fix_spinbox(DoubleSpinBox(right))
            sp.setRange(0.0, 600.0)
            sp.setSingleStep(0.1)
            sp.setDecimals(2)
            sp.setSuffix(" s")
            sp.valueChanged.connect(lambda _v, k=lab: self._clip_spin_changed(k))
            setattr(self, "spin_" + lab, sp)
            row.addWidget(sp, 1)
            rl.addLayout(row)

        # ---- 音量组：仅音频/视频片段显示（v3.7.0）----
        # 用户诉求：「选中 bgm 或语音时，编辑工程属性应该可以改声音大小」。
        # 做成滑块 + 数字双控：滑块好拖，数字好精调/回填。
        self.vol_group = StrongBodyLabel("音量", right)
        self.vol_group.setVisible(False)
        rl.addWidget(self.vol_group)
        _vr = QHBoxLayout()
        self.sld_gain = Slider(Qt.Horizontal, right)
        self.sld_gain.setRange(0, 200)          # 0~200% 线性
        self.sld_gain.setValue(100)
        self.sld_gain.valueChanged.connect(self._gain_slider_changed)
        _vr.addWidget(self.sld_gain, 1)
        self.spin_gain = TH.fix_spinbox(DoubleSpinBox(right))
        self.spin_gain.setRange(0.0, 2.0)
        self.spin_gain.setSingleStep(0.05)
        self.spin_gain.setDecimals(2)
        self.spin_gain.setSuffix(" ×")
        self.spin_gain.setValue(1.0)
        self.spin_gain.valueChanged.connect(self._gain_spin_changed)
        _vr.addWidget(self.spin_gain)
        rl.addLayout(_vr)
        _vrb = QHBoxLayout()
        self.btn_gain_reset = PushButton("还原 100%", right)
        self.btn_gain_reset.setFixedHeight(26)
        self.btn_gain_reset.clicked.connect(lambda: self._apply_clip_gain(1.0))
        _vrb.addWidget(self.btn_gain_reset)
        self.btn_gain_mute = PushButton("静音", right)
        self.btn_gain_mute.setFixedHeight(26)
        self.btn_gain_mute.clicked.connect(lambda: self._apply_clip_gain(0.0))
        _vrb.addWidget(self.btn_gain_mute)
        _vrb.addStretch(1)
        self.vol_btns = QWidget(right)
        _vbw = QHBoxLayout(self.vol_btns)
        _vbw.setContentsMargins(0, 0, 0, 0)
        _vbw.addLayout(_vrb)
        self.vol_btns.setVisible(False)
        rl.addWidget(self.vol_btns)

        # ---- 声道（v3.11.2 新增）：仅音频/视频片段显示 ----
        #
        # 用户需求：「给 bgm 和语音 clip 添加音量和声道的片段属性，
        #            同时支持关键帧的平滑切换」
        #
        # 声道用 -100~+100 表达（左 100% ~ 右 100%），内部映射到 -1.0~+1.0。
        # 与音量同一套交互：滑块好拖、数字好精调、◇ 在播放头加关键帧。
        self.pan_group = StrongBodyLabel("声道（左 ← → 右）", right)
        self.pan_group.setVisible(False)
        rl.addWidget(self.pan_group)
        _pr = QHBoxLayout()
        _pr.setSpacing(6)
        self.sld_pan = Slider(Qt.Horizontal, right)
        self.sld_pan.setRange(-100, 100)
        self.sld_pan.setValue(0)
        self.sld_pan.setToolTip(
            "0 = 居中；负值偏左，正值偏右。\n"
            "点右侧 ◇ 可在播放头位置加声道关键帧（平滑移动）。")
        self.sld_pan.valueChanged.connect(self._pan_slider_changed)
        _pr.addWidget(self.sld_pan, 1)
        self.spin_pan = TH.fix_spinbox(SpinBox(right))
        self.spin_pan.setRange(-100, 100)
        self.spin_pan.setSingleStep(5)
        self.spin_pan.setSuffix(" %")
        self.spin_pan.setValue(0)
        self.spin_pan.setFixedWidth(84)
        self.spin_pan.valueChanged.connect(self._pan_spin_changed)
        _pr.addWidget(self.spin_pan)
        # ◇ 声道关键帧
        self.btn_pan_kf = ToolButton(FluentIcon.ADD, right)
        self.btn_pan_kf.setFixedSize(28, 28)
        self.btn_pan_kf.setToolTip(
            "在播放头位置添加/删除**声道**关键帧\n"
            "（至少 2 帧才生效，多帧 = 声音平滑地从一边移到另一边）")
        self.btn_pan_kf.clicked.connect(self._toggle_pan_keyframe)
        _pr.addWidget(self.btn_pan_kf)
        # ◇ 音量关键帧（放在声道行，与音量滑块视觉上同组）
        self.btn_gain_kf = ToolButton(FluentIcon.ADD, right)
        self.btn_gain_kf.setFixedSize(28, 28)
        self.btn_gain_kf.setToolTip(
            "在播放头位置添加/删除**音量**关键帧\n"
            "（至少 2 帧才生效，多帧 = 音量平滑变化）")
        self.btn_gain_kf.clicked.connect(self._toggle_gain_keyframe)
        _pr.addWidget(self.btn_gain_kf)
        rl.addLayout(_pr)
        self.pan_hint = CaptionLabel("", right)
        self.pan_hint.setWordWrap(True)
        self.pan_hint.setVisible(False)
        rl.addWidget(self.pan_hint)

        # ---- 不透明度组（v3.11.10，参考剪映）----
        #
        # 剪映的交互：滑块改「当前时刻」的不透明度；点 ◇ 在播放头位置
        # 加关键帧；有关键帧后拖动滑块改的是当前那个关键帧。
        #
        # 数据：
        #   clip["alpha"]            静态不透明度（无关键帧时用）
        #   clip["alpha_keyframes"]  [{"t": 毫秒, "v": 0~1}, ...]
        # 两者都走 video_model.alpha_at()，导出/预览自动一致。
        self.alpha_group = StrongBodyLabel("不透明度", right)
        self.alpha_group.setVisible(False)
        rl.addWidget(self.alpha_group)
        _ar = QHBoxLayout()
        _ar.setSpacing(6)
        self.sld_alpha = Slider(Qt.Horizontal, right)
        self.sld_alpha.setRange(0, 100)
        self.sld_alpha.setValue(100)
        self.sld_alpha.valueChanged.connect(self._alpha_slider_changed)
        _ar.addWidget(self.sld_alpha, 1)
        self.spin_alpha = TH.fix_spinbox(SpinBox(right))
        self.spin_alpha.setRange(0, 100)
        self.spin_alpha.setSingleStep(5)
        self.spin_alpha.setSuffix(" %")
        self.spin_alpha.setValue(100)
        self.spin_alpha.setFixedWidth(88)
        self.spin_alpha.valueChanged.connect(self._alpha_spin_changed)
        _ar.addWidget(self.spin_alpha)
        # ◇ 关键帧按钮：在播放头处添加/删除
        self.btn_alpha_kf = ToolButton(FluentIcon.ADD, right)
        self.btn_alpha_kf.setFixedSize(28, 28)
        self.btn_alpha_kf.setToolTip(
            "在当前播放头位置添加/删除不透明度关键帧\n"
            "（点一下加，再点一下删；菱形实心 = 此处已有关键帧）")
        self.btn_alpha_kf.clicked.connect(self._toggle_alpha_keyframe)
        _ar.addWidget(self.btn_alpha_kf)
        rl.addLayout(_ar)
        # 关键帧状态提示
        self.alpha_kf_hint = CaptionLabel("", right)
        self.alpha_kf_hint.setWordWrap(True)
        self.alpha_kf_hint.setVisible(False)
        rl.addWidget(self.alpha_kf_hint)
        self.alpha_group.setVisible(False)

        # ---- 布局组：X/Y/Scale/Rot + 六向对齐（A2 StageView）----
        # ---- 跟随前一个片段（v3.11.2，仅人物轨）----
        #
        # 用户需求：「给人物 clip 添加一个'跟随'的开关，默认开启，开启时
        # 该 clip 自动应用前面一个 clip 最后一帧时的位置和大小和 alpha
        # 和滤镜属性。若前面没有 clip，则默认属性」
        #
        # 数据：clip["follow_prev"]，**缺键 = True**（默认开启）。
        # 渲染时由 `video_model.inherited_of()` 现算，不写进 clip 本身 ——
        # 跟随是派生值，写进去之后前驱一改就要同步所有后继，容易漏。
        self.chk_follow = QCheckBox("跟随前一个片段（位置/大小/透明度/滤镜）",
                                    right)
        self.chk_follow.setToolTip(
            "开启时：本片段自动沿用**同一轨道上前一个片段最后一帧**的\n"
            "位置、大小、旋转、不透明度、滤镜。\n\n"
            "前一个片段的这些属性如果有关键帧动画，取的是它**末帧的采样值**，\n"
            "所以换表情/换动作切出来的多个片段能无缝接上。\n\n"
            "前面没有片段时用默认属性（居中、100%、无滤镜）。\n"
            "关闭后本片段用自己的静态值。")
        self.chk_follow.setVisible(False)
        self.chk_follow.stateChanged.connect(self._follow_toggled)
        rl.addWidget(self.chk_follow)

        # ★ v3.11.25：跟随**实际生效值**的提示行
        #
        # 为什么必须加（用户 2026-12-15 报「跟随属性好像没有生效」）：
        #
        # 属性面板的 x/y/scale 显示的是**本片段自己的** layout，而画面
        # 实际用的是 `inherited_of` 算出来的前一段末帧值。两者不同时
        # 面板就在**说谎** —— 用户改了值没反应，就会以为"跟随没生效"。
        #
        # 更糟的情况是两者**恰好相同**（7话 c4_m2 -> c7 就是：
        # 自己的 0.32/0.85 == 前驱末帧 0.32/0.85），此时勾不勾跟随画面
        # 完全一样，用户根本没法判断跟随到底有没有工作。
        #
        # 所以这里明确写出"画面实际用的是哪组值、来自哪个片段"。
        self.lbl_follow_hint = BodyLabel("", right)
        self.lbl_follow_hint.setVisible(False)
        self.lbl_follow_hint.setWordWrap(True)
        with contextlib.suppress(Exception):
            self.lbl_follow_hint.setStyleSheet(
                "color: rgba(255,255,255,0.62); font-size: 11px;")
        rl.addWidget(self.lbl_follow_hint)

        self.lay_group = StrongBodyLabel("布局（舞台）", right)
        self.lay_group.setVisible(False)
        rl.addWidget(self.lay_group)
        for lab, key, rng in (("X", "x", (-0.5, 1.5)), ("Y", "y", (-0.5, 1.5)),
                              ("Scale", "scale", (0.1, 10.0)),
                              ("Rot", "rot", (-180.0, 180.0))):
            row = QHBoxLayout()
            row.addWidget(CaptionLabel(lab, right))
            sp = TH.fix_spinbox(DoubleSpinBox(right))
            sp.setRange(rng[0], rng[1])
            sp.setSingleStep(1.0 if key == "rot" else 0.01)
            sp.setDecimals(1 if key == "rot" else 3)
            sp.setSuffix(" °" if key == "rot" else "")
            sp.valueChanged.connect(lambda _v, k=key: self._layout_spin_changed(k))
            setattr(self, "spin_lay_" + key, sp)
            row.addWidget(sp, 1)
            rl.addLayout(row)
        al = QHBoxLayout()
        for label, (nx, ny) in (("左上", (0.0, 0.0)), ("上", (0.5, 0.0)),
                                ("右上", (1.0, 0.0)), ("左下", (0.0, 1.0)),
                                ("下", (0.5, 1.0)), ("右下", (1.0, 1.0))):
            btn = PushButton(label, right)
            # v3.8.0（UI 审计 S4）：六向对齐按钮原来钉死 28px（自然高度 31）
            btn.setMinimumHeight(28)
            btn.clicked.connect(lambda _=False, a=nx, b=ny: self._align_clip(a, b))
            al.addWidget(btn)
        rl.addLayout(al)

        # ---- 滤镜组（v3.11.1 新增，用户要求「clip 属性里要有滤镜编辑栏」）----
        #
        # 为什么不是一个参数一个滑块：`_FILTER_KEYS` 有 20 个数值键 + 6 个
        # 布尔键，全铺出来要占半屏，而且绝大多数场景只用得上 3~5 个。
        #
        # 这里做成「预设下拉 + 常用参数微调 + 清除」三层：
        #   ① 下拉：直接选场景滤镜/角色滤镜预设（按 clip 类型自动只列适用的那组）
        #   ② 微调：亮度/对比度/饱和度/边缘光 4 个最常用滑块，改动实时写入
        #   ③ 清除：一键回到原片
        #
        # 参数全走 `clip["filter"]`，与拖拽卡片、联动命令完全同一份数据。
        self.fx_group = StrongBodyLabel("滤镜", right)
        self.fx_group.setVisible(False)
        rl.addWidget(self.fx_group)

        _fxr = QHBoxLayout()
        _fxr.setSpacing(6)
        self.cmb_fx = ComboBox(right)
        self.cmb_fx.setToolTip(
            "选择滤镜预设。\n"
            "背景片段只列「场景滤镜」，立绘片段只列「角色滤镜」——\n"
            "两类的参数指向不同层，混用会让观感不对。")
        self.cmb_fx.currentIndexChanged.connect(self._fx_preset_changed)
        _fxr.addWidget(self.cmb_fx, 1)
        self.btn_fx_clear = PushButton("清除", right)
        self.btn_fx_clear.setFixedHeight(26)
        self.btn_fx_clear.setToolTip("移除该片段的滤镜，回到原片观感")
        self.btn_fx_clear.clicked.connect(self._fx_clear)
        _fxr.addWidget(self.btn_fx_clear)
        # ◇ 滤镜关键帧（v3.11.10，参考片有 5 段镜内滤镜渐变）
        self.btn_fx_kf = ToolButton(FluentIcon.ADD, right)
        self.btn_fx_kf.setFixedSize(28, 28)
        self.btn_fx_kf.setToolTip(
            "在播放头位置添加/删除**滤镜**关键帧\n"
            "（至少 2 帧才生效；多帧 = 这段画面的观感平滑变化，\n"
            "  例如「慢慢变暗进黑场」——参考片里 5 段都是这种手法）")
        self.btn_fx_kf.clicked.connect(self._toggle_fx_keyframe)
        _fxr.addWidget(self.btn_fx_kf)
        rl.addLayout(_fxr)

        # ---- 缓动曲线（v3.11.16）：给布局关键帧的每段设速度曲线 ----
        #
        # 布局关键帧原本是纯线性插值，人物平移看起来"匀速滑动"，机械、
        # 没有重量感。这里给一个下拉，选中片段的所有段统一套用。
        #
        # 为什么放在滤镜组下面而不是单独一组：布局关键帧原本没有独立 UI
        # （只能通过 figure.move 命令传），加一整组面板空间代价太大。
        # 这条下拉是「够用就好」的最小接入。
        _ezr = QHBoxLayout()
        _ezr.setSpacing(6)
        self.ease_group = StrongBodyLabel("运动缓动", right)
        self.ease_group.setVisible(False)
        _ezr.addWidget(self.ease_group)
        self.cmb_ease = ComboBox(right)
        self.cmb_ease.setToolTip(
            "给**布局关键帧**的每一段设速度曲线（立绘平移/缩放/旋转）。\n"
            "缺省「线性」= 匀速滑动；easeIn 慢起、easeOut 慢停、\n"
            "easeInOut 两头慢中间快（最常用）、backOut 带惯性过冲。\n"
            "⚠ 过冲/弹跳类会让画面短暂超出目标位置。")
        self._ease_items = []
        try:
            import easing as _EZ
            self.cmb_ease.addItem("（不设 / 线性）")
            self._ease_items.append(None)
            for _n, (_cn, _d) in _EZ.EASES.items():
                self.cmb_ease.addItem("%s  %s" % (_n, _cn))
                self._ease_items.append(_n)
        except Exception:
            self.cmb_ease.addItem("（easing 模块不可用）")
        self.cmb_ease.currentIndexChanged.connect(self._ease_changed)
        _ezr.addWidget(self.cmb_ease, 1)
        self.btn_ease_clear = PushButton("清除", right)
        self.btn_ease_clear.setFixedHeight(26)
        self.btn_ease_clear.setToolTip("清除该片段所有段的缓动（回到线性）")
        self.btn_ease_clear.clicked.connect(self._ease_clear)
        _ezr.addWidget(self.btn_ease_clear)
        self._ease_row = _ezr
        rl.addLayout(_ezr)

        self.ease_hint = CaptionLabel("", right)
        self.ease_hint.setWordWrap(True)
        self.ease_hint.setVisible(False)
        rl.addWidget(self.ease_hint)

        # 常用参数微调（4 个滑块，覆盖 90% 的调需求）
        self.fx_sliders = {}
        for _lab, _key, _lo, _hi, _init in (
                ("亮度", "brightness", 0, 200, 100),
                ("对比度", "contrast", 0, 200, 100),
                ("饱和度", "saturation", 0, 200, 100),
                ("边缘光", "bevel", 0, 200, 0)):
            _row = QHBoxLayout()
            _row.setSpacing(6)
            _row.addWidget(CaptionLabel(_lab, right))
            _sld = Slider(Qt.Horizontal, right)
            _sld.setRange(_lo, _hi)
            _sld.setValue(_init)
            _sld.valueChanged.connect(
                lambda _v, k=_key: self._fx_slider_changed(k))
            setattr(self, "sld_fx_" + _key, _sld)
            _row.addWidget(_sld, 1)
            _sp = TH.fix_spinbox(SpinBox(right))
            _sp.setRange(_lo, _hi)
            _sp.setSuffix(" %")
            _sp.setValue(_init)
            _sp.setFixedWidth(78)
            _sp.valueChanged.connect(
                lambda _v, k=_key: self._fx_spin_changed(k))
            setattr(self, "spin_fx_" + _key, _sp)
            _row.addWidget(_sp)
            self.fx_sliders[_key] = (_sld, _sp)
            rl.addLayout(_row)
            setattr(self, "_fx_row_" + _key, _row)

        # 滤镜摘要（"已应用：火光/爆炸（5 个参数）" / "无滤镜"）
        self.fx_hint = CaptionLabel("", right)
        self.fx_hint.setWordWrap(True)
        self.fx_hint.setVisible(False)
        rl.addWidget(self.fx_hint)

        # ---- puppet 预置动作/表情：下拉 + 预览按钮（C2）----
        self.act_group = StrongBodyLabel("预置动作 / 表情", right)
        self.act_group.setVisible(False)
        rl.addWidget(self.act_group)
        ar = QHBoxLayout()
        self._motion_ids = [mid for mid, _ in self._preset_choices("motion")]
        self.cmb_motion = ComboBox(right)
        for _mid, name in self._preset_choices("motion"):
            self.cmb_motion.addItem(name)
        self.cmb_motion.currentIndexChanged.connect(self._motion_changed)
        ar.addWidget(self.cmb_motion, 1)
        self._expression_ids = [eid for eid, _ in self._preset_choices("expression")]
        self.cmb_expr = ComboBox(right)
        for _eid, name in self._preset_choices("expression"):
            self.cmb_expr.addItem(name)
        self.cmb_expr.currentIndexChanged.connect(self._expression_changed)
        ar.addWidget(self.cmb_expr, 1)
        self.btn_play_clip = ToolButton(right)
        self.btn_play_clip.setIcon(FluentIcon.PLAY.icon())
        self.btn_play_clip.setToolTip("在该片段起点预览")
        self.btn_play_clip.clicked.connect(self._play_clip_preview)
        ar.addWidget(self.btn_play_clip)
        rl.addLayout(ar)

        self.btn_del_clip = PushButton("删除选中片段", right)
        self.btn_del_clip.clicked.connect(self._delete_selected)
        rl.addWidget(self.btn_del_clip)
        rl.addStretch(1)
        self._prop_scroll = pscroll = ScrollArea(right)
        pscroll.setWidgetResizable(True)
        # 内层底色按主题（同素材库）
        _ib2 = _inner_bg()
        pscroll.setStyleSheet(
            "QScrollArea{background:%s;border:none;}"
            "QScrollArea::viewport{background:%s;}"
            "QScrollArea > QWidget > QWidget{background:%s;}"
            % (_ib2, _ib2, _ib2))
        pscroll.setWidget(host)
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(0, 0, 0, 0)
        rlay.addWidget(pscroll)
        hsplit.addWidget(right)
        hsplit.setStretchFactor(0, 0)
        hsplit.setStretchFactor(1, 2)      # 预览列 stretch 最大
        hsplit.setStretchFactor(2, 0)
        hsplit.setSizes(SPLIT_H_DEFAULT)
        self._hsplit = hsplit

        # ---------- 顶部区域（pv + 幕条 + 三列 splitter）----------
        top = QWidget(self)
        tv = QVBoxLayout(top)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(0)
        tv.addWidget(pv)
        # F2-L5：幕 TabBar 的宿主（多幕时才建并插入）
        self._act_bar_host = QWidget(self)
        self._act_bar_layout = QHBoxLayout(self._act_bar_host)
        self._act_bar_layout.setContentsMargins(12, 2, 12, 2)
        self._act_bar_layout.setSpacing(6)
        self._act_bar_host.setVisible(False)
        tv.addWidget(self._act_bar_host)
        tv.addWidget(hsplit, 1)

        # ---------- 底部：clip 时间轴 ----------
        import clip_timeline as CT
        self.timeline = CT.ClipTimelinePanel(self, wb=self)
        self.timeline.seeked.connect(self.seek)
        self.timeline.selection_changed.connect(self._on_selection)
        # ★ v3.11.16：时间轴上点了不透明度关键帧圆点
        self.timeline.kf_selected.connect(self._on_alpha_kf_selected)
        # 面板 docstring 约定「任何成功的模型操作后发 edit_committed，
        # 外层负责 push history」——原来只连了 _after_edit（刷新），
        # 时间轴上的拖动/删除/切分**从没进过撤销栈**（撤销会直接跳回
        # 更早的状态）。多选成组编辑一次改一片，这个缺陷会被放大成
        # "删了十几个片段撤销不回来"，所以这里补上 push。
        self.timeline.edit_committed.connect(self._on_timeline_edit)
        self.timeline.setMinimumHeight(SPLIT_V_MIN_TIMELINE)
        # 语音轨读 wav 波形要绝对路径 -> 把工程目录同步给时间轴
        with contextlib.suppress(Exception):
            self.timeline.set_proj_dir(getattr(self, "proj_dir", "") or "")

        # ---------- 垂直 splitter：上方区域 | 时间轴 ----------
        vsplit = QSplitter(Qt.Vertical, self)
        vsplit.setObjectName("wbVSplit")
        vsplit.setChildrenCollapsible(False)
        vsplit.setHandleWidth(6)
        vsplit.setStyleSheet(_SPLIT_QSS)
        vsplit.addWidget(top)
        vsplit.addWidget(self.timeline)
        vsplit.setStretchFactor(0, 3)
        vsplit.setStretchFactor(1, 1)
        vsplit.setSizes(SPLIT_V_DEFAULT)
        self._vsplit = vsplit

        # ---------- splitter 尺寸持久化 ----------
        # QSettings(IniFormat) 在没设 organization 时会退到**当前工作目录**，
        # 把 muppet_workbench.ini 落进安装目录/仓库。这里强制绝对路径：
        # SETTINGS_NAME 是绝对路径（测试用临时 ini）就直接用，否则写到
        # %APPDATA%\MuppetStudio\，不污染应用目录。
        _sname = SETTINGS_NAME
        if os.path.isabs(_sname):
            _settings_path = _sname
        else:
            _base = os.environ.get("APPDATA") or os.path.expanduser("~")
            _settings_path = os.path.join(_base, "MuppetStudio", _sname)
            with contextlib.suppress(Exception):
                os.makedirs(os.path.dirname(_settings_path), exist_ok=True)
        self._settings = QSettings(_settings_path, QSettings.IniFormat)
        hsplit.splitterMoved.connect(lambda *a: self._save_splitter_sizes())
        vsplit.splitterMoved.connect(lambda *a: self._save_splitter_sizes())
        self._restore_splitter_sizes()

        v.addWidget(vsplit)
        _WORKBENCHES.append(self)
        self._apply_theme()
        # 首次渲染左栏：构造时没调过 _rebuild_asset_cards，
        # 否则「角色」页一片空白 + 显示"还没有素材"（用户实报）。
        with contextlib.suppress(Exception): self._rebuild_asset_cards()

        # 快捷键：全部走 shortcut_prefs 登记表（可在「编辑 → 设置…」里改键）。
        # scope="video" 与木偶工程编辑器的 "rig" 分开存 —— 两个窗口各有
        # 自己的 QShortcut，键位允许重复，互不干扰。
        _bind = SP.REGISTRY.bind
        _bind(self, "video", "save", "保存工程", "Ctrl+S",
              self.save_project, group="通用")
        _bind(self, "video", "undo", "撤销", "Ctrl+Z",
              self.undo, group="通用")
        _bind(self, "video", "redo", "重做", "Ctrl+Y",
              self.redo, group="通用")
        _bind(self, "video", "play", "播放 / 暂停", "Space",
              self.toggle_play, group="通用")
        _bind(self, "video", "cmd_palette", "命令面板", "Ctrl+K",
              self._open_cmd_palette, group="通用")
        # v3.5.2：时间轴键盘导航（左右 = ±1 帧；Shift = ±1 秒；Home/End 首尾）
        _bind(self, "video", "seek_left", "上一帧", "Left",
              lambda: self._seek_relative(-1), group="时间轴")
        _bind(self, "video", "seek_right", "下一帧", "Right",
              lambda: self._seek_relative(1), group="时间轴")
        _bind(self, "video", "seek_left_sec", "后退 1 秒", "Shift+Left",
              lambda: self._seek_relative(-1.0, True), group="时间轴")
        _bind(self, "video", "seek_right_sec", "前进 1 秒", "Shift+Right",
              lambda: self._seek_relative(1.0, True), group="时间轴")
        _bind(self, "video", "go_start", "回到开头", "Home",
              lambda: self.seek(0.0), group="时间轴")
        _bind(self, "video", "go_end", "跳到结尾", "End",
              lambda: self.seek(V.project_duration(
                  self.proj, getattr(self, "_cur_aid", None))),
              group="时间轴")

        self._apply_project(None)
        self._seed_history()
        # v3.6.2：工程属性里「已应用的滤镜 / 特效」首屏填充
        with contextlib.suppress(Exception): self._refresh_fx_panel()
        # v3.6.2：背景页签**懒渲染** —— 首次切到「背景」时才读索引建卡
        # （1053 条目建 400 张卡有开销，不该拖慢启动）。这里只清空占位。

    # ================= 命令面板（Ctrl+K） =================
    def _open_cmd_palette(self):
        """打开命令面板。"""
        try:
            import command_palette as CP
        except Exception:
            return
        pal = getattr(self, "_cmd_palette", None)
        if pal is None:
            pal = CP.CommandPalette(self)
            pal.invoked.connect(self._run_command)
            self._cmd_palette = pal
        pal.open_panel(self._cmd_items())

    def _cmd_items(self):
        """命令表：(标题, 提示, 分组, payload, 搜索键)。

        payload 是个可调用对象或元组，_run_command 负责执行。
        素材类命令点完会跳到对应页签/分类 —— 面板不只是"执行动作"，
        也是"定位入口"。

        第 5 项「搜索键」是**去掉前缀的核心词**（如「角色：高松灯」的
        搜索键是「高松灯」）—— 匹配时用它，前缀不参与，否则搜「gsd」
        会被「模型：」这类前缀的拼音首字母干扰。
        """
        items = []

        def add(title, hint, group, fn, key=None):
            items.append((title, hint, group, fn, key if key else title))

        # ---- 工程动作 ----
        add("保存工程", "Ctrl+S", "工程", self.save_project, "保存")
        add("导出", "导出 WebGAL / 视频", "工程", self._open_export_dialog, "导出")
        add("撤销", "Ctrl+Z", "工程", self.undo, "撤销")
        add("重做", "Ctrl+Y", "工程", self.redo, "重做")
        add("播放 / 暂停", "空格", "工程", self.toggle_play, "播放 暂停")
        add("导入模型", "把模型复制进素材库", "工程", self._import_model, "导入模型")

        # ---- 角色（定位到角色页并选中该角色）----
        try:
            for r in CL.roles():
                def _sel(slug=r["slug"]):
                    self._filter_assets("media")
                    self._tree_sel["media"] = slug
                    self._rebuild_tree()
                    self._rebuild_asset_cards()
                add("角色：%s" % r["cn"], "%d 套" % r["count"], "角色", _sel, r["cn"])
        except Exception:
            pass

        # ---- 滤镜（应用）----
        try:
            import film_filters as FF
            for f in FF.FILM_FILTERS:
                add("滤镜：%s" % f["name"], f.get("desc") or "", "滤镜",
                    (lambda n=f["name"]: self._apply_film_filter(n)), f["name"])
        except Exception:
            pass

        # ---- 转场（应用）----
        try:
            import transitions as TR
            for p in TR.catalog():
                add("转场：%s" % p["name"], p.get("desc") or "", "转场",
                    (lambda n=p["name"]: self._apply_transition(n)), p["name"])
        except Exception:
            pass

        # ---- 演出特效（插入到当前时刻）----
        try:
            import stage_effects as SE
            for cat, _n in SE.CATEGORIES:
                for e in SE.by_category(cat):
                    nm = e.get("name") or ""
                    add("特效：%s" % nm, cat, "特效",
                        (lambda ee=e: self._apply_stage_effect(ee)), nm)
        except Exception:
            pass

        # ---- 氛围光效 ----
        try:
            import light_effects as LE
            for p in LE.LIGHT_PRESETS:
                nm = p["name"]
                add("光效：%s" % nm, p.get("desc") or "", "光效",
                    (lambda pp=p: self._apply_light_preset(
                        {"name": pp["name"], "desc": pp.get("desc") or "",
                         "kind": "transform", "_light": pp})), nm)
        except Exception:
            pass

        # ---- 背景（设为当前时刻背景）----
        try:
            for b in self._load_bg_items():
                nm = b.get("name") or os.path.basename(b["full"])
                add("背景：%s" % nm, b.get("cat") or "", "背景",
                    (lambda bb=b: self._apply_background(bb)), nm)
        except Exception:
            pass

        # ---- 模型（加入时间轴）----
        try:
            for m in CL.all_models():
                nm = CL.display_name(m)
                add("模型：%s" % nm, (m.get("author") or ""), "模型",
                    (lambda mm=m: self._model_to_timeline(
                        _ModelCard(mm, None, parent=self.asset_host))), nm)
        except Exception:
            pass

        return items

    def _run_command(self, payload):
        """执行命令面板选中的条目。"""
        if callable(payload):
            with contextlib.suppress(Exception):
                payload()
        elif isinstance(payload, tuple) and payload:
            fn = payload[0]
            if callable(fn):
                with contextlib.suppress(Exception):
                    fn()

    # ================= splitter 尺寸持久化 =================
    def _save_splitter_sizes(self):
        """拖拽结束（splitterMoved）：把两个 splitter 的尺寸写入 QSettings。"""
        with contextlib.suppress(Exception):
            self._settings.setValue("splitter/horizontal", self._hsplit.sizes())
            self._settings.setValue("splitter/vertical", self._vsplit.sizes())
            self._settings.sync()

    def _restore_splitter_sizes(self):
        """构造时恢复：校验列表长度与正数，否则用默认尺寸。"""
        with contextlib.suppress(Exception):
            hs = self._settings.value("splitter/horizontal")
            if isinstance(hs, (list, tuple)) and len(hs) == 3 \
                    and all(int(v) > 0 for v in hs):
                self._hsplit.setSizes([int(v) for v in hs])
            vs = self._settings.value("splitter/vertical")
            if isinstance(vs, (list, tuple)) and len(vs) == 2 \
                    and all(int(v) > 0 for v in vs):
                self._vsplit.setSizes([int(v) for v in vs])

    # ================= 工程生命周期 =================
    def _refresh_all(self):
        """工程结构/属性变化后的统一刷新：时间轴 + 传输条 + 属性 + 预览。"""
        with contextlib.suppress(Exception): self.timeline.refresh()
        self._update_transport()
        self._fill_clip_props()
        with contextlib.suppress(Exception): self._refresh_fx_panel()
        if not self._playing:
            self.render_frame(self._t)

    def _apply_project(self, _ignored):
        p = self.proj
        self.timeline.set_project(p)
        # F2-L5：载入/新建工程后重幕条（幕数可能变了）
        self._cur_aid = None
        self._refresh_act_bar()
        self.spin_fps.blockSignals(True)
        self.spin_fps.setValue(int(round(p["fps"])))
        self.spin_fps.blockSignals(False)
        self._set_res_combo(p["width"], p["height"])
        self._refresh_all()

    def _set_res_combo(self, w, h):
        want = "%d×%d" % (w, h)
        self.cmb_res.blockSignals(True)
        idx = self.cmb_res.findText(want)
        if idx < 0:
            # ComboBox 只有 insertItem，没有 insertText（用 insertText 会 AttributeError）
            if want not in [self.cmb_res.itemText(i)
                            for i in range(self.cmb_res.count())]:
                self.cmb_res.insertItem(0, want)
            idx = self.cmb_res.findText(want)
        self.cmb_res.setCurrentIndex(idx)
        self.cmb_res.blockSignals(False)

    def _res_changed(self, idx):
        if self._loading:
            return
        txt = self.cmb_res.currentText()
        try:
            w, h = (int(x) for x in txt.split("×"))
        except ValueError:
            return
        self._push_pending()
        self.proj["width"], self.proj["height"] = w, h
        self._refresh_all()

    def _fps_changed(self, v):
        if self._loading:
            return
        self._push_pending()
        self.proj["fps"] = float(v)
        self._set_preview_timer_interval()
        self._refresh_all()

    # ---------- 历史（工程快照栈，先改后推约定同 puppet 工作台） ----------
    def _seed_history(self):
        """载入 / 新建工程后重置历史栈，并**重置 revision**（P0-1 / I4）。

        为什么这里要重置 revision 而不是延续：
            工程 A 的 revision = 100，加载工程 B（也是 100）
            如果延续，Agent 拿着 A 的 100 就能提交到 B。

        重置为 **1** 而不是 0 —— 0 表示「未知」，不能当有效版本参与比较。
        """
        self._hist = [V.clone_project(self.proj)]
        self._hist_i = 0
        # P0-1：换工程 -> revision 从头算
        with contextlib.suppress(Exception):
            import edit_txn as _ET
            _ET.reset_revision(self, 1)
        # v3.7.21：载入/新建工程后，把当前内容设为「已保存基线」。
        # 新建未命名工程（无 proj_dir）也设基线，避免一开窗口就弹退出确认；
        # 真正的「新工程有内容未存」由用户编辑后 push_history 自然变脏。
        self._saved_snapshot = self._proj_signature(self.proj)

    def push_history(self):
        """记录一个撤销点，并**推进工程 revision**（P0-1）。

        ## 为什么这里同时推进 revision

        GPT 审计指出：`bump_revision()` 原来只在 `edit_txn` 内部调用，
        UI 编辑完全不推进。后果不是"多 Agent 才有"的 ——

            T0  Agent 读 revision = 5
            T1  用户拖动 clip（本函数，revision 仍是 5）
            T2  Agent 带 expected_revision=5 提交
            T3  「成功」但用的是 T0 的快照 -> T1 被覆盖

        用户一边看一边改就中招，而且**静默**。

        ## 为什么插在这里是安全的（已实测）

        本函数开头有「内容与栈顶相同就 return」的早退。实测：

            拖动 clip 100 次 + 松开 1 次  -> 入栈 1 次
            拖回起点（内容与栈顶相同）    -> 入栈 0 次
            _push_pending 连发 100 次     -> 入栈 ~99 次（第 1 次早退）

        即 **入栈 <=> 内容真的变了**。所以「入栈即推进 revision」
        不需要额外节流，也不会因为高频拖动刷爆 revision。

        ## 锁定时响亮失败

        `edit_txn.revision_guard` 执行 mutator 期间会置 `_proj_locked`，
        防止 processEvents 把用户事件插进「检查 - 写入」之间。
        此时若走到这里，说明有人绕过约束 —— 拒绝并记 warning，
        而不是静默继续（静默覆盖正是要消灭的东西）。
        """
        if getattr(self, "_proj_locked", False):
            with contextlib.suppress(Exception):
                print("[P0-1] push_history 在 revision_guard 临界区内被调用，"
                      "已拒绝（避免插进检查-写入窗口）")
            return
        snap = V.clone_project(self.proj)
        if self._hist_i >= 0 and json.dumps(self._hist[self._hist_i], sort_keys=True) \
                == json.dumps(snap, sort_keys=True):
            return
        self._hist = self._hist[:self._hist_i + 1]
        self._hist.append(snap)
        if len(self._hist) > 60:
            self._hist.pop(0)
        self._hist_i = len(self._hist) - 1
        # P0-1：内容真的变了 -> 推进 revision
        with contextlib.suppress(Exception):
            import edit_txn as _ET
            _ET.note_mutation(self, "push_history")
        self.project_dirty_changed()     # v3.7.21：刷标题 *（原调 project_dirty()）

    def _push_pending(self):
        """属性面板连续改：先记录当前态再改（撤销能回到改之前）。"""
        self.push_history()

    def undo(self):
        if self._hist_i > 0:
            self._hist_i -= 1
            self._restore_hist()

    def redo(self):
        if self._hist_i < len(self._hist) - 1:
            self._hist_i += 1
            self._restore_hist()

    def _restore_hist(self):
        """撤销/重做：整份工程换回历史快照。

        ★ P0-1：**撤销/重做也必须推进 revision**。

        为什么「换回旧内容」还要 +1：revision 的语义是「这份工程被修改过
        多少次」，不是「内容的等价值」。撤销本身是一次修改。

        如果不推进：用户撤销掉一段内容，Agent 拿着撤销前的 revision 提交，
        会把用户刚撤销的东西又写回来，而且检查会**通过**。

        连续撤销 5 次 -> revision +5，正确（5 次内容变化）。
        撤销到头再按（`_hist_i` 不前进）-> 不调用本函数 -> 不推进，正确。
        """
        self.proj = V.clone_project(self._hist[self._hist_i])
        self._sel_clip = None
        self._pv_l2d_close()
        self._sources.close_all()
        self._loading = True
        self._apply_project(None)
        self._loading = False
        self._refresh_all()
        # P0-1：撤销/重做是一次修改 -> 推进 revision
        with contextlib.suppress(Exception):
            import edit_txn as _ET
            _ET.note_mutation(self, "restore_hist")
        self.project_dirty_changed()     # v3.7.21：撤销/重做后刷标题 *
        _se = getattr(self, "script_editor", None)
        if _se is not None:      # F1：撤销/重做后台词表刷新
            _se.refresh()

    def _proj_signature(self, proj=None):
        """工程内容指纹（排序后 JSON），用于脏判定。"""
        try:
            return json.dumps(proj if proj is not None else self.proj,
                              sort_keys=True, ensure_ascii=False, default=str)
        except Exception:
            return repr(proj if proj is not None else self.proj)

    def project_dirty(self):
        """是否有未保存改动（**返回 bool**，退出守卫读它）。

        v3.7.21 修：原来这个方法没有 return，只调用 project_dirty_changed()
        发标题通知；视频窗 closeEvent 写 `dirty = bool(wb.project_dirty())`
        拿到 bool(None)=False，**守卫从来不触发** —— 用户报「退出时没提醒」。
        现在以「当前工程 != 最近一次保存/载入的快照」判定：
          · 撤销回到保存点会正确判为干净（与主流编辑器一致）
          · 无基线（全新未命名工程且未存过）时，只要 proj 非空就算脏
        同时保留旧的副作用：通知外层刷标题星号。
        """
        base = getattr(self, "_saved_snapshot", None)
        cur = self._proj_signature()
        if base is None:
            # 从未保存过：有实质内容就算脏（空工程不算）
            try:
                dirty = bool(self.proj.get("tracks")) or bool(
                    self.proj.get("dialogue"))
            except Exception:
                dirty = False
        else:
            dirty = (cur != base)
        return dirty

    def project_dirty_changed(self):
        pass  # VideoWindow 覆写（见 _open_video_window 的 set_proj 闭包）

    # ---------- 保存 / 打开 ----------
    def save_project(self, ask=False, force=False):
        """保存工程。

        v3.7.16：**磁盘比内存新时不覆盖**（用户报「project.save 会把内存里
        的旧状态写回磁盘覆盖我的修改」）。典型场景：外部工具/DSH 联动直接
        改了 video_project.json，编辑器里的内存副本还是旧的，一存就把
        外部修改抹掉。
        判定：载入工程时记下磁盘 mtime；保存前再读一次，若比载入时新 ->
        认为磁盘被外部改过，默认**拒绝保存**并提示（force=True 可强存）。
        """
        if ask or not self.proj_dir:
            d = QFileDialog.getExistingDirectory(self, "选择工程目录", PROJ_BASE)
            if not d:
                return False
            self.proj_dir = d
            with contextlib.suppress(Exception):
                self.timeline.set_proj_dir(self.proj_dir or "")
            with contextlib.suppress(Exception):
                V.set_proj_context(self.proj_dir)
        if not force:
            try:
                meta = os.path.join(self.proj_dir, META_NAME)
                disk_mtime = os.path.getmtime(meta) if os.path.isfile(meta) else 0
                loaded_at = float(getattr(self, "_loaded_mtime", 0) or 0)
                if loaded_at and disk_mtime > loaded_at + 0.001:
                    TOAST.toast_warn(
                        self, "磁盘已被外部修改",
                        "video_project.json 在载入后被改过（可能来自 DSH 联动或"
                        "外部工具）。为避免覆盖你的修改，本次**未保存**。\n"
                        "如确认要覆盖，请先「重新载入工程」或用强制保存。",
                        duration=6000)
                    return False
            except Exception:
                pass                        # 检测失败不阻止保存
        try:
            os.makedirs(self.proj_dir, exist_ok=True)
            with open(os.path.join(self.proj_dir, META_NAME), "w",
                      encoding="utf8") as f:
                json.dump(self.proj, f, ensure_ascii=False, indent=1)
            with contextlib.suppress(Exception):
                self._loaded_mtime = os.path.getmtime(
                    os.path.join(self.proj_dir, META_NAME))
            # v3.7.21：保存成功后刷新「已保存基线」，退出守卫据此判干净，
            # 并通知外层刷标题（去掉 *）。
            self._saved_snapshot = self._proj_signature(self.proj)
            self.project_dirty_changed()
            self._record_recent()
            TOAST.toast_ok(self, "已保存", os.path.basename(self.proj_dir), duration=2000)
            # v3.8.3：保存后体检 motion/expression 键。
            # 剧本创作会话实测：把动作名当表情名用（anon/nf01），20 处无效键，
            # 保存不报错、渲染也不报错，直到导出发现表情不对才回头查。
            # 这里**只提示不阻断**（表情选错只是效果不好，不该拦保存）。
            # 用延迟调用：别让体检拖慢「已保存」的反馈。
            with contextlib.suppress(Exception):
                from PySide6.QtCore import QTimer as _QT
                _QT.singleShot(400, self._audit_presets_toast)
            return True
        except Exception as e:
            TOAST.toast_err(self, "保存失败", repr(e), duration=4000)
            return False

    def _audit_presets_toast(self):
        """保存后体检：动作/表情键是否有效 + 时间轴与背景是否对得上。

        v3.8.3。纯提示，不改数据、不阻断保存。

        为什么合在一起做：这两类问题的性质相同 —— **数据合法但内容会错**。
        保存不会失败、导出不会报错，只有看片才发现（立绘不动 / 背景错位）。
        所以都在保存后主动提示一次。

        时间轴校验的定位（剧本创作会话原话）：
        「帮我缩小检查范围，不是完全替代判断。
          能把需要人工看的从 160 句缩到 5 句就够用了。」
        所以这里只报数量与前几处，不做任何自动修正。
        """
        try:
            import video_model as _V
            txt = _V.audit_presets_text(
                self.proj, getattr(self, "_cur_aid", None))
            if txt:
                TOAST.toast_warn(
                    self, "有动作/表情键无效",
                    txt + "\n（不会影响保存，但这些键渲染时会被忽略；"
                          "用 catalog.get 查可用键名）",
                    duration=7000)
        except Exception:
            pass
        # 时间轴 vs 背景
        try:
            import timeline_audit as _TA
            t2 = _TA.audit_timeline_text(
                self.proj, getattr(self, "_cur_aid", None))
            if t2:
                TOAST.toast_warn(
                    self, "时间轴与背景可能不同步",
                    t2 + "\n（只是提示，不影响保存；"
                          "用 project.audit_timeline 看完整清单）",
                    duration=8000)
        except Exception:
            pass

    def save_as(self, path=None):
        """另存为：写 video_project.json -> 切 proj_dir -> _record_recent。

        v3.8.6（DSH 联动反馈 · BUG ①）：
            原来签名是 `save_as(self)` —— **只弹对话框，不收参数**。
            而 `remote_control._cmd_project_save` 写的是
            `wb.save_as(str(args["path"]))`，传了 1 个位置参数，
            直接抛 `TypeError: save_as() takes 1 positional argument
            but 2 were given`。文档 `DSH联动命令参考.md` 又说 path 可用
            —— 文档与实现脱节。

            现在：**给了 path 就用它（不弹框）**，没给才弹对话框。
            这样 DSH/AI 能确定性指定目录，GUI 行为不变。

        path 为目录（不是文件）。若传入的是 `...\\5话\\video_project.json`
        这种带文件名的，也容忍 —— 自动取 dirname。
        """
        p = str(path or "").strip()
        if p:
            # 容忍误传成 json 文件路径
            if os.path.isfile(p) or p.lower().endswith(".json"):
                p = os.path.dirname(p)
            p = os.path.abspath(os.path.normpath(p))
            try:
                os.makedirs(p, exist_ok=True)
            except Exception as e:
                TOAST.toast_warn(self, "另存为失败",
                                 "无法创建目录：%s\n%r" % (p, e),
                                 duration=5000)
                return False
            self.proj_dir = p
            with contextlib.suppress(Exception):
                self.timeline.set_proj_dir(self.proj_dir or "")
            with contextlib.suppress(Exception):
                V.set_proj_context(self.proj_dir)
            # 换目录后「磁盘较新」的基线不再适用：新目录没有旧 mtime，
            # 若不重置会拿上一个工程的 _loaded_mtime 去比，误判为外部改动。
            with contextlib.suppress(Exception):
                self._loaded_mtime = 0.0
            return self.save_project(ask=False, force=True)
        return self.save_project(ask=True)

    def _record_recent(self):
        """把当前视频工程写进最近列表（去重、置顶、剪掉失效条目）。

        2026-11-23 修：原实现直接 items[:100] 落盘，且不校验目录是否存在。
        视频工程动辄几百 MB，一旦目录被删（临时工程、清理、移动）条目会永远
        留在列表里点不开；欢迎页 load_recent 的存活过滤只在读时生效，不会
        回写清理，于是脏条目会一直跟着文件走。
        这里改成写入前先剔除「目录不存在」的条目，上限对齐主模块 RECENT_MAX
        （原来是硬编码 100，和 l2d_rig_qt.RECENT_MAX 两个数字各改各的）。
        """
        try:
            try:
                items = json.load(open(_recent_read(), encoding="utf8"))
                assert isinstance(items, list)
            except Exception:
                items = []

            # 先剔失效条目（目录没了 / 空 dir），顺便把损坏项丢掉
            alive = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                pd = str(it.get("dir") or "")
                if pd and os.path.isdir(pd):
                    alive.append(it)

            d = os.path.normpath(self.proj_dir)
            alive = [it for it in alive
                     if os.path.normpath(it.get("dir", "")) != d]
            alive.insert(0, {"dir": d, "name": os.path.basename(d),
                             "type": "video", "layers": 0})

            try:
                from l2d_rig_qt import RECENT_MAX as _MAX
            except Exception:
                _MAX = 100
            json.dump(alive[:_MAX], open(RECENT_FILE, "w", encoding="utf8"),
                      ensure_ascii=False, indent=2)
        except Exception:
            pass

    @staticmethod
    def is_video_project(d):
        return bool(d) and os.path.isfile(os.path.join(d, META_NAME))

    def load_dir(self, d):
        try:
            obj = json.load(open(os.path.join(d, META_NAME), encoding="utf8"))
        except Exception as e:
            TOAST.toast_err(self, "打开失败", "video_project.json 读取异常：%r" % e, duration=4000)
            return False
        p = V.sanitize_project(obj)
        if p is None:
            TOAST.toast_err(self, "打开失败", "不是合法的视频工程文件", duration=4000)
            return False
        V.normalize_ids(p)
        self._pv_l2d_close()
        self._sources.close_all()
        self.proj = p
        self.proj_dir = d
        with contextlib.suppress(Exception):
            self.timeline.set_proj_dir(self.proj_dir or "")
        with contextlib.suppress(Exception):
            # 2026-12-25（踩坑记录 1.7）：相对 voice.path 的解析基准
            V.set_proj_context(self.proj_dir)
        # v3.7.16：记下载入时的磁盘 mtime —— 保存前据此判断「磁盘是否被外部
        # 改过」，避免把外部修改覆盖掉（见 save_project）
        with contextlib.suppress(Exception):
            self._loaded_mtime = os.path.getmtime(
                os.path.join(d, META_NAME))
        self._sel_clip = None
        self._loading = True
        self._apply_project(None)
        self._loading = False
        self._seed_history()
        self.seek(0.0)
        # v3.7.16：工程加载完成 —— 若 DSH 联动记忆为开，自动把服务接到
        # 本工作台（_dsh_link_resume 在 l2d_rig_qt 里，容错调用避免反向依赖）
        with contextlib.suppress(Exception):
            _win = self.window()
            fn = getattr(_win, "_dsh_link_resume", None)
            if callable(fn):
                QTimer.singleShot(0, _win, fn)
        return True

    # ================= 素材库 =================
    def _add_files(self):
        fs, _ = QFileDialog.getOpenFileNames(
            self, "添加素材（图片/视频/音频）", "",
            "素材文件 (*.png *.jpg *.jpeg *.bmp *.webp *.tga "
            "*.mp4 *.avi *.mov *.mkv *.webm *.mp3 *.wav *.m4a *.aac *.flac);;"
            "所有文件 (*)")
        self._import_paths(fs)

    def _add_puppet(self):
        d = QFileDialog.getExistingDirectory(self, "选择木偶工程目录",
                                             os.path.join(_HERE, "projects"))
        if d:
            self._import_paths([d])

    def _import_paths(self, paths):
        import video_source as VS
        n = 0
        for p in paths:
            try:
                src = VS.probe_source(p)
            except Exception as e:
                TOAST.toast_warn(self, "跳过素材", "%s\n%r" % (os.path.basename(p), e))
                continue
            if any(a["path"] == src["path"] and a["kind"] == src["kind"]
                   for a in self.assets):
                continue
            self.assets.append(src)
            n += 1
        if n:
            TOAST.toast_ok(self, "已导入", "%d 个素材" % n, duration=2000)
        self._rebuild_asset_cards()

    def _thumb(self, src):
        """卡片缩略图：image/puppet/video 首帧。失败返回 None。"""
        try:
            import video_source as VS
            s = VS.open_source(src)
            try:
                arr = s.frame(0.0)
                if arr.ndim == 3 and arr.shape[2] == 4:
                    # v3.4.0：ImageSource 可返回 RGBA（透明底立绘）；
                    # 缩略图把 alpha 合成到中性灰底再走 RGB888
                    a = arr[:, :, 3:4].astype(np.float32) * (1.0 / 255.0)
                    bg = np.full(arr[:, :, :3].shape, 60.0, np.float32)
                    arr = (arr[:, :, :3].astype(np.float32) * a +
                           bg * (1.0 - a)).astype(np.uint8)
                elif arr.ndim == 2:
                    arr = np.dstack([arr] * 3)
                qimg = QImage(np.ascontiguousarray(arr).data, arr.shape[1],
                              arr.shape[0], 3 * arr.shape[1],
                              QImage.Format_RGB888).copy()
                return QPixmap.fromImage(qimg)
            finally:
                s.close()
        except Exception:
            return None

    def _viewport_y_of(self, widget):
        """widget 在滚动视口里的相对 Y（滚动条拉了多少就减多少）。"""
        try:
            sb = self.asset_scroll.verticalScrollBar()
            return widget.y() - sb.value()
        except Exception:
            return None

    def _find_card_widget(self, pred):
        """在 asset_flow 里找第一个满足 pred 的卡片 widget。"""
        with contextlib.suppress(Exception):
            for i in range(self.asset_flow.count()):
                it = self.asset_flow.itemAt(i)
                w = it.widget() if hasattr(it, "widget") else it
                if w is not None and pred(w):
                    return w
        return None

    def _rebuild_keeping(self, keep_pred):
        """重建卡片，并让满足 keep_pred 的那个卡片保持在原视口位置。"""
        from PySide6.QtCore import QTimer
        w0 = self._find_card_widget(keep_pred)
        vy = self._viewport_y_of(w0) if w0 is not None else None
        self._rebuild_asset_cards()
        if vy is None:
            return

        def _fix():
            w1 = self._find_card_widget(keep_pred)
            if w1 is None:
                return
            with contextlib.suppress(Exception):
                sb = self.asset_scroll.verticalScrollBar()
                sb.setValue(max(0, w1.y() - vy))

        QTimer.singleShot(0, _fix)
        QTimer.singleShot(40, _fix)

    # ---------- v3.6.6：左侧来源树（分类导航） ----------
    def _tree_clear(self):
        """清空树内容（保留尾部 stretch）。"""
        while self.tree_layout.count() > 1:
            it = self.tree_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        self._tree_items = {}

    def _tree_add(self, key, text, count=None, has_children=False,
                  expanded=False, on_click=None):
        # 「全部」用特殊 key（它的语义是"不选任何分类" = None）
        sel = self._tree_sel.get(self._asset_tab)
        selected = (sel == key) if key != "__all__" else (sel is None)
        it = _TreeItem(text, count=count, expanded=expanded,
                       has_children=has_children,
                       selected=selected,
                       on_click=on_click, parent=self.tree_content)
        self.tree_layout.insertWidget(self.tree_layout.count() - 1, it)
        self._tree_items[key] = it
        return it

    def _apply_tree_visibility(self):
        """按当前页签决定左侧分类树是否显示（v3.7.11）。

        滤镜页 / 转场页**不显示**分类树：这两页是用户明确要求「只保留
        右侧卡片区」，树列隐藏后内容区随之占满整栏，同时把内容区左侧
        8px 内边距归零，否则看着贴不满。文本页本来就没有分类树，但它的
        表单需要保留原有 8px 内边距，因此不参与归零。其它页签（角色 /
        音频 / 背景 / 特效）原样恢复。

        返回 True 表示本页签没有分类树。
        """
        tab = self._asset_tab
        no_tree = tab in ("text", "filter", "transition")
        wide = tab in ("filter", "transition")
        with contextlib.suppress(Exception):
            self.tree_host.setVisible(not no_tree)
        with contextlib.suppress(Exception):
            m = self._content_margins
            self._content_lay.setContentsMargins(
                0 if wide else m[0], m[1], m[2], m[3])
        # 树列显隐是宽度突变，布局必须重算，否则卡片列数停在旧值
        with contextlib.suppress(Exception):
            self._content_host.updateGeometry()
        with contextlib.suppress(Exception):
            self.asset_flow.invalidate()
        return no_tree

    def _rebuild_tree(self):
        """按当前页签重建左侧分类树。

        树是**导航**，不是分类标题卡的搬家：点一项 = 只看这一类，
        内容区随之过滤。分页签的分类来源不同：
          角色页   -> 角色（高松灯 91套 …）
          音频页   -> 音频分组
          背景页   -> 背景分类
          滤镜/转场/特效 -> 对应预设的分类
        """
        self._tree_clear()
        tab = self._asset_tab
        # v3.7.11：滤镜页 / 转场页**不要**左侧分类列表（用户要求「只保留右侧
        # 卡片区」）——整列隐藏，卡片区占满素材面板整宽；左内边距一并归零，
        # 否则隐藏树列后会留下 8px 空边。文本页本来就没有分类概念（单页表单）。
        _no_tree = self._apply_tree_visibility()
        if tab == "text":
            # 文本页没有分类概念（剧情编辑器是单页表单），树隐藏
            return
        if _no_tree:
            # 分类列表已取消：清掉可能残留的选中项，让卡片全量展示
            # （历史状态 / 命令面板可能留下 filter/transition 的分类键）
            self._tree_sel[tab] = None
            return
        # 顶层「全部」：不选任何分类 = 显示该页签的所有内容
        self._tree_add("__all__", "全部",
                       on_click=lambda _w, s="__all__": self._tree_pick(s))
        if tab == "media":
            roles = CL.roles()
            for r in roles:
                self._tree_add(r["slug"], r["cn"], count=r["count"],
                               has_children=True,
                               expanded=(self._role_open == r["slug"]),
                               on_click=lambda _w, s=r["slug"]: self._tree_pick(s))
        elif tab == "audio":
            for g in AL.groups():
                self._tree_add(g["id"], g["name"], count=len(g["items"]),
                               has_children=True,
                               expanded=(self._audio_open == g["id"]),
                               on_click=lambda _w, s=g["id"]: self._tree_pick(s))
        elif tab == "bg":
            items = self._load_bg_items()
            from collections import Counter, OrderedDict
            groups = OrderedDict()
            for b in items:
                groups.setdefault(b["cat"], []).append(b)
            for cat, arr in sorted(groups.items(), key=lambda kv: -len(kv[1])):
                self._tree_add(cat, cat, count=len(arr), has_children=True,
                               expanded=(getattr(self, "_bg_open", None) == cat),
                               on_click=lambda _w, s=cat: self._tree_pick(s))
        elif tab == "filter":
            # v3.11.1：左侧分类改为「场景滤镜 / 角色滤镜」两组
            # （原来按每条预设名列一遍，20+ 条挤在一起没有分组语义）
            self._filter_tree()
        elif tab == "transition":
            import transitions as TR
            for p in TR.catalog():
                self._tree_add(p["name"], p["name"],
                               on_click=lambda _w, s=p["name"]: self._tree_pick(s))
        elif tab == "template":
            import stage_effects as SE
            with contextlib.suppress(Exception):
                import light_effects as LE
                self._tree_add("氛围光效", "氛围光效", count=len(LE.LIGHT_PRESETS),
                               has_children=True,
                               on_click=lambda _w, s="氛围光效": self._tree_pick(s))
            for cat, n in SE.CATEGORIES:
                self._tree_add(cat, cat, count=n, has_children=True,
                               on_click=lambda _w, s=cat: self._tree_pick(s))

    def _tree_pick(self, key):
        """点树项：选中并切到该分类（再点同一项 = 取消选择，回「全部」）。"""
        cur = self._tree_sel.get(self._asset_tab)
        if key == "__all__":
            new = None
        else:
            new = None if cur == key else key
        # 换角色 => 作者展开状态清零（不同角色的作者分组不同，
        # 沿用旧的会把不相干的作者展开着）
        if self._asset_tab == "media" and new != cur:
            with contextlib.suppress(Exception):
                self._author_open = set()
        self._tree_sel[self._asset_tab] = new
        self._rebuild_tree()
        self._rebuild_asset_cards()

    def _tree_selected(self):
        """当前页签选中的分类（None = 全部）。"""
        return self._tree_sel.get(self._asset_tab)

    def _sync_cam_scroll_min(self, on):
        """把运镜面板的自然高度声明成滚动容器的最小高（仅特效页）。

        为什么需要：QScrollArea 自己的 sizeHint 只有几十像素，放进竖向布局
        后拿不到应得高度——多出来的空间会被可伸缩的特效卡片区吃掉，面板被
        压成 281px 又冒出滚动条，底部「预览 / 重置预览 / 应用到当前时刻」
        还得滚动才能点到。
        注意**不能**用 panel.sizeHint()：QScrollArea 的子 widget 的 sizeHint
        会被当前几何反推（当前 281 就报 281），必须问 layout 的 sizeHint /
        minimumSize；切页当下布局可能还没激活，先 activate() 一次拿到稳定值。
        """
        sc = getattr(self, "_cam_scroll", None)
        p = getattr(self, "_cam_panel", None)
        if sc is None or p is None:
            return
        if not on:
            sc.setMinimumHeight(0)
            return
        lay = p.layout()
        need = 0
        if lay is not None:
            with contextlib.suppress(Exception):
                lay.activate()
                need = max(lay.sizeHint().height(), lay.minimumSize().height())
        if need <= 0:
            need = p.minimumSizeHint().height()
        sc.setMinimumHeight(need + 2)

    # v3.7.20：内容区标题按页签取名。原来每页都叫「素材库」，但滤镜 /
    # 转场 / 特效页根本不是素材库概念（那三页是预设效果，没有「素材」），
    # 显示「素材库」会让用户以为走错页。角色/音频/背景才是真正的素材页。
    _ASSET_TITLES = {
        "media": "素材库", "audio": "素材库", "bg": "素材库",
        "text": "剧情", "filter": "滤镜", "transition": "转场",
        "template": "特效",
    }

    def _set_asset_title(self):
        """按当前页签刷新内容区标题（统一入口，避免散落各 return 分支）。"""
        with contextlib.suppress(Exception):
            self.asset_header.setText(
                self._ASSET_TITLES.get(self._asset_tab, "素材库"))

    def _rebuild_asset_cards(self):
        """重建左栏卡片。

        重建会清空再添加，FlowLayout 高度瞬时归零又恢复，
        QScrollArea 会把滚动条重置到顶部（用户抱怨「展开列表就跳回去」）。
        这里保存重建前的滚动位置，布局稳定后再恢复。
        """
        from PySide6.QtCore import QTimer
        self._set_asset_title()
        try:
            _sb = self.asset_scroll.verticalScrollBar()
            _old_pos = _sb.value()
        except Exception:
            _sb = None
            _old_pos = 0

        # 记住重建前视口顶部是「第几个卡片」—— 展开/收起会改变布局高度，
        # 单纯记像素值会在新布局里指向别的内容（实测偏到 161）。
        _anchor_idx = -1
        _anchor_dy = 0
        if _sb is not None and _old_pos > 0:
            try:
                _y = _old_pos
                _acc = 0
                for _i in range(self.asset_flow.count()):
                    _it = self.asset_flow.itemAt(_i)
                    _w = _it.widget() if hasattr(_it, "widget") else _it
                    if _w is None:
                        continue
                    _h = _w.height() or 60
                    if _acc + _h > _y:
                        _anchor_idx = _i
                        _anchor_dy = _y - _acc
                        break
                    _acc += _h
            except Exception:
                _anchor_idx = -1

        self._rebuild_asset_cards_inner()
        # v3.6.6：树跟着内容一起刷新（分类数量会变：导入模型后套数增加）。
        # 树项只有几十个，重建成本可忽略。
        with contextlib.suppress(Exception):
            self._rebuild_tree()

        if _sb is not None and _old_pos > 0:
            def _restore():
                try:
                    if _anchor_idx >= 0 and _anchor_idx < self.asset_flow.count():
                        # 按「第 N 个卡片」定位：累加它前面各卡高度
                        acc = 0
                        for i in range(_anchor_idx):
                            it = self.asset_flow.itemAt(i)
                            w = it.widget() if hasattr(it, "widget") else it
                            if w is not None:
                                acc += (w.height() or 60)
                        _sb.setValue(max(0, acc - _anchor_dy))
                    else:
                        _sb.setValue(_old_pos)
                except Exception:
                    pass
            QTimer.singleShot(0, _restore)
            QTimer.singleShot(40, _restore)

    def _rebuild_asset_cards_inner(self):
        while self.asset_flow.count():
            it = self.asset_flow.takeAt(0)
            # qfluentwidgets FlowLayout.takeAt 返回的就是 widget 本体（非 QLayoutItem）
            wi = it.widget() if hasattr(it, "widget") else it
            if isinstance(wi, QWidget):
                wi.deleteLater()
        # 旧卡已销毁 -> 清掉登记（否则 host 里攒着失效 widget，
        # 每次 resize 都去 setFixedWidth 一堆已死对象）
        with contextlib.suppress(Exception):
            self.asset_host.clear_cards()
        filt = self._asset_tab
        # 「导入模型」只在角色页可见：统一在这里判定，避免每个 return 分支
        # 各写一遍（漏一个就会出现「音频页也能导入模型」这种怪状态）。
        # **必须在 roles() 判空之前设**：空素材库正是最需要导入入口的时点，
        # 早退分支若跳过了它，用户会对着「没有模型」的提示找不到按钮。
        with contextlib.suppress(Exception):
            self.btn_import_model.setVisible(filt == "media")
        with contextlib.suppress(Exception):
            self.btn_bestdori.setVisible(filt == "media")
        # v3.6.2：运镜编辑器只在特效页出现（其他页它没意义，还占掉半屏）
        # v3.7.12：显隐针对外层的 ScrollArea（_cam_panel 的父级已换）
        # 面板套进 ScrollArea 后，QScrollArea 默认不把内部 widget 的最小宽度
        # 传给上层布局，左栏会缩到 355px——比面板最小宽（514）还窄，横向直接
        # 被裁（「背景（整个舞台）」下拉、精调区右列都会被切）。所以只在
        # 特效页把面板最小宽同步给滚动容器，其它页清零，不影响别的页。
        with contextlib.suppress(Exception):
            if getattr(self, "_cam_scroll", None) is not None:
                on = (filt == "template")
                self._cam_scroll.setVisible(on)
                self._cam_scroll.setMinimumWidth(
                    self._cam_panel.minimumSizeHint().width() if on else 0)
                self._sync_cam_scroll_min(on)
        if filt == "text":
            # F1：文本页 = 剧情编辑器
            self._show_script_editor(True)
            self._show_bg_panel(False)
            return
        self._show_script_editor(False)
        if filt == "bg":
            # v3.6.2：背景页签 —— 切到这一页只显示背景面板
            self._show_bg_panel(True)
            self._rebuild_bg_cards()
            return
        self._show_bg_panel(False)
        if filt == "template":
            # v3.6.2：模板页改成「特效」页 —— 206 个高级演出特效。
            # 原来的新建/演示/导入 WebGAL/运行时四个入口挪到「文件」菜单
            # （用户要求模板换成特效；这些功能本来就该在菜单里）。
            self._rebuild_effect_cards()
            return
        if filt == "media":
            # v3.5.16：媒体页改为「角色」页 —— 按角色分组，展开选模型
            self._rebuild_role_cards()
            return
        if filt == "audio":
            # 音频页 = 素材库音频（用户要求「直接引用包中的，供试听和拖入」）
            self._rebuild_audio_cards()
            return
        if filt == "filter":
            # 滤镜页：列出可用的画面滤镜（此前「特效」页是空的）
            self._rebuild_filter_cards()
            return
        if filt == "transition":
            # 转场页：列出引擎真实支持的转场预设（此前整页是空的）
            self._rebuild_transition_cards()
            return
        for src in self.assets:
            is_audio = src["kind"] == "audio"
            if filt == "media" and is_audio:
                continue
            if filt not in ("audio", "media"):
                continue
            th = self._thumb(src) if src["kind"] in ("image", "video",
                                                     "puppet") else None
            card = _AssetCard(src, th, on_add=self._add_asset_to_timeline,
                              parent=self.asset_host)
            self.asset_flow.addWidget(card)
        self.asset_empty.setVisible(
            not any((self._asset_tab == "media") == (s["kind"] != "audio")
                    for s in self.assets))

    # ---------- 角色页：左树选角色 → 右内容列该角色的模型 ----------
    def _rebuild_role_cards(self):
        """角色页：左树选角色，右内容列该角色名下的模型。

        v3.6.6 改排版（参考产品的媒体面板）：分类（角色）挪到左树，
        内容区不再重复角色标题卡 —— 树里已经写着「高松灯 91」，
        右边再挂一张同样的标题卡纯属重复（用户要求去掉）。
        作者仍作为**分组标题**保留（同一角色下有多个改模作者，不分组
        会认不出哪个模型是谁改的），但**默认收起**：
          · 展开要建该作者名下所有模型卡（高松灯有 91 套 = 97 张卡），
            一次铺开建卡+布局要 600ms+，进页面就卡；
          · 收起时首屏只有几个标题卡，几十毫秒。
        点作者标题卡才展开它那组模型。
        """
        roles = CL.roles()
        if not roles:
            self.asset_empty.setText(
                "素材库里没有模型\n（确认素材库位置：资产管理里可见；也可以直接点右上角「导入模型」）")
            self.asset_empty.setVisible(True)
            return
        sel = self._tree_selected()
        # 树上选的角色已不存在（素材库变了）-> 回到「全部」
        if sel is not None and not any(r["slug"] == sel for r in roles):
            sel = None
            self._tree_sel["media"] = None
        # 「全部」：**只列角色标题卡**，不展开模型。
        # 原来靠「点角色卡展开」避开一次建 447 张卡的卡顿（实测建卡
        # 987ms + 布局 1359ms）；现在分类挪到左树了，但「全部」仍不能
        # 一次铺开全部模型 —— 树里点某个角色才铺那一类。
        if sel is None:
            for r in roles:
                # 角色标题卡变成「入口」：点它 = 在左树里选中该角色
                c = _RoleHeaderCard(
                    r, expanded=True,
                    on_toggle=lambda slug, _r=r: self._tree_pick(slug),
                    parent=self.asset_host)
                self.asset_host.register_card(c)
                self.asset_flow.addWidget(c)
            self.asset_empty.setVisible(False)
            return
        # 选中单个角色：**不再挂角色标题卡**（左树已经写着「高松灯 91」，
        # 右边重复一张纯属冗余 —— 用户要求去掉）。直接从作者分组开始。
        # 按改模作者分组，**默认收起**（见 docstring）
        open_auth = getattr(self, "_author_open", None)
        if open_auth is None:
            open_auth = self._author_open = set()
        for g in CL.authors_of(sel):
            a = g["author"]
            aexp = (a in open_auth)
            c = _AuthorHeaderCard(
                a, len(g["items"]), expanded=aexp,
                on_toggle=lambda au: self._toggle_author(au),
                parent=self.asset_host)
            self.asset_host.register_card(c)
            self.asset_flow.addWidget(c)
            if not aexp:
                continue
            for m in g["items"]:
                pm = self._model_thumb_pixmap(m)
                card = _ModelCard(m, pm, on_add=self._model_to_timeline,
                                  on_add_persona=self._model_to_timeline_persona,
                                  parent=self.asset_host)
                self.asset_flow.addWidget(card)
        self.asset_empty.setVisible(False)

    # ---------- 导入模型（用户需求：命名 / 分类 / 改模人 / 缩略图）----------
    def _import_model(self):
        """打开导入对话框，把模型复制进素材库后刷新角色页。"""
        # 预设分类 = 左树当前选中的角色（v3.6.6：分类入口改成左树了）
        presets = self._tree_sel.get("media") or ""
        dlg = _ImportModelDialog(self, preset_role=presets)
        if not dlg.exec():
            return
        src, slug, author, costume, tmode, tsrc = dlg.values()
        # 名字含 Windows 非法字符时先挡下来（目录名建出来就删不掉）
        if not CL._slug_of(costume):
            TOAST.toast_warn(self, "命名不合法", "命名里没有可用字符，换一个")
            return
        ok, msg, entry = CL.add_model(src, slug, author, costume,
                                      thumb_mode=tmode, thumb_src=tsrc)
        if not ok:
            TOAST.toast_err(self, "导入失败", msg, duration=5000)
            return
        # 缓存里旧缩略图作废（新目录可能已有 _thumb.png）
        with contextlib.suppress(Exception):
            self._thumb_cache = {}
        # 导入后自动跳到该角色，让用户立刻看到新模型
        with contextlib.suppress(Exception):
            self._tree_sel["media"] = slug
        self._rebuild_asset_cards()
        TOAST.toast_ok(self, "导入完成", msg, duration=3000)
        # 缩略图渠道①「导入后渲染」：这里只负责如实告知，不假装成功
        if tmode == "render":
            self._render_imported_thumb(entry)

    def _import_from_bestdori(self):
        """从 Bestdori 拉取角色模型与全部动作/表情（v3.8.2）。

        为什么要有这条路：邦邦 114 个角色、素材库里往往只有十几个，
        以前补角色要手写脚本走 Bestdori，四个坑（URL 规律 / .bytes 后缀 /
        共享 bundle / 动作注册）每次重来。这个入口把这些一次性做掉。
        """
        try:
            import bestdori_ui as BUI
        except Exception as e:
            TOAST.toast_err(self, "Bestdori 导入不可用", repr(e), duration=5000)
            return
        presets = (self._tree_sel.get("media") or "")
        dlg = BUI.BestdoriImportDialog(self, preset_role=presets)
        dlg.exec()
        if dlg.install_done():
            # 装库成功 -> 刷新角色页（新分类/新模型立刻可见）
            with contextlib.suppress(Exception):
                self._thumb_cache = {}
            with contextlib.suppress(Exception):
                self._rebuild_asset_cards()
            TOAST.toast_ok(self, "Bestdori 导入", "已装进素材库", duration=3000)

    def _render_imported_thumb(self, entry):
        """导入后渲染缩略图（渠道①）。

        渲染需要 WebEngine + WebGAL 运行时 + Cubism SDK 三者齐全。缺任何
        一样都**如实告知**并保留占位，不谎报成功——用户看到空图比看到
        「已渲染」的假提示要好。

        实测（2026-11-23）：这条路能真出画面——渲染 332x607 RGBA，
        立绘区 38503 种颜色，归一后 _thumb.png 360x480 / 155KB。
        """
        try:
            import l2d_renderer as LR
        except Exception as e:
            TOAST.toast_warn(self, "无法渲染缩略图",
                             "渲染模块不可用：%s" % e, duration=4000)
            return
        try:
            import webgal_preview as WP
            has_we = getattr(WP, "HAS_WEBENGINE", False)
            has_rt = bool(WP._find_runtime_es(WP.RUNTIME_DIR))
            has_sdk = bool(WP._find_lib_dir())
        except Exception:
            has_we = has_rt = has_sdk = False
        if not (has_we and has_rt and has_sdk):
            miss = []
            if not has_we: miss.append("WebEngine 能力包")
            if not has_rt: miss.append("WebGAL 运行时")
            if not has_sdk: miss.append("Cubism SDK")
            TOAST.toast_warn(self, "无法渲染缩略图",
                             "缺少：%s\n可在资产管理里补齐，或导入时直接选一张图"
                             % "、".join(miss), duration=5000)
            return
        try:
            info = entry or {}
            d = CL.model_path(info)
            if not d or not os.path.isdir(d):
                TOAST.toast_warn(self, "无法渲染缩略图", "模型目录不存在")
                return
            ok = self._grab_model_thumb(d)
            if ok:
                TOAST.toast_ok(self, "缩略图已生成", "渲染完成", duration=2000)
            else:
                TOAST.toast_warn(self, "渲染未成功",
                                 "抓图失败，可稍后重试或直接选一张图",
                                 duration=4000)
        except Exception as e:
            TOAST.toast_warn(self, "渲染失败", str(e)[:120], duration=4000)

    def _grab_model_thumb(self, model_dir):
        """渲染单帧存成 <model_dir>/_thumb.png。返回 True/False。

        **走 l2d_renderer，不走 webgal_preview.grab_shot**：
        view.grab() 抓的是 QWidget 控件画面，抓不到 WebGL canvas 的内容
        （实测抓到 1280x720 全是窗口底色，唯一色=1；l2d_renderer._grab()
        的注释里记着这条坑）。l2d_renderer 走页面侧 canvas.toDataURL()
        （宿主页 PIXI 开了 preserveDrawingBuffer），拿到的是**透明底立绘本体**。

        渲染器是进程级单例（一个进程只能有一个 QWebEngineView 在跑渲染），
        所以用 shared_renderer()，不自己 new。
        """
        try:
            import l2d_renderer as LR
            r = LR.shared_renderer()
            if r is None:
                return False
            ref = r.register(model_dir)
            if not ref:
                return False
            img = r.render({"ref": ref, "modelId": "thumb1",
                            "layout": (0.5, 0.5, 1.0, 0.0),
                            "motion": "", "expression": ""}, timeout=40.0)
            if img is None:
                return False
            # 画面是空的（只有透明背景）不算成功
            if int((img[:, :, 3] > 8).sum()) < 100:
                return False
            import model_thumb as _MT
            from PIL import Image
            import io as _io
            buf = _io.BytesIO()
            Image.fromarray(img, "RGBA").save(buf, "PNG")
            raw = _MT.crop_png_bytes(buf.getvalue())
            with open(_MT.thumb_file(model_dir), "wb") as f:
                f.write(raw)
            return os.path.isfile(_MT.thumb_file(model_dir))
        except Exception:
            return False

    def _toggle_role(self, slug):
        """展开/收起某角色（同一时刻只展开一个）。

        重建后要让被点的角色标题停在原位（需求池第2条），
        否则列表会跳回顶部、用户找不到刚才点的那个角色。
        """
        self._role_open = None if self._role_open == slug else slug
        # 换角色 => 作者展开状态归零（新角色的作者组合不同）
        self._author_open = set()
        self._author_open_role = self._role_open
        self._rebuild_keeping(
            lambda w: (type(w).__name__ == "_RoleHeaderCard"
                       and getattr(w, "role", {}).get("slug") == slug))

    def _toggle_author(self, author):
        """展开/收起某个作者分组（可同时展开多个）。"""
        s = getattr(self, "_author_open", None)
        if s is None:
            s = self._author_open = set()
        if author in s:
            s.discard(author)
        else:
            s.add(author)
        self._rebuild_keeping(
            lambda w: (type(w).__name__ == "_AuthorHeaderCard"
                       and getattr(w, "author", None) == author))

    def _model_thumb_pixmap(self, m):
        """模型缩略图 QPixmap（带缓存）。读不到返回 None。"""
        cache = getattr(self, "_thumb_cache", None)
        if cache is None:
            cache = self._thumb_cache = {}
        key = m.get("file") or m.get("id")
        if key in cache:
            return cache[key]
        pm = None
        try:
            p = CL.thumb_path(m)
            if p and os.path.isfile(p):
                pm = QPixmap(p)
                if pm.isNull():
                    pm = None
        except Exception:
            pm = None
        cache[key] = pm
        return pm

    def _model_to_timeline(self, card):
        """把选中的模型作为 puppet 素材加到时间轴（引用素材库目录）。"""
        m = card.model
        d = CL.model_path(m)
        if not d or not os.path.isdir(d):
            TOAST.toast_warn(self, "加入失败", "模型目录不存在，请检查素材库。")
            return
        try:
            src = V.new_source("puppet", d, src_dur=0.0)
        except Exception as e:
            TOAST.toast_warn(self, "加入失败", str(e))
            return
        with contextlib.suppress(Exception):
            src["lib_file"] = m.get("file")
            src["lib_name"] = m.get("name")
            src["lib_author"] = m.get("author") or ""
            src["lib_role"] = m.get("slug")
        self._add_asset_to_timeline(src)
        TOAST.toast_ok(self, "已加入", CL.display_name(m), duration=1800)

    def _model_to_timeline_persona(self, card):
        """把模型作为「新人格」加入：建一条独立视频轨（新时间轴）再放片段。

        需求「同一角色有不同人格，需要多时间轴，同场景两个相同角色同屏」：
        同轨不允许重叠，所以两份同角色必须分轨。这里为该角色新建一条
        以角色名命名的视频轨，把片段放进去 —— 多条视频轨在合成时从底
        到顶叠加，自然形成同屏多份相同角色，各自可独立调位置/动作/时长。
        """
        m = card.model
        d = CL.model_path(m)
        if not d or not os.path.isdir(d):
            TOAST.toast_warn(self, "加入失败", "模型目录不存在，请检查素材库。")
            return
        try:
            src = V.new_source("puppet", d, src_dur=0.0)
        except Exception as e:
            TOAST.toast_warn(self, "加入失败", str(e))
            return
        with contextlib.suppress(Exception):
            src["lib_file"] = m.get("file")
            src["lib_name"] = m.get("name")
            src["lib_author"] = m.get("author") or ""
            src["lib_role"] = m.get("slug")
        # 为该角色建一条独立视频轨，命名体现「人格/副本」
        role_cn = m.get("role_cn") or m.get("slug") or "角色"
        ok, _m, tid = V.add_track(self.proj, "video", name=None,
                                  aid=getattr(self, "_cur_aid", None))
        if not ok:
            TOAST.toast_warn(self, "建轨失败", _m)
            return
        tr = V.find_track(self.proj, tid,
                          aid=getattr(self, "_cur_aid", None))
        if tr is not None:
            n = len([t for t in V._tracks_of(self.proj,
                         getattr(self, "_cur_aid", None))
                     if t["kind"] == "video"
                     and str(t.get("name") or "").startswith(role_cn)]) + 1
            tr["name"] = "%s·人格%d" % (role_cn, n)
        self._add_asset_to_timeline(src, track_id=tid)
        TOAST.toast_ok(self, "已作为新人格加入", "%s（独立时间轴）" % role_cn, duration=1800)

    # ---------- 音频页：素材库音频试听 + 上轨 ----------
    def _rebuild_audio_cards(self):
        """渲染音频页：默认只列分组标题，点开才画该组卡片。

        性能：一次性建 321 张卡要 590ms + 布局 340ms（实测），
        用户体感是「点了没反应」。改成分组折叠后，首屏只建 8~9 张
        标题卡（<10ms），展开一组最多约 60ms。
        """
        groups = AL.groups()
        if not groups:
            self.asset_empty.setText(
                "素材库里没有音频\n（确认素材库位置：资产管理里可见）")
            self.asset_empty.setVisible(True)
            return
        sel = self._tree_selected()
        if sel is not None and not any(g["id"] == sel for g in groups):
            sel = None
            self._tree_sel["audio"] = None
        target = ([g for g in groups if g["id"] == sel] if sel else list(groups))
        for g in target:
            if sel is None:
                # 「全部」：只列分组标题卡（点它 = 在左树里选中该组）。
                # 不一次铺开 333 张音频卡（实测建卡 609ms + 布局 944ms）。
                c = _AudioGroupCard(
                    g, expanded=True,
                    on_toggle=lambda gid: self._tree_pick(gid),
                    parent=self.asset_host)
                self.asset_host.register_card(c)
                self.asset_flow.addWidget(c)
                continue
            for it in g["items"]:
                card = _AudioCard(it, on_add=self._audio_item_to_timeline,
                                  on_preview=self._toggle_audio_preview,
                                  parent=self.asset_host)
                self.asset_flow.addWidget(card)
        self.asset_empty.setVisible(False)

    def _toggle_audio_group(self, gid):
        """展开/收起某个音频分组（同一时刻只展开一组），标题保持原位。"""
        self._audio_open = None if self._audio_open == gid else gid
        self._rebuild_keeping(
            lambda w: (type(w).__name__ == "_AudioGroupCard"
                       and getattr(w, "group", {}).get("id") == gid))

    def _ensure_audio_player(self):
        """懒建 QMediaPlayer。QtMultimedia 缺失时返回 None（不影响上轨）。"""
        if self._audio_player is not None:
            return self._audio_player
        try:
            from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
            from PySide6.QtCore import QUrl
            p = QMediaPlayer(self)
            out = QAudioOutput(self)
            out.setVolume(0.8)
            p.setAudioOutput(out)
            p.playbackStateChanged.connect(self._on_preview_state)
            self._audio_player = p
            self._audio_out = out
            return p
        except Exception:
            return None

    def _on_preview_state(self, st):
        """播放结束/停止时把卡片图标复原。"""
        with contextlib.suppress(Exception):
            from PySide6.QtMultimedia import QMediaPlayer
            if st == QMediaPlayer.PlaybackState.StoppedState:
                if self._previewing is not None:
                    self._previewing.set_playing(False)
                    self._previewing = None

    def _toggle_audio_preview(self, card):
        """试听：点同一条=停止，点别的=切过去。"""
        pl = self._ensure_audio_player()
        if pl is None:
            TOAST.toast_warn(self, "无法试听", "缺少 QtMultimedia 组件，但仍可加入时间轴。")
            return
        from PySide6.QtCore import QUrl
        if self._previewing is card:
            pl.stop()
            card.set_playing(False)
            self._previewing = None
            return
        if self._previewing is not None:
            with contextlib.suppress(Exception): self._previewing.set_playing(False)
        path = AL.audio_path(card.item)
        if not path or not os.path.isfile(path):
            TOAST.toast_warn(self, "试听失败", "音频文件不在素材库里：%s" % card.item)
            return
        pl.setSource(QUrl.fromLocalFile(path))
        pl.play()
        card.set_playing(True)
        self._previewing = card

    def _stop_audio_preview(self):
        if self._audio_player is not None:
            with contextlib.suppress(Exception): self._audio_player.stop()
        if self._previewing is not None:
            with contextlib.suppress(Exception): self._previewing.set_playing(False)
            self._previewing = None

    def _audio_item_to_timeline(self, card):
        """把素材库音频作为 source 加到音频轨（引用素材库原文件）。"""
        it = card.item
        path = AL.audio_path(it)
        if not path or not os.path.isfile(path):
            TOAST.toast_warn(self, "加入失败", "音频文件不在素材库里，请检查素材库位置。")
            return
        dur = float(it.get("dur") or 0.0)
        try:
            src = V.new_source("audio", path, src_dur=dur)
        except Exception as e:
            TOAST.toast_warn(self, "加入失败", str(e))
            return
        # 记下它来自素材库，导出时可直接复用相对路径
        with contextlib.suppress(Exception):
            src["lib_file"] = it.get("file")
            src["lib_name"] = it.get("name")
        was = self._asset_tab
        self._add_asset_to_timeline(src)
        self._asset_tab = was

    # ---------- 滤镜页 ----------
    def _fit_asset_card_widths(self):
        """滤镜页 / 转场页：卡片横向铺满可用宽度（v3.7.11）。

        这两页去掉左侧分类列表后内容区变宽，若继续用写死的 168px 卡片，
        右侧会空出大半列（视觉上像没生效）。这里按当前可用宽度重算列数，
        再把卡片拉到「列宽 = (可用宽 - 间距×(列数-1)) / 列数」：

          · 列数由最小卡宽 168 决定，所以永远不会横向溢出 / 被裁切；
          · 面板变窄（拖分栏）时列数自动减少、卡宽收回，仍然不溢出；
          · 只处理 `_TemplateCard`，整宽行（转场时长）由 `_FullWidthRow`
            自己跟随宽度，不参与这里。

        ★ 2026-12-17 注意：滤镜页的组标题是 `_FilterGroupHeader`，**故意
        不是** `_TemplateCard` —— 它的高度（34/28）不能被这里统一成 148，
        否则标题又变成「和卡片一模一样」，用户报的「未分类」立刻复发。
        改下面这个 isinstance 过滤时务必想清楚这一点
        （tests/test_filter_ui_headers.py 会拦住回退）。
        """
        if self._asset_tab not in ("filter", "transition"):
            return
        lay = self.asset_flow
        cs = []
        with contextlib.suppress(Exception):
            for i in range(lay.count()):
                it = lay.itemAt(i)
                w = it.widget() if it else None
                # 只收真卡片。组标题（_FilterGroupHeader）必须被排除，
                # 理由见上；它自己通过 register_card 跟随宽度。
                if isinstance(w, _TemplateCard):
                    cs.append(w)
        if not cs:
            return
        host_w = int(self.asset_host.width())
        gap = 10
        with contextlib.suppress(Exception):
            gap = int(lay.horizontalSpacing())
        m = self.asset_flow.contentsMargins()
        avail = host_w - m.left() - m.right()
        if avail <= 120:
            return
        min_w = 168
        # FlowLayout 折行判据是「x + 卡宽 + 间距 > 可用宽」，所以每列实际
        # 占位是 (卡宽 + 间距)；按这个口径反算列数，保证既铺满又不折行。
        cols = max(1, min(len(cs), avail // (min_w + gap)))
        w = max(min_w, avail // cols - gap)
        for c in cs:
            if int(c.width()) != int(w):
                with contextlib.suppress(Exception):
                    c.setFixedSize(int(w), 148)
        with contextlib.suppress(Exception):
            lay.invalidate()
        # 关键：页面重建后 FlowLayout 的几何可能还是 0×0（host 尚未 resize），
        # 此时 _doLayout 会以为每张卡都超出右边界，把卡片排成一整列。这里
        # 显式按内容区宽度重排一次，并让 host 重新上报尺寸（外层 ScrollArea
        # 与 heightForWidth 会跟上），避免「一列巨卡 + 右侧大片空白」。
        with contextlib.suppress(Exception):
            rect = self.asset_host.rect()
            if rect.width() > 0:
                lay.setGeometry(rect)
                self.asset_host.updateGeometry()

    def _watch_asset_host_resize(self):
        """让 asset_host 的尺寸变化触发卡片重排（只装一次）。"""
        if getattr(self, "_asset_host_watched", False):
            return
        with contextlib.suppress(Exception):
            self.asset_host.installEventFilter(self)
            self._asset_host_watched = True

    def _filter_tree(self):
        """滤镜页左侧分类树。

        ★ v3.11.21：从两类扩到**三类**（用户要求，参考素材库那种分组）：

            场景滤镜  13 条  只作用背景层
            人物滤镜  19 条  只作用立绘层
            通用滤镜  19 条  与层无关（**高斯模糊**、暗角、胶片、故障、柔光）

        「通用」这一类不是凑数 —— 它装的是与作用层无关的效果。强行归到
        场景/人物会误导用户以为「模糊只能给背景用」。
        """
        try:
            import film_filters as FF
            self._tree_add("场景滤镜", "场景滤镜",
                           count=len(FF.SCENE_FILTERS), has_children=False,
                           on_click=lambda _w, s="场景滤镜":
                           self._tree_pick(s))
            self._tree_add("人物滤镜", "人物滤镜",
                           count=len(FF.ROLE_FILTERS), has_children=False,
                           on_click=lambda _w, s="人物滤镜":
                           self._tree_pick(s))
            _n_common = 0
            with contextlib.suppress(Exception):
                import filter_kinds as _FK
                _n_common = len(_FK.COMMON_FILTERS)
            self._tree_add("通用滤镜", "通用滤镜",
                           count=_n_common, has_children=False,
                           on_click=lambda _w, s="通用滤镜":
                           self._tree_pick(s))
        except Exception:
            pass

    def _rebuild_filter_cards(self):
        """滤镜页卡片区：**场景滤镜 / 角色滤镜 两组**，全部可拖到单个 clip。

        ## v3.11.1 的改动（用户要求）

        「分为场景滤镜和角色滤镜，场景滤镜只应用于背景 clip，
          角色滤镜只应用于角色 clip」「同样用拖动来对单个 clip 应用」

        原实现是一组「成套」预设（bg+fig 一起套），只能整场统一观感，
        没法只给某一层调色。现在拆成两组独立卡片：

          · 场景滤镜 -> 只接受背景 clip，写 clip["filter"]
          · 角色滤镜 -> 只接受角色 clip，写 clip["filter"]

        拖错类型时时间轴会给明确提示（见 clip_timeline._apply_fx_to_clip），
        不做静默降级 —— 滤镜改的是观感，静默不生效最难查。

        点击卡片仍然保留旧的「套成套预设到整幕」行为（`_apply_film_filter`），
        那是既有习惯，且「整场统一」确实是常见需求。
        """
        import film_filters as FF
        # ★ 不要在这里重置 _tree_sel["filter"]。
        #
        # 原来写的是 `self._tree_sel["filter"] = None` —— 而左侧树的点击
        # 处理会先把选中项写进 _tree_sel，紧接着调本函数重建卡片。
        # 于是「点『场景滤镜』」-> 写入 sel -> 本函数立刻清成 None ->
        # 永远显示两组，筛选完全失效（实测点任一项都返回全部 32 张卡）。
        #
        # 正确做法：读当前选中项，有筛选就只出对应组。
        sel = self._tree_sel.get("filter")

        # ★★ 2026-12-17 修：**重建前必须先清场** ★★
        #
        # 这是个真 bug，症状就是用户报的「目前滤镜未分类」：
        # 左边卡片区只看到一个「场景滤镜（13）」标题，其它组不知道哪去了。
        #
        # 根因：本函数只 `addWidget` 不清空，于是每次重建都在**累加**。
        # 实测（选中项依次 None / 场景 / 人物 / 通用）：
        #
        #     控件数  72 -> 86 -> 106 -> 130     <- 一路涨
        #     真卡片  51 -> 64 ->  83 -> 102     <- 53/32/19 张是重复的
        #
        # 第一次（None）的 51 张是对的，后面全是叠加的旧卡片。
        # 叠加后视觉上后加的分组压住前面的，看起来就「只剩场景滤镜」。
        #
        # 为什么之前没暴露：`_apply_layer_filter` 之类只改工程不重建，
        # 而切分类才会重建 —— 一直没在一个会话里切过四次分类。
        while self.asset_flow.count():
            _it = self.asset_flow.takeAt(0)
            if _it is None:
                continue
            # ⚠ `asset_flow` 里存的**不全是 QLayoutItem** ——
            # 实测有 `_RoleHeaderCard` 这类对象被直接 addWidget 进来，
            # 取出来就是 widget 本身（没有 .widget() 方法）。
            # 第一版按布局项写，直接 AttributeError。
            _w = _it.widget() if hasattr(_it, "widget") else _it
            if _w is not None:
                _w.setParent(None)
                _w.deleteLater()

        def _add_group(title, items, kind_cn, group_kind="scene",
                       sub_groups=None, level=1):
            """加一组卡片。

            ★ v3.11.21：`group_kind` 区分三类（scene / role / common）。
            `sub_groups` 用于通用滤镜 —— 它内部再按 模糊/暗角/胶片/电子/柔光
            分小组，否则 19 张卡片挤在一起很难找。

            ★ 2026-12-17：组标题改用 `_FilterGroupHeader`（通栏横条），
            不再拿 `_TemplateCard` 冒充。原写法见下方注释留档，原因：
            标题一旦是 `_TemplateCard`，`_fit_asset_card_widths()` 就会
            把它当卡片统一拉到 237×148，和普通卡同尺寸同底色还带「应用」
            按钮 —— 用户报的「目前滤镜未分类」就是这么来的。
            `level` 1/2 对应一级分组与通用内部的二级小组。
            """
            if not items:
                return
            # 组标题：整行宽横条，不可点、不可拖、不参与卡片宽度重算
            # ★ 作用层提示只给一级标题：二级（通用内部的模糊/暗角…）向上
            # 紧邻的「◆ 通用滤镜（19）」已经写了「拖到任意片段上」，再重复
            # 一遍会把 5 条小标题撑得又长又杂，反而削弱层级感。
            _hdr = _FilterGroupHeader(
                title, len(items),
                hint=(("拖到时间轴的%s片段上" % kind_cn)
                      if (kind_cn and level == 1) else ""),
                level=level, parent=self.asset_host)
            # 必须登记到 host，才有 resize 时跟随内容区宽度（通栏的前提）
            self.asset_host.register_card(_hdr)
            self.asset_flow.addWidget(_hdr)
            for f in items:
                _payload = {
                    # ★ 通用滤镜的 payload kind 是 filter_common ——
                    # 时间轴那边据此**允许拖到任何片段**（背景或立绘）
                    "kind": ("filter_scene" if group_kind == "scene"
                             else ("filter_role" if group_kind == "role"
                                   else "filter_common")),
                    "name": f["name"],
                    # 复制一份：拖拽 payload 不该与库里的 dict 共享引用
                    "params": dict(f["params"]),
                }
                desc = (f.get("desc") or "")
                if f.get("credit"):
                    desc = "%s｜%s" % (desc, f["credit"])
                card = _TemplateCard(
                    f["name"], desc,
                    # 点击 = 套到选中 clip（若有）或整幕对应层
                    (lambda nm=f["name"], k=kind_cn:
                     self._apply_layer_filter(nm, k)),
                    self.asset_host,
                    drag_payload=_payload)
                self.asset_flow.addWidget(card)

        if sel in (None, "场景滤镜"):
            _add_group("场景滤镜", FF.SCENE_FILTERS, "背景", "scene")
        if sel in (None, "人物滤镜", "角色滤镜"):
            _add_group("人物滤镜", FF.ROLE_FILTERS, "人物", "role")
        if sel in (None, "通用滤镜"):
            # 通用滤镜内部按组细分，否则 19 张挤一起。
            # ★ 2026-12-17：总是先出一个「通用滤镜」母标题（一级），
            # 再列模糊/暗角/胶片/电子/柔光（二级）。
            # 原来只出「通用·模糊（6）」这种小组标题，于是「通用滤镜」
            # 这个类名在卡片区**根本不出现** —— 用户看到一堆没归类的
            # 模糊/暗角卡片，自然认为「未分类」。
            try:
                import filter_kinds as _FK
                _by_group = _FK.common_by_group()
                _n_common = len(_FK.COMMON_FILTERS)
            except Exception:
                _by_group = [("通用", FF.catalog("common"))]
                _n_common = len(FF.catalog("common"))
            if _by_group:
                _hdr = _FilterGroupHeader(
                    "通用滤镜", _n_common, hint="拖到任意片段上",
                    level=1, parent=self.asset_host)
                self.asset_host.register_card(_hdr)
                self.asset_flow.addWidget(_hdr)
                for _g, _items in _by_group:
                    # 二级小组标题 + 卡片（kind_cn="任意" 提示可拖到任何层）
                    _add_group(_g, _items, "任意", "common", level=2)
            else:
                _add_group("通用滤镜", FF.catalog("common"), "任意", "common")

        self.asset_empty.setVisible(False)
        self._watch_asset_host_resize()
        self._fit_asset_card_widths()
        with contextlib.suppress(Exception):
            QTimer.singleShot(0, self._fit_asset_card_widths)

    def _apply_layer_filter(self, name, kind_cn):
        """点卡片：把滤镜套到**对应层**。

        有选中 clip 且类型匹配 -> 只作用它；否则作用整幕所有该类型 clip。
        与拖拽的区别只是「范围」，参数与校验完全同源。

        ★ v3.11.21：三类
          · 「背景」-> 只作用背景片段
          · 「人物」/「角色」-> 只作用立绘片段
          · 「任意」-> **通用滤镜**，背景和立绘都套（高斯模糊、暗角等
            与作用层无关的效果）
        """
        import film_filters as FF
        is_common = kind_cn in ("任意", "通用")
        if is_common:
            f = FF.common_by_name(name) if hasattr(FF, "common_by_name") else None
            if f is None:
                try:
                    import filter_kinds as _FK
                    f = _FK.common_by_name(name)
                except Exception:
                    f = None
            want_bg = None          # None = 不限层
        elif kind_cn == "背景":
            f = FF.scene_by_name(name)
            want_bg = True
        else:
            f = FF.role_by_name(name)
            want_bg = False
        if f is None:
            TOAST.toast_warn(self, "找不到滤镜", name, duration=2500)
            return
        params = dict(f["params"])
        targets = []
        cid = getattr(self, "_sel_clip", None)
        if cid:
            try:
                _tr, _c = V.find_clip(self.proj, cid)
            except Exception:
                _tr, _c = None, None
            if isinstance(_c, dict):
                # 类型不匹配就不套（避免「点了没反应也不知道为什么」）
                # 通用滤镜 want_bg=None，任何片段都接受
                if want_bg is None or self._clip_is_bg(_c, _tr) == want_bg:
                    targets = [(_tr, _c)]
                else:
                    TOAST.toast_warn(
                        self, "选中的片段类型不符",
                        "「%s」是%s滤镜，但选中的不是%s片段。"
                        "可以清空选择后点卡片（作用于整幕），"
                        "或把卡片直接拖到正确的片段上。"
                        % (name, "场景" if want_bg else "角色",
                           "背景" if want_bg else "立绘"),
                        duration=4500)
                    return
        if not targets:
            for tr in V._tracks_of(self.proj,
                                   getattr(self, "_cur_aid", None)):
                if tr.get("kind") != "video" or tr.get("hidden"):
                    continue
                for c in (tr.get("clips") or []):
                    if want_bg is None or self._clip_is_bg(c, tr) == want_bg:
                        targets.append((tr, c))
        if not targets:
            TOAST.toast_warn(self, "没有可应用的对象",
                             "当前幕没有%s片段。" % ("背景" if want_bg
                                                    else "立绘"),
                             duration=3000)
            return
        n = 0
        for _tr, c in targets:
            try:
                _clean = V._sanitize_filter(params)
            except Exception:
                _clean = params
            if _clean:
                c["filter"] = dict(_clean)
                n += 1
        if not n:
            return
        self.push_history()
        self.timeline.refresh()
        self._after_edit()
        TOAST.toast_ok(
            self, "已套用%s滤镜" % ("场景" if want_bg else "角色"),
            "%s：%d 个片段" % (name, n), duration=2500)

    def _rebuild_filter_cards_legacy(self):
        """（保留原实现以备对照，当前不走这条）"""
        presets = self._filter_presets()
        self._tree_sel["filter"] = None
        for name, desc, fn in presets:
            card = _TemplateCard(name, desc, fn, self.asset_host)
            self.asset_flow.addWidget(card)
        self.asset_empty.setVisible(False)
        self._watch_asset_host_resize()
        self._fit_asset_card_widths()
        with contextlib.suppress(Exception):
            QTimer.singleShot(0, self._fit_asset_card_widths)

    def _filter_presets(self):
        """滤镜预设表：(名字, 说明, 应用回调)。

        v3.6.2：改为《webgal电影感滤镜1.21》的 17 个电影感预设（源自
        B站北风的猫 5306 整合包，作者见 film_filters.CREDIT_*）。
        每个预设是「背景 + 人物」成对参数——电影感靠两层配合，只调一层
        会脱节。应用时按 clip 所在轨类型分别取 bg / fig 参数。
        """
        import film_filters as FF
        out = [("原片", "不做任何处理", lambda: self._apply_filter(None))]
        for f in FF.FILM_FILTERS:
            desc = f.get("desc") or ""
            credit = f.get("credit") or ""
            if credit:
                desc = "%s｜%s" % (desc, credit)
            out.append((f["name"], desc,
                        (lambda name=f["name"]:
                         self._apply_film_filter(name))))
        return out

    def _clip_is_bg(self, clip, tr):
        """该 clip 是否算「背景层」（决定套用 bg 还是 fig 参数）。"""
        try:
            name = str((tr or {}).get("name") or "").upper()
            if name.startswith("BG"):
                return True
            src = clip.get("source") or {}
            lay = V.layout_at(clip)
            # 满幅 + cover + 无 alpha = 背景（与导出器口径一致）
            return bool(lay.get("cover")) and src.get("kind") == "image"
        except Exception:
            return False

    def _apply_film_filter(self, name):
        """把电影感预设套到目标 clip(s)：背景用 bg 参数、立绘用 fig 参数。"""
        import film_filters as FF
        preset = FF.by_name(name)
        if preset is None:
            return
        # v3.6.2：记下"当前滤镜"，供批量工具条的「批量套当前滤镜」使用。
        # 存的是合成后的单层参数（bg/fig 在批量时按 clip 类型各自取——这里
        # 退化成"人物层优先"，因为批量套用最常见的目的就是统一人物观感）。
        with contextlib.suppress(Exception):
            self._cur_filter_preset = (preset.get("fig")
                                       or preset.get("bg") or None)
            self._cur_filter_name = name
        cid = getattr(self, "_sel_clip", None)
        targets = []
        want_bg = preset.get("bg")
        want_fig = preset.get("fig")
        # 先定应用范围：有选中就只作用于选中 clip，否则整幕可见视频 clip
        if cid:
            try:
                tr, c = V.find_clip(self.proj, cid)
            except Exception:
                tr, c = None, None
            if isinstance(c, dict):
                targets = [(tr, c)]
        if not targets:
            for tr in V._tracks_of(self.proj,
                                   getattr(self, "_cur_aid", None)):
                if tr.get("kind") != "video" or tr.get("hidden"):
                    continue
                for c in (tr.get("clips") or []):
                    targets.append((tr, c))
        if not targets:
            TOAST.toast_warn(self, "没有可应用的对象", "先选中一个片段，或让时间轴上有画面片段。", duration=2500)
            return
        n_bg = n_fig = 0
        for tr, c in targets:
            is_bg = self._clip_is_bg(c, tr)
            filt = want_bg if is_bg else want_fig
            if not filt:
                continue
            c["filter"] = dict(filt)
            if is_bg:
                n_bg += 1
            else:
                n_fig += 1
        self.push_history()
        self.timeline.refresh()
        self._after_edit()
        parts = []
        if n_bg:
            parts.append("背景 %d 个" % n_bg)
        if n_fig:
            parts.append("人物 %d 个" % n_fig)
        if not parts:
            TOAST.toast_warn(self, "该滤镜不适用",
                       "「%s」只调%s层，当前没有对应片段。"
                            % (name, "背景" if want_bg else "人物"))
            return
        TOAST.toast_ok(self, "滤镜已应用", "%s：%s" % (name, "，".join(parts)), duration=2500)

    def _apply_filter(self, filt):
        """把滤镜写到目标 clip（有选中写选中，否则整幕所有可见 clip）。"""
        targets = []
        cid = getattr(self, "_sel_clip", None)
        if cid:
            # find_clip 返回 (track, clip) 二元组，取 clip；取不到就不加
            try:
                _tr, _c = V.find_clip(self.proj, cid)
            except Exception:
                _tr, _c = None, None
            if isinstance(_c, dict):
                targets = [_c]
        if not targets:
            for tr in self.proj.get("tracks", []):
                if tr.get("kind") != "video" or tr.get("hidden"):
                    continue
                for c in (tr.get("clips") or []):
                    targets.append(c)
        if not targets:
            TOAST.toast_warn(self, "没有可应用的对象", "先选中一个片段，或让时间轴上有画面片段。", duration=2500)
            return
        for c in targets:
            if filt is None:
                c.pop("filter", None)
            else:
                c["filter"] = dict(filt)
        self.push_history()
        self.timeline.refresh()
        self._after_edit()
        TOAST.toast_ok(self, "滤镜已应用", "清除滤镜" if filt is None
             else "应用到 %d 个片段" % len(targets),
                 duration=2000)

    # ---------- 已应用的滤镜 / 特效（删除管理） ----------
    def _fx_effect_kind(self, ef):
        cmd = str((ef or {}).get("cmd") or "")
        head = cmd.split(":", 1)[0].strip() if ":" in cmd else cmd[:16]
        if head == "setTempAnimation":
            return "镜头动画"
        if head == "setTransform":
            return "滤镜"
        if head == "setFocus":
            return "聚焦"
        if head == "setBlur":
            return "虚化"
        return "其他"

    def _on_fx_filter_changed(self, *_args):
        self._fx_panel_sig = None
        self._refresh_fx_panel()

    def _fx_effect_label(self, ef):
        """把一条 effects 指令折成便于阅读的「名字 + 关键参数」摘要。"""
        import re as _re
        cmd = str((ef or {}).get("cmd") or "")
        try:
            t = float((ef or {}).get("t") or 0.0)
        except (TypeError, ValueError):
            t = 0.0
        head = cmd.split(":", 1)[0].strip() if ":" in cmd else cmd[:16]
        tm = _re.search(r"-target=(\S+?)(?:\s|;|$)", cmd)
        target = tm.group(1) if tm else ""
        # 参数摘要：挑几个最能说明效果的键
        params = ""
        m = _re.search(r"[{\(\[](.+?)[\}\)\]]", cmd, _re.S)
        if m:
            body = m.group(1)
            if head == "setFocus":
                fm = _re.search(r'"focus"\s*:\s*([0-9.\-]+)', body)
                am = _re.search(r'"aperture"\s*:\s*([0-9.\-]+)', body)
                ps = []
                if fm:
                    ps.append("focus=%s" % fm.group(1))
                if am:
                    ps.append("ap=%s" % am.group(1))
                params = ", ".join(ps)
            elif head == "setBlur":
                bm = _re.search(r'"blur"\s*:\s*([0-9.\-]+)', body)
                if bm:
                    params = "blur=%s" % bm.group(1)
            else:
                keys = _re.findall(r'"([A-Za-z]+)"\s*:', body)
                show = [k for k in keys
                        if k in ("brightness", "contrast", "saturation", "gamma",
                                 "bevel", "bloom", "blur", "oldFilm", "glitchFilm",
                                 "rgbFilm", "dotFilm", "scale", "shakePower",
                                 "position", "alpha", "colorRed")]
                params = ", ".join(show[:4])
        if head == "setTempAnimation":
            kind = "镜头动画"
        elif head == "setTransform":
            kind = "滤镜"
        elif head == "setFocus":
            kind = "镜头聚焦"
        elif head == "setBlur":
            kind = "槽位虚化"
        else:
            kind = head
        tgt_txt = {"bg-main": "背景", "fig-center": "立绘中",
                   "fig-left": "立绘左", "fig-right": "立绘右",
                   "stage": "舞台"}.get(target, target)
        parts = [kind]
        if tgt_txt:
            parts.append(tgt_txt)
        if params:
            parts.append(params)
        return " · ".join(parts), "%.2fs" % t

    def _refresh_fx_panel(self):
        """重建「已应用的滤镜 / 特效」列表（工程属性面板里）。

        v3.6.5 性能（用户报「加载滤镜很卡」）：原来每次 _after_edit 都
        无条件清空并重建所有行 —— 220 条特效 = 220 个 _FxRow QWidget 的
        创建与销毁，这才是卡顿的真正来源（不是渲染，渲染实测只 +0.13ms）。

        现在先算「内容签名」（特效条数 + 每条 cmd 摘要 + 滤镜 clip id/参数），
        签名没变就直接 return，不碰任何控件。纯播放/拖播放头/改无关属性
        等大量 _after_edit 调用都会命中，只有真增删改才重建。
        """
        if not hasattr(self, "fx_count_lbl"):
            return
        aid = getattr(self, "_cur_aid", None)
        effects = list(V.act_view(self.proj, aid).get("effects") or [])
        cur_filter = (self.fx_filter_cb.currentText()
                      if hasattr(self, "fx_filter_cb") else "全部")
        # 片段上的滤镜
        clips_with_filter = []
        for tr in V._tracks_of(self.proj, aid):
            for c in (tr.get("clips") or []):
                f = c.get("filter")
                if isinstance(f, dict) and f:
                    clips_with_filter.append((tr, c, f))

        # ---- 内容签名：变了才重建（幂等短路，最大收益点）----
        try:
            sig = (
                cur_filter,
                len(effects),
                tuple(str(ef.get("cmd") or "")[:80] for ef in effects),
                tuple((str(c.get("id")), tuple(sorted(f.keys())))
                      for _t, c, f in clips_with_filter),
            )
        except Exception:
            sig = None
        if sig is not None and sig == getattr(self, "_fx_panel_sig", None):
            return
        self._fx_panel_sig = sig

        # ---- 清空旧行 ----
        for lay in (getattr(self, "fx_rows_lay", None),
                    getattr(self, "flt_rows_lay", None)):
            if lay is None:
                continue
            while lay.count():
                it = lay.takeAt(0)
                w = it.widget() if hasattr(it, "widget") else it
                if isinstance(w, QWidget):
                    w.deleteLater()

        n_eff = len(effects)
        n_flt = len(clips_with_filter)
        filtered_effects = [
            (idx, ef) for idx, ef in enumerate(effects)
            if cur_filter == "全部" or self._fx_effect_kind(ef) == cur_filter
        ]
        self.fx_count_lbl.setText(
            "特效 %d · 滤镜 %d" % (n_eff, n_flt) if cur_filter == "全部"
            else "显示 %d/%d · 滤镜 %d" % (len(filtered_effects), n_eff, n_flt)
        )
        empty = (n_eff == 0 and n_flt == 0)
        self.fx_empty_lbl.setVisible(empty)
        self.fx_rows_host.setVisible(len(filtered_effects) > 0)
        self.flt_rows_host.setVisible(n_flt > 0)
        self.btn_clear_effects.setEnabled(n_eff > 0)
        self.btn_clear_filters.setEnabled(n_flt > 0)

        # ---- 特效行（上限 120，避免几百个控件拖慢 UI）----
        _FX_CAP = 120
        for idx, ef in filtered_effects[:_FX_CAP]:
            title, sub = self._fx_effect_label(ef)
            cmd = str(ef.get("cmd") or "")
            try:
                _et = float(ef.get("t") or 0.0)
            except (TypeError, ValueError):
                _et = 0.0
            row = _FxRow(title, sub,
                         on_remove=(lambda i=idx: self._remove_effect(i)),
                         on_click=(lambda tt=_et: self.seek(tt)),
                         parent=self.fx_rows_host,
                         tooltip=(cmd[:300] + "\n（点击跳转时间轴）"))
            self.fx_rows_lay.addWidget(row)
        if len(filtered_effects) > _FX_CAP:
            cap_lbl = CaptionLabel(
                "仅显示前 %d / %d 条，请按类型筛选查看其余条目"
                % (_FX_CAP, len(filtered_effects)),
                self.fx_rows_host)
            cap_lbl.setStyleSheet("color:%s;font-size:10px;" % TH.t("text_dim"))
            cap_lbl.setWordWrap(True)
            self.fx_rows_lay.addWidget(cap_lbl)

        # ---- 滤镜行 ----
        for tr, c, f in clips_with_filter:
            # 参数摘要
            keys = [k for k in ("brightness", "contrast", "saturation", "gamma",
                                "bevel", "bloom", "blur", "colorRed",
                                "colorGreen", "colorBlue", "oldFilm",
                                "glitchFilm", "rgbFilm", "dotFilm")
                    if k in f]
            src = (c.get("source") or {})
            nm = os.path.basename(str(src.get("path") or "").rstrip("\\/")) \
                or str(c.get("id") or "")
            _ct = float(c.get("start") or 0.0)
            sub = "%s · %.2fs" % (nm[:18], _ct)
            row = _FxRow("滤镜 · " + (", ".join(keys[:5]) or "（空）"), sub,
                         on_remove=(lambda cid=c.get("id"):
                                    self._remove_clip_filter(cid)),
                         on_click=(lambda tt=_ct: self.seek(tt)),
                         parent=self.flt_rows_host,
                         tooltip="点击跳转到片段起点")
            self.flt_rows_lay.addWidget(row)

    def _remove_effect(self, idx):
        """删掉 proj["effects"] 里第 idx 条（当前幕）。"""
        aid = getattr(self, "_cur_aid", None)
        view = V.act_view(self.proj, aid)
        effs = view.get("effects")
        if not isinstance(effs, list) or not (0 <= idx < len(effs)):
            return
        try:
            name, _sub = self._fx_effect_label(effs[idx])
            del effs[idx]
        except Exception:
            return
        self.push_history()
        self._after_edit()
        self.render_frame(self._t)
        self._refresh_fx_panel()
        TOAST.toast_ok(self, "已删除特效", name or "特效已移除", duration=1800)

    def _remove_clip_filter(self, clip_id):
        """删掉某片段上的滤镜。"""
        try:
            _tr, c = V.find_clip(self.proj, clip_id)
        except Exception:
            _tr, c = None, None
        if not isinstance(c, dict) or "filter" not in c:
            return
        c.pop("filter", None)
        self.push_history()
        self._after_edit()
        self.render_frame(self._t)
        self._refresh_fx_panel()
        TOAST.toast_ok(self, "已删除滤镜", "片段滤镜已清除", duration=1800)

    def _clear_all_effects(self):
        """清空当前幕全部特效（二次确认）。"""
        aid = getattr(self, "_cur_aid", None)
        view = V.act_view(self.proj, aid)
        effs = view.get("effects")
        if not isinstance(effs, list) or not effs:
            return
        n = len(effs)
        # ⚠ 原来写 `MessageBox(...)` —— 那个类既没 import 也没定义，
        # 是 qfluentwidgets 里没有、本项目也没封装的空名字，调用必抛
        # `NameError: name 'MessageBox' is not defined`。
        # 本文件其他地方（如 5495 行）一律用 `QMessageBox`，这里统一。
        if QMessageBox.question(
                self, "清空所有特效",
                "确定删除当前幕的全部 %d 条特效指令吗？\n"
                "（可用撤销恢复）" % n,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) != QMessageBox.Yes:
            return
        effs.clear()
        self.push_history()
        self._after_edit()
        self.render_frame(self._t)
        self._refresh_fx_panel()
        TOAST.toast_ok(self, "已清空", "删除 %d 条特效" % n, duration=2000)

    def _clear_all_filters(self):
        """清空所有片段上的滤镜（二次确认）。"""
        aid = getattr(self, "_cur_aid", None)
        hits = []
        for tr in V._tracks_of(self.proj, aid):
            for c in (tr.get("clips") or []):
                if isinstance(c.get("filter"), dict) and c["filter"]:
                    hits.append(c)
        if not hits:
            return
        n = len(hits)
        # 同 `_clear_effects`：`MessageBox` 不存在，统一用 QMessageBox
        if QMessageBox.question(
                self, "清空所有滤镜",
                "确定删除 %d 个片段上的滤镜吗？\n"
                "（可用撤销恢复）" % n,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) != QMessageBox.Yes:
            return
        for c in hits:
            c.pop("filter", None)
        self.push_history()
        self._after_edit()
        self.render_frame(self._t)
        self._refresh_fx_panel()
        TOAST.toast_ok(self, "已清空", "删除 %d 个片段的滤镜" % n, duration=2000)

    # ---------- 背景栏数据（背景页签用；页面在左栏内） ----------
    def _load_bg_items(self):
        """读素材库 asset_index 里 kind=bg 的条目（首次调用时缓存）。"""
        if self._bg_items:
            return self._bg_items
        try:
            import asset_paths as AP
            import json as _json
            root = AP.ensure_library(scan=False)
            if not root:
                return []
            p = os.path.join(root, "asset_index.json")
            with open(p, encoding="utf-8-sig") as f:
                idx = _json.load(f)
        except Exception:
            return []
        out = []
        for e in idx:
            if not isinstance(e, dict) or e.get("kind") != "bg":
                continue
            rel = str(e.get("file") or "").replace("\\", "/")
            if not rel:
                continue
            full = os.path.join(root, rel.replace("/", os.sep))
            if not os.path.isfile(full):
                continue
            # 分类 = 父目录名（"background/商店/xx.webp" -> "商店"）
            parts = rel.split("/")
            cat = parts[-2] if len(parts) >= 3 else "未分类"
            # 二级目录（"学校、工作/羽丘"）合并成 "学校、工作·羽丘"
            if len(parts) >= 4:
                cat = "%s·%s" % (parts[-3], parts[-2])
            out.append({"full": full, "rel": rel, "name": str(e.get("name") or ""),
                        "cat": cat})
        self._bg_items = out
        return out

    def _bg_categories(self):
        """背景分类列表（按条目数降序）。"""
        from collections import Counter
        c = Counter(b["cat"] for b in self._load_bg_items())
        return [k for k, _ in c.most_common()]

    def _rebuild_bg_cards(self, *_a):
        """渲染背景页：**按分类折叠**（和角色页同款交互）。

        用户反馈「背景按钮点击太慢」——原来一次建 400 张缩略图卡（每张
        都要 QImageReader 解码），切页要几秒。改成分组折叠：
          · 首屏只建分类标题卡（39 个，几十 ms）
          · 点开某分类才解码并建该分类的缩略图（最多几十张）
          · 同一时刻只展开一个分类（与角色页一致，方便找）
        分类下拉同步：选中某分类等价于展开它。
        """
        items = self._load_bg_items()
        if not items:
            self.bg_empty.setText("素材库里没有背景图\n"
                                  "（资产管理里确认素材库位置）")
            self.bg_empty.setVisible(True)
            self.bg_count.setText("")
            return
        # 首次填充分类下拉（除「全部」外按条数降序）
        if self.bg_combo.count() <= 1:
            with contextlib.suppress(Exception):
                self.bg_combo.blockSignals(True)
                for cat in self._bg_categories():
                    self.bg_combo.addItem(cat)
                self.bg_combo.blockSignals(False)
        # 清空
        while self.bg_flow.count():
            it = self.bg_flow.takeAt(0)
            w = it.widget() if hasattr(it, "widget") else it
            if isinstance(w, QWidget):
                w.deleteLater()
        with contextlib.suppress(Exception):
            self.bg_host.clear_cards()
        # 分类 -> 条目
        from collections import Counter, OrderedDict
        groups = OrderedDict()
        for b in items:
            groups.setdefault(b["cat"], []).append(b)
        # v3.6.6：分类挪到左树后，内容区只显示**选中分类**的图；
        # 「全部」则按分类分组列出（保留分组标题卡，认出图的出处）。
        sel = self._tree_selected()
        if sel is not None and sel not in groups:
            sel = None
            self._tree_sel["bg"] = None
        ordered = sorted(groups.items(), key=lambda kv: -len(kv[1]))
        if sel is not None:
            ordered = [(cat, arr) for cat, arr in ordered if cat == sel]
        self.bg_count.setText("%d 张 / %d 类" % (len(items), len(groups)))
        for cat, arr in ordered:
            if sel is None:
                # 「全部」：只列分类标题卡（点它 = 在左树里选中该分类）。
                # 原来靠折叠规避一次建 1053 张缩略图卡的卡顿 —— 实测不折叠
                # 时建卡+布局要 13.6s，完全不能接受。
                c = _BgCateCard(cat, len(arr), expanded=True,
                                on_toggle=lambda c=cat: self._tree_pick(c),
                                parent=self.bg_host)
                self.bg_host.register_card(c)
                self.bg_flow.addWidget(c)
                continue
            for b in arr:
                pm = self._bg_thumb(b["full"])
                self.bg_flow.addWidget(_BgCard(b, pm,
                                               on_click=self._apply_background,
                                               parent=self.bg_host))
        self.bg_empty.setVisible(False)

    def _toggle_bg_cat(self, cat):
        """展开/收起某个背景分类（同一时刻只展开一个，与角色页一致）。"""
        self._bg_open = None if getattr(self, "_bg_open", None) == cat else cat
        # 下拉回到「全部」——展开状态由 _bg_open 表达，避免两处状态打架
        with contextlib.suppress(Exception):
            if self.bg_combo.currentIndex() != 0:
                self.bg_combo.blockSignals(True)
                self.bg_combo.setCurrentIndex(0)
                self.bg_combo.blockSignals(False)
        self._rebuild_bg_keeping(cat)

    def _rebuild_bg_keeping(self, cat):
        """重建背景页，并让被点的分类标题卡停在原视口位置。"""
        from PySide6.QtCore import QTimer
        w0 = None
        for i in range(self.bg_flow.count()):
            it = self.bg_flow.itemAt(i)
            w = it.widget() if hasattr(it, "widget") else it
            if type(w).__name__ == "_BgCateCard" and getattr(w, "cat", None) == cat:
                w0 = w
                break
        vy = None
        if w0 is not None:
            try:
                # 用 mapTo 拿视口内 y；QPoint 未在本模块导入，用 Qt 的
                # globalPos 换算（等价且不加 import）
                from PySide6.QtCore import QPoint as _QP
                vy = w0.mapTo(self.bg_scroll.viewport(), _QP(0, 0)).y()
            except Exception:
                vy = None
        self._rebuild_bg_cards()
        if vy is None:
            return

        def _fix():
            for i in range(self.bg_flow.count()):
                it = self.bg_flow.itemAt(i)
                w = it.widget() if hasattr(it, "widget") else it
                if type(w).__name__ == "_BgCateCard" \
                        and getattr(w, "cat", None) == cat:
                    with contextlib.suppress(Exception):
                        sb = self.bg_scroll.verticalScrollBar()
                        sb.setValue(max(0, w.y() - vy))
                    return
        QTimer.singleShot(0, _fix)
        QTimer.singleShot(40, _fix)

    def _bg_thumb(self, path):
        cache = getattr(self, "_bg_thumb_cache", None)
        if cache is None:
            cache = self._bg_thumb_cache = {}
        if path in cache:
            return cache[path]
        pm = None
        try:
            from PySide6.QtGui import QPixmap, QImageReader
            r = QImageReader(path)
            r.setScaledSize(QSize(96, 54))     # 直接让 Qt 解码到小尺寸（快）
            img = r.read()
            if not img.isNull():
                pm = QPixmap.fromImage(img)
        except Exception:
            pm = None
        cache[path] = pm
        return pm

    def _apply_background(self, bg):
        """点背景卡：把该图设为**当前时刻**生效的背景。

        做法：写一个 cover 满幅 image clip 到最底视频轨，从当前时刻起
        延续到工程末尾（或下一个背景 clip 起点前）。这样既有即时预览，
        导出时也自然变成 changeBg。
        """
        t = float(getattr(self, "_t", 0.0) or 0.0)
        try:
            import video_source as VS
            src = VS.probe_source(bg["full"])
        except Exception as e:
            TOAST.toast_warn(self, "背景加载失败", str(e)[:120])
            return
        # 找/建底轨（BG 命名优先，否则最前可见视频轨）
        tid = None
        aid = getattr(self, "_cur_aid", None)
        for tr in V._tracks_of(self.proj, aid):
            if tr.get("kind") == "video" and not tr.get("hidden") \
                    and str(tr.get("name") or "").upper().startswith("BG"):
                tid = tr.get("id")
                break
        if tid is None:
            ok, _m, tid = V.add_track(self.proj, "video", "BG", aid=aid)
            if not ok:
                TOAST.toast_warn(self, "建立背景轨失败", _m, duration=2500)
                return
        tr = V.find_track(self.proj, tid, aid)
        # 时长：到工程末尾（至少 5s），并让位于当前时刻之后的旧背景 clip
        dur_end = max(V.project_duration(self.proj, aid), t + 5.0)
        dur = max(V.MIN_DUR, dur_end - t)
        clip = V.new_clip(src, t, dur)
        lay = clip["layout"]
        lay["x"], lay["y"], lay["scale"] = 0.5, 0.5, 1.0
        lay["cover"] = True          # 背景铺满（WebGAL changeBg 语义）
        # 与同轨后续背景冲突时，把新 clip 截到下一个起点
        nxt = [float(c.get("start") or 0.0)
               for c in (tr.get("clips") or [])
               if float(c.get("start") or 0.0) > t + 1e-6]
        if nxt:
            clip["dur"] = round(min(float(clip["dur"]), min(nxt) - t), 3)
            if clip["dur"] < V.MIN_DUR:
                clip["dur"] = V.MIN_DUR
        ok, cid = V.add_clip(self.proj, tid, clip, aid=aid)
        if not ok:
            TOAST.toast_warn(self, "背景插入失败", cid, duration=2500)
            return
        self.push_history()
        self.timeline.refresh()
        self.render_frame(self._t)
        self._after_edit()
        TOAST.toast_ok(self, "背景已设置", bg.get("name") or os.path.basename(
            bg["full"]),
                 duration=1800)
    def _rebuild_effect_cards(self):
        """特效页：按分类分组列出 206 个演出特效，点卡片=在当前时刻插入。

        数据源 stage_effects（来自《WebGAL 高级演出特效代码整合》docx）。
        特效是**按时刻生效的指令**，写进 proj["effects"]（[{t,cmd}]），
        导出时按时刻原样 emit 回引擎——这条链路 webgal_import 已经在用
        （导入端把 setTransform/setTempAnimation 留档到 effects）。
        """
        import stage_effects as SE
        cur_aid = getattr(self, "_cur_aid", None)
        # v3.6.2：运镜编辑器是左栏顶部的常驻面板（构建期插入，见 _build），
        # 这里只管下面的现成特效库。编辑器不入流动布局——FlowLayout 会把
        # 整宽面板挤成卡片大小。
        # v3.6.6：分类挪到左树 —— 选中某分类时内容区只列该分类，
        # 「全部」时按分类分组列出（标题卡只做视觉分组，不再折叠）。
        sel = self._tree_selected()
        all_cats = [c for c, _n in SE.CATEGORIES]
        if sel is not None and sel not in all_cats and sel != "氛围光效":
            sel = None
            self._tree_sel["template"] = None

        # v3.6.2：**氛围光效**置顶（用官方引擎真支持的滤镜拼出的布光观感）。
        # 它和下面的「206 个演出特效」是两套东西：光效库只有 13 条、每条
        # 是精调过的双层参数（bg+fig），点一下同时作用于两层。
        with contextlib.suppress(Exception):
            import light_effects as LE
            if sel in (None, "氛围光效"):
                exp_light = (sel == "氛围光效")
                if sel is None:
                    # 「全部」：只列分类标题卡（点它 = 在左树里选中该分类）
                    c = _FxCateCard("氛围光效", len(LE.LIGHT_PRESETS),
                                    expanded=True,
                                    on_toggle=lambda: self._tree_pick("氛围光效"),
                                    parent=self.asset_host)
                    self.asset_host.register_card(c)
                    self.asset_flow.addWidget(c)
                for p in LE.LIGHT_PRESETS:
                    self.asset_flow.addWidget(
                        _FxCard({"name": p["name"], "desc": p["desc"],
                                 "kind": "transform", "_light": p},
                                self._apply_light_preset,
                                parent=self.asset_host))

        for cat, cnt in SE.CATEGORIES:
            items = SE.by_category(cat)
            if not items:
                continue
            if sel is not None and cat != sel:
                continue
            if sel is None:
                c = _FxCateCard(cat, len(items), expanded=True,
                                 on_toggle=lambda c=cat: self._tree_pick(c),
                                 parent=self.asset_host)
                self.asset_host.register_card(c)
                self.asset_flow.addWidget(c)
                continue
            for e in items:
                self.asset_flow.addWidget(_FxCard(e, self._apply_stage_effect,
                                                  parent=self.asset_host))
        self.asset_empty.setVisible(False)

    def _toggle_fx_cat(self, cat):
        s = getattr(self, "_fx_open", None)
        if s is None:
            s = self._fx_open = set()
        if cat in s:
            s.discard(cat)
        else:
            s.add(cat)
        self._rebuild_keeping(
            lambda w: (type(w).__name__ == "_FxCateCard"
                       and getattr(w, "cat", None) == cat))

    def _apply_stage_effect(self, eff):
        """把特效指令插入当前时刻（写 proj["effects"]）。"""
        t = float(getattr(self, "_t", 0.0) or 0.0)
        codes = [str(c).strip().rstrip(";") for c in (eff.get("code") or [])
                 if str(c).strip()]
        if not codes:
            return
        effs = self.proj.get("effects")
        if not isinstance(effs, list):
            effs = self.proj["effects"] = []
        for c in codes:
            effs.append({"t": round(t, 3), "cmd": c + ";"})
        # effects 需按时刻有序（导出/合成都按序扫）
        with contextlib.suppress(Exception): effs.sort(key=lambda x: float(x.get("t") or 0.0))
        self.push_history()
        self._after_edit()
        TOAST.toast_ok(self, "特效已插入", "%s（%.2fs，%d 条指令）" % (eff.get("name") or "特效", t,
                                     len(codes)),
                 duration=2200)

    # ---------- v3.6.2：多段路径运镜 ----------
    # ---------- v3.6.2：批量脚本操作 ----------
    # ---------- v3.6.2：氛围光效 / 人物投影 ----------
    def _apply_light_preset(self, eff):
        """把一条氛围光效预设落到当前时刻（背景 + 立绘各一条 setTransform）。

        与「206 个演出特效」的区别：那些是单条指令、单一 target；光效预设
        是**成对**的（bg 参数给背景、fig 参数给立绘），因为光效要让两层
        协调才像"打光"，只调一层会脱节。
        """
        import light_effects as LE
        p = (eff or {}).get("_light") or LE.by_name((eff or {}).get("name"))
        if not p:
            return
        t = float(getattr(self, "_t", 0.0) or 0.0)
        effs = self.proj.get("effects")
        if not isinstance(effs, list):
            effs = self.proj["effects"] = []
        n = 0
        target = p.get("target", "both")
        for layer, tgt in (("bg", "bg-main"), ("fig", "fig-center")):
            if target not in ("both", layer) and not (target == "fig"
                                                      and layer == "fig"):
                if target == "bg" and layer == "fig":
                    continue
                if target == "fig" and layer == "bg":
                    continue
            cmd = LE.to_transform_cmd(p["name"], target=tgt)
            if not cmd:
                continue
            effs.append({"t": round(t, 3), "cmd": cmd})
            n += 1
        if not n:
            return
        with contextlib.suppress(Exception): effs.sort(key=lambda x: float(x.get("t") or 0.0))
        self.push_history()
        self._after_edit()
        TOAST.toast_ok(self, "光效已应用", "%s（%.2fs，%d 条指令）" % (p["name"], t, n), duration=2400)

    def _add_shadow(self, who=None):
        """给指定角色加地面投影（用贴图 clip 实现，官方引擎真能渲染）。

        为什么用贴图：官方 WebGAL 4.6.6 的滤镜注册表里没有投影能力
        （见 light_effects.LIMITS）。但投影本质是「一张铺在地面的图」，
        用普通 image clip 就能做到，导出后真能看到。
        """
        import character_shadow as CS
        aid = getattr(self, "_cur_aid", None)
        # 找该角色的立绘 clip（按 FIG-<角色> 轨名）
        who = str(who or "").strip()
        figs = []
        for tr in V._tracks_of(self.proj, aid):
            if not isinstance(tr, dict) or tr.get("kind") != "video":
                continue
            nm = str(tr.get("name") or "")
            if not nm.upper().startswith("FIG"):
                continue
            ch = nm[4:].lstrip("-_")
            if who and ch != who:
                continue
            for c in (tr.get("clips") or []):
                figs.append((ch, tr, c))
        if not figs:
            TOAST.toast_warn(self, "没有立绘", "先给角色上一条立绘 clip，再加投影")
            return
        ch, tr, c = figs[0]
        lay = V.layout_at(c)
        # 按当前环境光决定影子浓度（暗场景影子淡）
        cur_light = getattr(self, "_cur_light_name", None)
        conc = CS.preset_concentration(cur_light) if cur_light else 0.38
        s_layout = CS.place_shadow(lay, self.proj.get("width", 1920),
                                   self.proj.get("height", 1080),
                                   concentration=conc)
        # 生成贴图
        png = CS.make_shadow_png(
            os.path.join(getattr(self, "proj_dir", "") or
                         os.path.expanduser("~"),
                         "_shadow_%s.png" % (ch or "default")),
            concentration=conc, softness=0.55)
        # 建一条 SHADOW-<角色> 轨，clip 覆盖人物 clip 的时间范围
        sname = CS.shadow_track_name(ch)
        strack = None
        for t2 in V._tracks_of(self.proj, aid):
            if isinstance(t2, dict) and str(t2.get("name")) == sname:
                strack = t2
                break
        if strack is None:
            # add_track 返回 (ok, msg, track_id) —— 是 id 字符串不是轨道字典，
            # 要按 id 回查真实轨道对象（否则拿到 str 后续全崩）
            try:
                _ok, _msg, _tid = V.add_track(self.proj, "video", sname, aid=aid)
                if _ok:
                    for t2 in V._tracks_of(self.proj, aid):
                        if isinstance(t2, dict) and str(t2.get("id")) == str(_tid):
                            strack = t2
                            break
            except Exception:
                strack = None
        if strack is None:
            TOAST.toast_warn(self, "加投影失败", "无法创建投影轨")
            return
        try:
            sc = V.new_clip(V.new_source("image", png),
                            float(c.get("start") or 0.0),
                            float(c.get("dur") or 5.0))
            sc["layout"] = dict(s_layout)
            strack.setdefault("clips", []).append(sc)
            # 投影必须在人物**下面**：把它移到人物轨之前
            with contextlib.suppress(Exception):
                trucks = self.proj.get("tracks") or []
                if strack in trucks and tr in trucks:
                    trucks.remove(strack)
                    trucks.insert(trucks.index(tr), strack)
        except Exception as e:
            TOAST.toast_warn(self, "加投影失败", str(e))
            return
        self.push_history()
        self.timeline.refresh()
        self._after_edit()
        TOAST.toast_ok(self, "投影已添加", "%s（浓度 %.0f%%）" % (sname, conc * 100), duration=2600)

    def _clear_shadows(self):
        """移除所有投影轨（SHADOW-*）。"""
        tracks = self.proj.get("tracks") or []
        keep = [t for t in tracks if not str(t.get("name") or "")
                .upper().startswith("SHADOW")]
        n = len(tracks) - len(keep)
        if n <= 0:
            TOAST.toast_info(self, "没有投影", "当前工程里没有投影轨", duration=2000)
            return
        self.proj["tracks"] = keep
        self.push_history()
        self.timeline.refresh()
        self._after_edit()
        TOAST.toast_ok(self, "已移除投影", "清理 %d 条投影轨" % n, duration=2200)

    def _run_batch(self, name, extra=None):
        """执行一个批处理动作（由 batch_bar 触发）。

        统一流程：算新工程 -> 有改动才替换 + 存档 + 刷新；无改动如实告知。
        **一定走 push_history()**：批量改一批东西，用户很可能要撤销。
        """
        import batch_ops as BO
        extra = extra or {}
        aid = getattr(self, "_cur_aid", None)
        try:
            if name == "apply_filter":
                filt = getattr(self, "_cur_filter_preset", None)
                if not filt:
                    self._batch_report("先去「滤镜」页选一个滤镜再批量套用", False)
                    return
                scope = int(extra.get("scope") or 0)
                which = {0: "all", 1: "fig", 2: "bg"}.get(scope, "all")
                newp, st = BO.apply_filter_batch(self.proj, filt, which=which,
                                                 aid=aid)
                msg = "套用滤镜到 %d 个片段（%s）" % (
                    st["updated"], {0: "全部", 1: "只立绘",
                                    2: "只背景"}.get(scope, "全部"))
            elif name == "clear_filter":
                which = {0: "all", 1: "fig",
                         2: "bg"}.get(int(extra.get("scope") or 0), "all")
                newp, st = BO.apply_filter_batch(self.proj, None, which=which,
                                                 aid=aid)
                msg = "清除 %d 个片段的滤镜" % st["updated"]
            else:
                newp, st, msg = BO.run_preset(self.proj, name, aid=aid)
        except Exception as e:
            self._batch_report("批处理失败：%s" % e, False)
            return
        if not any((st or {}).values()):
            self._batch_report("%s —— 没有需要改动的地方" % msg, True)
            return
        self.proj = newp
        self.push_history()
        with contextlib.suppress(Exception): self.timeline.refresh()
        self._after_edit()
        self._batch_report(msg, True)
        TOAST.toast_ok(self, "批量操作完成", msg, duration=2600)

    def _batch_report(self, text, ok=True):
        bar = getattr(self, "_batch_bar", None)
        if bar is not None:
            with contextlib.suppress(Exception):
                bar.report(text, ok)
                return

    def _apply_camera_path(self, payload):
        """把运镜编辑器生成的多段路径落到当前时刻。

        payload = {"paths": [{"level": "stage"/"fig", "cmd": "setTempAnimation:..."}]}
        背景与立绘各一条 → 这就是对方的「独立构图」：两层用各自的 keyframes，
        引擎按 -target 分别作用，互不干扰。
        """
        paths = (payload or {}).get("paths") or []
        if not paths:
            return
        t = float(getattr(self, "_t", 0.0) or 0.0)
        effs = self.proj.get("effects")
        if not isinstance(effs, list):
            effs = self.proj["effects"] = []
        n = 0
        for p in paths:
            cmd = str(p.get("cmd") or "").strip()
            if not cmd.startswith("setTempAnimation"):
                continue
            effs.append({"t": round(t, 3),
                         "cmd": cmd if cmd.endswith(";") else cmd + ";"})
            n += 1
        if not n:
            return
        with contextlib.suppress(Exception): effs.sort(key=lambda x: float(x.get("t") or 0.0))
        self.push_history()
        self._after_edit()
        TOAST.toast_ok(self, "运镜已应用", "%.2fs · %d 条路径（%s）" % (
                t, n, "背景+立绘独立构图" if n > 1 else "单层"),
                 duration=2600)

    def _on_camera_preview(self, data):
        """运镜编辑器预览：把采样结果作用到实时预览的舞台上。

        走同一条 setCamera 通道（页面里用 CSS transform 作用在 #stagebox），
        所以编辑器看到的 = 预览页看到的 = 导出后引擎跑的（口径同源）。
        """
        if not getattr(self, "_preview_real", False):
            return
        wv = getattr(self, "_webview", None)
        if wv is None:
            return
        st = (data or {}).get("stage") or {}
        sc = st.get("scale") or {}
        po = st.get("position") or {}
        cam = {"active": True, "p": float(st.get("_p") or 0),
               "scaleX": float(sc.get("x", 1.0) or 1.0),
               "scaleY": float(sc.get("y", 1.0) or 1.0),
               "x": float(po.get("x", 0.0) or 0.0) / 1280.0 * 100.0,
               "y": float(po.get("y", 0.0) or 0.0) / 720.0 * 100.0}
        with contextlib.suppress(Exception): wv._send("setCamera", cam)

    def _on_camera_reset(self):
        wv = getattr(self, "_webview", None)
        if wv is not None:
            with contextlib.suppress(Exception): wv._send("setCamera", {"active": False})

    # ---------- v3.7.10（3.4）：背景转场时长可调 ----------
    def _bg_ms_bounds(self):
        """(最小, 最大, 默认) 毫秒，直接取导出侧常量，避免两处各写一套。"""
        import bg_transition as BT
        return (int(getattr(BT, "_MS_MIN", 50)),
                int(getattr(BT, "_MS_MAX", 5000)),
                int(getattr(BT, "DEFAULT_MS", 600)))

    def _bg_transition_ms(self):
        """当前该用的背景转场时长（ms）：工程已配 > 本次会话暂存 > 默认。"""
        lo, hi, dflt = self._bg_ms_bounds()
        bt = (self.proj or {}).get("bg_transition") or {}
        v = 0
        if isinstance(bt, dict):
            try:
                v = int(bt.get("duration_ms") or 0)
            except (TypeError, ValueError):
                v = 0
        if v <= 0:
            v = int(getattr(self, "_bg_tr_ms", 0) or dflt)
        return max(lo, min(hi, int(v)))

    def _build_bg_transition_ms_row(self):
        """转场页顶部一行：背景转场时长（ms）输入框（v3.7.10 / 3.4）。

        绑定 `proj["bg_transition"]["duration_ms"]`：
          · 打开/重刷本页时回显工程里已有的时长（选中已有转场 = 看到它的
            真实时长，而不是永远显示卡片写死的那个数）；
          · 改这里 => 立即写回工程（已有转场时），随后点任意转场卡片都用
            这个值（`_bg_ms_user_set` 标记「用户亲手动过」，卡片预设自带的
            时长只在没动过时生效）；
          · 保存重开不丢：duration_ms 在 video_model._sanitize_bg_transition
            白名单里，范围 50~5000 与本控件完全一致。
        """
        lo, hi, dflt = self._bg_ms_bounds()
        # v3.7.11：本页去掉左侧分类列表后卡片区变宽，原来写死的 348px
        # （按跨两张 168px 卡片算的）会独占一行、右边留半行空槽。改成
        # `_FullWidthRow`：宽度跟随内容区，整行由 label + 输入框 + 提示组成。
        box = _FullWidthRow(self.asset_host)
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 6, 0, 2)
        lay.setSpacing(8)
        lay.addWidget(StrongBodyLabel("转场时长", box))
        spin = TH.fix_spinbox(SpinBox(box))
        spin.setRange(lo, hi)
        spin.setSingleStep(50)
        spin.setValue(self._bg_transition_ms())
        # 不再横向拉伸：整行变宽后一个 300+px 的输入框很难看，固定 150 更稳
        spin.setFixedWidth(150)
        lay.addWidget(spin)
        tip = CaptionLabel("%d~%d ms　作用于背景转场" % (lo, hi), box)
        tip.setStyleSheet("color:%s;" % TH.t("text_dim"))
        lay.addWidget(tip)
        lay.addStretch(1)
        spin.valueChanged.connect(self._on_bg_transition_ms)
        self.asset_flow.addWidget(box)
        # 登记到 host：resize 时按内容区宽度同步（与 _FullWidthCard 同机制）
        self.asset_host.register_card(box)
        self._bg_tr_spin = spin
        return box

    def _on_bg_transition_ms(self, ms):
        """SpinBox 改了时长：记住（点卡片时用），已有转场则立即写回工程。"""
        lo, hi, _ = self._bg_ms_bounds()
        ms = max(lo, min(hi, int(ms)))
        self._bg_tr_ms = ms
        self._bg_ms_user_set = True
        bt = (self.proj or {}).get("bg_transition")
        if not isinstance(bt, dict) or not bt:
            return                       # 还没选转场：只暂存，等点卡片
        if int(bt.get("duration_ms") or 0) == ms:
            return
        bt["duration_ms"] = ms
        self.push_history()
        self._after_edit()

    def _rebuild_transition_cards(self):
        """转场页：引擎预设 + **背景转场**（点卡片=设为全片转场）。

        转场是**工程级**选择（WebGAL 的 setTransition 一次设置全程生效），
        所以这里不是逐 clip 应用，而是写 proj["transition"]；导出侧
        （WebGAL + 视频）据此还原。当前已选中的预设卡片高亮。

        v3.7.1：顶部新增三张「背景转场」卡片（渐变交叉 / 渐变黑场 / 关闭），
        写的是 proj["bg_transition"] —— 这是**视频导出专用**的背景层转场，
        与下面引擎预设是两套东西（引擎预设走 WebGAL setTransition，视频侧
        只做近似）。用户要「导出视频里有效」的是前者。
        """
        import transitions as TR
        import bg_transition as BT
        cur = (self.proj or {}).get("transition") or {}
        cur_name = str(cur.get("name") or "")
        cur_bg = BT.config(self.proj)          # (kind,秒) 或 None
        # v3.7.11：本页不再有左侧分类列表（用户要求「只保留右侧卡片区」），
        # 下面所有卡片一律全量展示；残留的分类选中项清掉，避免卡片被过滤。
        self._tree_sel["transition"] = None

        # ---- v3.7.10（3.4）：转场时长（ms）可调，回显工程现值 ----
        self._build_bg_transition_ms_row()

        # ---- 背景转场（视频导出生效）----
        # v3.7.16：移除「渐变黑场」选项（与旧 _scene_fade 的黑场残留混淆，
        # 造成整片闪烁）。只留渐变 + 关闭。
        bg_opts = (
            ("背景渐变", "旧背景淡出、新背景淡入，同时可见（交叉渐变）",
             BT.KIND_CROSSFADE),
            ("背景转场：关", "背景硬切，不做任何过渡", BT.KIND_NONE),
        )
        for title, desc, kind in bg_opts:
            on = (cur_bg is not None and cur_bg[0] == kind) or \
                 (cur_bg is None and kind == BT.KIND_NONE)
            card = _TemplateCard(
                ("✓ " if on else "") + title,
                desc + ("　【导出视频有效】" if kind != BT.KIND_NONE else ""),
                (lambda k=kind: self._apply_bg_transition(k)),
                self.asset_host)
            self.asset_flow.addWidget(card)

        # ---- v3.7.2：五种引擎转场在视频侧的真实还原 ----
        # 滑入/推拉/模糊/冲击波原来只在 WebGAL 导出里有效、视频侧退化成
        # 交叉渐变；现在视频侧也真做了，所以这里单独列一块，点卡片同时写
        # bg_transition（视频）与 transition（WebGAL），一个选择两边都对。
        cur_bg_name = ""
        try:
            cb = (self.proj or {}).get("bg_transition") or {}
            cur_bg_name = str(cb.get("name") or "")
        except Exception:
            cur_bg_name = ""
        for preset_name in ("左侧滑入", "右侧滑入", "底部滑入",
                            "模糊过渡", "推拉", "冲击波"):
            p = TR.by_name(preset_name)
            if not p:
                continue
            on = (cur_bg_name == p["name"])
            card = _TemplateCard(
                ("✓ " if on else "") + p["name"],
                (p.get("desc") or "") + "　【导出视频有效】",
                (lambda pn=preset_name: self._apply_transition_effect(pn)),
                self.asset_host)
            self.asset_flow.addWidget(card)

        # ---- v3.7.16：BGM 淡入 / 淡出**拆开**（用户要求）----
        # 原来「淡入淡出」绑在一张卡上（2s/2s 一起开关），但实际需求常常
        # 只要一头：整条 BGM 的开头淡入、结尾淡出；或者只有片段衔接处的
        # 短淡入。拆成两组独立卡片，互不影响。
        cur_fade = (self.proj or {}).get("bgm_fade") or {}
        fi = int(cur_fade.get("fade_in") or 0)
        fo = int(cur_fade.get("fade_out") or 0)
        # 淡入组：（时长ms, 标题, 说明）；None=关
        fade_in_opts = (
            (2000, "BGM 淡入：2 秒", "每段 BGM 起点用 2 秒渐入　【导出有效】"),
            (800, "BGM 淡入：0.8 秒", "短淡入，适合片段衔接　【导出有效】"),
            (None, "BGM 淡入：关", "BGM 起点直接切入（默认）"),
        )
        fade_out_opts = (
            (2000, "BGM 淡出：2 秒", "每段 BGM 收尾用 2 秒渐出　【导出有效】"),
            (800, "BGM 淡出：0.8 秒", "短淡出，适合片段衔接　【导出有效】"),
            (None, "BGM 淡出：关", "BGM 收尾直接切出（默认）"),
        )
        for group, cur_ms in ((fade_in_opts, fi), (fade_out_opts, fo)):
            _which = ("fade_in" if group is fade_in_opts else "fade_out")
            for ms, title, desc in group:
                on = (ms is not None and cur_ms == ms) or \
                     (ms is None and cur_ms <= 0)
                # v3.10.3（用户：「使过渡卡片能够拖动，拖动到 clip 上应用于
                # 这个 clip」）：带 drag_payload 后可以拖到时间轴某一段上，
                # 只作用于那一段（写 clip 级字段，比工程级更具体、优先生效）。
                #
                # 点「应用」仍是老的工程级行为（作用于全部 BGM），
                # 拖拽才是精确控制 —— 两者并存，不破坏既有习惯。
                _payload = (None if ms is None else
                            {"kind": "bgm_fade", "which": _which,
                             "ms": int(ms)})
                card = _TemplateCard(
                    ("✓ " if on else "") + title, desc,
                    (lambda kind=group, ms_=ms: self._apply_bgm_fade(
                        {"fade_in" if kind is fade_in_opts else "fade_out":
                         ms_} if ms_ is not None
                        else {"off_kind":
                              "in" if kind is fade_in_opts else "out"})),
                    self.asset_host,
                    drag_payload=_payload)
                self.asset_flow.addWidget(card)

        # ---- v3.11.8：人物 clip 淡入 / 淡出（拖到单个立绘 clip 上）----
        #
        # 与 BGM 那组卡片完全对称：
        #   · 点「应用」= 给当前选中的 clip 加（没有选中则提示）
        #   · 拖到时间轴某个 clip 上 = 只作用于那一段（精确控制）
        #
        # 数据落到 clip["fade_in_ms"] / clip["fade_out_ms"]，
        # 由 video_model.fade_alpha_at 计算系数，
        # video_export._paste_prep 按 lay["alpha"] 缩放 —— 预览与导出自动一致。
        _fig_fade_in_opts = (
            (1000, "人物淡入：1 秒", "立绘从透明渐显　拖到某个立绘片段上生效"),
            (500, "人物淡入：0.5 秒", "短淡入，适合快速切换"),
            (2000, "人物淡入：2 秒", "长淡入，适合场景开场"),
            (None, "人物淡入：关", "立绘直接出现（默认）"),
        )
        _fig_fade_out_opts = (
            (1000, "人物淡出：1 秒", "立绘渐隐为透明　拖到某个立绘片段上生效"),
            (500, "人物淡出：0.5 秒", "短淡出，适合快速切换"),
            (2000, "人物淡出：2 秒", "长淡出，适合场景收尾"),
            (None, "人物淡出：关", "立绘直接消失（默认）"),
        )
        for _opts, _which, _group in (
                (_fig_fade_in_opts, "fade_in", "fig_in"),
                (_fig_fade_out_opts, "fade_out", "fig_out")):
            for _ms, _title, _desc in _opts:
                # 选中 clip 上是否已有这个值 -> 打勾
                _sel = None
                with contextlib.suppress(Exception):
                    _sel = self._sel_clip_obj()
                _curv = 0
                if isinstance(_sel, dict):
                    with contextlib.suppress(Exception):
                        _curv = int(_sel.get(
                            "fade_in_ms" if _which == "fade_in"
                            else "fade_out_ms") or 0)
                _on = ((_ms is None and _curv <= 0)
                       or (_ms is not None and _curv == int(_ms)))
                _payload = (None if _ms is None else
                            {"kind": "fig_fade", "which": _which,
                             "ms": int(_ms)})
                card = _TemplateCard(
                    ("✓ " if _on else "") + _title, _desc,
                    (lambda g=_group, m=_ms, w=_which:
                     self._apply_fig_fade(g, m, w)),
                    self.asset_host,
                    drag_payload=_payload)
                self.asset_flow.addWidget(card)

        # ---- 引擎原生转场预设（仅 WebGAL；已在上面的块里给了视频侧入口）----
        for p in TR.catalog():
            title = p["name"]
            if cur_name and cur_name == p["name"]:
                title = "✓ " + p["name"]
            card = _TemplateCard(
                title, p["desc"],
                (lambda pn=p["name"]: self._apply_transition(pn)),
                self.asset_host)
            self.asset_flow.addWidget(card)
        self.asset_empty.setVisible(False)
        # v3.7.11：无分类列表后卡片区占满面板宽度——按当前宽度重算列数并拉伸
        self._watch_asset_host_resize()
        self._fit_asset_card_widths()
        with contextlib.suppress(Exception):
            QTimer.singleShot(0, self._fit_asset_card_widths)

    def _apply_bgm_fade(self, cfg):
        """设置 BGM 淡入/淡出（v3.7.2，v3.7.16 拆分）。

        cfg 形态（**两键独立**，互不覆盖）：
          {"fade_in": ms}   只改淡入，淡出保持原值
          {"fade_out": ms}  只改淡出，淡入保持原值
          {"off_kind": "in"|"out"}  只关掉某一头
          {"fade_in": 0, "fade_out": 0} / None  全关（删键）
        单位毫秒；只作用于 BGM/音乐轨（见 video_export._fade_of），不碰配音。
        """
        if not isinstance(cfg, dict):
            cfg = {}
        cur = dict(self.proj.get("bgm_fade") or {})
        if "off_kind" in cfg:
            cur["fade_in" if cfg["off_kind"] == "in" else "fade_out"] = 0
        else:
            if "fade_in" in cfg:
                cur["fade_in"] = max(0, int(cfg["fade_in"]))
            if "fade_out" in cfg:
                cur["fade_out"] = max(0, int(cfg["fade_out"]))
        # 双头都是 0 = 没有任何淡变 -> 删键（老工程零 diff）
        fi = int(cur.get("fade_in") or 0)
        fo = int(cur.get("fade_out") or 0)
        if fi <= 0 and fo <= 0:
            self.proj.pop("bgm_fade", None)
            msg = "BGM 淡入/淡出已关闭（直接切入切出）"
        else:
            self.proj["bgm_fade"] = {"fade_in": fi, "fade_out": fo}
            parts = []
            if fi > 0: parts.append("淡入 %dms" % fi)
            if fo > 0: parts.append("淡出 %dms" % fo)
            msg = "BGM %s（导出视频与仅音轨都生效）" % " / ".join(parts)
        self.push_history()
        self._after_edit()
        if self._asset_tab == "transition":
            self._rebuild_asset_cards()
        TOAST.toast_ok(self, "BGM 淡入淡出", msg, duration=3000)


    def _sel_clip_obj(self):
        """当前时间轴选中的 clip dict（没有选中返回 None）。v3.11.8。"""
        with contextlib.suppress(Exception):
            panel = getattr(self, "timeline", None) or getattr(
                self, "clip_timeline", None)
            if panel is None:
                return None
            cid = panel.selected_clip_id()
            if not cid:
                return None
            for tr in (self.proj.get("tracks") or []):
                for c in (tr.get("clips") or []):
                    if c.get("id") == cid:
                        return c
        return None

    def _apply_fig_fade(self, group, ms, which):
        """点「人物淡入/淡出」卡片：给**当前选中的 clip** 加。

        v3.11.8。group 只用于日志区分（fig_in / fig_out），
        真正决定写哪个字段的是 which（fade_in / fade_out）。

        · ms=None  = 关掉这个 clip 的这一头
        · 没有选中 clip -> 提示「请先选中一个立绘片段」
        · 选中了但不在立绘轨 -> 提示
        """
        clip = self._sel_clip_obj()
        if not isinstance(clip, dict):
            TOAST.toast_warn(
                self, "请先选中一个立绘片段",
                "点时间轴上的立绘（FIG）片段，再点这张卡片；"
                "或者直接把卡片拖到那个片段上。", duration=4000)
            return
        # 校验：必须在立绘轨
        on_fig = False
        with contextlib.suppress(Exception):
            for tr in (self.proj.get("tracks") or []):
                if not str(tr.get("name") or "").upper().startswith("FIG"):
                    continue
                for c in (tr.get("clips") or []):
                    if c is clip:
                        on_fig = True
                        break
                if on_fig:
                    break
            if not on_fig:
                # 退一步：看 source 是不是 puppet
                sd = clip.get("source") or {}
                on_fig = (sd.get("kind") == "puppet")
        if not on_fig:
            TOAST.toast_warn(
                self, "只能用于立绘片段",
                "淡入淡出只对 FIG（立绘）轨的片段生效。", duration=3500)
            return

        key = "fade_in_ms" if which == "fade_in" else "fade_out_ms"
        if ms is None:
            clip.pop(key, None)
            msg = "%s 已关闭" % ("淡入" if which == "fade_in" else "淡出")
        else:
            clip[key] = max(0, int(ms))
            msg = "%s %dms（只作用于这一段）" % (
                "淡入" if which == "fade_in" else "淡出", int(ms))
        self.push_history()
        self._after_edit()
        with contextlib.suppress(Exception):
            if self._asset_tab == "transition":
                self._rebuild_asset_cards()
        TOAST.toast_ok(self, "人物%s" % ("淡入" if which == "fade_in"
                                        else "淡出"), msg, duration=3000)

    def _apply_transition_effect(self, preset_name):
        """点引擎预设卡片：**同时**写 WebGAL 转场与视频侧背景转场（v3.7.2）。

        为什么两处都写：用户点一张卡片，期望的是「这个转场在游戏和视频里
        都生效」。原来只写 proj["transition"]（仅 WebGAL），视频侧完全没反应。
        现在写两处，一个选择两边一致。
        """
        import transitions as TR
        p = TR.by_name(preset_name)
        if not p:
            TOAST.toast_warn(self, "转场不可用", "找不到该预设。", duration=2500)
            return
        t = TR.to_proj_transition(preset_name)
        if t is None:
            TOAST.toast_warn(self, "转场不可用", "引擎不支持该转场动画。",
                             duration=2500)
            return
        self.proj["transition"] = t
        # 视频侧：滑入方向/时长都从预设派生
        self._apply_bg_transition(None, preset=preset_name)
        if self._asset_tab == "transition":
            self._rebuild_asset_cards()

    def _apply_bg_transition(self, kind, preset=None):
        """设置背景/全片转场（v3.7.1/v3.7.2，v3.7.16 移除黑场）。

        kind = crossfade/none（基础两档），或传 preset（引擎预设名，
        用于 slide/zoom/blur/shockwave —— 方向、时长都从预设派生）。
        写 proj["bg_transition"]，**导出视频生效**。
        """
        import bg_transition as BT
        import transitions as TR
        if preset:
            p = TR.by_name(preset)
            if not p:
                TOAST.toast_warn(self, "转场不可用", "找不到该预设。", duration=2500)
                return
            vk = p["video_kind"]
            kind_map = {"slide": "slide", "zoom": "zoom", "blur": "blur",
                        "engine_only": "shockwave", "fade": BT.KIND_CROSSFADE}
            eff = kind_map.get(vk, BT.KIND_CROSSFADE)
            # v3.7.10（3.4）：用户在 SpinBox 里亲手动过时长就用它，否则沿用
            # 预设自带时长（点「模糊过渡」仍是 800ms，不会被默认 600 顶掉）
            p_ms = int(p["duration_ms"] or 600)
            ms = self._bg_transition_ms() if getattr(self, "_bg_ms_user_set", False) \
                else p_ms
            self.proj["bg_transition"] = {
                "kind": eff, "duration_ms": int(ms),
                "slide_dir": p.get("slide_dir") or "",
                "name": p["name"], "video_kind": vk, "at": "clip",
            }
            msg = ("%s（%dms，仅导出视频；背景片段边界自动过渡）"
                   % (p["name"], int(ms)))
        elif kind == BT.KIND_NONE:
            # v3.7.8 修复：这里原来是 pop("bg_transition")，于是
            # bg_transition.config() 会回退去读老字段 transition.video_kind，
            # 导出**仍然按交叉渐变过渡**（实测 pop 后 config 返回
            # ('crossfade', 0.3)）；而且「关」卡片永远打不上勾，用户点了
            # 没有任何反馈。改为显式写 kind="none"：config() 遇 none 返回
            # None（导出零介入），同时把「明确关闭」的意图持久化下来。
            self.proj["bg_transition"] = {"kind": BT.KIND_NONE,
                                          "duration_ms": int(BT.DEFAULT_MS),
                                          "at": "clip"}
            msg = "背景转场已关闭（硬切）"
        else:
            cur = BT.config(self.proj)
            dlg_ms = int(cur[1] * 1000) if cur else BT.DEFAULT_MS
            # v3.7.10（3.4）：SpinBox 里手动设过时长则以它为准
            if getattr(self, "_bg_ms_user_set", False):
                dlg_ms = self._bg_transition_ms()
            self.proj["bg_transition"] = {
                "kind": kind, "duration_ms": int(dlg_ms), "at": "clip",
            }
            msg = ("%s（%dms，仅导出视频；背景片段边界自动过渡）"
                   % ("背景渐变", dlg_ms))
        # 时长已落盘：后续以工程回显为准，别再让「用户改过」标记覆盖预设时长
        self._bg_ms_user_set = False
        self.push_history()
        self._after_edit()
        if self._asset_tab == "transition":
            self._rebuild_asset_cards()
        TOAST.toast_ok(self, "转场已设置", msg, duration=3000)

    def _apply_transition(self, name):
        """把某预设写入工程转场（None/无效名 = 恢复默认淡入淡出）。"""
        import transitions as TR
        t = TR.to_proj_transition(name)
        if t is None:
            TOAST.toast_warn(self, "转场不可用", "引擎不支持该转场动画。", duration=2500)
            return
        self.proj["transition"] = t
        self.push_history()
        self._after_edit()
        # 转场页需要重刷高亮
        if self._asset_tab == "transition":
            self._rebuild_asset_cards()
        TOAST.toast_ok(self, "转场已设置", "已恢复默认淡入淡出" if not t["enter"] and not t["exit"]
             else "%s（%dms，WebGAL 导出与视频导出都会带上）"
             % (name, t["duration_ms"]),
                 duration=2500)

    # ---------- A4 模板页（三张卡片背后的动作） ----------
    @staticmethod
    def _templates_dir():
        _base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(_base, "MuppetStudio", "templates")

    def _ensure_demo_assets(self):
        """生成/复用内置演示素材（渐变背景 + 两个半透明人形剪影），零外部版权素材。"""
        d = self._templates_dir()
        os.makedirs(d, exist_ok=True)
        bg = os.path.join(d, "demo_bg.png")
        fig_l = os.path.join(d, "demo_fig_left.png")
        fig_r = os.path.join(d, "demo_fig_right.png")
        if all(os.path.isfile(p) for p in (bg, fig_l, fig_r)):
            return bg, fig_l, fig_r
        from PIL import Image, ImageDraw
        W, H = 1920, 1080
        bg_img = Image.new("RGB", (W, H))
        px = bg_img.load()
        top = (38, 46, 78)
        bot = (120, 86, 96)
        for y in range(H):
            r = y / max(1, H - 1)
            row = tuple(int(top[i] + (bot[i] - top[i]) * r) for i in range(3))
            for x in range(W):
                px[x, y] = row
        bg_img.save(bg)

        def _silhouette(path, cx):
            canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            dr = ImageDraw.Draw(canvas)
            col = (24, 28, 40, 170)
            head_r = 74
            head_y = 300
            body_top = head_y + head_r - 6
            body_bot = 820
            half_top, half_bot = 96, 168
            dr.ellipse([cx - head_r, head_y - head_r, cx + head_r, head_y + head_r],
                       fill=col)
            dr.polygon([(cx - half_top, body_top), (cx + half_top, body_top),
                        (cx + half_bot, body_bot), (cx - half_bot, body_bot)],
                       fill=col)
            canvas.save(path)

        _silhouette(fig_l, int(W * 0.30))
        _silhouette(fig_r, int(W * 0.70))
        return bg, fig_l, fig_r

    def _src_for(self, path, kind="image"):
        """构造 source dict（尽量探测真实尺寸，探测不到用 0 兜底）。"""
        with contextlib.suppress(Exception):
            import video_source as VS
            src = VS.probe_source(path)
            if isinstance(src, dict) and src.get("path"):
                src["kind"] = kind
                return src
        return V.new_source(kind, path)

    def _load_template_blank(self):
        """空白 WebGAL 工程：project.new 语义 + 清空台词。"""
        self._pv_l2d_close()
        self._sources.close_all()
        self.proj = V.new_project()
        self.proj["dialogue"] = []
        self._loading = True
        self._apply_project(None)
        self._loading = False
        self._seed_history()
        self.seek(0.0)
        self.push_history()

    def _load_template_demo(self):
        """单背景+双立绘演示：BG 轨 + 两 FIG 轨 + 两条示例台词。"""
        bg, fig_l, fig_r = self._ensure_demo_assets()
        self._pv_l2d_close()
        self._sources.close_all()
        proj = V.new_project()
        proj["tracks"] = []
        proj["dialogue"] = []
        ok, _m, tid = V.add_track(proj, "video", "BG")
        if ok:
            V.add_clip(proj, tid, V.new_clip(self._src_for(bg), 0.0, 10.0))
        for path, name, x in ((fig_l, "FIG-1", 0.30), (fig_r, "FIG-2", 0.70)):
            ok, _m, tid = V.add_track(proj, "video", name)
            if not ok:
                continue
            clip = V.new_clip(self._src_for(path), 0.0, 10.0)
            lay = clip["layout"]
            lay["x"], lay["y"], lay["scale"] = x, 0.70, V.FIG_LAYOUT_SCALE
            V.add_clip(proj, tid, clip)
        proj["dialogue"] = [
            {"t": 0.5, "dur": 3.0, "who": "旁白",
             "text": "这是一个内置的演示模板。"},
            {"t": 4.0, "dur": 3.0, "who": "角色",
             "text": "背景与立绘均为程序生成，可自由编辑。"},
        ]
        self.proj = proj
        self.proj_dir = None
        with contextlib.suppress(Exception):
            self.timeline.set_proj_dir(self.proj_dir or "")
        with contextlib.suppress(Exception):
            # 2026-12-25（踩坑记录 1.7）：相对 voice.path 的解析基准
            V.set_proj_context(self.proj_dir)
        self._loading = True
        self._apply_project(None)
        self._loading = False
        self._seed_history()
        self.seek(0.0)
        self.push_history()
        TOAST.toast_ok(self, "模板", "已载入「单背景+双立绘演示」", duration=2500)

    def _import_webgal_dir(self):
        """导入 WebGAL game 目录：background→底轨，figure→上层轨（尽力而为）。"""
        d = QFileDialog.getExistingDirectory(self, "选择 WebGAL 游戏目录（含 game\\）")
        if not d:
            return
        game = os.path.join(d, "game")
        if not os.path.isdir(game):
            game = d
        bg_dir = os.path.join(game, "background")
        fig_dir = os.path.join(game, "figure")
        img_ext = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
        bg_files = sorted(f for f in os.listdir(bg_dir)
                          if os.path.isdir(bg_dir) and f.lower().endswith(img_ext)) \
            if os.path.isdir(bg_dir) else []
        fig_files = sorted(f for f in os.listdir(fig_dir)
                           if os.path.isdir(fig_dir) and f.lower().endswith(img_ext)) \
            if os.path.isdir(fig_dir) else []
        self._pv_l2d_close()
        self._sources.close_all()
        proj = V.new_project()
        proj["tracks"] = []
        proj["dialogue"] = []
        n = 0
        if bg_files:
            ok, _m, tid = V.add_track(proj, "video", "BG")
            if ok:
                t0 = 0.0
                for fn in bg_files[:8]:
                    # 同轨不允许重叠：背景图依次首尾相接
                    V.add_clip(proj, tid,
                               V.new_clip(self._src_for(os.path.join(bg_dir, fn)),
                                          t0, 10.0))
                    n += 1
                    t0 += 10.0
        fig_idx = 1
        for fn in fig_files[:12]:
            ok, _m, tid = V.add_track(proj, "video", "FIG-%d" % fig_idx)
            if not ok:
                continue
            clip = V.new_clip(self._src_for(os.path.join(fig_dir, fn)), 0.0, 10.0)
            lay = clip["layout"]
            lay["x"], lay["y"], lay["scale"] = 0.5, 0.70, V.FIG_LAYOUT_SCALE
            V.add_clip(proj, tid, clip)
            n += 1
            fig_idx += 1
        gname = ""
        cfg = os.path.join(game, "config.txt")
        if os.path.isfile(cfg):
            with contextlib.suppress(Exception):
                for line in open(cfg, encoding="utf8", errors="ignore"):
                    if line.startswith("Game_name:"):
                        gname = line.split(":", 1)[1].strip().rstrip(";")
                        break
        self.proj = proj
        self.proj_dir = d
        with contextlib.suppress(Exception):
            self.timeline.set_proj_dir(self.proj_dir or "")
        with contextlib.suppress(Exception):
            # 2026-12-25（踩坑记录 1.7）：相对 voice.path 的解析基准
            V.set_proj_context(self.proj_dir)
        self._loading = True
        self._apply_project(None)
        self._loading = False
        self._seed_history()
        self.seek(0.0)
        self.push_history()
        TOAST.toast_ok(self, "导入 WebGAL",
                 "已导入 %d 个素材%s" % (
            n, ("（%s）" % gname) if gname else ""))

    # ---------- E2：WebGAL 运行时状态卡动作 ----------
    def _runtime_online(self):
        """在线获取 -> 指引到资产管理「WebGAL 引擎运行时」条目（E1 已注册）。"""
        TOAST.toast_info(self, "WebGAL 运行时", "请到「资产管理」菜单的「WebGAL 引擎运行时」条目下载", duration=4000)

    def _runtime_import_confirm(self, zip_path, msg):
        """覆盖确认通过后，带 confirm=True 重跑 import_zip（后台线程）。"""
        self._runtime_busy = True

        def work():
            try:
                import runtime_pack as RP
                ok, msg2, _data = RP.import_zip(zip_path, confirm_overwrite=True)
            except Exception as e:
                ok, msg2 = False, "导入异常 %s: %s" % (type(e).__name__, e)

            def done():
                self._runtime_busy = False
                if ok:
                    self._refresh_runtime_cards()
                    TOAST.toast_ok(self, "运行时导入", msg2, duration=4000)
                else:
                    TOAST.toast_warn(self, "运行时导入", msg2, duration=5000)
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self, done)

        threading.Thread(target=work, daemon=True).start()

    def _runtime_import_zip(self):
        """选 zip -> 后台导入；已装需确认覆盖 -> 主线程确认框后 confirm=True。"""
        if getattr(self, "_runtime_busy", False):
            TOAST.toast_info(self, "导入中", "请等待当前导入完成", duration=1800)
            return
        zip_path, _ = QFileDialog.getOpenFileName(
            self, "选择 WebGAL 运行时压缩包", "", "WebGAL 运行时压缩包 (*.zip)")
        if not zip_path:
            return
        self._runtime_busy = True

        def work():
            try:
                import runtime_pack as RP
                ok, msg, data = RP.import_zip(zip_path, confirm_overwrite=False)
            except Exception as e:
                ok, msg, data = False, "导入异常 %s: %s" % (type(e).__name__, e), None
            need_confirm = bool(data and data.get("needs_confirm"))

            def done():
                self._runtime_busy = False
                if need_confirm:
                    ret = QMessageBox.question(
                        self, "覆盖确认", "WebGAL 运行时已安装，是否覆盖？",
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                    if ret == QMessageBox.Yes:
                        self._runtime_import_confirm(zip_path, msg)
                    else:
                        TOAST.toast_info(self, "覆盖确认", "已取消覆盖", duration=2000)
                    return
                if ok:
                    self._refresh_runtime_cards()
                    TOAST.toast_ok(self, "运行时导入", msg, duration=4000)
                else:
                    TOAST.toast_warn(self, "运行时导入", msg, duration=5000)
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self, done)

        threading.Thread(target=work, daemon=True).start()

    def _refresh_runtime_cards(self):
        """刷新运行时状态卡（未在模板页则忽略）。"""
        card = getattr(self, "_runtime_card", None)
        if card is not None:
            with contextlib.suppress(Exception): card.refresh()

    def _show_script_editor(self, show):
        """文本 tab：显示剧情编辑器并隐藏素材库；其它 tab 反之。"""
        se = getattr(self, "script_editor", None)
        if se is None:
            return
        se.setVisible(bool(show))
        # v3.6.2：批量操作条只在文本页出现（它作用于台词/片段，别的页没意义）
        with contextlib.suppress(Exception):
            bb = getattr(self, "_batch_bar", None)
            if bb is not None:
                bb.setVisible(bool(show))
        try:
            self.asset_scroll.setVisible(not show)
            self.asset_empty.setVisible(not show)
            # v3.6.2：文本页也要把背景面板收起来（否则文本页会叠在上面）
            bp = getattr(self, "bg_panel", None)
            if bp is not None and show:
                bp.setVisible(False)
            if self.btn_add_file is not None:
                self.btn_add_file.setVisible(not show)
            if self.btn_add_puppet is not None:
                self.btn_add_puppet.setVisible(not show)
            # v3.7.20：标题统一由 _set_asset_title 按页签设置（见 _ASSET_TITLES），
            # 这里不再写死，避免切到滤镜/转场/特效页时残留「素材库」。
        except Exception:
            pass
        if show:
            se.refresh()

    def _show_bg_panel(self, show):
        """背景 tab：只显示背景面板，隐藏素材卡片区（与文本页互斥）。"""
        bp = getattr(self, "bg_panel", None)
        if bp is None:
            return
        try:
            bp.setVisible(bool(show))
            self.asset_scroll.setVisible(not show)
            self.asset_empty.setVisible(False if show else
                                        self.asset_empty.isVisible())
            # v3.7.20：标题统一由 _set_asset_title 按页签设置。
            if show:
                # 头行交给面板自己的计数标签
                pass
        except Exception:
            pass

    def _filter_assets(self, key):
        self._asset_tab = str(key) if key else "media"
        self._rebuild_asset_cards()
        self._animate_content_fade()

    def _animate_content_fade(self):
        """v3.7.20：切页签后内容区淡入，给切换一个柔和的过渡反馈。

        对内容区整体做 windowOpacity 0→1（150ms，Out 缓动）。用户选定的
        「内容区淡入」方案 —— 比下划线/图标动效更柔，且不影响点击响应。
        要点：
          · 动画对象复用（快速连点不累积 QPropertyAnimation）；
          · 只对 _content_host 做透明度，标题/卡片/背景面板都在里面，
            整体一起淡入，观感统一；
          · 结束时把 opacity 复位到 1.0，避免后续控件在半透明态被误绘。
        """
        host = getattr(self, "_content_host", None)
        if host is None:
            return
        try:
            anim = getattr(self, "_content_fade_anim", None)
            if anim is None:
                anim = QPropertyAnimation(host, b"windowOpacity", self)
                anim.setDuration(150)
                anim.setEasingCurve(QEasingCurve.OutCubic)
                self._content_fade_anim = anim
            # 复用前先停，避免上一次未播完时状态叠在一起
            anim.stop()
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.start()
        except Exception:
            pass

    def _add_asset_to_timeline(self, src, track_id=None):
        """双击卡片：追加到对应轨末尾。track_id 指定时直接用该轨。"""
        kind = src["kind"]
        if track_id is None:
            tid = "a1" if kind == "audio" else "v1"
        else:
            tid = track_id
        tr = V.find_track(self.proj, tid,
                          aid=getattr(self, "_cur_aid", None))
        if tr is None:
            ok, _m, tid = V.add_track(self.proj,
                                      "audio" if kind == "audio" else "video")
            if not ok:
                return
            tr = V.find_track(self.proj, tid,
                              aid=getattr(self, "_cur_aid", None))
        end = max([V.clip_end(c) for c in tr["clips"]] or [0.0])
        dur = DEFAULT_DUR.get(kind) or src.get("src_dur") or 3.0
        dur = max(V.MIN_DUR, min(dur, src["src_dur"]) if src.get("src_dur")
                  and kind != "image" else dur)
        clip = V.new_clip(src, end, dur)
        # K1（task-69）：同屏人数上限撤销——立绘上轨不再事前拦截。
        ok, cid = V.add_clip(self.proj, tid, clip,
                             aid=getattr(self, "_cur_aid", None))
        if not ok:
            TOAST.toast_warn(self, "上轨失败", cid, duration=2500)
            return
        self.push_history()
        self.timeline.refresh()
        self._after_edit()

    # ================= 预览播放 =================
    def _preview_scale(self):
        return min(1.0, 720.0 / max(1, self.proj["height"]))

    def _sync_preset_sources(self, t):
        """把当前 t 时刻生效的 puppet clip 的 motion/expression 灌给其源。

        preset 是 clip 级状态，SourceManager 按素材缓存；每次 render 前按
        当前 clip 字段重算 -> seek/撤销/重做后不残留错值。
        """
        try:
            for tr in self.proj.get("tracks", []):
                if tr.get("kind") != "video" or tr.get("hidden"):
                    continue
                for c in (tr.get("clips") or []):
                    if not isinstance(c, dict):
                        continue
                    s0 = float(c.get("start", 0.0))
                    d = float(c.get("dur", 0.0))
                    if t < s0 - 1e-6 or t >= s0 + d - 1e-6:
                        continue
                    if (c.get("source") or {}).get("kind") != "puppet":
                        continue
                    with contextlib.suppress(Exception):
                        src = self._sources.get(c["source"])
                        src.set_preset(c.get("motion", ""),
                                       c.get("expression", ""))
        except Exception:
            pass

    def render_frame(self, t):
        self._sync_preset_sources(t)
        # v3.5.7：实时态引擎自绘，跳过重型合成（numpy 帧纯浪费）
        if getattr(self, "_preview_real", False):
            self.stage.playing = bool(self._playing)
            self.stage.tick_busy = bool(self._tick_busy)
            _se = getattr(self, "script_editor", None)
            if _se is not None:
                _se.refresh_highlight()
            self._sync_real_preview(t)
            return
        # F2-L5（v3.5）：多幕工程只合成**当前幕**（一幕一条独立时间轴）
        # v3.5.4：subtitle=False —— 工作台预览的台词由 StageView.paintEvent
        # 画（widget 自适应字号）；视频导出走 compose_frame 的烧录版。
        # 两条路同规格（MyGO 风），但各画各的，避免预览双重字幕。
        #
        # ★ v3.11.1：**预览也要能看到滤镜**（用户要求）。
        #
        # 原来这里写死 `fx=False`，注释理由是「滤镜链 ~330ms/帧卡爆预览」。
        # 但实测（2026-12-14，`_fx_chain` 直接作用整帧、取 6 次最小值）：
        #
        #     1920x1080  简单 19.8ms / 典型 51.0ms / 最重 44.1ms   <- 确实卡
        #      960x540  简单  4.6ms / 典型 12.2ms / 最重 13.0ms   <- 可用
        #      640x360  简单  1.3ms / 典型  4.2ms / 最重  4.5ms   <- 很轻
        #
        # 也就是说「330ms」是早期未优化实现的数据，现在的瓶颈随**像素数**
        # 线性下降。所以正确做法不是关掉滤镜，而是**把预览渲染尺寸降下来**：
        # 预览本身只显示到几百像素宽的控件里，按工程原尺寸渲染纯浪费。
        #
        # 策略：
        #   · 有滤镜/特效时走 `_render_preview_with_fx`：按 ≤960 宽渲染
        #     （最坏 ~13ms，仍有余量），再交给 StageView 缩放显示
        #   · 无滤镜时保持原路径（fx=False + 原尺寸），零行为变化
        #
        # ★ 2026-12-19：**去掉了无滤镜的 fx=False 快路径**（用户要求）。
        # 预览一律走 `_render_preview_with_fx`（480p + 完整滤镜链），
        # 与导出 / 验证图共用同一条合成语义 —— 不再有「预览不渲染滤镜」
        # 的旁路，也不会再出现预览与导出不一致。
        # v4.0.2：暂停/定位时，如果 t 正好落在已预渲染分段的帧网格上，
        # 直接读硬盘（省一次现场渲染）；网格对不上（拖动 scrub）仍现场
        # 渲染，保证暂停画面精确到 t。
        arr = None
        if not getattr(self, "_playing", False):
            self._pv_sync_store()
            store = getattr(self, "_pv_store", None)
            if store is not None and not getattr(self, "_pv_sig_dirty", True):
                with contextlib.suppress(Exception):
                    arr = store.read_frame(t, mode="exact")
        if arr is None:
            arr = self._render_preview_with_fx(t)
        self._last_preview_arr = arr
        # 交互门控：播放/逐帧合成中 StageView 跳过鼠标，但照常刷新画面与框
        self.stage.playing = bool(self._playing)
        self.stage.tick_busy = bool(self._tick_busy)
        self.stage.set_frame(arr, self.proj, t,
                              getattr(self, "_cur_aid", None))
        # F1：台词表当前时刻生效行高亮
        _se = getattr(self, "script_editor", None)
        if _se is not None:
            _se.refresh_highlight()
        # H3：实时预览 diff 同步（非实时态内部零开销直接 return）
        self._sync_real_preview(t)
        # 普通预览：启动后台预渲染线程（已在跑则立即返回）
        self._pv_prefetch_ensure_started()

    def _sync_real_preview(self, t):
        """render_frame 尾部调用：实时态下按 diff 同步（不实时态零开销）。

        ⚠ 这个方法在 v3.11.1 被我编辑时误删过（插入新方法时把它当锚点
        整段替换掉），导致 `render_frame` 抛 AttributeError。这里恢复原实现。
        """
        if not self._preview_real or self._webview is None:
            return
        if not getattr(self, "_preview_ready", False):
            return                       # 页面未就绪：等 pageReady 后统一推
        # v3.5.2：当前幕要传对。
        # 原来这里写 getattr(self, "_aid", None) —— workbench 上根本没有
        # `_aid` 属性（幕游标叫 `_cur_aid`），永远拿到 None = 恒按第一幕
        # 取数据。单幕无感，多幕必错（切到 a2 预览还在推 a1 的背景/台词）。
        aid = getattr(self, "_cur_aid", None)
        try:
            self._webview._aid = aid      # 背景/字幕/滤镜三层也按幕取
        except Exception:
            pass
        try:
            view = V.act_view(self.proj, aid)
            # v3.6.3：播放中不节流（每帧都推，画面才跟手）；
            # 拖动时间轴走 80ms 节流。
            self._webview.apply_state(view, t, playing=bool(self._playing))
        except TypeError:
            with contextlib.suppress(Exception):
                self._webview.apply_state(self.proj, t,
                                          playing=bool(self._playing))
        except Exception:
            pass

    # ================= F2-L5（v3.5）：多幕 UI =================
    # 一幕一条独立时间轴（设计 §2.2）。单幕工程（v1）**整个幕条不出现**
    # -> 既有 UI 零 diff（564+ 既有测试不受影响）。
    def _act_ids(self):
        """当前工程的幕 id 列表（v1 单幕 -> ['a1'] 虚拟幕）。"""
        try:
            return V.act_ids(self.proj)
        except Exception:
            return ["a1"]

    def _is_multi(self):
        try:
            return V.is_multi_act(self.proj)
        except Exception:
            return False

    def _act_name(self, aid):
        with contextlib.suppress(Exception):
            a = V.find_act(self.proj, aid)
            if a:
                return str(a.get("name") or aid)
        return str(aid)

    def _refresh_act_bar(self):
        """按工程当前幕数重建幕条（单幕 -> 隐藏整行）。

        幕 id 变了才重建（增删/改名/载入工程时调用）。"""
        ids = self._act_ids()
        if not self._is_multi() or len(ids) <= 1:
            # 单幕：整行隐藏，不建任何按钮（零 diff）
            self._act_bar_host.setVisible(False)
            for b in list(self._act_buttons.values()):
                self._act_bar_layout.removeWidget(b)
                b.deleteLater()
            self._act_buttons = {}
            self._cur_aid = ids[0] if ids else "a1"
            self._apply_cur_act()
            return
        # **游标归一必须先做**：载入/新建工程会把 _cur_aid 清成 None，
        # 而下面「幕集合没变」的早退分支不碰游标 -> 游标一直 None，
        # 分支面板/时间轴拿不到当前幕（实测 bug）。
        if self._cur_aid not in ids:
            self._cur_aid = ids[0]
        # 幕 id 集合没变 -> 只刷新名字（改名场景）
        if set(self._act_buttons.keys()) == set(ids):
            for aid, b in self._act_buttons.items():
                b.setText(self._act_name(aid))
            self._sync_act_buttons()
            self._apply_cur_act()
            return
        for b in list(self._act_buttons.values()):
            self._act_bar_layout.removeWidget(b)
            b.deleteLater()
        self._act_buttons = {}
        for aid in ids:
            b = PillPushButton(self._act_name(aid), self._act_bar_host)
            b.setCheckable(True)
            b.setFixedHeight(26)
            b.setToolTip("切到这一幕（%s）" % aid)
            b.clicked.connect(lambda _c=False, a=aid: self._switch_act(a))
            self._act_bar_layout.addWidget(b)
            self._act_buttons[aid] = b
        self._act_bar_layout.addStretch(1)
        self._act_add_btn = PushButton("+ 新增幕", self._act_bar_host)
        self._act_add_btn.setFixedHeight(26)
        self._act_add_btn.clicked.connect(self._act_add)
        self._act_bar_layout.addWidget(self._act_add_btn)
        # 操作按钮：改名 / 复制 / 删除
        for text, fn in (("改名", self._act_rename),
                         ("复制", self._act_duplicate),
                         ("删除", self._act_remove)):
            btn = PushButton(text, self._act_bar_host)
            btn.setFixedHeight(26)
            btn.clicked.connect(lambda _c=False, f=fn: f())
            self._act_bar_layout.addWidget(btn)
        self._act_bar_host.setVisible(True)
        self._sync_act_buttons()
        # 重建后同样要同步一次（构造期 / 载入工程时组件内容是旧的）
        self._apply_cur_act()

    def _sync_act_buttons(self):
        """让当前幕的按钮处于选中态（其余取消）。"""
        for aid, b in (self._act_buttons or {}).items():
            with contextlib.suppress(Exception):
                b.blockSignals(True)
                b.setChecked(aid == self._cur_aid)
                b.blockSignals(False)

    def _apply_cur_act(self):
        """把当前幕游标同步给所有幕感知组件（时间轴/剧情编辑器/舞台）。"""
        aid = self._cur_aid
        # 切幕 = 预览内容整体换了：分段签名重算（多幕各用各的文件夹）
        self._pv_cache_invalidate()
        with contextlib.suppress(Exception): self.timeline.set_act(aid)
        # 剧情编辑器必须整表重刷：台词表与分支区都是按幕取的数据，
        # 只 render_frame 不够（那只刷高亮）——切幕后表格会停在旧幕内容。
        with contextlib.suppress(Exception): self.script_editor.refresh()
        with contextlib.suppress(Exception): self.render_frame(self._t)
        with contextlib.suppress(Exception): self._fill_clip_props()

    def _switch_act(self, aid):
        """切当前幕（时间轴/剧情编辑器/舞台都跟着切）。"""
        if aid == self._cur_aid:
            return
        self._cur_aid = aid
        self._sync_act_buttons()
        self._apply_cur_act()

    def _act_add(self):
        """新增一幕（复用 video_model.add_act，不自己造数据逻辑）。"""
        try:
            ok, msg, aid = V.add_act(self.proj, None, self._cur_aid)
        except Exception as e:
            TOAST.toast_warn(self, "新增幕", "失败：%s" % e, duration=4000)
            return
        if not ok:
            TOAST.toast_warn(self, "新增幕", msg or "失败", duration=4000)
            return
        self._cur_aid = aid
        self.push_history()
        self._refresh_act_bar()
        self._apply_cur_act()
        TOAST.toast_ok(self, "新增幕", "已创建 %s" % aid)

    def _act_rename(self, aid=None):
        """重命名当前幕（弹简单输入框）。"""
        aid = aid or self._cur_aid
        old = self._act_name(aid)
        dlg = _ActNameDialog(self, old)
        if not dlg.exec():
            return
        name = dlg.value().strip()
        if not name:
            TOAST.toast_warn(self, "重命名幕", "幕名不能为空")
            return
        try:
            ok, msg = V.rename_act(self.proj, aid, name)
        except Exception as e:
            ok, msg = False, str(e)
        if not ok:
            TOAST.toast_warn(self, "重命名幕", msg or "失败", duration=4000)
            return
        self.push_history()
        self._refresh_act_bar()

    def _act_duplicate(self, aid=None):
        """复制当前幕。"""
        aid = aid or self._cur_aid
        try:
            ok, msg, new_aid = V.duplicate_act(self.proj, aid)
        except Exception as e:
            ok, msg, new_aid = False, str(e), None
        if not ok:
            TOAST.toast_warn(self, "复制幕", msg or "失败", duration=4000)
            return
        self._cur_aid = new_aid
        self.push_history()
        self._refresh_act_bar()
        self._apply_cur_act()

    def _act_remove(self, aid=None):
        """删除当前幕（级联清引用，提示清理了几处）。"""
        aid = aid or self._cur_aid
        try:
            ok, msg, cleared = V.remove_act(self.proj, aid)
        except Exception as e:
            ok, msg, cleared = False, str(e), None
        if not ok:
            TOAST.toast_warn(self, "删除幕", msg or "失败", duration=4000)
            return
        self.push_history()
        self._refresh_act_bar()
        self._apply_cur_act()
        # remove_act 返回的是**清理了几处引用**（int），不是列表
        n = int(cleared or 0)
        TOAST.toast_ok(self, "删除幕", ("已删除 %s" % aid) +
                        ("，并清理 %d 处引用" % n if n else ""),
                 duration=4000)

    # ================= H3 实时预览（v3.5，设计 §5） =================
    def _preview_runtime_ready(self):
        """WebGAL 运行时是否已就位（决定要不要给「实时预览」角标）。

        v3.5：只查 WebEngine（available()）会出现「开关常亮但页面空白」——
        用户装了 WebEngine 可选件但**运行时素材没下载**（当前发行形态
        运行时与安装包分离），点开只能得到 no_runtime 错误页。
        所以这里额外查运行时是否存在，查不到就**连开关都不出现**
        （与 available()==False 同等对待：宁可不出现，也不要一个点不动的开关）。"""
        WP = getattr(self, "_wp", None)
        if WP is None or not WP.available():
            return False
        fn = getattr(WP, "runtime_ready", None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                return True
        # 没有 runtime_ready()（旧版预览模块）-> 不阻断（保持兼容）
        return True

    def _make_preview_badge(self, host):
        """预览区右上角「实时预览」角标开关。
        仅在「WebEngine 可用 + WebGAL 运行时已就位」时创建。"""
        btn = PushButton("实时预览", host)
        btn.setCheckable(True)
        # v3.8.0（UI 审计 S4）：角标按钮原来钉死 26px（自然高度 31）
        btn.setMinimumHeight(26)
        btn.setToolTip("用 WebGAL 引擎实时渲染立绘（布置辅助，不影响导出画质）")
        btn.toggled.connect(self._toggle_real_preview)
        self._preview_badge = btn
        self._badge_host = host
        host.installEventFilter(self)
        # v3.5.7：创建时容器还没布局（宽 0），且实时页会盖住先创建的角标；
        # 用 _place_preview_badge（含 raise_）统一摆放。
        self._place_preview_badge()
        btn.show()

    def _place_preview_badge(self):
        """角标随容器 resize 重摆 + 常驻顶层（v3.5.7：实时态页面会盖住
        先创建的角标，必须 raise_；创建时容器还没布局，宽度 0 定位错）。"""
        b = getattr(self, "_preview_badge", None)
        h = getattr(self, "_badge_host", None)
        if b is None or h is None:
            return
        b.adjustSize()
        b.move(max(6, h.width() - b.width() - 12), 12)
        b.raise_()

    def eventFilter(self, obj, ev):
        if obj is getattr(self, "_badge_host", None) \
                and ev.type() == QEvent.Resize:
            self._place_preview_badge()
        # v3.7.11：滤镜页 / 转场页卡片随内容区宽度重算列宽（拖分栏也跟手）
        if obj is getattr(self, "asset_host", None) \
                and ev.type() == QEvent.Resize:
            with contextlib.suppress(Exception):
                self._fit_asset_card_widths()
        return super().eventFilter(obj, ev)

    def keyPressEvent(self, ev):
        # 全屏预览下 ESC 退出（主窗口自己接键，不再依赖独立窗口）
        if getattr(self, "_fs_on", False) and ev.key() == Qt.Key_Escape:
            self._exit_fullscreen_preview()
            ev.accept()
            return
        super().keyPressEvent(ev)

    def _ensure_webview(self):
        """懒创建 WebPreviewView（首次开实时预览时才建，避免启动开销）。"""
        if self._webview is not None:
            return self._webview
        if not getattr(self, "_wp", None) or not self._wp.available():
            return None
        try:
            v = self._wp.WebPreviewView(parent=self)
            # 交互恒归 StageView（设计 §5）：实时页纯显示
            v.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            # 页面 module 就绪前下发命令会被 bootstrap 丢弃（其
            # `if (window.__muppetOnCmd)` 为假即丢）——而 boot() 只在
            # loadModel 里被调用，丢弃后引擎永不启动。故必须等页面
            # 就绪再推首帧状态（v3.5 实测根因）。
            self._preview_ready = False
            v.pageReady.connect(self._on_preview_page_ready)
            # J3 §8-7：连续机制级 error 达阈值 -> 引擎自动降级，
            # UI 侧取消勾选 + 置灰（会话内不再弹，置灰保持）。
            with contextlib.suppress(Exception):
                v.previewDisabled.connect(self._on_preview_disabled)
            v.start()
            self._webview = v
            self._stack.addWidget(v)
            # v3.5.7：实时页加入后会盖住角标，重新摆到顶层
            self._place_preview_badge()
            return v
        except Exception as e:
            TOAST.toast_warn(self, "实时预览", "初始化失败：%s" % e, duration=4000)
            return None

    def _on_preview_disabled(self):
        """J3 §8-7：预览引擎降级（连续机制级 error）-> 取消勾选 + 置灰。"""
        try:
            if getattr(self, "_preview_real", False):
                self._preview_real = False
                if self._stack is not None:
                    self._stack.setCurrentIndex(0)   # 回 StageView
                b = getattr(self, "_preview_badge", None)
                if b is not None:
                    b.blockSignals(True)
                    b.setChecked(False)
                    b.blockSignals(False)
        except Exception:
            pass
        b = getattr(self, "_preview_badge", None)
        if b is not None:
            b.setEnabled(False)
            b.setToolTip("实时预览已自动停用：引擎连续报错（多半是模型文件缺失）"
                         "，修好模型后可重新开启")
        TOAST.toast_warn(self, "实时预览", "引擎连续报错，已自动停用实时预览", duration=8000)

    def _on_preview_page_ready(self, ok):
        """宿主页 loadFinished：module script 还需一点时间求值，延迟推首帧。"""
        if not ok:
            return
        self._preview_ready = True
        QTimer.singleShot(400, self._push_preview_state)

    def _push_preview_state(self, force=True):
        """把当前时刻的立绘状态推给实时预览（内部做越界/异常兜底）。"""
        v = self._webview
        if v is None or not getattr(self, "_preview_ready", False):
            return
        # v3.5.2：同 _sync_real_preview —— 幕游标是 `_cur_aid` 不是 `_aid`
        aid = getattr(self, "_cur_aid", None)
        with contextlib.suppress(Exception): v._aid = aid
        try:
            view = V.act_view(self.proj, aid)
            # v3.9.1：seek 路径也要带 playing —— 拖动/定位时 _playing 是
            # False，_do_apply 据此 set_manual(True) 冻结模型（否则拖到某帧
            # 停下，人物还在原地呼吸眨眼，用户报「暂停也在动」）。
            v.apply_state(view, self._t, force=force,
                          playing=bool(getattr(self, "_playing", False)))
        except TypeError:
            with contextlib.suppress(Exception):
                v.apply_state(self.proj, self._t, force=force,
                              playing=bool(getattr(self, "_playing", False)))
        except Exception:
            pass

    def _toggle_real_preview(self, on):
        """切实时/布局态。实时态=WebEngine 画面为底；布局态=QPainter 帧。"""
        if not on:
            self._preview_real = False
            self._preview_clock_start = time.monotonic()
            self._preview_clock_time = self._t
            self._set_preview_timer_interval()
            self._stack.setCurrentIndex(0)          # 回 StageView（不销毁）
            if self._webview is not None:
                self._webview.clear_all()           # 清掉页面侧模型
            self.render_frame(self._t)              # 立即回填当前帧，不闪白
            btn = getattr(self, "_preview_badge", None)
            if btn is not None:
                btn.setToolTip("用 WebGAL 引擎实时渲染立绘（布置辅助，不影响导出画质）")
            self._place_preview_badge()
            return
        v = self._ensure_webview()
        if v is None:
            btn = self._preview_badge
            if btn is not None:
                btn.blockSignals(True)
                btn.setChecked(False)
                btn.blockSignals(False)
            TOAST.toast_info(self, "实时预览", "实时预览不可用：需要 WebEngine 能力包与 WebGAL 运行时", duration=4000)
            return
        self._preview_real = True
        self._set_preview_timer_interval()
        self._stack.setCurrentIndex(1)
        btn = getattr(self, "_preview_badge", None)
        if btn is not None:
            btn.setToolTip("正在实时预览：再点一次返回普通预览（更快，不渲染滤镜）")
        self._place_preview_badge()
        # 页面已就绪就立刻推；否则等 pageReady 回调（见 _on_preview_page_ready）
        if getattr(self, "_preview_ready", False):
            self._push_preview_state(force=True)

    def _preview_needs_fx(self, t):
        """当前时刻是否需要走「带滤镜」的预览渲染。

        v3.11.1 新增。判据（任一成立即为真）：
          · 本帧任一可见视频 clip 带 `filter`
          · 工程在本帧有生效的 `effects`（setTransform 时间轴）

        刻意做成**每帧现算**而不是缓存：clip 的 filter 会被拖拽/属性面板
        随时改，缓存反而容易出现「拖了没反应，动一下时间轴才生效」。
        成本可忽略（几十个 clip 的 dict 查找，微秒级）。
        """
        try:
            import video_model as _V
            import video_export as _VE
            aid = getattr(self, "_cur_aid", None)
            # effects 时间轴（setTransform）
            try:
                if _VE._active_fx(self.proj, t, aid):
                    return True
            except Exception:
                pass
            for tr in _V._tracks_of(self.proj, aid):
                if tr.get("kind") != "video" or tr.get("hidden"):
                    continue
                c = _VE._track_clip_at(tr, t)
                if c is None:
                    continue
                f = c.get("filter")
                if isinstance(f, dict) and f:
                    return True
        except Exception:
            return False
        return False

    def _pv_l2d_close(self, wait_worker=True):
        """关掉工作台预览的 L2D 会话（泵 / 新 SourceManager）与分段读句柄。

        会话由 ExitStack 持有，close() 会走 `l2d_session` 的 finally：
        `sm.close_all()` + `l2d_end(cert)`（只停自己起的泵）。

        v4.0.2：同时停掉后台分段渲染线程、关闭分段 mp4 读句柄。注意
        `wait_worker=False` 用于「调用方正持有 _pv_compose_lock」的场合
        （`_pv_l2d_ensure` 在渲染函数内部），避免 join 一个正等锁的线程。
        分段文件本身**不删**（换工程/导出只是关闭句柄，下次还能复用）。
        """
        sess = getattr(self, "_pv_l2d_sess", None)
        self._pv_l2d_sess = None
        self._pv_cache_init()
        self._pv_cache_invalidate()
        if wait_worker:
            self._pv_worker_stop(wait=True)
        store = getattr(self, "_pv_store", None)
        if store is not None:
            with contextlib.suppress(Exception):
                store.close()
            self._pv_store = None
            self._pv_store_key = None
        if not sess:
            return
        # 先等在途的后台预渲染帧合成完再关会话（避免关泵时后台正在取帧）
        lock = getattr(self, "_pv_compose_lock", None)
        with contextlib.suppress(Exception):
            if lock is not None:
                with lock:
                    sess["_stack"].close()
            else:
                sess["_stack"].close()

    def _pv_l2d_ensure(self, w, h):
        """按需建/复用**工作台预览**的 L2D 会话 -> src_get（SourceManager.get）。

        ## 为什么必须另开会话（P0-2 同类 bug，工作台预览路径）

        `wb._sources` 是工作台启动时建的 SourceManager —— 当时没有立绘
        预渲染、也没有渲染泵，`PuppetSource` 构造时就把自己定死成剪影
        占位卡（`_atlas` + `is_static=True`）。`SourceManager` 按路径永久
        缓存，之后开泵也改不掉（查表永远拿到那张灰图）。

        所以**工作台普通预览的人物一直是灰剪影**（用户截图：实时预览
        画面里面向镜头的是灰色人形剪影）。

        ## 修法

        与 `preview.frame` / 导出对齐：`l2d_session`（= l2d_begin 备好
        预渲染+泵，再用**新开的** SourceManager）。会话按「工程对象身份 +
        渲染尺寸」缓存：
          · 换工程 -> proj 对象变了 -> 关掉重建
          · 预览尺寸变了 -> 关掉重建
          · 建会话失败 -> 返回 `self._sources.get`（绝不阻断预览）
        """
        import video_export as _VE2
        sess = getattr(self, "_pv_l2d_sess", None)
        if sess is not None:
            if sess.get("_proj") is self.proj and \
                    sess.get("_size") == (w, h):
                return sess["sm"].get
            self._pv_l2d_close(wait_worker=False)
        stack = contextlib.ExitStack()
        try:
            sess = stack.enter_context(_VE2.l2d_session(
                self.proj, fps=(self.proj or {}).get("fps"),
                workers=1, animate=True, render_size=(int(w), int(h))))
            sess["_proj"] = self.proj
            sess["_size"] = (int(w), int(h))
            sess["_stack"] = stack
            self._pv_l2d_sess = sess
            return sess["sm"].get
        except Exception:
            with contextlib.suppress(Exception):
                stack.close()
            return self._sources.get

    def _render_preview_with_fx(self, t):
        """带滤镜的预览渲染：**按缩小后的工程尺寸合成 + 滤镜**，返回 RGB。

        ## 为什么不让 compose_frame 按原尺寸算再缩

        第一版就是那么写的，但它没有省任何钱 —— 滤镜耗时发生在
        `compose_frame` **内部**，按 1920x1080 算完再缩到 960x540 显示，
        沈镜那 44~51ms 一分没少，只是白多了一次 resize。

        ## 正确做法：把 proj 的宽高临时缩小后再合成

        layout 的 x/y 是 0~1 相对坐标、scale 是倍率，**缩小画布不改变构图**。
        实测（2026-12-14，同一工程同参数，fx=True 取 6 次最小值）：

            1920x1080   10.6 ms/帧   （最重滤镜另测 44~51ms）
             960x540    5.5 ms/帧    -> 1.93x
             640x360    4.5 ms/帧    -> 2.37x

        等价性实测：960x540 放大回 1080p 与直接 1080p 相比
        **mean diff 0.07**（单像素最大 83 出现在文字/轮廓边缘，属正常
        重采样差异），画面内容占比 42.2% 两边完全一致。
        对「预览」这个用途，这个精度足够。

        ## 尺寸选择

        v4.0.2：普通预览改为**磁盘分段预渲染**（30 秒一段，480p / 10fps）。
        尺寸口径统一在 `_pv_preview_size()`：高度 ≤ 480、保持原构图比例，
        小工程不放大。16:9 的 1080p 工程 -> 852x480。
        """
        import copy as _copy
        import numpy as _np
        try:
            pw = int(self.proj.get("width") or 1920)
            ph = int(self.proj.get("height") or 1080)
        except Exception:
            pw, ph = 1920, 1080
        w, h = self._pv_preview_size()
        aid = getattr(self, "_cur_aid", None)
        try:
            # 浅拷贝 proj 改宽高：只影响本次渲染，不动真实工程。
            # 用 copy.copy（浅）+ 只替换两个标量字段，其余结构共享，
            # 避免深拷贝 129 个 clip 的开销。
            if (w, h) == (pw, ph):
                _p = self.proj
            else:
                _p = _copy.copy(self.proj)
                _p["width"] = w
                _p["height"] = h
            # ★ 2026-12-19：预览的立绘源走 L2D 会话（不再是 wb._sources
            # 里那个启动时定死的剪影占位对象）。见 _pv_l2d_ensure 注释。
            # ★ 预渲染缓存串行保护（v4.0.1）：
            # 后台预渲染线程与主线程兜底合成共用一把锁，避免同时改同一
            # PuppetSource 的状态（motion/口型）。播放命中缓存时不走这里，
            # 所以播放端完全不会等这把锁。
            self._pv_cache_init()
            with self._pv_compose_lock:
                if getattr(self, "_preview_real", False):
                    # 实时态在锁内状态变了，交给实时态处理
                    return None
                _src_get = self._pv_l2d_ensure(w, h)
                arr = VE.compose_frame(_p, t, _src_get,
                                       aid=aid, subtitle=False)
            return None if arr is None else _np.asarray(arr)
        except Exception:
            return None

    def seek(self, t):
        self._t = float(max(0.0, min(
            t, V.project_duration(self.proj, getattr(self, "_cur_aid", None)))))
        self._preview_clock_start = time.monotonic()
        self._preview_clock_time = self._t
        self.timeline.set_time(self._t)
        self.render_frame(self._t)
        self._update_transport()
        # 画面跳转后音频跟上
        self._sync_mix()

    def _seek_relative(self, direction, seconds=False):
        """v3.5.2：←/→ 逐帧走，Shift+←/→ ±1 秒，Home/End 由 seek() 直达。

        direction ±1；seconds=True 时步长 1 秒，否则 1 帧（1/fps）。
        播放中同样生效（时间轴/预览跟着跳）。"""
        step = 1.0 if seconds else 1.0 / max(1.0, float(
            self.proj.get("fps") or 30.0))
        self.seek(self._t + direction * step)

    def _set_preview_timer_interval(self):
        fps = float(self.proj.get("fps") or 30.0)
        if self._preview_real:
            interval = round(1000.0 / fps)
        else:
            # v4.0.2：普通预览的预渲染分段是 10fps，播放/回退也按 10fps 驱动
            # （向上取整）。工程 FPS 和 L2D 相位网格不改。
            interval = math.ceil(1000.0 / min(fps, 10.0))
        self.timer.setInterval(max(1, int(interval)))

    # ---------------- 普通预览：磁盘分段预渲染缓存 ----------------
    # 用户要求（v4.0.2）：
    #   · 取消内存淘汰缓存（200MB 装不下整片，看过的地方一淘汰就白渲）；
    #   · 30 秒一段预渲染成 mp4 放硬盘（480p / 10fps），播放直接读硬盘；
    #   · 工程改动后**修改的分段删除旧文件并重新渲染**，没改动的段继续复用；
    #   · 导出仍走自己的完整管线（不受这里影响）。
    # 分段目录：<程序目录>/.runtime/preview_segments/<工程名>_<路径hash>/
    _PV_SEG_SEC = 30.0
    _PV_BASE_FPS = 10.0
    _PV_MAX_H = 480
    _PV_AHEAD_SEGS = 3
    _PV_BEHIND_SEGS = 1

    def _pv_cache_init(self):
        if getattr(self, "_pv_inited", False):
            return
        self._pv_inited = True
        self._pv_store = None
        self._pv_store_key = None
        self._pv_compose_lock = threading.RLock()
        self._pv_prefetch_stop = False
        self._pv_prefetch_gen = 0
        self._pv_prefetch_thread = None
        self._last_preview_arr = None
        self._pv_sig_dirty = True
        self._pv_destroy_hooked = False

    def _pv_cache_invalidate(self):
        """工程内容变了：签名待重算（下一次 sync 会删除受影响段的旧文件）。"""
        self._pv_cache_init()
        self._pv_sig_dirty = True
        # 递增代数让正在渲染的在途分段作废（编辑后不能写出旧画面）
        self._pv_prefetch_gen += 1
        self._last_preview_arr = None

    def _pv_grid_fps(self):
        try:
            return min(float(self.proj.get("fps") or 30.0), self._PV_BASE_FPS)
        except Exception:
            return self._PV_BASE_FPS

    def _pv_preview_size(self):
        """普通预览/预渲染分段的统一尺寸：高度 ≤ 480，保持原比例，不放大。"""
        try:
            pw = int(self.proj.get("width") or 1920)
            ph = int(self.proj.get("height") or 1080)
        except Exception:
            pw, ph = 1920, 1080
        s = min(1.0, float(self._PV_MAX_H) / max(1, ph))
        w = max(2, int(round(pw * s)) & ~1)
        h = max(2, int(round(ph * s)) & ~1)
        return w, h

    def _pv_segments_dir(self):
        import hashlib as _hl
        root = os.path.join(_HERE, ".runtime", "preview_segments")
        pd = getattr(self, "proj_dir", None) or ""
        if pd:
            ident = os.path.normcase(os.path.abspath(pd))
        else:
            ident = "untitled:%d" % id(self.proj)
        h = _hl.sha1(ident.encode("utf-8")).hexdigest()[:10]
        name = os.path.basename(os.path.normpath(pd)) if pd else "未命名"
        safe = "".join(ch if (ch.isalnum() or ch in "-_") else "_"
                       for ch in name)[:24] or "project"
        base = os.path.join(root, "%s_%s" % (safe, h))
        # 多幕工程按幕分文件夹（切幕不互相删缓存）；单幕固定 main
        try:
            multi = bool(V.is_multi_act(self.proj))
        except Exception:
            multi = False
        aid = getattr(self, "_cur_aid", None)
        if multi and aid is not None:
            act = "".join(ch if (ch.isalnum() or ch in "-_") else "_"
                          for ch in str(aid))[:24] or "act"
            return os.path.join(base, act)
        return base

    def _pv_ensure_store(self):
        """按当前工程/尺寸/fps 取（或重建）分段 store。"""
        self._pv_cache_init()
        w, h = self._pv_preview_size()
        fps = self._pv_grid_fps()
        key = (self._pv_segments_dir(), round(fps, 4), w, h)
        old = getattr(self, "_pv_store", None)
        if old is not None and getattr(self, "_pv_store_key", None) == key:
            return old
        self._pv_store = None
        self._pv_store_key = None
        if old is not None:
            with contextlib.suppress(Exception):
                old.close()
        import preview_segments as _PS
        try:
            store = _PS.PreviewSegmentStore(
                key[0], fps=fps, width=w, height=h, seg_sec=self._PV_SEG_SEC)
        except Exception:
            return None
        self._pv_store = store
        self._pv_store_key = key
        return store

    def _pv_ser(self, obj, cache):
        """把工程里的 dict 序列化成稳定字符串（一次 sync 内按对象缓存）。"""
        if cache is None:
            return json.dumps(obj, sort_keys=True, ensure_ascii=False,
                              default=str)
        k = id(obj)
        hit = cache.get(k)
        if hit is not None and hit[0] is obj:
            return hit[1]
        s = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
        cache[k] = (obj, s)
        return s

    def _pv_segment_sig(self, idx, _ser=None):
        """分段签名：只覆盖会影响本段 [t0, t1) 画面的工程内容。

        改了哪个分段，只有那个分段（以及确实被跨段改到的邻段）签名变化；
        其余分段签名不变 -> 磁盘上的旧视频继续复用。
        """
        import hashlib as _hl
        seg_sec = self._PV_SEG_SEC
        fps = self._pv_grid_fps()
        aid = getattr(self, "_cur_aid", None)
        try:
            dur = V.project_duration(self.proj, aid)
        except Exception:
            dur = 0.0
        t0 = idx * seg_sec
        t1 = min(dur, (idx + 1) * seg_sec)
        margin = 0.5
        lo = t0 - margin
        hi = t1 + margin
        try:
            multi = bool(V.is_multi_act(self.proj))
        except Exception:
            multi = False
        act_key = str(aid) if (multi and aid is not None) else ""
        parts = {
            "w": self.proj.get("width"), "h": self.proj.get("height"),
            "fps": self.proj.get("fps"), "grid": fps,
            "t0": round(t0, 6), "t1": round(t1, 6),
            "aid": act_key,
            "bg_transition": self.proj.get("bg_transition"),
            "transition": self.proj.get("transition"),
        }
        try:
            view = V.act_view(self.proj, aid)
        except Exception:
            view = self.proj or {}
        tracks = []
        for tr in (view.get("tracks") or []):
            if not isinstance(tr, dict):
                continue
            trc = {k: v for k, v in tr.items() if k != "clips"}
            picked = []
            prev = None
            for c in (tr.get("clips") or []):
                if not isinstance(c, dict):
                    continue
                try:
                    cs = float(c.get("start") or 0.0)
                    cd = float(c.get("dur") or 0.0)
                except Exception:
                    continue
                ce = cs + cd
                if ce <= lo:
                    prev = c
                    continue
                if cs >= hi:
                    break
                picked.append(c)
            if prev is not None:
                picked.insert(0, prev)     # 跟随/继承要看本段之前最近那个 clip
            tracks.append({"track": self._pv_ser(trc, _ser),
                           "clips": [self._pv_ser(c, _ser) for c in picked]})
        parts["tracks"] = tracks
        # 特效是「持续到被下一条覆盖」：本段之前的所有特效都可能影响本段
        effs = []
        for src_eff in (view.get("effects"), self.proj.get("effects")):
            if not isinstance(src_eff, list):
                continue
            out = []
            for ef in src_eff:
                if not isinstance(ef, dict):
                    continue
                try:
                    et = float(ef.get("t") or 0.0)
                except Exception:
                    et = 0.0
                if et <= t1 + 1e-6:
                    out.append(self._pv_ser(ef, _ser))
            if out and out not in effs:
                effs.append(out)
        parts["effects"] = effs
        # 口型：dialogue 里带 voice 的台词，与 [lo, hi] 有重叠的
        voices = []
        for i, it in enumerate(view.get("dialogue") or []):
            if not isinstance(it, dict):
                continue
            v = it.get("voice")
            if not isinstance(v, dict) or not v.get("path"):
                continue
            try:
                vt = float(v.get("t") if v.get("detach") is True
                           else (it.get("t") or 0.0))
                vd = float(v.get("dur") or 0.0)
            except Exception:
                vt, vd = 0.0, 0.0
            if vd <= 0:
                vd = 1.0
            if vt + vd >= lo and vt <= hi:
                voices.append(self._pv_ser(
                    {"i": i, "who": it.get("who"), "voice": v,
                     "t": it.get("t")}, _ser))
        parts["voices"] = voices
        blob = json.dumps(parts, sort_keys=True, ensure_ascii=False,
                          default=str)
        return _hl.sha1(blob.encode("utf-8")).hexdigest()

    def _pv_sync_store(self, force=False):
        """主线程：重算分段签名。

        签名变化 / 缺失的分段 -> store.refresh 里**删除旧文件**并进入待重渲；
        签名没变的分段 -> 保留磁盘文件，继续复用。
        返回当前 store（失败 None）。
        """
        self._pv_cache_init()
        if not force and not getattr(self, "_pv_sig_dirty", True) and \
                getattr(self, "_pv_store", None) is not None:
            return self._pv_store
        store = self._pv_ensure_store()
        if store is None:
            return None
        try:
            import preview_segments as _PS
            dur = V.project_duration(self.proj, getattr(self, "_cur_aid", None))
            n = _PS.segment_count(dur, self._PV_SEG_SEC)
            _ser = {}
            sigs = [self._pv_segment_sig(i, _ser=_ser) for i in range(n)]
            changed = store.refresh(dur, sigs)
            self._pv_sig_dirty = False
            if changed:
                # 旧文件已删；在途分段渲染作废（它可能正按旧签名写 tmp）
                self._pv_prefetch_gen += 1
            return store
        except Exception:
            self._pv_sig_dirty = True
            return store

    def _pv_prefetch_ensure_started(self):
        if getattr(self, "_preview_real", False):
            return
        self._pv_cache_init()
        if not getattr(self, "_pv_destroy_hooked", False):
            self._pv_destroy_hooked = True
            with contextlib.suppress(Exception):
                self.destroyed.connect(
                    lambda *a: self._pv_worker_stop(wait=False))
        store = self._pv_sync_store()
        if store is None or getattr(self, "_pv_sig_dirty", True):
            return
        t = getattr(self, "_pv_prefetch_thread", None)
        if t is not None and t.is_alive():
            return
        self._pv_prefetch_stop = False
        t = threading.Thread(target=self._pv_worker_loop,
                             name="muppet-preview-segments", daemon=True)
        self._pv_prefetch_thread = t
        t.start()

    def _pv_worker_stop(self, wait=True):
        """停后台分段渲染线程。wait=False 用于可能持有合成锁的调用方。"""
        self._pv_prefetch_stop = True
        t = getattr(self, "_pv_prefetch_thread", None)
        if t is not None and t.is_alive() and \
                t is not threading.current_thread():
            if wait:
                with contextlib.suppress(Exception):
                    t.join(timeout=3.0)
        if t is not None and t.is_alive():
            return      # 还活着：保留引用，避免同时跑起两个渲染线程
        self._pv_prefetch_thread = None

    def _pv_worker_loop(self):
        """后台分段渲染循环：当前段 → 前方 3 段 → 后方 1 段。"""
        try:
            import shiboken6 as _sh
        except Exception:
            _sh = None
        while not getattr(self, "_pv_prefetch_stop", True):
            if _sh is not None:
                try:
                    if not _sh.isValid(self):
                        return
                except Exception:
                    return
            try:
                if getattr(self, "_preview_real", False):
                    time.sleep(0.2)
                    continue
                if getattr(self, "_pv_sig_dirty", True):
                    time.sleep(0.05)
                    continue
                store = getattr(self, "_pv_store", None)
                if store is None:
                    time.sleep(0.05)
                    continue
                cur_t = float(getattr(self, "_t", 0.0) or 0.0)
                center = int(max(0.0, cur_t) // self._PV_SEG_SEC)
                idx = store.next_task(center, ahead=self._PV_AHEAD_SEGS,
                                      behind=self._PV_BEHIND_SEGS)
                if idx is None:
                    time.sleep(0.15)
                    continue
                self._pv_render_segment(store, idx)
            except Exception:
                time.sleep(0.25)

    def _pv_render_segment(self, store, idx):
        """渲染一整段（30 秒 / 10fps = 300 帧）到临时 mp4，完成后原子替换。"""
        import cv2 as _cv2
        import preview_segments as _PS
        sig = store.sig_of(idx)
        if not sig:
            return
        gen = self._pv_prefetch_gen
        dur = V.project_duration(self.proj, getattr(self, "_cur_aid", None))
        fps = store.fps
        t0, t1, k0, k1 = _PS.segment_frame_range(idx, dur, fps, store.seg_sec)
        nframes = k1 - k0
        if nframes <= 0:
            return
        w, h = int(store.width), int(store.height)
        # 临时文件名带线程 id：极端情况下新旧两个渲染线程短暂并存也不会
        # 抢同一个临时文件
        tmp = os.path.join(store.dir, ".tmp_%s_%d.mp4" % (
            _PS.segment_filename(idx), threading.get_ident()))
        with contextlib.suppress(Exception):
            if os.path.isfile(tmp):
                os.remove(tmp)
        vw = _cv2.VideoWriter(tmp, _cv2.VideoWriter_fourcc(*"mp4v"),
                              float(fps), (w, h))
        if not vw.isOpened():
            with contextlib.suppress(Exception):
                os.remove(tmp)
            time.sleep(0.5)
            return
        ok = True
        written = 0
        try:
            for k in range(k0, k1):
                if getattr(self, "_pv_prefetch_stop", True) or \
                        gen != self._pv_prefetch_gen or \
                        getattr(self, "_preview_real", False):
                    ok = False
                    break
                arr = self._render_preview_with_fx(k / fps)
                if arr is None or getattr(arr, "size", 0) == 0:
                    ok = False
                    break
                if arr.shape[0] != h or arr.shape[1] != w:
                    arr = _cv2.resize(arr, (w, h),
                                      interpolation=_cv2.INTER_AREA)
                vw.write(_cv2.cvtColor(arr, _cv2.COLOR_RGB2BGR))
                written += 1
        except Exception:
            ok = False
        finally:
            with contextlib.suppress(Exception):
                vw.release()
        if not ok or written != nframes:
            with contextlib.suppress(Exception):
                os.remove(tmp)
            return
        if getattr(self, "_pv_prefetch_stop", True) or \
                gen != self._pv_prefetch_gen:
            with contextlib.suppress(Exception):
                os.remove(tmp)
            return
        try:
            done = store.finish_render(idx, tmp, sig, nframes)
        except Exception:
            done = False
        if not done:
            with contextlib.suppress(Exception):
                os.remove(tmp)

    def _pv_advance_from_disk(self, nt):
        """从磁盘分段读 nt 时刻的预渲染帧；读不到返回 False（调用方现场渲染）。"""
        self._pv_cache_init()
        store = getattr(self, "_pv_store", None)
        if store is None or getattr(self, "_pv_sig_dirty", True):
            return False
        arr = store.read_frame(nt, mode="floor")
        if arr is None or getattr(arr, "size", 0) == 0:
            return False
        self._last_preview_arr = arr
        self.stage.playing = bool(self._playing)
        self.stage.tick_busy = bool(self._tick_busy)
        self.stage.set_frame(arr, self.proj, nt,
                              getattr(self, "_cur_aid", None))
        _se = getattr(self, "script_editor", None)
        if _se is not None:
            with contextlib.suppress(Exception):
                _se.refresh_highlight()
        return True

    def _advance(self):
        if self._tick_busy or not self._playing:
            return
        self._tick_busy = True
        try:
            if self._preview_real:
                nt = self._t + 1.0 / float(self.proj["fps"])
            else:
                # 渲染超预算时跳过显示帧，不让播放头落后于声音。
                nt = self._preview_clock_time + (
                    time.monotonic() - self._preview_clock_start)
            _dur = V.project_duration(self.proj,
                                      getattr(self, "_cur_aid", None))
            if nt >= _dur:
                self.stop_play()
                self.seek(_dur)
                return
            self._t = nt
            self.timeline.set_time(nt)
            if not self._preview_real:
                # v4.0.2：普通预览从磁盘分段读帧；当前段还没渲好就现场渲染
                # 兜底（同时后台继续渲染该段，渲好后自动切到读盘）。
                self._pv_sync_store()
                self._pv_prefetch_ensure_started()
                if not self._pv_advance_from_disk(nt):
                    self.render_frame(nt)
            else:
                self.render_frame(nt)
            self._update_transport()
        finally:
            self._tick_busy = False

    # ================= 全屏预览（剪映风格） =================
    def _toggle_fullscreen_preview(self):
        """进入/退出预览区全屏。

        **不复用 reparent 方案**（踩过）：原先用一个独立 QMainWindow +
        setCentralWidget(stack_host) 把预览宿主搬过去，QMainWindow 接管了
        stage 的 C++ 所有权，退出时 setParent 回去 -> 原控件已被析构，
        直接抛 `libshiboken: Internal C++ object (QWidget) already deleted`。

        现在改为**原地留**：不动控件树，只
          1) 主窗口 windowState 全屏
          2) 隐藏左面板 / 时间轴 / 右属性面板
        预览区因此独占整个窗口，退出时逐项恢复原可见性。零 reparent，
        零所有权转移，反复进出也不会积累失效对象。"""
        if getattr(self, "_fs_on", False):
            self._exit_fullscreen_preview()
            return
        snap = {}
        for name in ("_left_panel", "_right_panel", "timeline"):
            w = getattr(self, name, None)
            if w is not None:
                snap[name] = w.isVisible()
                with contextlib.suppress(Exception):
                    w.hide()
        # 垂直 splitter 的第二项（时间轴）隐藏后，把上方区域拉满
        with contextlib.suppress(Exception):
            vs = getattr(self, "_vsplit", None)
            if vs is not None:
                snap["_vsplit_sizes"] = list(vs.sizes())
                vs.setSizes([1, 0])
        self._fs_snapshot = snap
        self._fs_on = True
        with contextlib.suppress(Exception):
            self.showFullScreen()
        self.btn_fullscreen.setIcon(FluentIcon.BACK_TO_WINDOW.icon())
        self.btn_fullscreen.setToolTip("退出全屏（ESC）")
        with contextlib.suppress(Exception):
            self.stage.updateGeometry()
            self.stage.update()

    def _exit_fullscreen_preview(self):
        """退出全屏预览：还原窗口状态与各面板可见性。"""
        self._fs_on = False
        with contextlib.suppress(Exception):
            self.showNormal()
        snap = getattr(self, "_fs_snapshot", {}) or {}
        for name in ("_left_panel", "_right_panel", "timeline"):
            w = getattr(self, name, None)
            if w is not None:
                with contextlib.suppress(Exception):
                    w.setVisible(bool(snap.get(name, True)))
        with contextlib.suppress(Exception):
            vs = getattr(self, "_vsplit", None)
            old = snap.get("_vsplit_sizes")
            if vs is not None and old:
                vs.setSizes(old)
        self._fs_snapshot = {}
        self.btn_fullscreen.setIcon(FluentIcon.FULL_SCREEN.icon())
        self.btn_fullscreen.setToolTip("全屏预览（ESC 退出）")
        with contextlib.suppress(Exception):
            self.stage.updateGeometry()
            self.stage.update()

    def toggle_play(self):
        if self._playing:
            self.stop_play()
        else:
            _dur = V.project_duration(self.proj,
                                      getattr(self, "_cur_aid", None))
            if _dur <= 0:
                return
            if self._t >= _dur - 1e-6:
                self.seek(0.0)
            self._playing = True
            self._preview_clock_start = time.monotonic()
            self._preview_clock_time = self._t
            self.btn_play.setIcon(FluentIcon.PAUSE.icon())
            self._set_preview_timer_interval()
            self.timer.start()
            # 预览要有声音（用户要求）：准备混音并起播
            self._ensure_mix_async(then_play=True)

    def stop_play(self):
        self._playing = False
        self.timer.stop()
        self.btn_play.setIcon(FluentIcon.PLAY.icon())
        self._stop_mix()
        # v3.9.1（用户需求「预览暂停人物也应不运动」）：
        # 停播放后**立刻冻结模型**。原来只停定时器，画面停在那一帧，
        # 但模型仍被 Ticker.shared 驱动 -> 呼吸/眨眼继续跑。
        # 这里主动 set_manual(True)，把时间锁死；再次播放时 apply_state
        # 会传 playing=True 把它解冻。
        with contextlib.suppress(Exception):
            import l2d_renderer as _L2R
            _rd = _L2R.shared_renderer()
            if _rd is not None:
                _rd.set_manual(True)
        # 补推一次当前状态（让 _do_apply 走 playing=False 分支，
        # 顺便把 seek 到当前位置的画面定住）
        with contextlib.suppress(Exception):
            self._sync_real_preview(self._t)

    def _update_transport(self):
        dur = V.project_duration(self.proj, getattr(self, "_cur_aid", None))
        self.time_lbl.setText("%s / %s" % (fmt_time(self._t), fmt_time(dur)))
        self.sld_pos.setValue(int(round(self._t / dur * 1000)) if dur > 0 else 0)
        self.dur_lbl.setText("总时长：%s" % fmt_time(dur))

    # ================= 预览声音 =================
    def _mix_cache_dir(self):
        d = os.path.join(os.environ.get("TEMP") or "/tmp", "muppet_preview_mix")
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            return (os.environ.get("TEMP") or "/tmp")
        return d

    def _mix_fingerprint(self):
        """工程音频指纹：内容不变就不重混（省的每次播放都等）。"""
        try:
            import hashlib
            import json as _json
            parts = []
            for tr in self.proj.get("tracks", []):
                for c in (tr.get("clips") or []):
                    k = (c.get("source") or {}).get("kind")
                    if k in ("puppet", "image"):
                        continue
                    parts.append((k, (c.get("source") or {}).get("path"),
                                  round(float(c.get("start") or 0), 3),
                                  round(float(c.get("src_in") or 0), 3),
                                  round(float(c.get("dur") or 0), 3),
                                  # 音量必须进指纹：否则改完音量预览还是旧缓存
                                  round(float(c.get("gain")
                                              if c.get("gain") is not None
                                              else 1.0), 3),
                                  bool(tr.get("hidden"))))
            # ★ 2027-01-01：dialogue[].voice 也必须进指纹（含 mute/mtime/size）
            # 否则增删/重配/静音台词配音后，实时预览仍会播旧缓存。
            _pdir = getattr(self, "proj_dir", None)
            _aid = getattr(self, "_cur_aid", None)
            for vc in V.voice_clips(self.proj, _aid):
                _vp = V.resolve_asset_path(vc.get("path") or "", _pdir)
                _mt = _sz = 0
                with contextlib.suppress(OSError):
                    if _vp and os.path.isfile(_vp):
                        _st = os.stat(_vp)
                        _mt = int(_st.st_mtime)
                        _sz = int(_st.st_size)
                parts.append(("voice", str(vc.get("path") or ""),
                              round(float(vc.get("t") or 0.0), 3),
                              round(float(vc.get("dur") or 0.0), 3),
                              bool(vc.get("mute")), _mt, _sz))
            blob = _json.dumps(parts, sort_keys=True, ensure_ascii=False)
            return hashlib.md5(blob.encode("utf-8")).hexdigest()
        except Exception:
            return None

    def _ensure_mix_async(self, then_play=False):
        """准备预览音轨（有缓存直接用，否则后台混音）。

        跨线程回调踩过两个坑（都不稳，别再回头）：
          ① work() 里 QTimer.singleShot(0, done) —— 非主线程创建的 timer
             不保证被主线程事件循环派发，_mix_busy 永远 True
          ② 局部 QObject + Signal —— 对象可能被 GC，且依赖事件循环
        改用**主线程轮询共享变量**，最简单最可靠。
        """
        from PySide6.QtCore import QTimer
        fp = self._mix_fingerprint()
        if fp is None:
            return
        if (self._mix_file and os.path.isfile(self._mix_file)
                and self._mix_key == fp):
            if then_play:
                self._start_mix_playback()
            return
        if self._mix_busy:
            self._mix_pending = self._mix_pending or then_play
            return
        self._mix_busy = True
        self._mix_pending = self._mix_pending or then_play
        self._mix_result = None            # 后台线程写这里：(path, fp)

        def work():
            with contextlib.suppress(Exception):
                import video_export as _VE
                buf = _VE.mix_audio(self.proj, 44100,
                                    getattr(self, "_cur_aid", None),
                                    proj_dir=getattr(self, "proj_dir", None))
                if buf is not None and len(buf) > 0:
                    p = os.path.join(self._mix_cache_dir(), "mix_%s.wav" % fp)
                    _VE.write_wav(p, buf, 44100)
                    if os.path.isfile(p) and os.path.getsize(p) > 44:
                        self._mix_result = (p, fp)
                        return
            self._mix_result = ("", fp)

        import threading
        threading.Thread(target=work, daemon=True).start()

        # 主线程轮询：每 100ms 看后台是否写完（最多等 120 秒）
        ticks = {"n": 0}

        def check():
            ticks["n"] += 1
            res = getattr(self, "_mix_result", None)
            if res is None and ticks["n"] < 1200:
                QTimer.singleShot(100, check)
                return
            self._mix_busy = False
            path, fpr = res if res else ("", fp)
            if path:
                self._mix_file = path
                self._mix_key = fpr
            want = self._mix_pending
            self._mix_pending = False
            if want:
                self._start_mix_playback()

        QTimer.singleShot(100, check)

    def _ensure_mix_player(self):
        if self._mix_player is not None:
            return self._mix_player
        try:
            from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
            p = QMediaPlayer(self)
            out = QAudioOutput(self)
            out.setVolume(0.9)
            p.setAudioOutput(out)
            self._mix_player = p
            self._mix_out = out
            return p
        except Exception:
            return None

    def _start_mix_playback(self):
        """从当前播放头开始放音轨。"""
        if not self._mix_file or not os.path.isfile(self._mix_file):
            return
        pl = self._ensure_mix_player()
        if pl is None:
            return
        with contextlib.suppress(Exception):
            from PySide6.QtCore import QUrl
            pl.setSource(QUrl.fromLocalFile(self._mix_file))
            pl.setPosition(int(round(self._t * 1000)))
            pl.play()

    def _sync_mix(self):
        """画面与音频对齐（seek 后调用）。"""
        if self._mix_player is None or not self._playing:
            return
        try:
            want = int(round(self._t * 1000))
            cur = self._mix_player.position()
            if abs(cur - want) > 180:      # 偏差超过 180ms 才纠偏，避免抖动
                self._mix_player.setPosition(want)
        except Exception:
            pass

    def _stop_mix(self):
        if self._mix_player is not None:
            with contextlib.suppress(Exception): self._mix_player.stop()

    # ================= 时间轴联动 =================
    def _on_selection(self, clip_id):
        self._sel_clip = clip_id
        self._fill_clip_props()

    # ══════════════════════════════════════════════════════════
    #  不透明度（v3.11.10，参考剪映）
    # ══════════════════════════════════════════════════════════
    def _alpha_playhead_in_clip(self):
        """播放头相对当前 clip 的秒数；不在 clip 内返回 None。"""
        c = self._sel_clip_obj()
        if not isinstance(c, dict):
            return None
        try:
            st = float(c.get("start") or 0.0)
            du = float(c.get("dur") or 0.0)
        except (TypeError, ValueError):
            return None
        if du <= 0:
            return None
        try:
            t_abs = float(self.timeline.current_time())
        except Exception:
            return None
        tl = t_abs - st
        if tl < 0.0 or tl > du:
            return None
        return tl

    # ============ v3.11.1：clip 属性面板的滤镜编辑栏 ============
    #
    # 设计见属性面板构造处的注释（预设下拉 + 4 个常用参数微调 + 清除）。
    # 所有写入都走 `clip["filter"]`，与拖拽卡片 / 联动命令同一份数据，
    # 所以「面板改的」和「拖进去的」永远一致。

    def _fx_scope(self, c):
        """该 clip 该用哪一组滤镜：'scene' / 'role' / None。

        判定与导出/时间轴拖拽同口径（三处必须一致，否则会出现
        「面板列的预设和拖拽接受的类型不匹配」）。
        """
        try:
            _tr, _c = V.find_clip(self.proj, (c or {}).get("id"))
        except Exception:
            _tr, _c = None, c
        if not isinstance(_c, dict):
            return None
        _nm = str((_tr or {}).get("name") or "").upper()
        _lay = _c.get("layout") or {}
        _sd = _c.get("source") or {}
        if _nm.startswith("BG") or bool(_lay.get("cover")):
            return "scene"
        if _nm.startswith("FIG") or _sd.get("kind") == "puppet":
            return "role"
        return None

    def _fx_current_clip(self):
        """取当前该编辑滤镜的 clip。

        优先用时间轴的选中项（`_sel_clip_obj`），失败则回退到
        `self._sel_clip`（属性面板自己的选中 id）。

        为什么要有回退：`_sel_clip_obj` 走 `timeline.selected_clip_id()`，
        而某些流程（如程序化设置选中、测试、刚落盘还没刷新时间轴）只有
        `_sel_clip` 有值。只认一条路的话，面板会「看着有控件但改不动」。
        """
        c = self._sel_clip_obj()
        if isinstance(c, dict):
            return c
        cid = getattr(self, "_sel_clip", None)
        if cid:
            with contextlib.suppress(Exception):
                _tr, _c = V.find_clip(self.proj, cid)
                if isinstance(_c, dict):
                    return _c
        return None

    def _refresh_fx_ui(self, c=None):
        """按当前 clip 刷新滤镜栏（下拉列表 + 滑块值 + 摘要）。

        只对**视频轨**的 clip 显示（音频没有画面，滤镜无意义）。
        """
        try:
            import film_filters as FF
        except Exception:
            return
        if c is None:
            c = self._fx_current_clip()
        show = isinstance(c, dict) and self._fx_scope(c) is not None
        for w in (self.fx_group, self.cmb_fx, self.btn_fx_clear,
                  self.fx_hint):
            with contextlib.suppress(Exception):
                w.setVisible(show)
        for _k, (_sld, _sp) in self.fx_sliders.items():
            for w in (_sld, _sp):
                with contextlib.suppress(Exception):
                    w.setVisible(show)
            with contextlib.suppress(Exception):
                getattr(self, "_fx_row_" + _k)
        if not show:
            return

        scope = self._fx_scope(c)
        # ---- 下拉列表：只列适用的那一组 + 一个「无滤镜」 ----
        self._fx_loading = True
        try:
            self.cmb_fx.clear()
            self.cmb_fx.addItem("（无滤镜）")
            items = (FF.SCENE_FILTERS if scope == "scene"
                     else FF.ROLE_FILTERS)
            self._fx_items = items
            for f in items:
                self.cmb_fx.addItem(f["name"])
        finally:
            self._fx_loading = False

        # ---- 当前值回填 ----
        #
        # ★ v3.11.10：有关键帧时回填**播放头处的采样值**，而不是静态值。
        # 否则用户拖动播放头滑块不动，看不出「这一刻滤镜是什么样」。
        # 与 alpha / gain / pan 的回填口径一致。
        import video_model as _V
        _kfs = _V.filter_keyframes(c)
        _kf_on = len(_kfs) >= 2
        cur = c.get("filter") if isinstance(c.get("filter"), dict) else None
        if _kf_on:
            try:
                _st = float(c.get("start") or 0.0)
                _rel = max(0.0, float(getattr(self, "_t", 0.0)) - _st)
                cur = _V.filter_at(c, _rel) or None
            except (TypeError, ValueError):
                pass
        idx = 0
        label = "无滤镜"
        if cur:
            # 找参数完全一致的预设（用户可能只改了某几个键，那就对不上）
            best = None
            for i, f in enumerate(getattr(self, "_fx_items", []), start=1):
                if f["params"] == cur:
                    best = i
                    break
            if best is not None:
                idx = best
                label = self._fx_items[best - 1]["name"]
            else:
                label = "自定义"
        self._fx_loading = True
        try:
            self.cmb_fx.setCurrentIndex(idx)
        finally:
            self._fx_loading = False

        # ---- 4 个滑块：按参数回填（百分比化，1.0 = 100%）----
        #
        # ★ v3.11.10 修：`mul` 原来写的是 1.0 —— 那是**错的量纲**。
        # 滑块范围是 0~200（百分数），而参数是 0~3 的倍率，所以必须 ×100。
        #
        # 为什么以前没被发现：滤镜值大多就在 1.0 附近，
        # `int(round(1.0 * 1.0)) = 1` 显示成 1%，看着「像个越界的 0」，
        # 而用户实际很少盯着这个数字看；一有 0.4 或 1.8 这种值就露馅
        # （0.4 -> 0%、1.8 -> 2%）。
        specs = (("brightness", 100.0, 100.0), ("contrast", 100.0, 100.0),
                 ("saturation", 100.0, 100.0), ("bevel", 100.0, 0.0))
        for key, mul, zero_default in specs:
            _sld, _sp = self.fx_sliders[key]
            if cur is None:
                v = int(round(zero_default))
            else:
                raw = cur.get(key)
                v = (int(round(float(raw) * mul))
                     if isinstance(raw, (int, float)) else int(round(
                         zero_default)))
                v = max(0, min(200, v))
            for w in (_sld, _sp):
                with contextlib.suppress(Exception):
                    w.blockSignals(True)
                    w.setValue(v)
                    w.blockSignals(False)

        with contextlib.suppress(Exception):
            n = len(cur or {})
            if _kf_on:
                self.fx_hint.setText(
                    "◆ 滤镜关键帧 %d 个（当前显示播放头处采样：%d 个参数）"
                    % (len(_kfs), n))
            elif len(_kfs) == 1:
                self.fx_hint.setText(
                    "◆ 滤镜关键帧 1 个（再加一个才开始生效）")
            else:
                self.fx_hint.setText(
                    ("已应用：%s（%d 个参数）" % (label, n)) if cur
                    else "无滤镜（可下拉选、或从左侧滤镜页拖卡片到片段上）")
            self.fx_hint.setVisible(True)
        # v3.11.16：顺带刷缓动面板（布局关键帧的速度曲线）
        with contextlib.suppress(Exception):
            self._refresh_ease_ui(c)

    def _fx_write(self, params):
        """把参数写进当前 clip 并刷新（统一入口，保证历史/预览一致）。"""
        c = self._fx_current_clip()
        if not isinstance(c, dict):
            return False
        try:
            clean = V._sanitize_filter(dict(params)) if params else None
        except Exception:
            clean = dict(params) if params else None
        if clean:
            c["filter"] = dict(clean)
        else:
            c.pop("filter", None)
        with contextlib.suppress(Exception):
            self.push_history()
        with contextlib.suppress(Exception):
            self.timeline.refresh()
        with contextlib.suppress(Exception):
            self._after_edit()
        with contextlib.suppress(Exception):
            self._refresh_fx_ui(c)
        return True

    def _fx_preset_changed(self, idx):
        """下拉选了某个预设（0 = 无滤镜）。"""
        if getattr(self, "_fx_loading", False):
            return
        if idx <= 0:
            self._fx_write(None)
            return
        items = getattr(self, "_fx_items", [])
        if not (1 <= idx <= len(items)):
            return
        self._fx_write(dict(items[idx - 1]["params"]))

    def _fx_slider_changed(self, key):
        """拖滑块改单个参数（百分比 -> 倍率）。"""
        if getattr(self, "_fx_loading", False):
            return
        c = self._fx_current_clip()
        if not isinstance(c, dict):
            return
        _sld, _sp = self.fx_sliders[key]
        v = _sld.value()
        with contextlib.suppress(Exception):
            _sp.blockSignals(True)
            _sp.setValue(v)
            _sp.blockSignals(False)
        cur = c.get("filter")
        merged = dict(cur) if isinstance(cur, dict) else {}
        if key == "bevel":
            # 边缘光：0 表示关闭（删键），否则 0~2 的强度
            if v <= 0:
                for k in ("bevel", "bevelThickness", "bevelRotation",
                          "bevelRed", "bevelGreen", "bevelBlue",
                          "bevelSoftness"):
                    merged.pop(k, None)
            else:
                merged["bevel"] = round(v / 100.0, 3)
                merged.setdefault("bevelThickness", 12)
                merged.setdefault("bevelRotation", 30)
        else:
            merged[key] = round(v / 100.0, 3)
        self._fx_write(merged or None)

    def _fx_spin_changed(self, key):
        """改数字框（与滑块同步）。"""
        if getattr(self, "_fx_loading", False):
            return
        _sld, _sp = self.fx_sliders[key]
        v = _sp.value()
        with contextlib.suppress(Exception):
            _sld.blockSignals(True)
            _sld.setValue(v)
            _sld.blockSignals(False)
        self._fx_slider_changed(key)

    def _fx_clear(self):
        """清除当前 clip 的滤镜（静态 + 关键帧全清）。"""
        c = self._fx_current_clip()
        if isinstance(c, dict):
            # v3.11.10：关键帧也要一起清，否则「点了清除但画面还在变」
            c.pop("filter_keyframes", None)
        self._fx_write(None)

    # ---------- v3.11.10：滤镜关键帧（镜内滤镜渐变） ----------

    def _toggle_fx_keyframe(self):
        """在播放头处增/删**滤镜**关键帧。

        ## 为什么要这个

        参考片实测有 **5 段镜头内部的明度渐变**（如「68.1s 起 −90.6/1.63s
        渐暗进黑场」）。在此之前 Muppet 的滤镜是「整段一个静态值」，
        做不出这种镜内渐变。

        数据：`clip["filter_keyframes"] = [{"t":毫秒, "v":{参数}}, ...]`
        —— 注意值是**一整套滤镜参数**，不是单个数值（见 video_model 的说明）。

        ## 行为

        · 播放头处已有关键帧 -> 删掉它
        · 否则用**当前面板上那套参数**（滑块/预设选出来的）加一帧
        · 加了第 1 帧时明确提示「再加一个才开始生效」
        """
        c = self._fx_current_clip()
        if not isinstance(c, dict):
            TOAST.toast_warn(self, "先选中片段",
                             "请先在时间轴上选一个视频片段", duration=2500)
            return
        # 播放头是否在该 clip 内
        try:
            st = float(c.get("start") or 0.0)
            du = float(c.get("dur") or 0.0)
            t = float(getattr(self, "_t", 0.0))
        except (TypeError, ValueError):
            TOAST.toast_warn(self, "无法取播放头", "", duration=2000)
            return
        if du <= 0 or not (st - 1e-6 <= t < st + du - 1e-6):
            TOAST.toast_warn(
                self, "播放头不在片段内",
                "把播放头移到这个片段的时间范围内再加关键帧",
                duration=3000)
            return
        rel_s = t - st
        rel_ms = rel_s * 1000.0

        import video_model as _V
        exist = [k for k in _V.filter_keyframes(c)
                 if abs(k["t"] - rel_ms) < 50]
        if exist:
            ok, msg = _V.remove_filter_keyframe(c, exist[0]["t"])
        else:
            # 用当前面板上那套参数
            cur = c.get("filter")
            base = dict(cur) if isinstance(cur, dict) else {}
            if not base:
                # 没设过滤镜：用滑块当前值拼一套
                base = self._fx_params_from_sliders()
            if not base:
                TOAST.toast_warn(
                    self, "没有可记录的滤镜",
                    "先选一个预设或调一下滑块，再加关键帧",
                    duration=3000)
                return
            ok, msg = _V.set_filter_keyframe(c, rel_ms, base)
        if not ok:
            TOAST.toast_warn(self, "滤镜关键帧", msg, duration=3000)
            return
        with contextlib.suppress(Exception):
            self.push_history()
        with contextlib.suppress(Exception):
            self.timeline.refresh()
        with contextlib.suppress(Exception):
            self._after_edit()
        with contextlib.suppress(Exception):
            self._refresh_fx_ui(c)
        TOAST.toast_ok(self, "滤镜关键帧", msg, duration=2400)

    # ---------- v3.11.16：布局关键帧的缓动（速度曲线） ----------

    def _ease_changed(self):
        """下拉切换 -> 给当前片段所有段设这条曲线。"""
        if getattr(self, "_ease_loading", False):
            return
        c = self._fx_current_clip()
        if not isinstance(c, dict):
            return
        lay = c.get("layout")
        if not isinstance(lay, dict):
            return
        kfs = lay.get("keyframes")
        if not isinstance(kfs, list) or len(kfs) < 2:
            TOAST.toast_warn(
                self, "没有布局关键帧",
                "先给这个片段加布局关键帧（figure.move 传 keyframes），"
                "才有段可以缓动", duration=3500)
            self._refresh_ease_ui(c)
            return
        idx = self.cmb_ease.currentIndex()
        name = (self._ease_items[idx]
                if 0 <= idx < len(self._ease_items) else None)
        try:
            import easing as _EZ
        except Exception:
            return
        n = 0
        for k in kfs[:-1]:
            if not isinstance(k, dict):
                continue
            if name:
                k["ease"] = _EZ.norm(name)
            else:
                k.pop("ease", None)
            n += 1
        with contextlib.suppress(Exception):
            self.push_history()
        with contextlib.suppress(Exception):
            self._after_edit()
        with contextlib.suppress(Exception):
            self._refresh_ease_ui(c)
        if name:
            TOAST.toast_ok(self, "运动缓动",
                           "已给 %d 段设 %s" % (n, _EZ.norm(name)),
                           duration=2400)
        else:
            TOAST.toast_info(self, "运动缓动", "已回到线性", duration=2000)

    def _ease_clear(self):
        """清除当前片段所有段的缓动。"""
        c = self._fx_current_clip()
        if not isinstance(c, dict):
            return
        lay = c.get("layout")
        if not isinstance(lay, dict):
            return
        kfs = lay.get("keyframes")
        if not isinstance(kfs, list) or len(kfs) < 2:
            return
        n = 0
        for k in kfs[:-1]:
            if isinstance(k, dict) and "ease" in k:
                k.pop("ease", None)
                n += 1
        with contextlib.suppress(Exception):
            self.push_history()
        with contextlib.suppress(Exception):
            self._after_edit()
        with contextlib.suppress(Exception):
            self._refresh_ease_ui(c)
        TOAST.toast_ok(self, "运动缓动",
                       ("已清除 %d 段的缓动" % n) if n else "本来就没有缓动",
                       duration=2200)

    def _refresh_ease_ui(self, c=None):
        """回填缓动下拉：显示该片段「第一段」用的曲线。"""
        if c is None:
            c = self._fx_current_clip()
        lay = (c or {}).get("layout") if isinstance(c, dict) else None
        kfs = (lay or {}).get("keyframes") if isinstance(lay, dict) else None
        has_kf = isinstance(kfs, list) and len(kfs) >= 2
        for w in (getattr(self, "ease_group", None),
                  getattr(self, "ease_hint", None)):
            if w is not None:
                with contextlib.suppress(Exception):
                    w.setVisible(True)
        with contextlib.suppress(Exception):
            self.cmb_ease.setEnabled(True)
            self.btn_ease_clear.setEnabled(has_kf)
        if not has_kf:
            self._ease_loading = True
            with contextlib.suppress(Exception):
                self.cmb_ease.setCurrentIndex(0)
                self.ease_hint.setText(
                    "该片段没有布局关键帧（至少 2 帧才有段可缓动）")
            self._ease_loading = False
            return
        first = "linear"
        n_seg = len(kfs) - 1
        eased = 0
        for k in kfs[:-1]:
            if isinstance(k, dict) and k.get("ease"):
                eased += 1
        if isinstance(kfs[0], dict) and kfs[0].get("ease"):
            first = kfs[0]["ease"]
        self._ease_loading = True
        try:
            want = 0
            for i, nm in enumerate(self._ease_items):
                if nm == first:
                    want = i
                    break
            with contextlib.suppress(Exception):
                self.cmb_ease.setCurrentIndex(want)
            self.ease_hint.setText(
                "%d 段关键帧，%d 段有缓动（显示第一段：%s）"
                % (n_seg, eased, first if first != "linear" else "线性"))
        finally:
            self._ease_loading = False

    def _fx_params_from_sliders(self):
        """把 4 个滑块的当前值拼成一套滤镜参数（百分比 -> 倍率）。"""
        out = {}
        for key in ("brightness", "contrast", "saturation"):
            pair = (self.fx_sliders or {}).get(key)
            if not pair:
                continue
            v = pair[0].value()
            if v and abs(v - 100) > 0.5:
                out[key] = round(v / 100.0, 3)
        pair = (self.fx_sliders or {}).get("bevel")
        if pair:
            v = pair[0].value()
            if v > 0:
                out["bevel"] = round(v / 100.0, 3)
                out.setdefault("bevelThickness", 12)
                out.setdefault("bevelRotation", 30)
        return out

    def _on_alpha_kf_selected(self, clip_id, t_ms):
        """时间轴上点选了某个不透明度关键帧圆点（v3.11.16）。

        播放头已经由时间轴挪到该帧（见 `_Area._select_alpha_kf`），
        这里只需要把属性面板刷新成「正在编辑这一帧」的状态：
        滑块值 = 该帧的值，提示文字指明是哪一帧，方便直接拖滑块改它。
        """
        if not clip_id:
            # 取消选中（点空白/换 clip）
            with contextlib.suppress(Exception):
                self._refresh_alpha_ui()
            return
        c = self._sel_clip_obj()
        if not isinstance(c, dict) or c.get("id") != clip_id:
            return
        with contextlib.suppress(Exception):
            self._refresh_alpha_ui(c)

    def _alpha_kf_sel(self, c=None):
        """当前选中的不透明度关键帧 (clip_id, t_ms) 或 None。"""
        with contextlib.suppress(Exception):
            sel = getattr(self.timeline, "kf_sel", None)
            if sel and sel.get("clip_id"):
                if c is None or c.get("id") == sel.get("clip_id"):
                    return sel.get("clip_id"), float(sel.get("t"))
        return None

    def _refresh_alpha_ui(self, c=None):
        """按当前 clip + 播放头刷新滑块/菱形/提示。"""
        if c is None:
            # 注意：这里保持 `_sel_clip_obj`（不是 `_fx_current_clip`）。
            # 不透明度的语义是「严格跟着时间轴选中走」；而 `_fx_current_clip`
            # 多了 `_sel_clip` 回退，是为滤镜面板在「时间轴还没刷新」时
            # 仍能工作而加的。两者混用会让 alpha 在边界情况下改错 clip。
            c = self._sel_clip_obj()
        if not isinstance(c, dict):
            return
        import video_model as _V
        self._loading = True
        try:
            tl = self._alpha_playhead_in_clip()
            kfs = _V.alpha_keyframes(c)
            has_kf = len(kfs) >= 2
            # 值：优先当前播放头处的采样
            if tl is not None:
                v = _V.alpha_at(c, tl)
            else:
                v = _V.alpha_at(c, None)
            iv = max(0, min(100, int(round(float(v) * 100))))
            with contextlib.suppress(Exception):
                self.sld_alpha.setValue(iv)
            with contextlib.suppress(Exception):
                self.spin_alpha.setValue(iv)
            # 菱形状态：当前播放头是否已有关键帧
            at_kf = False
            if tl is not None:
                at_kf = _V.alpha_keyframe_at(c, tl) >= 0
            with contextlib.suppress(Exception):
                self.btn_alpha_kf.setIcon(
                    FluentIcon.REMOVE if at_kf else FluentIcon.ADD)
                self.btn_alpha_kf.setToolTip(
                    ("删除此处的关键帧" if at_kf
                     else "在此处添加关键帧")
                    + "\n（%d 个关键帧）" % len(kfs))
            # 提示文字
            # ★ v3.11.16：若用户点了时间轴上的某个关键帧圆点（实心），
            # 提示要**明确说正在编辑哪一帧**，而不是只列出所有帧 ——
            # 否则「拖滑块改的是哪一帧」还是不清楚。
            _kfsel = self._alpha_kf_sel(c)
            msg = ""
            if _kfsel is not None:
                _cid2, _t2 = _kfsel
                _kv = _V.alpha_at(c, _t2 / 1000.0)
                # 该帧在列表里的序号（1-based），方便对着圆点数
                _ord = ""
                for _i, (_t, _vv) in enumerate(kfs):
                    if abs(_t - _t2) <= 40.0:
                        _ord = " 第 %d/%d 帧" % (_i + 1, len(kfs))
                        break
                msg = ("正在编辑关键帧%s：%.2fs = %.0f%%"
                       "（改滑块即改这一帧）"
                       % (_ord, _t2 / 1000.0, float(_kv) * 100))
            elif has_kf:
                ts = ", ".join("%.2fs" % (t / 1000.0) for t, _v in kfs[:6])
                if len(kfs) > 6:
                    ts += " …"
                msg = "关键帧 %d 个：%s" % (len(kfs), ts)
            elif float(c.get("alpha") or 1.0) < 0.999:
                msg = "静态不透明度 %.0f%%" % (
                    float(c.get("alpha") or 1.0) * 100)
            elif _V.fade_enabled(c):
                msg = "使用淡入/淡出（拖动滑块会覆盖）"
            with contextlib.suppress(Exception):
                self.alpha_kf_hint.setText(msg)
                self.alpha_kf_hint.setVisible(bool(msg))
            # ★ v3.11.16：选中某个关键帧时，菱形按钮变成「删除这一帧」
            # （播放头已挪到该帧，行为天然一致），并把不透明度组标题
            # 标成黄色提示「正在编辑某帧」，与「整体不透明度」区分开。
            with contextlib.suppress(Exception):
                _is_kf_mode = _kfsel is not None
                self.alpha_group.setText(
                    "不透明度 · 编辑关键帧" if _is_kf_mode else "不透明度")
                self.alpha_group.setStyleSheet(
                    "color:#f5a623;" if _is_kf_mode else "")
        finally:
            self._loading = False

    def _apply_clip_alpha(self, v01, as_keyframe=None):
        """把不透明度写到当前 clip。

        Args:
            v01: 0.0~1.0
            as_keyframe: True=强制写关键帧, False=强制写静态,
                         None=自动（有关键帧则写关键帧，否则写静态）
        """
        c = self._sel_clip_obj()
        if not isinstance(c, dict):
            return
        import video_model as _V
        v01 = 0.0 if v01 < 0.0 else (1.0 if v01 > 1.0 else float(v01))
        tl = self._alpha_playhead_in_clip()
        kfs = _V.alpha_keyframes(c)
        use_kf = as_keyframe
        if use_kf is None:
            use_kf = (len(kfs) >= 2) and (tl is not None)
        msg = ""
        if use_kf:
            if tl is None:
                TOAST.toast_warn(
                    self, "播放头不在片段内",
                    "把播放头移到该片段上，再加关键帧。", duration=3500)
                return
            ok, msg = _V.set_alpha_keyframe(c, tl, v01)
            if not ok:
                TOAST.toast_warn(self, "关键帧失败", msg, duration=3500)
                return
        else:
            if v01 >= 0.999:
                c.pop("alpha", None)       # 100% = 无字段（老工程零 diff）
                msg = "不透明度 100%（已清除）"
            else:
                c["alpha"] = round(v01, 4)
                msg = "不透明度 %.0f%%" % (v01 * 100)
        self.push_history()
        self._after_edit()
        self._refresh_alpha_ui(c)
        TOAST.toast_ok(self, "不透明度", msg, duration=2200)

    def _alpha_slider_changed(self, iv):
        if getattr(self, "_loading", False):
            return
        self._apply_clip_alpha(float(iv) / 100.0)

    def _alpha_spin_changed(self, iv):
        if getattr(self, "_loading", False):
            return
        self._apply_clip_alpha(float(iv) / 100.0)

    def _toggle_alpha_keyframe(self):
        """点菱形：在当前播放头添加/删除关键帧。"""
        c = self._sel_clip_obj()
        if not isinstance(c, dict):
            TOAST.toast_warn(self, "未选中片段", "先点时间轴上一个片段。",
                             duration=3000)
            return
        import video_model as _V
        tl = self._alpha_playhead_in_clip()
        if tl is None:
            TOAST.toast_warn(
                self, "播放头不在片段内",
                "把播放头移到该片段的时间范围内再点菱形。",
                duration=3500)
            return
        # 已有关键帧 -> 删；否则用滑块当前值加
        if _V.alpha_keyframe_at(c, tl) >= 0:
            ok, msg = _V.remove_alpha_keyframe(c, tl)
        else:
            v = float(self.sld_alpha.value()) / 100.0
            ok, msg = _V.set_alpha_keyframe(c, tl, v)
        if not ok:
            TOAST.toast_warn(self, "关键帧", msg, duration=3000)
            return
        self.push_history()
        self._after_edit()
        self._refresh_alpha_ui(c)
        TOAST.toast_ok(self, "不透明度关键帧", msg, duration=2400)

    def _fill_clip_props(self):
        # 语音 clip 是 dialogue 投影，find_clip 摸不到 —— 单独判
        _vidx = -1
        try:
            _vidx = self.timeline.selected_voice_index()
        except Exception:
            pass
        is_voice = _vidx >= 0
        # ★ v3.11.9：二选一显示（工程属性 / 片段属性）
        with __import__("contextlib").suppress(Exception):
            _has_sel = bool(is_voice) or bool(self._sel_clip)
            self.proj_props_host.setVisible(not _has_sel)
            self.clip_props_host.setVisible(_has_sel)
        if is_voice:
            # 语音选中：属性面板只给「删除语音」，不显示 clip 布局组
            self.btn_del_clip.setEnabled(True)
            self.btn_del_clip.setText("删除这段语音（台词保留）")
            self.lay_group.setVisible(False)
            self.act_group.setVisible(False)
            self.vol_group.setVisible(False)
            self.vol_btns.setVisible(False)
            with contextlib.suppress(Exception):
                self.alpha_group.setVisible(False)
                self.alpha_kf_hint.setVisible(False)
            self.sld_gain.setEnabled(False)
            self.spin_gain.setEnabled(False)
            self.clip_info.setText("语音（台词 %d）" % _vidx)
            for sp in (self.spin_start, self.spin_in, self.spin_dur):
                sp.setEnabled(False)
            return
        self.btn_del_clip.setText("删除选中片段")
        tr, c = V.find_clip(self.proj, self._sel_clip) if self._sel_clip \
            else (None, None)
        on = c is not None
        # ★ v3.11.9：以「真的找到 clip」为准切换两容器
        #
        # 用户要求：「点击 clip 显示 clip 属性，点空白显示整体属性」。
        # _sel_clip 可能有残值（clip 被删了但 id 还在），所以用 on。
        with __import__("contextlib").suppress(Exception):
            self.proj_props_host.setVisible(not on)
            self.clip_props_host.setVisible(on)
        for sp in (self.spin_start, self.spin_in, self.spin_dur):
            sp.setEnabled(on)
        self.btn_del_clip.setEnabled(on)
        # 布局组：有选中即显示
        self.lay_group.setVisible(on)
        # ★ v3.11.10：不透明度组（所有有选中的 clip 都显示）
        with contextlib.suppress(Exception):
            self.alpha_group.setVisible(on)
            if on:
                self._refresh_alpha_ui(c)
            else:
                self.alpha_kf_hint.setVisible(False)
        # ★ v3.11.1：滤镜组（只对视频轨的 clip 显示 —— 音频没画面）
        with contextlib.suppress(Exception):
            if on:
                self._refresh_fx_ui(c)
            else:
                for _w in (self.fx_group, self.cmb_fx, self.btn_fx_clear,
                           self.fx_hint):
                    with contextlib.suppress(Exception):
                        _w.setVisible(False)
                for _k, (_sld, _sp) in getattr(self, "fx_sliders", {}).items():
                    for _x in (_sld, _sp):
                        with contextlib.suppress(Exception):
                            _x.setVisible(False)
        # puppet 预置动作组：仅 puppet 片段显示
        is_puppet = bool(on and (c.get("source") or {}).get("kind") == "puppet")
        self.act_group.setVisible(is_puppet)
        # 音量组：仅音频/视频片段（有音轨的源）显示
        _kind = (c.get("source") or {}).get("kind") if on else None
        is_audio = bool(on and _kind in ("audio", "video"))
        self.vol_group.setVisible(is_audio)
        self.vol_btns.setVisible(is_audio)
        if not is_audio:
            self.sld_gain.setEnabled(False)
            self.spin_gain.setEnabled(False)
        else:
            self.sld_gain.setEnabled(True)
            self.spin_gain.setEnabled(True)
        # ★ v3.11.2：声道组 + 音量/声道关键帧按钮（同一条件：有音轨的源）
        with contextlib.suppress(Exception):
            self._refresh_pan_ui(c if on else None)
        # ★ v3.11.2：跟随开关（仅人物轨）
        with contextlib.suppress(Exception):
            self._refresh_follow_ui(c if on else None)
        self._loading = True
        if on:
            self.clip_info.setText("%s\n%s" % (
                os.path.basename(str(c["source"]["path"]).rstrip("\\/")),
                c["source"]["kind"]))
            self.spin_start.setValue(c["start"])
            self.spin_in.setValue(c["src_in"])
            self.spin_dur.setValue(c["dur"])
            lay = V.layout_at(c)          # 读布局只走 layout_at
            self.spin_lay_x.setValue(lay["x"])
            self.spin_lay_y.setValue(lay["y"])
            self.spin_lay_scale.setValue(lay["scale"])
            self.spin_lay_rot.setValue(lay["rot"])
            self._set_combo_by_data(self.cmb_motion, c.get("motion", ""),
                                   self._motion_ids)
            self._set_combo_by_data(self.cmb_expr, c.get("expression", ""),
                                   self._expression_ids)
            # 音量回填（缺键 = 1.0）
            if is_audio:
                self.sld_gain.setEnabled(True)
                self.spin_gain.setEnabled(True)
                # ★ v3.11.2：有关键帧时回填**播放头处的采样值**，
                # 而不是静态值 —— 否则用户拖动播放头，滑块不动，
                # 看不出「这一刻音量是多少」。
                try:
                    _ms = self._audio_kf_t()
                    _rel = (_ms / 1000.0) if _ms is not None else None
                    _g = V.gain_at(c, _rel)
                except Exception:
                    _g = c.get("gain")
                    try:
                        _g = 1.0 if _g is None else float(_g)
                    except (TypeError, ValueError):
                        _g = 1.0
                self.sld_gain.setValue(int(round(_g * 100)))
                self.spin_gain.setValue(round(_g, 2))
        else:
            self.clip_info.setText("未选中")
            for sp in (self.spin_start, self.spin_in, self.spin_dur):
                sp.setValue(0.0)
            for sp in (self.spin_lay_x, self.spin_lay_y,
                       self.spin_lay_scale, self.spin_lay_rot):
                sp.setValue(0.0)
            self._set_combo_by_data(self.cmb_motion, "", self._motion_ids)
            self._set_combo_by_data(self.cmb_expr, "", self._expression_ids)
            self.sld_gain.setValue(100)
            self.spin_gain.setValue(1.0)
        self._loading = False

    def _set_combo_by_data(self, combo, val, ids):
        """按 id（并行列表）设置下拉当前项，不触发信号。"""
        with contextlib.suppress(Exception):
            combo.blockSignals(True)
            if val and val in ids:
                combo.setCurrentIndex(ids.index(val))
            combo.blockSignals(False)

    # ---------- A2 StageView 联动 ----------
    def _on_stage_select(self, clip_id):
        """StageView 点选 -> 联动时间轴 + 刷新属性面板。"""
        cid = clip_id or None
        self._sel_clip = cid
        setter = getattr(self.timeline, "_set_sel", None)
        if setter is not None:
            with contextlib.suppress(Exception): setter(cid)
        self._fill_clip_props()
        self.timeline.refresh()

    def _on_stage_layout_changed(self):
        """StageView 拖拽/手柄改布局后：压历史 + 重渲染 + 刷新时间轴。"""
        self.push_history()
        self.render_frame(self._t)
        with contextlib.suppress(Exception): self.timeline.refresh()

    def _layout_spin_changed(self, key):
        """属性面板改布局：layout_at 读 -> 原地写 clip["layout"] -> 压历史。"""
        if self._loading or not self._sel_clip:
            return
        tr, c = V.find_clip(self.proj, self._sel_clip)
        if c is None:
            return
        lay = V.layout_at(c)
        val = getattr(self, "spin_lay_" + key).value()
        if key == "rot":
            lay["rot"] = float(val)
        else:
            lay[key] = float(val)
        if not isinstance(c.get("layout"), dict):
            c["layout"] = V.default_layout()
        c["layout"][key] = lay[key]
        self.push_history()
        self.render_frame(self._t)

    def _align_clip(self, nx, ny):
        """六向对齐：左上基准换算到中心归一化，写回 layout。"""
        if not self._sel_clip:
            return
        tr, c = V.find_clip(self.proj, self._sel_clip)
        if c is None:
            return
        if not isinstance(c.get("layout"), dict):
            c["layout"] = V.default_layout()
        c["layout"]["x"] = float(nx)
        c["layout"]["y"] = float(ny)
        self.push_history()
        self.render_frame(self._t)
        self._fill_clip_props()

    @staticmethod
    def _motion_names():
        """预置动作展示名（来自 motion_table.catalog，C2 数据文件驱动）。"""
        try:
            import motion_table as MT
            return [m["name"] for m in MT.catalog()["motions"]]
        except Exception:
            return ["idle"]

    @staticmethod
    def _expression_names():
        """预置表情展示名（来自 motion_table.catalog）。"""
        try:
            import motion_table as MT
            return [e["name"] for e in MT.catalog()["expressions"]]
        except Exception:
            return []

    @staticmethod
    def _preset_choices(kind):
        """(id, name) 列表，供下拉 addItem(name, id) 写回 clip 字段。"""
        try:
            import motion_table as MT
            cat = MT.catalog()
            if kind == "motion":
                return [(m["id"], m["name"]) for m in cat["motions"]]
            return [(e["id"], e["name"]) for e in cat["expressions"]]
        except Exception:
            return []

    def _motion_changed(self, _idx=0):
        """预置动作下拉 -> 写 clip["motion"]（合法 id）+ 压历史 + 重渲染。"""
        if self._loading or not self._sel_clip:
            return
        tr, c = V.find_clip(self.proj, self._sel_clip)
        if c is None:
            return
        idx = self.cmb_motion.currentIndex()
        if idx < 0 or idx >= len(self._motion_ids):
            return
        c["motion"] = self._motion_ids[idx]
        self.push_history()
        self.render_frame(self._t)

    def _expression_changed(self, _idx=0):
        """预置表情下拉 -> 写 clip["expression"] + 压历史 + 重渲染。"""
        if self._loading or not self._sel_clip:
            return
        tr, c = V.find_clip(self.proj, self._sel_clip)
        if c is None:
            return
        idx = self.cmb_expr.currentIndex()
        if idx < 0 or idx >= len(self._expression_ids):
            return
        c["expression"] = self._expression_ids[idx]
        self.push_history()
        self.render_frame(self._t)

    def _play_clip_preview(self):
        """在选中片段起点 seek 预览（不做导出依赖）。"""
        if not self._sel_clip:
            return
        tr, c = V.find_clip(self.proj, self._sel_clip)
        if c is None:
            return
        self.seek(c["start"])

    def _clip_spin_changed(self, which):
        if self._loading or not self._sel_clip:
            return
        tr, c = V.find_clip(self.proj, self._sel_clip)
        if c is None:
            return
        if which == "start":
            ok, msg = V.move_clip(self.proj, self._sel_clip,
                                  self.spin_start.value())
        elif which == "in":
            nv = self.spin_in.value()
            d = nv - c["src_in"]
            ok = V.trim_clip(self.proj, self._sel_clip, "start",
                             c["start"] + d)[0]
            msg = "入点越界"
        else:
            ok, msg = V.trim_clip(self.proj, self._sel_clip, "end",
                                  c["start"] + self.spin_dur.value())
        if not ok:
            TOAST.toast_warn(self, "修改被拒", msg, duration=2500)
            self._fill_clip_props()
            return
        self.push_history()
        self.timeline.refresh()
        self._after_edit()

    # ---------- 音量（v3.7.0） ----------
    def _gain_slider_changed(self, v):
        """滑块（0~200 整数）-> 线性增益 0~2.0，同步数字框。"""
        if self._loading:
            return
        self._loading = True
        with contextlib.suppress(Exception):
            self.spin_gain.setValue(round(v / 100.0, 2))
        self._loading = False
        self._apply_clip_gain(round(v / 100.0, 3))

    def _gain_spin_changed(self, v):
        """数字框 -> 滑块同步 + 写工程。"""
        if self._loading:
            return
        self._loading = True
        with contextlib.suppress(Exception):
            self.sld_gain.setValue(int(round(float(v) * 100)))
        self._loading = False
        self._apply_clip_gain(v)

    def _follow_toggled(self, state):
        """跟随开关切换：写 clip["follow_prev"]。

        写 `True`/`False` 都显式落盘（不删键）—— 因为**缺键 = 默认开启**，
        用户明确关掉时必须留下 False，否则读回来又变成开启。
        """
        if getattr(self, "_loading", False):
            return
        c = None
        with contextlib.suppress(Exception):
            c = self._sel_clip_obj()
        if not isinstance(c, dict):
            return
        on = bool(state)
        c["follow_prev"] = on
        with contextlib.suppress(Exception):
            self.push_history()
        with contextlib.suppress(Exception):
            self.timeline.refresh()
        with contextlib.suppress(Exception):
            self._after_edit()
        TOAST.toast_ok(
            self, "跟随前一个片段",
            "已开启：沿用前一段末帧的位置/大小/透明度/滤镜" if on
            else "已关闭：本片段用自己的属性", duration=2400)

    def _refresh_follow_hint(self, c, tr):
        """更新「跟随实际生效值」提示。

        用户报「跟随属性好像没有生效」时，最容易踩的坑是：
        面板显示自己的 layout，画面用前一段的值，两者不同 -> 用户以为坏了；
        两者**恰好相同** -> 勾不勾都一样，用户没法验证。

        这里把「画面实际用什么、来自哪」写出来，两种情况都能自证。
        """
        lbl = getattr(self, "lbl_follow_hint", None)
        if lbl is None:
            return
        txt = ""
        with contextlib.suppress(Exception):
            if not (isinstance(c, dict) and isinstance(tr, dict)):
                lbl.setVisible(False)
                return
            if not V.follow_enabled(c):
                lbl.setText("跟随已关闭：本片段用自己的属性")
                lbl.setVisible(True)
                return
            prev = V.prev_clip_of(tr, c)
            if prev is None:
                lbl.setText("跟随已开启：前面没有片段，用本片段自己的属性")
                lbl.setVisible(True)
                return
            inh = V.inherited_of(tr, c)
            own = c.get("layout") or {}
            if isinstance(inh, dict):
                lay = inh.get("layout") or {}
                same = True
                for ch in ("x", "y", "scale", "rot"):
                    try:
                        if abs(float(own.get(ch, 0.0))
                               - float(lay.get(ch, 0.0))) > 1e-6:
                            same = False
                            break
                    except (TypeError, ValueError):
                        same = False
                        break
                txt = ("画面实际：x=%.3f  y=%.3f  scale=%.3f"
                       "（来自前一段 %s 的末帧）"
                       % (float(lay.get("x", 0.0)),
                          float(lay.get("y", 0.0)),
                          float(lay.get("scale", 1.0)),
                          prev.get("id") or "?"))
                if same:
                    txt += "\n本片段自己的值与此相同，所以勾不勾画面都一样" \
                           "（改前一段就能看出区别）"
        if txt:
            lbl.setText(txt)
            lbl.setVisible(True)
        else:
            lbl.setText("")
            lbl.setVisible(False)

    def _refresh_follow_ui(self, c=None):
        """刷新跟随开关的可见性 + 状态 + **实际生效值提示**。

        只对**人物轨（FIG）**显示：背景/音频没有"上一个片段接上去"的语义。
        """
        if c is None:
            with contextlib.suppress(Exception):
                c = self._sel_clip_obj()
        show = False
        tr = None
        if isinstance(c, dict):
            with contextlib.suppress(Exception):
                for _t in V._tracks_of(self.proj,
                                       getattr(self, "_cur_aid", None)):
                    if c in (_t.get("clips") or []):
                        tr = _t
                        break
                _nm = str((tr or {}).get("name") or "").upper()
                _sd = c.get("source") or {}
                show = (_nm.startswith("FIG") or _sd.get("kind") == "puppet")
        with contextlib.suppress(Exception):
            self.chk_follow.setVisible(show)
        if not show:
            with contextlib.suppress(Exception):
                self.lbl_follow_hint.setVisible(False)
            return
        self._refresh_follow_hint(c, tr)
        self._loading = True
        with contextlib.suppress(Exception):
            self.chk_follow.setChecked(V.follow_enabled(c))
        self._loading = False


    def _apply_clip_pan(self, pan):
        """把声道位置写进当前选中 clip（-1 左 ~ 0 中 ~ +1 右）。

        与音量同一套口径：只对能出声的源生效；0（居中）时删键保持工程干净。
        有关键帧时改静态值**不生效**，所以这里主动清关键帧 ——
        否则用户拖了滑块看不到变化，会以为坏了。
        """
        if self._loading or not self._sel_clip:
            return
        tr, c = V.find_clip(self.proj, self._sel_clip)
        if c is None:
            return
        kind = (c.get("source") or {}).get("kind")
        if kind not in ("audio", "video"):
            return
        p = V._sanitize_pan(pan)
        if p is None:
            return
        # 有关键帧 -> 拖静态滑块视为「取消关键帧，改用静态值」
        if V.pan_keyframes(c):
            c.pop("pan_keyframes", None)
        if abs(p) < 1e-6:
            c.pop("pan", None)
        else:
            c["pan"] = p
        self._loading = True
        with contextlib.suppress(Exception):
            self.sld_pan.setValue(int(round(p * 100)))
            self.spin_pan.setValue(int(round(p * 100)))
        self._loading = False
        self.push_history()
        self._mix_key = None
        with contextlib.suppress(Exception):
            self.timeline.refresh()
        self._after_edit()
        with contextlib.suppress(Exception):
            self._refresh_pan_ui(c)

    def _pan_slider_changed(self, v):
        if self._loading:
            return
        self._loading = True
        with contextlib.suppress(Exception):
            self.spin_pan.setValue(int(v))
        self._loading = False
        self._apply_clip_pan(round(float(v) / 100.0, 3))

    def _pan_spin_changed(self, v):
        if self._loading:
            return
        self._loading = True
        with contextlib.suppress(Exception):
            self.sld_pan.setValue(int(v))
        self._loading = False
        self._apply_clip_pan(round(float(v) / 100.0, 3))

    def _audio_kf_t(self):
        """当前播放头在该 clip 内的相对毫秒；不在 clip 内返回 None。"""
        c = None
        with contextlib.suppress(Exception):
            c = self._sel_clip_obj()
        if not isinstance(c, dict):
            return None
        try:
            st = float(c.get("start") or 0.0)
            du = float(c.get("dur") or 0.0)
            t = float(self._t)
        except (TypeError, ValueError):
            return None
        if not (st - 1e-6 <= t < st + du - 1e-6):
            return None
        return (t - st) * 1000.0

    def _toggle_gain_keyframe(self):
        """在播放头处增/删音量关键帧。"""
        c = None
        with contextlib.suppress(Exception):
            c = self._sel_clip_obj()
        if not isinstance(c, dict):
            TOAST.toast_warn(self, "先选中片段", "请先在时间轴上选一个音频片段",
                             duration=2500)
            return
        if (c.get("source") or {}).get("kind") not in ("audio", "video"):
            TOAST.toast_warn(self, "该片段没有声音",
                             "立绘/图片片段不能加音量关键帧", duration=2500)
            return
        ms = self._audio_kf_t()
        if ms is None:
            TOAST.toast_warn(self, "播放头不在片段内",
                             "把播放头移到这个片段的时间范围内再加关键帧",
                             duration=3000)
            return
        # 已有同位置 -> 删；否则用当前滑块值加
        exist = [k for k in V.gain_keyframes(c) if abs(k["t"] - ms) < 50]
        if exist:
            ok, msg = V.remove_gain_keyframe(c, exist[0]["t"])
        else:
            v = float(self.sld_gain.value()) / 100.0
            ok, msg = V.set_gain_keyframe(c, ms, v)
        if not ok:
            TOAST.toast_warn(self, "音量关键帧", msg, duration=3000)
            return
        self.push_history()
        self._mix_key = None
        with contextlib.suppress(Exception):
            self.timeline.refresh()
        self._after_edit()
        with contextlib.suppress(Exception):
            self._refresh_pan_ui(c)
        TOAST.toast_ok(self, "音量关键帧", msg, duration=2400)

    def _toggle_pan_keyframe(self):
        """在播放头处增/删声道关键帧。"""
        c = None
        with contextlib.suppress(Exception):
            c = self._sel_clip_obj()
        if not isinstance(c, dict):
            TOAST.toast_warn(self, "先选中片段", "请先在时间轴上选一个音频片段",
                             duration=2500)
            return
        if (c.get("source") or {}).get("kind") not in ("audio", "video"):
            TOAST.toast_warn(self, "该片段没有声音",
                             "立绘/图片片段不能加声道关键帧", duration=2500)
            return
        ms = self._audio_kf_t()
        if ms is None:
            TOAST.toast_warn(self, "播放头不在片段内",
                             "把播放头移到这个片段的时间范围内再加关键帧",
                             duration=3000)
            return
        exist = [k for k in V.pan_keyframes(c) if abs(k["t"] - ms) < 50]
        if exist:
            ok, msg = V.remove_pan_keyframe(c, exist[0]["t"])
        else:
            v = float(self.sld_pan.value()) / 100.0
            ok, msg = V.set_pan_keyframe(c, ms, v)
        if not ok:
            TOAST.toast_warn(self, "声道关键帧", msg, duration=3000)
            return
        self.push_history()
        self._mix_key = None
        with contextlib.suppress(Exception):
            self.timeline.refresh()
        self._after_edit()
        with contextlib.suppress(Exception):
            self._refresh_pan_ui(c)
        TOAST.toast_ok(self, "声道关键帧", msg, duration=2400)

    def _refresh_pan_ui(self, c=None):
        """刷新声道滑块 + 关键帧提示。"""
        if c is None:
            with contextlib.suppress(Exception):
                c = self._sel_clip_obj()
        show = isinstance(c, dict) and \
            (c.get("source") or {}).get("kind") in ("audio", "video")
        for w in (self.pan_group, self.sld_pan, self.spin_pan,
                  self.btn_pan_kf, self.btn_gain_kf, self.pan_hint):
            with contextlib.suppress(Exception):
                w.setVisible(show)
        if not show:
            return
        # 值：优先播放头处的采样（有关键帧时才有意义）
        ms = self._audio_kf_t()
        try:
            rel = (ms / 1000.0) if ms is not None else None
            p = V.pan_at(c, rel)
        except Exception:
            p = 0.0
        self._loading = True
        with contextlib.suppress(Exception):
            self.sld_pan.setValue(int(round(p * 100)))
            self.spin_pan.setValue(int(round(p * 100)))
        self._loading = False
        gk = len(V.gain_keyframes(c))
        pk = len(V.pan_keyframes(c))
        parts = []
        if gk >= 2:
            parts.append("音量关键帧 %d 个" % gk)
        if pk >= 2:
            parts.append("声道关键帧 %d 个" % pk)
        with contextlib.suppress(Exception):
            self.pan_hint.setText(
                ("◆ " + "，".join(parts) + "（拖动播放头可看中间值）")
                if parts else "")
            self.pan_hint.setVisible(bool(parts))

    def _apply_clip_gain(self, gain):
        """把音量写进当前选中 clip。

        只对能出声的源生效（audio/video）；立绘/图片没有音轨，直接忽略。
        gain 走 V._sanitize_clip_gain 钳位，1.0 时**删掉键**保持工程干净。
        """
        if self._loading or not self._sel_clip:
            return
        tr, c = V.find_clip(self.proj, self._sel_clip)
        if c is None:
            return
        kind = (c.get("source") or {}).get("kind")
        if kind not in ("audio", "video"):
            return
        g = V._sanitize_clip_gain(gain)
        if g is None:
            return
        if abs(g - 1.0) < 1e-6:
            c.pop("gain", None)          # 还原 1.0 = 不写键（旧工程口径）
        else:
            c["gain"] = g
        self._loading = True
        with contextlib.suppress(Exception):
            self.sld_gain.setValue(int(round(g * 100)))
            self.spin_gain.setValue(g)
        self._loading = False
        self.push_history()
        # 预览混音缓存要失效（指纹含 gain），否则改了音量还听到旧的
        self._mix_key = None
        with contextlib.suppress(Exception):
            self.timeline.refresh()
        self._after_edit()

    def _delete_selected(self):
        # 多选（框选/Ctrl 加选）时成组删；单选集合就一个元素，行为同旧。
        # 语音 clip 是 dialogue 投影：timeline.remove_selected 内部会
        # 分流到 voice_remove（台词保留），这里只处理普通 clip。
        if self.timeline.selected_voice_index() >= 0:
            ok, msg = self.timeline.voice_delete_selected()
            if ok:
                self._sel_clip = None
                self.push_history()
                self._after_edit()
            else:
                TOAST.toast_warn(self, "删除失败", msg, duration=2500)
            return
        ids = self.timeline.selected_clip_ids() or (
            [self._sel_clip] if self._sel_clip else [])
        if not ids:
            return
        ok, _m = V.remove_clips(self.proj, ids)
        if ok:
            self._sel_clip = None
            self.push_history()
            self.timeline.refresh()
            self._after_edit()

    def _on_timeline_edit(self):
        """时间轴一次成功编辑（拖/裁/切/删）：先 push 快照再刷新。

        面板约定是「先改数据、后发 edit_committed」，所以这里 push 的是
        **改之后**的状态，撤销栈因此能停在编辑前那一格（push_history 自带
        与栈顶相同则跳过的去重，成组操作只发一次信号也只进一条）。"""
        self.push_history()
        self._after_edit()

    def _after_edit(self):
        """任何成功编辑后：刷新预览/时长/属性。"""
        # 工程内容变了 -> 预渲染缓存里的旧画面作废
        self._pv_cache_invalidate()
        self._update_transport()
        self._fill_clip_props()
        # v3.6.2：滤镜/特效列表跟着工程变（插入特效、套滤镜、删片段都要刷）
        with contextlib.suppress(Exception): self._refresh_fx_panel()
        if not self._playing:
            self.render_frame(self._t)

    # K1（task-69）：同屏人数上限撤销——原 I1u 事后超限提示整体移除
    # （figure_* 助手保留在 video_model，供未来纯信息展示用）。

    # ================= 导出 =================
    def _preflight_confirm(self, time_range=None, with_audio=True):
        """导出前资产完整性预检；发现缺失时弹窗让用户决定取消修复还是继续。"""
        try:
            chk = VE.preflight_check_project(
                self.proj,
                aid=getattr(self, "_cur_aid", None),
                time_range=time_range,
                with_audio=with_audio,
                proj_dir=getattr(self, "proj_dir", None),
            )
        except Exception:
            return True
        if chk.get("ok", True):
            return True
        miss = chk.get("missing") or []
        lines = []
        for item in miss[:6]:
            lines.append("· [%s] %s：%s" % (
                item.get("kind", "asset"),
                item.get("track", ""),
                item.get("path", ""),
            ))
        if len(miss) > 6:
            lines.append("…… 另有 %d 项缺失" % (len(miss) - 6))
        body = ("导出前检测到以下 %d 项素材缺失，继续导出可能出现占位卡或无声：\n\n%s\n\n是否仍要继续导出？"
                % (len(miss), "\n".join(lines)))
        box = MessageBox("导出前资产预检告警", body, self)
        box.yesButton.setText("仍然继续导出")
        box.cancelButton.setText("取消并先修复")
        return bool(box.exec())

    def _open_export_dialog(self):
        dlg = _ExportDialog(self, self.proj)
        if dlg.exec():
            kind = dlg.export_kind()
            # 仅音轨 / SRT：不做视频合成，也不需要帧率校验与立绘预渲染
            if kind in ("audio", "srt"):
                self._export_sidecar(kind, dlg.sidecar_path())
                return
            rng = dlg.export_range()
            with_audio = dlg.export_with_audio()
            if kind == "storyboard":
                if not self._preflight_confirm(time_range=rng, with_audio=False):
                    return
                self._export_storyboard(dlg.sidecar_path(), time_range=rng)
                return
            # v3.5.8：自定义帧率非法时阻止导出
            if not dlg._fps_valid():
                TOAST.toast_warn(self, "帧率无效", "帧率需为 1-120 的整数，请修正后再导出", duration=4000)
                return
            if not self._preflight_confirm(
                    time_range=rng,
                    with_audio=(with_audio if kind != "fig_alpha" else False)):
                return
            path, scale, fps, workers, animate, codec = dlg.result_values()
            quality = dlg.quality_value()
            # ★ v3.11.7：应用「渲染后端」选择（必须在起导出之前）
            with contextlib.suppress(Exception):
                _bname = dlg.l2d_backend_value()
                self._apply_l2d_backend_choice(_bname)
            # 持久化到联动表（v3.11.7，motion_table.set_export_default）
            with contextlib.suppress(Exception):
                import motion_table as _MTw
                _okb, _msgb = _MTw.set_export_default("l2d_backend", _bname)
                if not _okb:
                    TOAST.toast_warn(self, "渲染后端未保存", _msgb,
                                     duration=4000)
            if kind == "fig_alpha":
                self._start_export(
                    dlg.sidecar_path(), scale, fps, workers, animate,
                    codec="png_alpha", quality=quality,
                    time_range=rng, with_audio=False,
                    layer_mode="fig_alpha")
                return
            if kind == "layered":
                self._start_export_layered(
                    dlg.sidecar_path(), scale, fps, workers, animate,
                    codec=codec, quality=quality,
                    time_range=rng, with_audio=with_audio)
                return
            procs = dlg.procs_value()
            if procs > 1:
                # 多进程路径：走 export_parallel（阻塞，所以要起线程）
                self._start_export_parallel(
                    path, scale, fps, workers, animate,
                    procs=procs,
                    time_range=rng,
                    with_audio=with_audio)
                return
            # v3.8.7：带上时间段与音轨选项 + GPU 编码画质档
            self._start_export(path, scale, fps, workers, animate, codec,
                               quality=quality,
                               time_range=rng,
                               with_audio=with_audio)

    def _apply_l2d_backend_choice(self, name=None):
        """把「渲染后端」下拉框的选择落到环境变量 + 重建渲染器。

        v3.11.7。返回实际生效的后端名（"node" / "twe" / "auto"）。

        ★ 为什么必须 shutdown：`l2d_renderer.shared_renderer()` 是进程级
          单例，已创建的实例不会因为环境变量变化而重建。不关掉就一直是
          旧后端，用户会以为切换没生效。
        """
        if name is None:
            idx = 1
            with contextlib.suppress(Exception):
                idx = int(self.cmb_l2d_backend.currentIndex())
            name = ("node", "twe", "auto")[max(0, min(2, idx))]
        name = str(name or "twe")
        with contextlib.suppress(Exception):
            os.environ["MUPPET_L2D_BACKEND"] = name
        # 重建
        with contextlib.suppress(Exception):
            import l2d_renderer as _LR1
            _LR1.shutdown()
            # 让模块级常量跟着变
            _raw = name
            if _raw in ("", "twe", "webengine", "qt", "0", "false"):
                _LR1.L2D_BACKEND = "twe"
            elif _raw in ("node", "gl", "native", "1", "true"):
                _LR1.L2D_BACKEND = "node"
            elif _raw == "auto":
                _LR1.L2D_BACKEND = "auto"
            _LR1._L2D_BACKEND_RAW = _raw
            _LR1._NODE_RENDERER = None
            _LR1._RENDERER = None
        # pump 也要清缓存
        with contextlib.suppress(Exception):
            import l2d_pump as _LPM3
            _pm3 = _LPM3.pump()
            if _pm3._renderer is not None:
                with contextlib.suppress(Exception):
                    _pm3._renderer.close()
                _pm3._renderer = None
                _pm3._avail = None
        return name

    def _start_export_parallel(self, path, scale, fps, workers, animate, *,
                               procs=2, time_range=None, with_audio=True):
        """多进程分段并行导出（v3.8.6，借鉴 WebVideo+ 的 parts 架构）。

        为什么单起一个方法而不是塞进 `_start_export`：
          · `_start_export` 那一大段是「主线程起渲染泵 + QThread 逐帧」，
            多进程路径完全不用泵（每个子进程自己管自己的）。
          · 混在一起会让那条已经踩过很多坑的路径更难读。

        注意：`run_parallel` 是**阻塞**的，所以必须放线程里，否则界面卡死。
        """
        import threading
        try:
            import export_parallel as _EP
        except Exception as e:
            TOAST.toast_warn(self, "多进程导出不可用",
                             "模块加载失败：%r\n已回退单进程导出。" % (e,),
                             duration=5000)
            self._start_export(path, scale, fps, workers, animate, None,
                               time_range=time_range, with_audio=with_audio)
            return

        self.stop_play()
        self.act_export.setEnabled(False)
        self.act_export.setText("多进程导出中…")
        aid = getattr(self, "_cur_aid", None)
        proj_path = ""
        with contextlib.suppress(Exception):
            pd = getattr(self, "proj_dir", None)
            if pd:
                cand = os.path.join(pd, "video_project.json")
                if os.path.isfile(cand):
                    proj_path = cand
        if not proj_path:
            TOAST.toast_warn(self, "多进程导出",
                             "找不到工程 json（子进程要自己 load）。"
                             "已回退单进程导出。", duration=6000)
            self._start_export(path, scale, fps, workers, animate, None,
                               time_range=time_range, with_audio=with_audio)
            return

        # 时间段 -> 帧范围：run_parallel 按整片切段，这里先裁剪 proj 的时长
        # 口径（time_range 交给子进程不现实，它只认帧索引）。
        # 简化处理：有 time_range 时先算段时长，后续版本再支持区间并行。
        total_sec = 0.0
        with contextlib.suppress(Exception):
            total_sec = float(V.project_duration(self.proj, aid))
        if time_range is not None:
            t0, t1 = time_range
            seg_sec = max(20.0, (t1 - t0) / float(max(1, procs)))
        else:
            seg_sec = max(20.0, total_sec / float(max(1, procs)))

        fps_v = float(fps or self.proj.get("fps") or 30.0)
        seg_frames = max(1, int(round(seg_sec * fps_v)))
        w, h = int(self.proj.get("width", 1920)), int(self.proj.get("height", 1080))
        size = (max(2, int(round(w * scale / 2)) * 2),
                max(2, int(round(h * scale / 2)) * 2))

        box = {"done": False, "ok": False, "msg": ""}

        def _work():
            try:
                ok, msg, info = _EP.run_parallel(
                    self.proj, path, fps_v, size, seg_frames,
                    proj_path=proj_path, aid=aid, animate=bool(animate),
                    workers=int(workers or 4), scale=float(scale),
                    parallel=int(procs),
                    proj_dir=getattr(self, "proj_dir", None),
                    on_progress=lambda d, t, m: TOAST.toast_info(
                        self, "多进程导出", "段 %d/%d %s" % (d, t, m or ""),
                        duration=2000))
                box.update(done=True, ok=bool(ok), msg=str(msg))
            except Exception as e:
                box.update(done=True, ok=False, msg="异常：%r" % (e,))

        th = threading.Thread(target=_work, daemon=True, name="export-parallel")
        th.start()

        def _poll():
            if not box["done"]:
                QTimer.singleShot(500, _poll)
                return
            self.act_export.setEnabled(True)
            self.act_export.setText("导出")
            if box["ok"]:
                TOAST.toast_ok(self, "导出完成",
                               "%s\n%s" % (box["msg"], path), duration=6000)
                with contextlib.suppress(Exception):
                    os.startfile(os.path.dirname(os.path.abspath(path)))
            else:
                TOAST.toast_err(self, "导出未完成", box["msg"][:300],
                                duration=8000)

        QTimer.singleShot(500, _poll)

    def _export_sidecar(self, kind, path):
        """导出附属产物：仅音轨 / SRT 字幕（v3.6.2）。

        两者都不走 VideoExportWorker——没有逐帧合成，混音/写字幕都是
        秒级操作，直接在主线程做完并如实汇报结果（含降级说明）。
        """
        import video_export as VE
        if not path:
            TOAST.toast_warn(self, "路径为空", "请先填写保存路径")
            return
        with contextlib.suppress(Exception):
            os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        aid = getattr(self, "_cur_aid", None)
        try:
            if kind == "srt":
                ok, msg, n = VE.export_srt(self.proj, path, aid=aid)
            else:
                ok, msg, real = VE.export_audio_only(
                    self.proj, path, aid=getattr(self, "_cur_aid", None),
                    proj_dir=getattr(self, "proj_dir", None))
                path = real
        except Exception as e:
            ok, msg = False, "导出失败：%s" % e
        if ok:
            TOAST.toast_ok(self, "导出完成", "%s\n%s" % (msg, path), duration=5000)
            with contextlib.suppress(Exception):
                os.startfile(os.path.dirname(os.path.abspath(path)))
        else:
            TOAST.toast_warn(self, "未导出", msg, duration=5000)

    def _export_storyboard(self, path, time_range=None):
        """导出分镜长图 PNG（按台词自动抽帧拼接）。"""
        if not path:
            TOAST.toast_warn(self, "路径为空", "请先填写保存路径")
            return
        self.stop_play()
        self.act_export.setEnabled(False)
        self.act_export.setText("生成分镜长图…")
        QApplication.processEvents()
        self._pv_l2d_close()
        try:
            VE.l2d_begin(self.proj, fps=30, workers=1, animate=False)
            ok, msg, _n = VE.export_storyboard(
                self.proj, path,
                aid=getattr(self, "_cur_aid", None),
                time_range=time_range,
                proj_dir=getattr(self, "proj_dir", None),
            )
        except Exception as e:
            ok, msg = False, "分镜长图导出失败：%s" % e
        finally:
            self.act_export.setEnabled(True)
            self.act_export.setText("导出")
        if ok:
            TOAST.toast_ok(self, "导出完成", "%s\n%s" % (msg, path), duration=5000)
            with contextlib.suppress(Exception):
                os.startfile(os.path.dirname(os.path.abspath(path)))
        else:
            TOAST.toast_warn(self, "未导出", msg, duration=5000)

    def _start_export_layered(self, path, scale, fps=None, workers=None,
                              animate=None, codec=None, quality="balanced",
                              time_range=None, with_audio=True):
        """单遍异步分层导出（背景 MP4 + 透明立绘 MOV + 透明字幕 MOV + 音轨 + SRT）。"""
        self.stop_play()
        self.act_export.setEnabled(False)
        self.act_export.setText("准备分层导出…")
        QApplication.processEvents()
        if animate is None:
            animate = True
        self._pv_l2d_close()
        _l2d_cert = VE.l2d_begin(self.proj, fps=fps, workers=workers,
                                 animate=bool(animate))
        self._export_animate = bool(_l2d_cert.get("animate"))
        self._export_t0 = time.monotonic()
        self._export_last_t = self._export_t0
        self._export_last_pct = 0
        self._export_rates = []
        self._export_worker = VE.LayeredExportWorker(
            self.proj, path, preview_scale=scale, fps=fps, quality=quality,
            workers=workers, l2d_animate=self._export_animate,
            codec=codec, alpha_codec="png_alpha",
            aid=getattr(self, "_cur_aid", None),
            time_range=time_range, with_audio=with_audio,
            include_sub=True, zip_output=str(path).lower().endswith(".zip"),
            proj_dir=getattr(self, "proj_dir", None), parent=self,
        )
        self._export_worker.progress.connect(self._export_progress)
        self._export_worker.done.connect(self._export_done)
        self._export_worker.start()

    def _start_export(self, path, scale, fps=None, workers=None, animate=None,
                      codec=None, segment_sec=0.0, time_range=None,
                      with_audio=True, quality=None, layer_mode="composite"):
        self.stop_play()
        self.act_export.setEnabled(False)
        # v3.5.11：L2D 立绘预渲染（**必须在主线程做**——渲染依赖
        # QWebEngine 事件循环，导出 QThread 里会死锁）。只渲染唯一状态
        # （真实工程 8 个 / 0.2s），导出线程逐帧只查缓存。
        # 失败/无 WebEngine 时静默跳过，导出自动回退占位卡，不阻断。
        self.act_export.setText("准备立绘…")
        QApplication.processEvents()
        # ---- 立绘渲染条件（预渲染 + 泵）----
        #
        # ★ P0-2（preview.frame 人物全是灰剪影）之后，这段姿势被收敛到
        # `video_export.l2d_begin()`：预览和导出**共用同一个真相**。
        #
        # 原来这里是内联的一大坨（预渲染 + configure + start + 失败收尾），
        # preview.* 那边完全没有对应逻辑，于是预览永远是剪影。
        # 现在两边都调 l2d_begin，顺序（预渲染 -> 泵 -> SourceManager 取源）
        # 只在一个地方定义，不会再各自漂。
        #
        # 注意**顺序铁律**：`PuppetSource.__init__` 就决定了自己是"真立绘"
        # 还是"剪影占位卡"，所以预渲染/泵必须早于任何 SourceManager.get()。
        # 导出这边天然满足（Worker 还没起线程），预览那边由
        # `l2d_session()` 新开 SourceManager 保证。
        if animate is None:
            animate = True
        # ★ 2026-12-19：**导出前先关掉预览的 L2D 会话**。
        #
        # 预览会话开着时泵是全局单例且在跑 —— `l2d_begin` 会把它当
        # "别人的泵"只借用（不 configure fps/render_size）。那样导出会
        # 沿用预览的小尺寸渲染（如 800x450），画质受损。
        # 先关闭自己的预览会话，接着 l2d_begin 就能按导出参数重新配置。
        self._pv_l2d_close()
        _l2d_cert = VE.l2d_begin(self.proj, fps=fps, workers=workers,
                                 animate=bool(animate))
        n_states = int(_l2d_cert.get("prefetch") or 0)
        _l2d_want = int(_l2d_cert.get("want") or 0)
        self._export_animate = bool(_l2d_cert.get("animate"))
        # v3.8.3：预渲染失败的**明确提示**。
        # 用户报「导出视频没有渲染 L2D」，排查发现预渲染返回 0 时导出会
        # 静默退回剪影占位卡（画面里是个黑影），且全程不报错。
        # 现在：工程里确实有立绘、却一个状态都没渲染出来 -> 明确告知原因。
        if _l2d_want and not n_states:
            _why = ""
            with contextlib.suppress(Exception):
                import l2d_renderer as _L2R
                _rd = _L2R.shared_renderer()
                if _rd is None:
                    _why = "渲染器未创建"
                elif not _rd.ready():
                    _why = "渲染器未就绪"
                else:
                    _why = getattr(_rd, "_last_err", "") or "渲染结果为空"
            TOAST.toast_warn(
                self, "立绘未能渲染",
                "工程有 %d 个立绘状态，但一个都没渲染出来（%s）。"
                "本次导出立绘会显示为剪影占位卡。" % (_l2d_want, _why or "原因未知"),
                duration=7000)
        elif n_states:
            TOAST.toast_info(self, "立绘已预渲染", "%d 个立绘状态已就绪（导出视频含完整 L2D）" % n_states, duration=4000)
        # 逐帧动画（方案 A）：泵必须在**主线程**起 —— QTimer 要活在有事件
        # 循环的线程里，而 VideoExportWorker.run() 在 QThread，那儿起不了。
        # 上面的定格预渲染在动画模式下**照旧执行**：它是泵的兜底，某帧泵
        # 超时/失败就退回定格图，画面不会缺（宁可少一次眨眼）。
        #
        # **不能拿 n_states 当门槛**：n_states 是「定格预渲染成功了几张」，
        # 它受 WebEngine 就绪时机、渲染器首帧冷启动影响，完全可能这次是 0。
        # 而口型（lip）**只在泵的动画路径里生效** —— PuppetSource.frame()
        # 的预渲染分支是查表拿定格图，压根没有传 lip 的入口。早先写成
        # `if animate and n_states:`，n_states=0 时泵根本不起，整片导出
        # 直接退回定格立绘 -> 嘴一动不动（用户实测「口型又没有了」）。
        # 现在：只要用户要动画就尝试起泵；预渲染只是兜底，0 张也不拦。
        if animate:
            if not self._export_animate:
                # start 失败：l2d_begin 已把全局 enabled 收回去（否则
                # PuppetSource 仍以为动画在跑，逐帧 request 全部撞超时）。
                TOAST.toast_warn(self, "逐帧动画未启用",
                                 "渲染泵起不来（%s），本次导出改用定格立绘"
                                 "（口型不可用）"
                                 % (_l2d_cert.get("reason") or "原因未知"),
                                 duration=5000)
            else:
                # 成功也留痕：导出完成后的 msg 里能看到「含逐帧动画」
                TOAST.toast_info(self, "逐帧动画已启用",
                                 "口型/呼吸/眨眼将逐帧渲染", duration=2500)
        # v3.5.8：导出进度计时（滑动平均估速 -> 剩余时间）
        self._export_t0 = time.monotonic()
        self._export_last_t = self._export_t0
        self._export_last_pct = 0
        self._export_rates = []
        self._export_worker = VE.VideoExportWorker(self.proj, path, scale,
                                                   fps=fps, quality=quality,
                                                   workers=workers,
                                                   l2d_animate=self._export_animate,
                                                   codec=codec,
                                                   aid=getattr(self, "_cur_aid", None),
                                                   parent=self,
                                                   segment_sec=segment_sec,
                                                   time_range=time_range,
                                                   with_audio=with_audio,
                                                   proj_dir=getattr(self, "proj_dir", None),
                                                   layer_mode=layer_mode)
        self._export_worker.progress.connect(self._export_progress)
        self._export_worker.done.connect(self._export_done)
        self._export_worker.start()

    def _export_progress(self, pct):
        # v3.5.8：滑动平均估速，剩余≈(100-pct)/速率；前两次回调数据不足只显示百分比
        t = time.monotonic()
        last_t = getattr(self, "_export_last_t", None)
        last_pct = getattr(self, "_export_last_pct", None)
        rates = list(getattr(self, "_export_rates", []))
        if last_t is not None and last_pct is not None and t > last_t \
                and pct > last_pct:
            dt = t - last_t
            if dt > 0:
                inst = (pct - last_pct) / dt
                if inst > 0:
                    rates = (rates + [inst])[-3:]
        if last_t is not None:
            self._export_last_t = t
        self._export_last_pct = pct
        self._export_rates = rates
        if len(rates) >= 2:
            rate = sum(rates) / len(rates)
            if rate > 0 and pct < 100:
                remain = (100.0 - pct) / rate
                if remain > 0:
                    secs = int(round(remain))
                    self.act_export.setText("导出 %d%% · 剩约 %d 分 %d 秒"
                                            % (pct, secs // 60, secs % 60))
                    return
        self.act_export.setText("导出 %d%%" % pct)

    def _export_done(self, ok, msg):
        for _k in ("_export_t0", "_export_last_t", "_export_last_pct",
                   "_export_rates"):
            with contextlib.suppress(AttributeError): delattr(self, _k)
        # 逐帧动画：收泵。stop() 会停 QTimer、把页面时钟交回墙上时间，并
        # 唤醒还在等的线程 —— 不 stop 的话下次预览/导出会接手一个被暂停
        # 的 ticker 和残留 slot。
        if getattr(self, "_export_animate", False):
            self._export_animate = False
            with contextlib.suppress(Exception):
                import l2d_pump as LPM
                pm = LPM.pump()
                st = dict(pm.stats)
                pm.stop()
                pm.configure(False)
                bad = st.get("timeouts", 0) + st.get("failed", 0)
                if bad:
                    msg = "%s（立绘动画 %d 帧，其中 %d 帧超时/失败已回落定格）" % (
                        msg, st.get("frames", 0), bad)
                else:
                    msg = "%s（含逐帧动画，口型已渲染）" % msg
        self.act_export.setEnabled(True)
        self.act_export.setText("导出")
        (InfoBar.success if ok else InfoBar.error)(
            "导出完成" if ok else "导出失败", msg, parent=self,
            position=InfoBarPosition.TOP, duration=5000)


class _ExportDialog(MessageBoxBase):
    """剪映式导出参数：分辨率（精确像素）/ 帧率 / 耗时预估。"""

    # v3.5.8：分辨率档位 scale（跟工程 1.0 起），帧率档位（None=跟工程）
    _RES_SCALES = [1.0, 0.6667, 0.5, 0.4444]
    _RES_TAGS = ["跟工程", "720p", "540p", "480p"]
    _FPS_VALS = [None, 60, 30, 24, 15]

    # v3.5.8：并行线程加速比（实测曲线粗略拟合，>8 按 2.1x）
    _SPEEDUP = {1: 1.0, 2: 1.6, 3: 1.85, 4: 2.0, 5: 2.1,
                6: 2.15, 7: 2.15, 8: 2.1}

    @staticmethod
    def _speedup(n):
        try:
            n = int(n)
        except (TypeError, ValueError):
            return 1.0
        return _ExportDialog._SPEEDUP.get(n, 2.1 if n > 8 else 1.0)

    def __init__(self, parent, proj):
        super().__init__(parent)
        self.proj = proj
        # v3.10.0：导出默认值来自联动表（templates/webgal/motion_table.json
        # 的 export_defaults 节）。用户需求：「导出设置也要更新到联动表」。
        #
        # 好处：改 JSON 就能调默认值（分辨率/帧率/进程数/线程/编码/动画/
        # 时间段/音轨/导出内容），不用改代码重打包。
        # 读不到或字段非法时全部退回内置默认（见 motion_table.export_defaults）
        try:
            import motion_table as _MT
            _ed = _MT.export_defaults()
        except Exception:
            _ed = {}
        self._export_defaults = _ed
        self.viewLayout.addWidget(StrongBodyLabel("导出"))

        # v3.6.2：导出内容（视频 / 仅音轨 / SRT 字幕）。
        # 放在最前面——它决定下面哪些参数有意义，也决定默认扩展名。
        rk = QHBoxLayout()
        rk.addWidget(CaptionLabel("导出内容"))
        self.cmb_kind = ComboBox()
        self.cmb_kind.addItems([
            "视频（MP4）",
            "仅音轨（WAV/M4A）",
            "字幕（SRT）",
            "透明立绘视频（MOV Alpha）",
            "分层素材包（背景+透明立绘+透明字幕 ZIP）",
            "分镜长图（PNG）",
        ])
        # 默认值来自联动表：kind -> 索引 0..5
        _ki = {
            "video": 0, "audio": 1, "srt": 2,
            "fig_alpha": 3, "layered": 4, "storyboard": 5,
        }.get(str(_ed.get("kind") or "video"), 0)
        self.cmb_kind.setCurrentIndex(_ki)
        rk.addWidget(self.cmb_kind, 1)
        self.viewLayout.addLayout(rk)

        r = QHBoxLayout()
        r.addWidget(CaptionLabel("保存路径"))
        default = os.path.join(
            PROJ_BASE, (os.path.basename(parent.proj_dir)
                        if getattr(parent, "proj_dir", None)
                        else unique_video_name()) + ".mp4")
        self._default_stem = os.path.splitext(default)[0]
        self.ed_path = LineEdit()
        self.ed_path.setText(default)
        r.addWidget(self.ed_path, 1)
        self.viewLayout.addLayout(r)

        # v3.6.2：视频专属参数装进一个容器，选「仅音轨/字幕」时整块隐藏
        # （而不是逐个控件 setVisible —— 它们挂在 QHBoxLayout 上，没有
        #  可整体隐藏的 widget，逐个藏会留下空行和标签）
        self.video_box = QWidget(self)
        _vb = QVBoxLayout(self.video_box)
        _vb.setContentsMargins(0, 0, 0, 0)
        _vb.setSpacing(8)
        self.viewLayout.addWidget(self.video_box)

        pw = int(proj.get("width", 1920))
        ph = int(proj.get("height", 1080))
        # 分辨率：精确像素，用 proj 实际宽高算目标并四舍五入到偶数
        res_labels = []
        for sc, tag in zip(self._RES_SCALES, self._RES_TAGS):
            tw = max(2, int(round(pw * sc / 2)) * 2)
            th = max(2, int(round(ph * sc / 2)) * 2)
            if tag == "跟工程":
                res_labels.append("跟工程 (%d×%d)" % (tw, th))
            else:
                res_labels.append("%d×%d (%s)" % (tw, th, tag))
        r2 = QHBoxLayout()
        r2.addWidget(CaptionLabel("分辨率"))
        self.cmb_out = ComboBox()
        self.cmb_out.addItems(res_labels)
        # 默认值来自联动表：scale -> 档位索引
        with contextlib.suppress(Exception):
            _sc = float(_ed.get("scale") if _ed.get("scale") is not None else 1.0)
            for _i, _s in enumerate(self._RES_SCALES):
                if abs(_s - _sc) < 1e-6:
                    self.cmb_out.setCurrentIndex(_i)
                    break
        r2.addWidget(self.cmb_out, 1)
        _vb.addLayout(r2)

        # 帧率：第一项显示工程实际 fps，末项「自定义…」配数字输入（1-120）
        pfps = float(proj.get("fps", 30) or 30)
        fps_labels = ["跟工程 (%dfps)" % int(round(pfps))]
        fps_labels += ["%dfps" % f for f in self._FPS_VALS[1:]]
        fps_labels.append("自定义…")
        r3 = QHBoxLayout()
        r3.addWidget(CaptionLabel("帧率"))
        self.cmb_fps = ComboBox()
        self.cmb_fps.addItems(fps_labels)
        # 默认值来自联动表：fps（None=跟工程；否则匹配档位或填充自定义框）
        with contextlib.suppress(Exception):
            _fv = _ed.get("fps")
            if _fv is None:
                self.cmb_fps.setCurrentIndex(0)          # 跟工程
            else:
                _hit = False
                for _i, _v in enumerate(self._FPS_VALS):
                    if _v is not None and abs(float(_v) - float(_fv)) < 1e-6:
                        self.cmb_fps.setCurrentIndex(_i)
                        _hit = True
                        break
                if not _hit:
                    # 不在预设档位 -> 选「自定义…」并填值
                    self.cmb_fps.setCurrentIndex(len(fps_labels) - 1)
                    self.ed_fps.setText(str(int(round(float(_fv)))))
        r3.addWidget(self.cmb_fps, 1)
        self.ed_fps = LineEdit(self)
        self.ed_fps.setPlaceholderText("1-120")
        self.ed_fps.setMaximumWidth(72)
        with contextlib.suppress(Exception):
            from PySide6.QtGui import QIntValidator
            self.ed_fps.setValidator(QIntValidator(1, 120, self.ed_fps))
        self.ed_fps.editingFinished.connect(self._validate_fps)
        r3.addWidget(self.ed_fps)
        self.ed_fps.setVisible(False)
        _vb.addLayout(r3)

        # 并行线程：1..upper_w，default_w 项标「（推荐）」；选项取自
        # video_export.export_worker_limits()，不自己猜核数。
        try:
            import video_export as _VE
            dw, uw = _VE.export_worker_limits()
            dw, uw = int(dw), int(uw)
        except Exception:
            dw, uw = 1, max(1, int(os.cpu_count() or 1))
        if dw < 1 or dw > uw:
            dw = max(1, min(uw, dw))
        self._worker_dw, self._worker_uw = dw, uw
        w_labels = ["%d 线程%s" % (n, "（推荐）" if n == dw else "")
                    for n in range(1, uw + 1)]
        r4 = QHBoxLayout()
        r4.addWidget(CaptionLabel("并行线程"))
        self.cmb_workers = ComboBox()
        self.cmb_workers.addItems(w_labels)
        # 默认值来自联动表：workers（None=自动用推荐值 dw）
        _wsel = dw
        with contextlib.suppress(Exception):
            _wv = _ed.get("workers")
            if _wv is not None:
                _wsel = max(1, min(uw, int(_wv)))
        self.cmb_workers.setCurrentIndex(max(0, _wsel - 1))
        r4.addWidget(self.cmb_workers, 1)
        _vb.addLayout(r4)
        cpu = max(1, int(os.cpu_count() or 1))
        self.workers_hint = CaptionLabel(
            "线程越多越快，但受内存带宽限制，超过甜点反而变慢；"
            "默认值已按本机核数（%d 核）实测调过" % cpu, self)
        self.workers_hint.setWordWrap(True)
        self.workers_hint.setStyleSheet("color:%s; font-size:11px;"
                                        % TH.t("text_dim"))
        _vb.addWidget(self.workers_hint)

        # ---- v3.8.6：多进程分段并行导出（借鉴 WebVideo+ 的架构）----
        #
        # 与上面「并行线程」的本质区别：
        #   并行线程 = 1 个 WebEngine 页面 + N 个合成线程抢着 request()
        #               实测 workers=4 时 0.29 秒/帧（抢 GL 上下文 + 锁竞争）
        #   并行进程 = N 个独立进程，各自 QApplication + 独立 WebEngine
        #               2026-12-07 实测（anon 单立绘，60 帧/进程）：
        #                 1 进程   11.1 fps
        #                 2 进程   24.4 fps  (2.2x)
        #                 4 进程   42.5 fps  (3.8x，每帧 33.9 -> 23.6 ms)
        #               对照 WebVideo+ 实测 60.9 fps —— 同一量级
        #
        # 所以默认改成「4 进程」：同一台机器上比单进程快 3.8 倍。
        # 但保留「1 进程」选项（老路径），用户想逐位复现或排错时可退回。
        r4b = QHBoxLayout()
        r4b.addWidget(CaptionLabel("并行进程"))
        self.cmb_procs = ComboBox()
        try:
            import export_parallel as _EP
            _pmax = int(getattr(_EP, "MAX_PARALLEL", 4) or 4)
        except Exception:
            _pmax = 4
        _pmax = max(1, min(4, _pmax))
        _p_opts = []
        for n in range(1, _pmax + 1):
            tag = ""
            if n == 1:
                tag = "（单进程，最慢）"
            elif n == _pmax:
                tag = "（推荐，最快）"
            _p_opts.append("%d 进程%s" % (n, tag))
        self.cmb_procs.addItems(_p_opts)
        # 默认值来自联动表：procs（1.._pmax）；非法时退回「最快」（最大进程）
        _psel = len(_p_opts) - 1
        with contextlib.suppress(Exception):
            _pv = _ed.get("procs")
            if _pv is not None:
                _psel = max(0, min(_pmax, int(_pv)) - 1)
        self.cmb_procs.setCurrentIndex(_psel)
        r4b.addWidget(self.cmb_procs, 1)
        _vb.addLayout(r4b)
        # ★ 渲染后端选择（v3.11.7）
        #
        # Node 后端实测比 TWE 快 2.68x（workers=4，6话 60 秒片段）：
        #     TWE   69.12 s   230.4 ms/帧
        #     NODE  25.81 s    86.0 ms/帧
        # 画质 IoU 0.9990（同一模型同一帧对比）。
        #
        # 但 Node 依赖 gl 原生模块 + live2d.min.js 在 Node 环境运行，
        # 部署环境未必具备，所以**默认仍保守**：读现有环境变量，
        # 用户在这里显式选择后才覆盖。
        r4c = QHBoxLayout()
        r4c.addWidget(CaptionLabel("渲染后端"))
        self.cmb_l2d_backend = ComboBox()
        _b_opts = [
            "Node 原生（最快，推荐）",
            "QtWebEngine（兼容性好）",
            "自动（优先 Node，失败回退）",
        ]
        self.cmb_l2d_backend.addItems(_b_opts)
        # 当前实际后端 -> 下拉框默认值
        _cur_b = ""
        with contextlib.suppress(Exception):
            import l2d_renderer as _LR0
            _cur_b = str(getattr(_LR0, "L2D_BACKEND", "") or "")
        _bmap = {"node": 0, "twe": 1, "auto": 2}
        _bidx = _bmap.get(_cur_b, 2 if _cur_b == "auto" else 1)
        # 联动表里的偏好优先
        with contextlib.suppress(Exception):
            _bv = _ed.get("l2d_backend")
            if _bv in _bmap:
                _bidx = _bmap[_bv]
        self.cmb_l2d_backend.setCurrentIndex(_bidx)
        r4c.addWidget(self.cmb_l2d_backend, 1)
        _vb.addLayout(r4c)
        self.backend_hint = CaptionLabel(
            "Node 原生用 headless-gl 离屏渲染，实测比 QtWebEngine 快 2.68 倍"
            "（画质 IoU 0.9990）。依赖 gl 原生模块与 live2d.min.js；"
            "若你的机器缺少这些组件，请选 QtWebEngine。"
            "切换后需重新开始导出才生效。",
            self)
        self.backend_hint.setWordWrap(True)
        self.backend_hint.setStyleSheet("color:%s; font-size:11px;"
                                        % TH.t("text_dim"))
        _vb.addWidget(self.backend_hint)

        self.procs_hint = CaptionLabel(
            "进程数 = 同时跑几路独立渲染（每路有自己的浏览器与 GPU 上下文）。"
            "实测 4 进程比单进程快 3.8 倍；段太短时冷启动开销占比高，"
            "长时间轴（>2 分钟）收益最明显。1 进程 = 老的逐帧路径。",
            self)
        self.procs_hint.setWordWrap(True)
        self.procs_hint.setStyleSheet("color:%s; font-size:11px;"
                                      % TH.t("text_dim"))
        _vb.addWidget(self.procs_hint)

        # v3.9.8：多进程的**画质提示**（实测结论，不是猜测）
        #
        # 分段导出时每段是独立 H264 编码，段头强制 I 帧；
        # 而单片导出是整条 GOP，段头的帧本来是 P 帧（参考前一帧）。
        # 实测（4话 200~260s，1800 帧）：
        #    整片 1 段 vs 分段 2 段 -> PSNR 28.44 dB
        #    其中第 1 段 90/90 帧完全相同（同一份编码产物）
        #         第 2 段 0/90 帧相同（独立编码）
        #
        # 这是 H264 的固有行为，任何「分段编码再拼接」都躲不掉。
        # 合并环节已改成 ffmpeg concat 流复制（不再二次编码），
        # 但**段自身各自编码**这一点改不了。
        #
        # 提示放这里而不是弹窗：用户选进程数时就能看到，不打断流程。
        # 只在 >1 时有意义，所以跟着下拉框状态显示/隐藏。
        self.procs_quality_hint = CaptionLabel(
            "⚠ 多进程会在分段边界处重新编码（每段独立 H264，段头是 I 帧）。"
            "画质与单片导出有极细微差异（实测 PSNR 28.4 dB）；"
            "要逐位复现请选 1 进程。合并环节已用流复制，不影响体积。",
            self)
        self.procs_quality_hint.setWordWrap(True)
        self.procs_quality_hint.setStyleSheet(
            "color:%s; font-size:11px;" % TH.t("text_dim"))
        _vb.addWidget(self.procs_quality_hint)

        def _sync_procs_hint():
            """进程数 > 1 才显示画质提示（单进程没有这个问题）。"""
            with contextlib.suppress(Exception):
                multi = (self.cmb_procs.currentIndex() + 1) > 1
                self.procs_quality_hint.setVisible(multi)
        with contextlib.suppress(Exception):
            self.cmb_procs.currentIndexChanged.connect(
                lambda _i: _sync_procs_hint())
        _sync_procs_hint()

        # 立绘动画：逐帧（方案 A，主线程渲染泵）/ 定格（方案 B，预渲染图）。
        # 默认逐帧——用户明确要动画优先；代价写在提示里，别让人事后惊讶。
        r5 = QHBoxLayout()
        r5.addWidget(CaptionLabel("立绘动画"))
        self.cmb_anim = ComboBox()
        self.cmb_anim.addItems(["逐帧动画（人物会呼吸眨眼，较慢）",
                                "定格（快，人物不动）"])
        # 默认值来自联动表：animate（true=逐帧索引0 / false=定格索引1）
        self.cmb_anim.setCurrentIndex(0 if _ed.get("animate", True) else 1)
        r5.addWidget(self.cmb_anim, 1)
        _vb.addLayout(r5)
        self.anim_hint = CaptionLabel(
            "逐帧：人物呼吸眨眼真的在动。开销随工程而变——合成越重的工程"
            "（视频轨/滤镜）越能被并行隐藏，实测只慢 10% 上下；素材简单的"
            "工程慢 2-3 倍。两种模式产物都可逐位复现。", self)
        self.anim_hint.setWordWrap(True)
        self.anim_hint.setStyleSheet("color:%s; font-size:11px;"
                                     % TH.t("text_dim"))
        _vb.addWidget(self.anim_hint)

        # 编码档（含 GPU NVENC 硬件编码 + CPU 回退）
        r6 = QHBoxLayout()
        r6.addWidget(CaptionLabel("编码"))
        self.cmb_enc = ComboBox()
        self._enc_opts = []
        try:
            import video_export as _VE2
            self._enc_opts = list(_VE2.all_video_encoder_options())
        except Exception:
            self._enc_opts = [("mp4v", "兼容（小体积）")]
        if not self._enc_opts:
            self._enc_opts = [("mp4v", "兼容（小体积）")]
        self.cmb_enc.addItems([lbl for _cc, lbl in self._enc_opts])
        # 默认值来自联动表：若未指定且本机支持 GPU NVENC，默认选第一项（h264_nvenc）
        with contextlib.suppress(Exception):
            _cv = _ed.get("codec")
            if _cv:
                _want = str(_cv).lower()
                for _i, (_cc, _lbl) in enumerate(self._enc_opts):
                    if str(_cc).lower() == _want:
                        self.cmb_enc.setCurrentIndex(_i)
                        break
        r6.addWidget(self.cmb_enc, 1)
        _vb.addLayout(r6)

        # 画质/码率档（NVENC CQ 档位 + 体积预估联动）
        r6b = QHBoxLayout()
        r6b.addWidget(CaptionLabel("画质档位"))
        self.cmb_quality = ComboBox()
        try:
            import video_export as _VEQ
            self._qual_opts = [(k, lbl) for k, lbl, _cq, _mb in _VEQ.EXPORT_QUALITY_PRESETS]
        except Exception:
            self._qual_opts = [("balanced", "均衡（推荐，CQ 22）")]
        self.cmb_quality.addItems([lbl for _k, lbl in self._qual_opts])
        with contextlib.suppress(Exception):
            _qv = str(_ed.get("quality") or "balanced").lower()
            for _i, (_qk, _ql) in enumerate(self._qual_opts):
                if _qk == _qv:
                    self.cmb_quality.setCurrentIndex(_i)
                    break
        r6b.addWidget(self.cmb_quality, 1)
        _vb.addLayout(r6b)

        self.enc_hint = CaptionLabel(
            "GPU 硬件编码（H.264/HEVC NVENC）通过 FFmpeg 管道直出，速度更快且体积可控；"
            "无 NVIDIA 显卡时自动退回 CPU 编码。", self)
        self.enc_hint.setWordWrap(True)
        self.enc_hint.setStyleSheet("color:%s; font-size:11px;"
                                    % TH.t("text_dim"))
        _vb.addWidget(self.enc_hint)

        # 耗时预估（CaptionLabel，随任一下拉变化刷新）
        self.est_lbl = CaptionLabel("耗时预估：—", self)
        self.est_lbl.setWordWrap(True)
        self.est_lbl.setStyleSheet("color:%s; font-size:11px;"
                                       % TH.t("text_dim"))
        self.viewLayout.addWidget(self.est_lbl)

        # ---- v3.8.7：导出范围与音轨（用户提的两个需求）----
        #
        # ① 分时间段导出：长片子改一小段也要重导全片，成本太高。
        #    现在可选「只导 A~B 秒」，配合起止时间两个输入框。
        # ② 不含音轨：有时只要画面（给外面配音/做素材），
        #    跳过混音能省一次 ffmpeg 调用（几秒到几十秒）。
        _vb.addWidget(QLabel("导出范围", self))
        r7 = QHBoxLayout()
        self.chk_range = QCheckBox("只导指定时间段", self)
        self.ed_t0 = LineEdit(self)
        self.ed_t1 = LineEdit(self)
        for e in (self.ed_t0, self.ed_t1):
            e.setPlaceholderText("秒")
            e.setFixedWidth(90)
            e.setEnabled(False)
        self.ed_t0.setPlaceholderText("从…")
        self.ed_t1.setPlaceholderText("到…")

        def _toggle_range(on):
            self.ed_t0.setEnabled(bool(on))
            self.ed_t1.setEnabled(bool(on))
            if on:
                # 默认填全片，用户改一个数就行
                with contextlib.suppress(Exception):
                    dur = V.project_duration(self.proj)
                    if not (self.ed_t0.text() or "").strip():
                        self.ed_t0.setText("0")
                    if not (self.ed_t1.text() or "").strip():
                        self.ed_t1.setText("%.1f" % dur)
            self._refresh_estimate()

        self.chk_range.toggled.connect(_toggle_range)
        # 默认值来自联动表：range_enabled + range（[t0, t1] 秒）
        #
        # 注意 setChecked 会触发上面的 _toggle_range：它只在输入框为空时
        # 才填全片。所以这里先 setChecked、再覆盖成联动表里的区间。
        with contextlib.suppress(Exception):
            _rng = _ed.get("range")
            if _ed.get("range_enabled") and isinstance(_rng, (list, tuple)) \
                    and len(_rng) == 2:
                self.chk_range.setChecked(True)
                self.ed_t0.setText("%.2f" % float(_rng[0]))
                self.ed_t1.setText("%.2f" % float(_rng[1]))
            elif _ed.get("range_enabled"):
                self.chk_range.setChecked(True)
        r7.addWidget(self.chk_range)
        r7.addWidget(QLabel("从", self))
        r7.addWidget(self.ed_t0)
        r7.addWidget(QLabel("到", self))
        r7.addWidget(self.ed_t1)
        r7.addWidget(CaptionLabel("秒", self))
        r7.addStretch(1)
        _vb.addLayout(r7)
        self.range_hint = CaptionLabel(
            "留空 = 全片。分段导出（segment_sec）与时间段同时用时，"
            "分段覆盖所选区间。", self)
        self.range_hint.setWordWrap(True)
        self.range_hint.setStyleSheet("color:%s; font-size:11px;"
                                      % TH.t("text_dim"))
        _vb.addWidget(self.range_hint)

        r8 = QHBoxLayout()
        self.chk_noaudio = QCheckBox("不含音轨（只导画面）", self)
        self.chk_noaudio.setToolTip(
            "跳过混音与合流。适合另配 BGM、导出无声素材、或只想快速看画面。")
        # 默认值来自联动表：with_audio（true=带音轨 -> 不勾「不含音轨」）
        with contextlib.suppress(Exception):
            self.chk_noaudio.setChecked(not bool(_ed.get("with_audio", True)))
        r8.addWidget(self.chk_noaudio)
        r8.addStretch(1)
        _vb.addLayout(r8)

        self.cmb_out.currentIndexChanged.connect(self._refresh_estimate)
        self.cmb_fps.currentIndexChanged.connect(self._on_fps_changed)
        self.cmb_workers.currentIndexChanged.connect(self._refresh_estimate)
        self.cmb_anim.currentIndexChanged.connect(self._refresh_estimate)
        self.cmb_enc.currentIndexChanged.connect(self._refresh_estimate)
        self.cmb_quality.currentIndexChanged.connect(self._refresh_estimate)
        self.cmb_kind.currentIndexChanged.connect(self._on_kind_changed)
        self._refresh_estimate()

        self.yesButton.setText("开始导出")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(480)

    # ---- 导出内容（视频 / 仅音轨 / SRT / 透明立绘 / 分层包 / 分镜长图） ----
    _KINDS = ("video", "audio", "srt", "fig_alpha", "layered", "storyboard")
    _KIND_EXT = {
        "video": ".mp4",
        "audio": ".wav",
        "srt": ".srt",
        "fig_alpha": ".mov",
        "layered": ".zip",
        "storyboard": ".png",
    }

    def export_kind(self):
        try:
            return self._KINDS[max(0, min(len(self._KINDS) - 1,
                                          self.cmb_kind.currentIndex()))]
        except Exception:
            return "video"

    def sidecar_path(self):
        """仅音轨 / SRT 的保存路径（自动补对应扩展名）。

        空输入必须返回空串——normpath("") 会得到 "."，拼上扩展名就成了
        "..wav" 这种会在当前目录落怪文件的路径（UI 测试 19 抓到）。
        """
        raw = (self.ed_path.text() or "").strip()
        if not raw:
            return ""
        p = os.path.normpath(raw)
        want = self._KIND_EXT[self.export_kind()]
        if os.path.splitext(p)[1].lower() != want:
            p = os.path.splitext(p)[0] + want
        return p

    def _on_kind_changed(self):
        kind = self.export_kind()
        is_video = kind in ("video", "fig_alpha", "layered")
        # 视频专属参数整块显隐（分辨率/帧率/线程/立绘动画）
        self.video_box.setVisible(is_video)
        # 扩展名跟着换，但保留用户已改过的目录与文件名主体。
        cur = (self.ed_path.text() or "").strip()
        if cur:
            stem = os.path.splitext(cur)[0]
            if stem:
                self.ed_path.setText(stem + self._KIND_EXT[kind])
        if is_video:
            self._refresh_estimate()
        elif kind == "audio":
            self.est_lbl.setText(
                "只导出整工程混音，不做画面合成（秒级完成）。"
                "与「导出视频」里的音轨逐样本一致；隐藏轨不参与。"
                "改扩展名为 .m4a 可走 ffmpeg 编码，不可用时自动回落 WAV。")
        elif kind == "storyboard":
            self.est_lbl.setText(
                "按台词中点自动抽帧拼接分镜长图 PNG（无台词按等间隔抽帧），"
                "附带时间戳与角色台词条，适合快速审片与分镜复盘。")
        else:
            self.est_lbl.setText(
                "导出 SRT 字幕（UTF-8 BOM）。时间口径与画面烧录一致："
                "多条台词重叠时取后一条，相邻同内容自动合并；"
                "角色名作前缀，旁白不加。")
        self.yesButton.setText("开始导出" if is_video else "导出")

    def _fps_custom(self):
        return self.cmb_fps.currentIndex() >= len(self._FPS_VALS)

    def _fps_value(self):
        """当前所选帧率：档位返回数字（None=跟工程）；自定义解析输入，非法返回 None。"""
        if not self._fps_custom():
            return self._FPS_VALS[max(0, self.cmb_fps.currentIndex())]
        txt = (self.ed_fps.text() or "").strip()
        try:
            v = int(txt)
        except ValueError:
            return None
        return v if 1 <= v <= 120 else None

    def _fps_valid(self):
        """帧率是否合法（自定义时校验 1-120 整数）。"""
        if not self._fps_custom():
            return True
        txt = (self.ed_fps.text() or "").strip()
        try:
            v = int(txt)
        except ValueError:
            return False
        return 1 <= v <= 120

    def _on_fps_changed(self):
        custom = self._fps_custom()
        self.ed_fps.setVisible(custom)
        if custom:
            self.ed_fps.setFocus()
        self._refresh_estimate()

    def _validate_fps(self):
        if self._fps_custom() and not self._fps_valid():
            TOAST.toast_warn(self, "帧率无效", "帧率需为 1-120 的整数")

    def _refresh_estimate(self):
        """按当前分辨率+帧率估算「预计约 X 分钟（N 帧）」。

        帧数 = 工程时长 × 所选帧率；每帧毫秒 ≈ 96.8×(所选高/1080)² + 5.3×(所选高/1080)²
        （线性外推；粗略预估，实际随素材复杂度浮动）。
        """
        try:
            p = self.proj
            dur = V.project_duration(p)
            sc = self._RES_SCALES[max(0, self.cmb_out.currentIndex())]
            th = max(2, int(round(int(p.get("height", 1080)) * sc / 2)) * 2)
            r2 = (th / 1080.0) ** 2
            fps = self._fps_value()
            if self._fps_custom() and fps is None:
                self.est_lbl.setText(
                    "帧率需为 1-120 的整数 · 粗略预估，实际随素材复杂度浮动")
                return
            if fps is None:
                fps = float(p.get("fps", 30) or 30)
            frames = max(1, int(round(dur * fps)))
            workers = self._workers_value()
            sp = self._speedup(workers)
            ms_per = (96.8 * r2 + 5.3 * r2) / sp
            animate = self._animate_value()
            if animate:
                # 逐帧动画开销实测（同一工程 still/anim 对比）：
                #  · 合成贵的工程（视频轨+滤镜）：主线程取图与 worker 合成
                #    天然重叠，只慢 6-12%；
                #  · 合成便宜的工程（静态图+立绘）：取图（~13ms/帧）成为
                #    瓶颈，慢 2-3 倍；
                #  · workers=1 时两者串行相加，最慢。
                # 取 2.0x 是区间中偏保守的一档：宁可让用户提前看到完成，
                # 也不要 ETA 一路往后跳。
                ms_per *= 2.0
            minutes = frames * ms_per / 60000.0
            tw = max(2, int(round(int(p.get("width", 1920)) * sc / 2)) * 2)
            kind = self.export_kind()
            cc = "png_alpha" if kind == "fig_alpha" else self._encoder_value()
            q = self.quality_value()
            est_mb = None
            with contextlib.suppress(Exception):
                est_mb = VE.estimate_export_size_mb(
                    dur, tw, th, fps, codec=cc, quality=q,
                    with_audio=(not self.chk_noaudio.isChecked()
                                if hasattr(self, "chk_noaudio") else True))
                if kind == "layered":
                    est_mb = round(est_mb + VE.estimate_export_size_mb(
                        dur, tw, th, fps, codec="png_alpha",
                        with_audio=False), 1)
            sz_txt = (" · 预估体积约 %.1f MB" % est_mb) if est_mb is not None else ""
            self.est_lbl.setText(
                "预计约 %.1f 分钟（%d 帧）%s · %s · 粗略预估"
                % (minutes, frames, sz_txt,
                   "含立绘逐帧动画" if animate else "立绘定格（快）"))
        except Exception:
            self.est_lbl.setText("耗时预估：— · 粗略预估，实际随素材复杂度浮动")

    def _workers_value(self):
        """当前所选并行线程数（1..upper_w）。"""
        try:
            return max(1, int(self.cmb_workers.currentIndex()) + 1)
        except Exception:
            return 1

    def _animate_value(self):
        """立绘动画开关：0=逐帧动画，1=定格。异常一律回默认（逐帧）。"""
        try:
            return self.cmb_anim.currentIndex() != 1
        except Exception:
            return True

    def _encoder_value(self):
        """当前所选编码档的 fourcc / 管道编码名（默认优先 NVENC 或 mp4v）。"""
        try:
            i = max(0, min(len(self._enc_opts) - 1, self.cmb_enc.currentIndex()))
            return self._enc_opts[i][0]
        except Exception:
            return "mp4v"

    def quality_value(self):
        """当前所选画质档位名（balanced/high/max/small）。"""
        try:
            i = max(0, min(len(self._qual_opts) - 1, self.cmb_quality.currentIndex()))
            return self._qual_opts[i][0]
        except Exception:
            return "balanced"

    def result_values(self):
        scale = self._RES_SCALES[max(0, self.cmb_out.currentIndex())]
        fps = self._fps_value()
        workers = self._workers_value()
        return (os.path.normpath(self.ed_path.text().strip()), scale, fps,
                workers, self._animate_value(), self._encoder_value())

    def l2d_backend_value(self):
        """返回渲染后端名（"node" / "twe" / "auto"）。v3.11.7。"""
        try:
            idx = int(self.cmb_l2d_backend.currentIndex())
        except Exception:
            idx = 1
        return ("node", "twe", "auto")[max(0, min(2, idx))]

    def procs_value(self):
        """v3.8.6：并行进程数（1 = 老的单进程路径）。

        UI 里是「1 进程 … N 进程」，索引 0 对应 1 进程。
        """
        try:
            return max(1, int(self.cmb_procs.currentIndex()) + 1)
        except Exception:
            return 1

    # ---- v3.8.7：导出范围与音轨 ----
    def export_range(self):
        """返回 (start_sec, end_sec) 或 None（全片）。

        不合法（非数字/起止颠倒/负数）一律当全片并提示，
        **绝不静默导错区间** —— 那是「导出内容不对」最常见的来源。
        """
        if not self.chk_range.isChecked():
            return None
        try:
            a = float((self.ed_t0.text() or "").strip() or 0)
            b = float((self.ed_t1.text() or "").strip())
        except (TypeError, ValueError):
            TOAST.toast_warn(self, "时间段无效",
                             "起止时间必须是数字（秒），本次按全片导出",
                             duration=4000)
            return None
        dur = 0.0
        with contextlib.suppress(Exception):
            dur = float(V.project_duration(self.proj))
        if b <= a:
            TOAST.toast_warn(self, "时间段无效",
                             "结束时间必须大于开始时间，本次按全片导出",
                             duration=4000)
            return None
        if a < 0:
            a = 0.0
        if dur > 0 and a >= dur:
            TOAST.toast_warn(self, "时间段无效",
                             "开始时间 %.1fs 超过工程时长 %.1fs，本次按全片导出"
                             % (a, dur), duration=4000)
            return None
        if dur > 0 and b > dur:
            b = dur
        return (a, b)

    def export_with_audio(self):
        """是否带音轨。默认 True（老行为不变）。"""
        try:
            return not self.chk_noaudio.isChecked()
        except Exception:
            return True

class _ImportModelDialog(MessageBoxBase):
    """导入模型对话框（用户需求：命名 + 一级分类 + 二级改模人 + 缩略图）。

    四个字段的顺序就是用户填写的顺序，从上到下一条直线，不用来回跳：
      ① 源目录（选一个含 model.json 的目录）
      ② 命名（服装名，索引里存「角色·服装名」）
      ③ 一级：角色分类（可新建）
      ④ 二级：改模人（可新建）
      ⑤ 缩略图：两个渠道（自己选图 / 导入后渲染）
    """

    THUMB_PICK, THUMB_RENDER = 0, 1
    THUMB_NONE = 2

    def __init__(self, parent, preset_role=""):
        super().__init__(parent)
        # 这个版本的 MessageBoxBase 只有 yesButton/cancelButton，
        # **没有** titleLabel/contentLabel —— 标题自己加。
        self.viewLayout.addWidget(StrongBodyLabel("导入模型", self))
        _sub = CaptionLabel("把模型复制进木偶素材库（复制后与源目录无关）", self)
        _sub.setStyleSheet("color:%s;" % TH.t("text_dim"))
        self.viewLayout.addWidget(_sub)
        self._src_dir = ""
        self.yesButton.setText("导入")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(520)

        # ① 源目录
        r = QHBoxLayout()
        r.addWidget(CaptionLabel("模型目录"))
        self.ed_src = LineEdit(self)
        self.ed_src.setPlaceholderText("选一个含 model.json 的模型目录")
        self.ed_src.setReadOnly(True)
        r.addWidget(self.ed_src, 1)
        self.btn_src = PushButton("浏览…", self)
        self.btn_src.clicked.connect(self._pick_src)
        r.addWidget(self.btn_src)
        self.viewLayout.addLayout(r)

        # ② 命名
        r = QHBoxLayout()
        r.addWidget(CaptionLabel("命名"))
        self.ed_name = LineEdit(self)
        self.ed_name.setPlaceholderText("服装名，例如：月之森JK")
        r.addWidget(self.ed_name, 1)
        self.viewLayout.addLayout(r)

        # ③ 一级：角色分类
        r = QHBoxLayout()
        r.addWidget(CaptionLabel("角色分类"))
        self.cmb_role = ComboBox(self)
        self._reload_roles(preset_role)
        r.addWidget(self.cmb_role, 1)
        self.btn_new_role = PushButton("新建…", self)
        self.btn_new_role.clicked.connect(self._new_role)
        r.addWidget(self.btn_new_role)
        self.viewLayout.addLayout(r)

        # ④ 二级：改模人
        # qfluentwidgets 的 ComboBox 不支持 setEditable（不是 QComboBox），
        # 所以「新建改模人」用一个输入框 + 按钮，而不是可编辑下拉。
        r = QHBoxLayout()
        r.addWidget(CaptionLabel("改模人"))
        self.cmb_author = ComboBox(self)
        self.cmb_author.addItem("（未署名）")
        for a in self._known_authors():
            self.cmb_author.addItem(a)
        r.addWidget(self.cmb_author, 1)
        self.btn_new_author = PushButton("新建…", self)
        self.btn_new_author.clicked.connect(self._new_author)
        r.addWidget(self.btn_new_author)
        self.viewLayout.addLayout(r)

        # ⑤ 缩略图：两个渠道
        self.viewLayout.addWidget(CaptionLabel("缩略图"))
        r = QHBoxLayout()
        self.cmb_thumb = ComboBox(self)
        self.cmb_thumb.addItems(["自己选一张图", "导入后渲染生成", "先不要"])
        r.addWidget(self.cmb_thumb, 1)
        self.btn_thumb = PushButton("选图…", self)
        self.btn_thumb.clicked.connect(self._pick_thumb)
        r.addWidget(self.btn_thumb)
        self.viewLayout.addLayout(r)
        self._thumb_path = ""
        self.lbl_thumb = CaptionLabel("", self)
        self.lbl_thumb.setStyleSheet("color:%s;" % TH.t("text_dim"))
        self.viewLayout.addWidget(self.lbl_thumb)
        self.cmb_thumb.currentIndexChanged.connect(self._on_thumb_mode)

        # 实时校验提示（离开对话框前就该知道能不能导）
        self.lbl_hint = CaptionLabel("", self)
        self.lbl_hint.setWordWrap(True)
        self.lbl_hint.setStyleSheet("color:%s;" % TH.t("text_dim"))
        self.viewLayout.addWidget(self.lbl_hint)
        self.ed_src.textChanged.connect(self._refresh_hint)
        self.ed_name.textChanged.connect(self._refresh_hint)
        self._on_thumb_mode()
        self._refresh_hint()

    # ---------- 数据填充 ----------
    @staticmethod
    def _known_authors():
        """素材库里已出现过的改模人（去重、排序），供下拉直接选。"""
        out = set()
        try:
            for m in CL.all_models():
                a = str(m.get("author") or "").strip()
                if a: out.add(a)
        except Exception:
            pass
        return sorted(out)

    def _reload_roles(self, preset=""):
        self.cmb_role.clear()
        try:
            rs = CL.roles()
        except Exception:
            rs = []
        names = [r["cn"] for r in rs]
        self.cmb_role.addItems(names or ["（素材库无分类）"])
        self._role_slugs = [r["slug"] for r in rs]
        if preset:
            for i, r in enumerate(rs):
                if r["slug"] == preset or r["cn"] == preset:
                    self.cmb_role.setCurrentIndex(i)
                    return
        # 新素材库/空库时 roles() 为空——要能把「内置分类」都列出来才行，
        # 否则第一次导入根本选不到分类（实测用户第一台机器就是这个状态）。
        if not rs:
            self._populate_builtin_roles()
        elif not self._role_slugs:
            self._populate_builtin_roles()

    def _populate_builtin_roles(self):
        """空素材库兜底：列出内置 + 自定义分类（没有模型也该能选）。"""
        try:
            all_roles = CL._role_info_all()
        except Exception:
            all_roles = []
        if not all_roles:
            return
        self.cmb_role.clear()
        self.cmb_role.addItems([cn for _s, cn in all_roles])
        self._role_slugs = [s for s, _cn in all_roles]

    # ---------- 交互 ----------
    def _pick_src(self):
        d = QFileDialog.getExistingDirectory(self, "选择模型目录（含 model.json）",
                                             self._src_dir or "")
        if not d:
            return
        self._src_dir = d
        self.ed_src.setText(d)
        # 目录名当默认命名，用户可改
        if not self.ed_name.text().strip():
            self.ed_name.setText(os.path.basename(os.path.normpath(d)))
        self._refresh_hint()

    def _pick_thumb(self):
        p, _ = QFileDialog.getOpenFileName(
            self, "选一张缩略图", os.path.expanduser("~"),
            "图片 (*.png *.jpg *.jpeg *.webp *.bmp)")
        if not p:
            return
        self._thumb_path = p
        self.lbl_thumb.setText("已选：%s" % os.path.basename(p))
        # 选了图就切到「自己选一张图」渠道
        self.cmb_thumb.setCurrentIndex(self.THUMB_PICK)

    def _on_thumb_mode(self, *_):
        is_pick = self.cmb_thumb.currentIndex() == self.THUMB_PICK
        self.btn_thumb.setEnabled(is_pick)
        if not is_pick:
            self.lbl_thumb.setText("")
        self._refresh_hint()

    def _new_role(self):
        """新建一级分类：输入名字 -> 立刻出现在下拉里。"""
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "新建角色分类", "分类名：")
        if not ok or not str(name).strip():
            return
        try:
            CL.register_role(str(name).strip())
        except Exception as e:
            TOAST.toast_err(self, "新建分类失败", str(e))
            return
        self._reload_roles(preset=str(name).strip())

    def _new_author(self):
        """新建二级「改模人」：加进下拉并选中。

        改模人不用持久化登记——它本来就是模型目录里的署名，导入时写进
        目录即可；这里只是让用户少打一次字。
        """
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "新建改模人", "改模人名称：")
        name = str(name or "").strip()
        if not ok or not name:
            return
        for i in range(self.cmb_author.count()):
            if self.cmb_author.itemText(i) == name:
                self.cmb_author.setCurrentIndex(i)
                return
        self.cmb_author.addItem(name)
        self.cmb_author.setCurrentIndex(self.cmb_author.count() - 1)

    def _refresh_hint(self, *_):
        """实时告诉用户「还差什么」，而不是点了导入才报错。"""
        self.yesButton.setEnabled(self._ready())
        missing = []
        if not self._src_dir:
            missing.append("选模型目录")
        elif not os.path.isfile(os.path.join(self._src_dir, "model.json")):
            missing.append("该目录没有 model.json")
        if not self.ed_name.text().strip():
            missing.append("填命名")
        if self.cmb_thumb.currentIndex() == self.THUMB_PICK \
                and not self._thumb_path:
            missing.append("选缩略图（或改成别的方式）")
        self.lbl_hint.setText("还需：%s" % "、".join(missing) if missing else "可以导入")

    def _ready(self):
        if not self._src_dir:
            return False
        if not os.path.isfile(os.path.join(self._src_dir, "model.json")):
            return False
        if not self.ed_name.text().strip():
            return False
        if self.cmb_thumb.currentIndex() == self.THUMB_PICK \
                and not self._thumb_path:
            return False
        return bool(self._role_slugs)

    # ---------- 结果 ----------
    def values(self):
        """-> (src_dir, role_slug, author, costume, thumb_mode, thumb_src)"""
        idx = self.cmb_role.currentIndex()
        slug = self._role_slugs[idx] if 0 <= idx < len(self._role_slugs) else ""
        au = self.cmb_author.currentText().strip()
        if au in ("（未署名）", ""):
            au = ""
        ti = self.cmb_thumb.currentIndex()
        mode = {0: "pick", 1: "render", 2: "none"}.get(ti, "none")
        return (self._src_dir, slug, au, self.ed_name.text().strip(),
                mode, self._thumb_path if mode == "pick" else "")


class _ActNameDialog(MessageBoxBase):
    """F2-L5：幕重命名的单行输入对话框。"""

    def __init__(self, parent, old=""):
        super().__init__(parent)
        self.titleLabel.setText("重命名幕")
        self.contentLabel.setText("给这一幕起个名字：")
        self.ed = LineEdit(self)
        self.ed.setText(str(old or ""))
        self.ed.setPlaceholderText("幕名")
        self.viewLayout.addWidget(self.ed)
        self.yesButton.setText("确定")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(360)

    def value(self):
        return self.ed.text()


# 注：窗口壳（FluentWindow 包装）在 l2d_rig_qt.FluentShellWindow 里做，
# 本模块只出纯 QWidget 工作台，避免双向 import。
