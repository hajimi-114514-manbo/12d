# -*- coding: utf-8 -*-
"""欢迎页（v2.12.0）：启动后先选项目类型 / 打开历史项目，然后才进工作台。

布局仿 After Effects 主页：
    ┌──────────┬────────────────────────────────────┐
    │ 新建项目  │        欢迎使用 木偶制作            │
    │ 打开项目  │  最近使用项          [筛选][____]    │
    │ ──────   │  ┌────────┬────────┬─────┬────┐    │
    │ 🏠 主页  │  │ 名称    │最近使用 │ 大小 │类型 │    │
    │          │  └────────┴────────┴─────┴────┘    │
    └──────────┴────────────────────────────────────┘

约定：本模块**不 import l2d_rig_qt**（脚本直跑时 __main__ 双实例问题），
最近列表 / 版本号 / 图标路径全部由 run_app 传进来；交互结果用信号发出。
"""
import contextlib
import json
import os
import time

from PySide6.QtCore import Qt, Signal, QSize, QTimer, QThread
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QFrame,
                               QAbstractItemView, QHeaderView, QSizePolicy,
                               QFileDialog, QTableWidgetItem)
from qfluentwidgets import (PrimaryPushButton, PushButton, LineEdit,
                            TableWidget, StrongBodyLabel, BodyLabel,
                            CaptionLabel, MessageBoxBase, InfoBar,
                            InfoBarPosition, TogglePushButton,
                            ToolButton, FluentIcon, ProgressBar, CheckBox,
                            SubtitleLabel)

import ui_theme as TH

# ---------------- 配色（跟随 ui_theme：深色 / 浅色磨砂白） ----------------
# QSS 类样式走 _apply_theme() 里现取令牌；模块级存一份存活控件表，
# 切主题时 _refresh_themed() 逐个重刷。
_WELCOME_WIDGETS = []


def _refresh_themed():
    """切主题时由 TH.register 调用：重刷所有存活欢迎页控件。"""
    for w in list(_WELCOME_WIDGETS):
        with contextlib.suppress(Exception): w._apply_theme()


TH.register(_refresh_themed)

# 更新检查（task-13）：只依赖它自己的 QtCore，方向单向，无循环 import
import update_checker as _UC
import ui_toast as TOAST

# git 源码同步（task-71）：**仅在用户点击检查更新时才被 import/调用**，
# 模块 import 本体零网络零 git（见 git_sync 模块 docstring 第 3 条）。
try:
    import git_sync as _GS
except Exception:                    # 环境缺 git 等极端情况：功能降级但不影响启动
    _GS = None

# 本文件与 l2d_rig_qt.py 同级（V2 根目录）；不 import 它（__main__ 双实例坑）
_V2 = os.path.dirname(os.path.abspath(__file__))

PAGE_SIZE = 8           # 最近列表每页行数（v3.11.6：5 -> 8）
# 分页参数维护说明：
#   · v3.11.5 用户要「分页可以加到 5 页」-> PAGE_SIZE 10→5、上限 25 条
#   · v3.11.6 用户说「5 行有点少，换 8 行」-> PAGE_SIZE 5→8
#     **上限保持 25 不变**（用户明确「不改上限」），于是变成 4 页
#     （8+8+8+1），最后一页只有 1 条 —— 这是预期结果，不是 bug。
#
#   ⚠ PAGE_SIZE_MAX 与 PAGE_SIZE 是**独立**的两个数，别写成
#     `PAGE_SIZE * 5` —— 那样一改每页行数，「总条数上限」会跟着漂，
#     而用户要的是「只改每页行数」。页数由代码算出来（rowCount），
#     不需要常量锁死。
PAGE_SIZE_MAX = 25      # 总展示条数上限（与每页行数解耦）
MAX_PER_TYPE = 50       # 每种类型（图片/视频）最多展示工程数


def is_project_dir(d):
    """工程目录判定：layers_meta.json / ComfyUI *_layers.json / video_project.json。"""
    if not d or not os.path.isdir(d): return False
    for fn in ("layers_meta.json", "video_project.json"):
        if os.path.isfile(os.path.join(d, fn)): return True
    try:
        return any(f.endswith("_layers.json") for f in os.listdir(d))
    except OSError:
        return False


def _rel_time(ts):
    """时间戳 -> AE 风格相对时间（刚刚 / X分钟前 / X小时前 / X天前 / 日期）。"""
    if not ts: return "—"
    d = max(0, time.time() - ts)
    if d < 60: return "刚刚"
    if d < 3600: return "%d分钟前" % int(d // 60)
    if d < 86400: return "%d小时前" % int(d // 3600)
    if d < 30 * 86400: return "%d天前" % int(d // 86400)
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _proj_mtime(d):
    """工程"最近使用"时间：meta/工程 json/目录三者取最新 mtime。"""
    best = 0.0
    for fn in ("layers_meta.json", "rig_project.json", "video_project.json"):
        with contextlib.suppress(OSError): best = max(best, os.path.getmtime(os.path.join(d, fn)))
    with contextlib.suppress(OSError): best = max(best, os.path.getmtime(d))
    return best


def _dir_size(d):
    """目录总大小（字节）。工程目录可能上 GB，walk 一次可接受（欢迎页只算 ≤5 个）。"""
    tot = 0
    try:
        for root, _dirs, files in os.walk(d):
            for fn in files:
                with contextlib.suppress(OSError): tot += os.path.getsize(os.path.join(root, fn))
    except OSError:
        pass
    return tot


def _human_size(n):
    if n <= 0: return "—"
    for unit, div in (("GB", 2 ** 30), ("MB", 2 ** 20), ("KB", 2 ** 10)):
        if n >= div: return "%.1f %s" % (n / div, unit)
    return "%d B" % n


def _proj_display_name(d, fallback=""):
    """工程名：优先 rig_project.json 的 name，否则目录名（与 Workbench 同规则）。"""
    with contextlib.suppress(Exception):
        p = json.load(open(os.path.join(d, "rig_project.json"),
                           encoding="utf8"))
        nm = (p.get("name") or "").strip()
        if nm: return nm
    return fallback or os.path.basename(d)


class _TypeCard(QFrame):
    """项目类型卡片：可选中（蓝框），disabled 卡片置灰不可选。

    v3.8.5：新增 `badge` 参数 —— 在标题右侧挂一个状态标记
    （用户要求给「模型编辑」标注「测试功能」）。
    """

    clicked = Signal(str)

    def __init__(self, type_id, title, desc, enabled=True, parent=None,
                 badge=""):
        super().__init__(parent)
        self.type_id = type_id
        self.enabled = enabled
        self.selected = False
        self.setObjectName("typeCard")
        self.setCursor(Qt.PointingHandCursor if enabled else Qt.ArrowCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(2)

        # 标题行：标题 +（可选）状态标记
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        t = StrongBodyLabel(title if enabled else title + "（敬请期待）", self)
        head.addWidget(t)
        if badge:
            b = CaptionLabel(badge, self)
            b.setStyleSheet(
                "color:%s;background:%s;border-radius:4px;"
                "padding:1px 7px;" % (TH.t("accent"), TH.t("accent_soft")))
            head.addWidget(b, 0, Qt.AlignVCenter)
        head.addStretch(1)
        lay.addLayout(head)

        dsc = CaptionLabel(desc, self)
        dsc.setWordWrap(True)
        lay.addWidget(dsc)
        if not enabled:
            t.setEnabled(False)
            dsc.setEnabled(False)
        self._refresh()
        _WELCOME_WIDGETS.append(self)

    def _refresh(self):
        self._apply_theme()

    def _apply_theme(self):
        """按当前主题重刷卡片 QSS（切主题时由 _refresh_themed 调用）。"""
        if not self.enabled:
            ss = "#typeCard{background:%s;border:1px solid %s;border-radius:8px;}" \
                 % (TH.t("wel_card"), TH.t("wel_card_border"))
        elif self.selected:
            ss = "#typeCard{background:%s;border:2px solid %s;border-radius:8px;}" \
                 % (TH.t("wel_card_sel"), TH.t("accent"))
        else:
            ss = "#typeCard{background:%s;border:1px solid %s;border-radius:8px;}" \
                 % (TH.t("wel_card"), TH.t("wel_card_border"))
        self.setStyleSheet(ss)

    def mousePressEvent(self, ev):
        if self.enabled and ev.button() == Qt.LeftButton:
            self.clicked.emit(self.type_id)
            ev.accept()
            return
        super().mousePressEvent(ev)


class _TypeDialog(MessageBoxBase):
    """选择项目类型：视频编辑 / 模型编辑。

    v3.8.3：第一张卡片由「图片编辑」（image_edit）改成「模型编辑」
    （model_edit）。旧卡片进去是劈图/绑骨骼工作台，与现在的 Live2D
    素材库是两套东西；模型管理原先只藏在视频工作台素材页里，入口太深。

    v3.8.5（用户：「模型编辑可以放到视频编辑下面了,并标注测试功能」）：
      · 顺序调换 —— 视频编辑在上（主力功能），模型编辑在下
      · 模型编辑挂「测试功能」标记 —— 它的动作列表/中心舞台是新增的，
        动作库目前只有 anon / tsugumi 两个角色有，还在打磨
      · 默认选中改成 video_edit（主力功能放第一且默认选它更顺）
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.title_lbl = StrongBodyLabel("选择项目类型", self)
        self.viewLayout.addWidget(self.title_lbl)
        self._cards = []
        self.chosen = "video_edit"
        c1 = _TypeCard("video_edit", "视频编辑",
                       "多轨时间轴剪辑：图片/视频/音频/木偶动画合成导出",
                       enabled=True, parent=self)
        c2 = _TypeCard("model_edit", "模型编辑",
                       "Live2D 模型素材库：导入模型、管理角色分类、"
                       "补渲染缩略图、动作预览",
                       enabled=True, parent=self, badge="测试功能")
        for c in (c1, c2):
            c.clicked.connect(self._pick)
            self.viewLayout.addWidget(c)
            self._cards.append(c)
        c1.selected = True
        c1._refresh()
        self.yesButton.setText("进入工作台")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(420)

    def _pick(self, type_id):
        for c in self._cards:
            c.selected = (c.type_id == type_id and c.enabled)
            c._refresh()
        self.chosen = type_id


class _RecentTable(TableWidget):
    """历史项目表：回车打开选中行（双击之外的常规路径）。"""

    enter_pressed = Signal(int)

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Return, Qt.Key_Enter):
            it = self.currentItem()
            if it is not None:
                self.enter_pressed.emit(it.row())
                ev.accept()
                return
        super().keyPressEvent(ev)


class WelcomeWindow(QWidget):
    """启动欢迎页。信号：
        new_requested(type_id)   新建某类型项目（model_edit / video_edit）
        open_requested(dir)      打开工程目录（历史行 或 「打开项目」选好的目录）
    「打开项目」在**本页**弹目录选择框，选完才发信号——绝不先把用户换进工作台
    （v2.12.0 流程 bug：browse 先建主窗再弹框，工作台直接露出来了）。
    """

    new_requested = Signal(str)
    open_requested = Signal(str)
    # v3.10.3（用户要求「在欢迎页右下角做批量导出」）：
    # (工程目录列表, 导出设置 dict)
    # 为什么发信号而不是在这里直接导出：导出必须进工作台（要渲染泵、
    # 要工程上下文、要进度条），欢迎页没有这些。由主窗接信号后
    # 切到工作台再排队。
    batch_export_requested = Signal(list, dict)

    def __init__(self, items=None, version="", icon_path="", parent=None):
        super().__init__(parent)
        self.setObjectName("welcomeRoot")
        self.setWindowTitle("木偶制作" + (" v" + version if version else ""))
        if icon_path and os.path.exists(icon_path): self.setWindowIcon(QIcon(icon_path))
        self.items = [it for it in (items or [])
                      if it.get("dir") and os.path.isdir(it["dir"])]
        self._tab = "all"          # all | image | video
        self._page = 0
        self._filt = ""
        self._rows = []            # 当前页行 -> 工程目录（_open_row 用）
        self._version = str(version or "")
        self._upd_thread = None    # UpdateThread（检查更新，task-13）
        self._upd_gen = 0          # 更新轮次号：ready 后 1.5s 的隐藏定时器按代失效
        self.resize(1060, 660)
        self._apply_theme()
        _WELCOME_WIDGETS.append(self)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---------- 左侧栏 ----------
        side = QFrame(self)
        side.setObjectName("sideBar")
        side.setFixedWidth(260)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(24, 28, 24, 24)
        sl.setSpacing(10)
        self.btn_new = PrimaryPushButton("新建项目", side)
        self.btn_new.setFixedHeight(38)
        self.btn_new.clicked.connect(self._on_new)
        sl.addWidget(self.btn_new)
        self.btn_open = PushButton("打开项目", side)
        self.btn_open.setFixedHeight(38)
        self.btn_open.clicked.connect(self._on_browse)
        sl.addWidget(self.btn_open)
        # 「资产管理」：列出所有按需下载的能力包（运行环境 / 拆图模型 / 加速包 /
        # WebEngine 预览 / WebGAL 运行时），可看状态、看体积、一键下载。
        # 工作台里也有同名菜单（AssetMenuMixin），但那按当前编辑页过滤且藏在顶部
        # 菜单里；欢迎页是「还没进任何页」的视角，需要全量。
        self.btn_assets = PushButton("资产管理", side)
        self.btn_assets.setFixedHeight(38)
        self.btn_assets.clicked.connect(self._on_assets)
        sl.addWidget(self.btn_assets)
        sl.addStretch(1)
        tip = CaptionLabel("每种工程最多保留 50 个", side)
        tip.setStyleSheet("color:%s;" % TH.t("text_dim"))
        sl.addWidget(tip)
        # ---------- 左下角：检查更新（task-13）+ 可见下载进度（task-19）----------
        # 侧栏内容宽仅 260-24*2=212px：按钮 32 + 进度条 150 + 百分比 ~40 挤不进
        # 同一行（会溢出裁切），进度条放按钮正下方第二行（实测 ~150 宽、默认隐藏）。
        upd_box = QVBoxLayout()
        upd_box.setSpacing(6)
        upd_row = QHBoxLayout()
        upd_row.setSpacing(10)
        _up_icon = getattr(FluentIcon, "UPDATE", None) or \
            getattr(FluentIcon, "SYNC", None)
        self.btn_update = ToolButton(_up_icon, side)
        self.btn_update.setObjectName("btnUpdate")
        self.btn_update.setFixedSize(32, 32)
        self.btn_update.setIconSize(QSize(18, 18))
        if _up_icon is not None:
            self.btn_update.setIcon(_up_icon)   # 双保险：旧版构造签名只认 parent
        self.btn_update.setCursor(Qt.PointingHandCursor)
        self.btn_update.setToolTip("检查更新")
        self.btn_update.clicked.connect(self._on_check_update)
        upd_row.addWidget(self.btn_update)
        # v3.8.5（用户：「外观设置可以换成icon放在更新按钮旁边」）：
        # 从侧栏大按钮改成图标钮，和「检查更新」并排。
        # 复用 settings_dialog.open_settings() —— 与主窗口「编辑 → 设置…」
        # 同一个对话框、同一份偏好，改完经 ui_theme 的全局回调链
        # 重刷所有已注册窗口，所以对**整个木偶**生效。
        _th_icon = (getattr(FluentIcon, "PALETTE", None)
                    or getattr(FluentIcon, "CONSTRACT", None)
                    or getattr(FluentIcon, "SETTING", None))
        self.btn_appearance = ToolButton(_th_icon, side)
        self.btn_appearance.setObjectName("btnAppearance")
        self.btn_appearance.setFixedSize(32, 32)
        self.btn_appearance.setIconSize(QSize(18, 18))
        if _th_icon is not None:
            self.btn_appearance.setIcon(_th_icon)
        self.btn_appearance.setCursor(Qt.PointingHandCursor)
        self.btn_appearance.setToolTip(
            "外观设置：主题 / 磨砂壁纸 / 自定义背景\n"
            "（与主窗口「编辑 → 设置…」是同一份设置，改动对全程序生效）")
        self.btn_appearance.clicked.connect(self._on_appearance)
        upd_row.addWidget(self.btn_appearance)
        self.update_lbl = CaptionLabel("", side)
        self.update_lbl.setStyleSheet("color:%s;" % TH.t("text_dim"))
        self.update_lbl.setWordWrap(False)
        upd_row.addWidget(self.update_lbl, 1)
        upd_row.addStretch(1)
        upd_box.addLayout(upd_row)
        # 进度行：ProgressBar（1.11.3 的 paintEvent 不画文字）+ 右侧 CaptionLabel 百分比
        prog_row = QHBoxLayout()
        prog_row.setSpacing(8)
        self.update_bar = ProgressBar(side)
        self.update_bar.setFixedWidth(150)
        self.update_bar.setUseAni(False)   # 150ms 动画对小步进度无益，值即时生效
        self.update_bar.setRange(0, 100)
        self.update_bar.setValue(0)
        self.update_bar.hide()
        self.upd_pct_lbl = CaptionLabel("", side)
        self.upd_pct_lbl.setStyleSheet("color:%s;" % TH.t("text_dim"))
        self.upd_pct_lbl.setFixedWidth(40)
        self.upd_pct_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.upd_pct_lbl.hide()
        prog_row.addWidget(self.update_bar)
        prog_row.addWidget(self.upd_pct_lbl)
        prog_row.addStretch(1)
        upd_box.addLayout(prog_row)
        sl.addLayout(upd_box)
        root.addWidget(side)

        # ---------- 右侧主区 ----------
        main = QWidget(self)
        ml = QVBoxLayout(main)
        ml.setContentsMargins(40, 36, 40, 28)
        ml.setSpacing(12)
        self.title = StrongBodyLabel("欢迎使用 木偶制作", main)
        f = self.title.font()
        f.setPixelSize(28)
        f.setBold(True)
        self.title.setFont(f)
        self.title.setAlignment(Qt.AlignHCenter)
        self.title.setStyleSheet("color:%s;" % TH.t("text_hi"))
        ml.addWidget(self.title)
        # 英文品牌名（Muppet），与中文名「木偶制作」配套
        self.subtitle = CaptionLabel("Muppet", main)
        sf = self.subtitle.font()
        sf.setPixelSize(13)
        self.subtitle.setFont(sf)
        self.subtitle.setAlignment(Qt.AlignHCenter)
        self.subtitle.setStyleSheet("color:%s;" % TH.t("text_dim"))
        ml.addWidget(self.subtitle)
        ml.addSpacing(22)

        head = QHBoxLayout()
        h_lbl = StrongBodyLabel("最近使用项", main)
        h_lbl.setStyleSheet("color:%s;" % TH.t("text"))
        head.addWidget(h_lbl)
        head.addSpacing(16)
        # 类型分段：全部 | 视频工程 | 其他
        #
        # v3.8.5（用户：「图片工程已经没了」）：原来的「图片工程」标签
        # 改成「其他」。判定逻辑没变（`_is_video` = 有 video_project.json），
        # 但**图片工程这个类型本身已经不存在了** —— 拆图/骨骼编辑那套
        # 随 v3.8.4 移除后，剩余的非视频目录实测全是音频相关
        # （vocal / vocal_bak_* / vocal_废弃备份_* 等），叫「图片工程」
        # 会误导用户。
        self._tabs = {}
        for key, text in (("all", "全部"), ("video", "视频工程"),
                          ("other", "其他")):
            tb = TogglePushButton(text, main)
            tb.setChecked(key == "all")
            tb.clicked.connect(lambda _c=False, k=key: self._set_tab(k))
            head.addWidget(tb)
            self._tabs[key] = tb
        head.addStretch(1)
        cap = CaptionLabel("筛选", main)
        cap.setStyleSheet("color:%s;" % TH.t("text_dim"))
        head.addWidget(cap)
        self.ed_filter = LineEdit(main)
        self.ed_filter.setPlaceholderText("筛选最近的文件")
        self.ed_filter.setFixedWidth(220)
        self.ed_filter.setClearButtonEnabled(True)
        self.ed_filter.textChanged.connect(self._filter)
        head.addWidget(self.ed_filter)
        ml.addLayout(head)

        self.table = _RecentTable(main)
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["名称", "最近使用", "大小", "类型"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setWordWrap(False)
        self.table.setMinimumHeight(240)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.Fixed)
        hdr.setSectionResizeMode(2, QHeaderView.Fixed)
        hdr.setSectionResizeMode(3, QHeaderView.Fixed)
        self.table.setColumnWidth(1, 150)
        self.table.setColumnWidth(2, 110)
        self.table.setColumnWidth(3, 90)
        self.table.itemDoubleClicked.connect(self._on_dbl)
        self.table.enter_pressed.connect(self._open_row)
        ml.addWidget(self.table, 1)

        self.empty_lbl = BodyLabel(
            "暂无历史项目 —— 点击左侧「新建项目」开始", main)
        self.empty_lbl.setAlignment(Qt.AlignCenter)
        self.empty_lbl.setStyleSheet("color:%s;" % TH.t("text_dim"))
        self.empty_lbl.hide()
        ml.addWidget(self.empty_lbl)

        # ---------- 分页条 ----------
        pager = QHBoxLayout()
        # v3.10.3（用户：「在欢迎页右下角做一个批量导出功能」）：
        # 左侧放批量导出入口，右侧是原来的翻页。
        # 放在分页条这一行而不是侧栏 —— 侧栏宽 260px 塞不下「批量导出」
        # 这样带说明的按钮，且用户明确说的是「右下角」。
        self.btn_batch = PushButton("批量导出…", main)
        self.btn_batch.setFixedHeight(32)
        self.btn_batch.setToolTip(
            "勾选多个已保存的工程，统一设置后排队导出。\n"
            "按**总时长从短到长**依次导出（短工程先完成）。")
        self.btn_batch.clicked.connect(self._on_batch_export)
        pager.addWidget(self.btn_batch)
        pager.addStretch(1)
        self.btn_prev = PushButton("‹ 上一页", main)
        self.page_lbl = CaptionLabel("第 1 / 1 页", main)
        self.page_lbl.setStyleSheet("color:%s;" % TH.t("text"))
        self.btn_next = PushButton("下一页 ›", main)
        self.btn_prev.clicked.connect(lambda: self._goto_page(self._page - 1))
        self.btn_next.clicked.connect(lambda: self._goto_page(self._page + 1))
        pager.addWidget(self.btn_prev)
        pager.addSpacing(12)
        pager.addWidget(self.page_lbl)
        pager.addSpacing(12)
        pager.addWidget(self.btn_next)
        ml.addLayout(pager)

        root.addWidget(main, 1)
        self._populate()

    def _apply_theme(self):
        """按当前主题重刷根 QSS 与按钮底色（切主题时由 _refresh_themed 调用）。"""
        try:
            self.setStyleSheet(
                "#welcomeRoot{background:%s;}"
                "QFrame#sideBar{background:%s;border-radius:0px;}"
                "#btnUpdate{border-radius:16px;background:%s;}"
                "#btnUpdate:hover{background:%s;}"
                % (TH.t("wel_bg"), TH.t("wel_side"),
                   TH.t("wel_card_border"), TH.t("wel_card_sel")))
        except Exception:
            pass

    # ---------------- 数据 ----------------
    @staticmethod
    def _is_video(d):
        return os.path.isfile(os.path.join(d, "video_project.json"))

    def _typed_pool(self):
        """按类型各截前 MAX_PER_TYPE 个，合并后保持原顺序（新在前）。"""
        vi = ii = 0
        pool = []
        for it in self.items:
            d = it.get("dir") or ""
            if not d or not os.path.isdir(d): continue
            vid = self._is_video(d)
            if vid:
                vi += 1
                if vi > MAX_PER_TYPE: continue
            else:
                ii += 1
                if ii > MAX_PER_TYPE: continue
            pool.append((it, vid))
        return pool

    def _filtered(self):
        t = self._filt.strip().casefold()
        out = []
        for it, vid in self._typed_pool():
            if self._tab == "video" and not vid: continue
            # v3.8.5：「图片工程」已不存在，非视频的一律归「其他」
            # （实测那批目录是音频相关的 vocal / vocal_bak_*）。
            if self._tab == "other" and vid: continue
            if t:
                nm = _proj_display_name(
                    it["dir"], it.get("name") or "").casefold()
                if t not in nm: continue
            out.append((it, vid))
        # ★ v3.11.5：总条数封顶 PAGE_SIZE_MAX（= 25 = 5 页 × 5 行）。
        #
        # 为什么在**过滤后**截断而不是只截输入：搜索/页签会进一步缩小集合，
        # 在这里截才能保证「任何视图都不超过 5 页」这个承诺成立。
        # 截断取**前 N 条**：`_typed_pool` 已按「新在前」排序，即最近的优先。
        return out[:PAGE_SIZE_MAX]

    def _set_tab(self, key):
        if self._tab == key: return
        self._tab = key
        for k, tb in self._tabs.items():
            tb.blockSignals(True)
            tb.setChecked(k == key)
            tb.blockSignals(False)
        self._page = 0
        self._refresh_view()

    def _goto_page(self, p):
        rows = self._filtered()
        pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
        p = max(0, min(p, pages - 1))
        if p != self._page:
            self._page = p
            self._refresh_view()

    def _populate(self):
        self._page = 0
        self._refresh_view()

    def _refresh_view(self):
        rows = self._filtered()
        pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
        self._page = min(self._page, pages - 1)
        chunk = rows[self._page * PAGE_SIZE:(self._page + 1) * PAGE_SIZE]
        self.table.setRowCount(len(chunk))
        self._rows = []
        for r, (it, vid) in enumerate(chunk):
            d = it["dir"]
            name = _proj_display_name(d, it.get("name") or "")
            cells = [name, _rel_time(_proj_mtime(d)),
                     _human_size(_dir_size(d)),
                     # v3.8.5：非视频工程不再叫「图片工程」（该类型已移除），
                     # 实测那批是音频相关的 vocal 目录，统一显示「其他」。
                     "视频工程" if vid else "其他"]
            for c, txt in enumerate(cells):
                wi = QTableWidgetItem(txt)
                wi.setToolTip(d if c == 0 else "")
                self.table.setItem(r, c, wi)
            self._rows.append(d)
        self.page_lbl.setText("第 %d / %d 页" % (self._page + 1, pages))
        self.btn_prev.setEnabled(self._page > 0)
        self.btn_next.setEnabled(self._page < pages - 1)
        if not rows:
            if self._filt.strip():
                self.empty_lbl.setText("没有匹配「%s」的项目"
                                       % self._filt.strip())
            elif self._tab != "all": self.empty_lbl.setText("该类型还没有工程 —— 点击左侧「新建项目」开始")
            else: self.empty_lbl.setText("暂无历史项目 —— 点击左侧「新建项目」开始")
        self.empty_lbl.setVisible(not rows)

    # ---------------- 交互 ----------------
    def _open_row(self, r):
        if r < 0 or r >= len(self._rows): return
        d = self._rows[r]
        if not os.path.isdir(d): return
        self.open_requested.emit(d)

    def _on_dbl(self, item):
        self._open_row(item.row())

    def _on_new(self):
        dlg = _TypeDialog(self)
        if dlg.exec(): self.new_requested.emit(dlg.chosen)

    def _on_browse(self):
        """「打开项目」：在欢迎页内弹目录框，选**且校验通过**才发 open_requested；
        取消/非法目录都留在本页——绝不先把用户换进工作台。"""
        start = os.path.join(_V2, "projects")
        if not os.path.isdir(start): start = _V2
        d = QFileDialog.getExistingDirectory(
            self, "打开工程（选择含 layers_meta.json 的文件夹）", start)
        if not d: return
        if not is_project_dir(d):
            TOAST.toast_err(self, "不是工程目录", "所选文件夹里没有 layers_meta.json"
                          "（也没有 ComfyUI 的 *_layers.json）：\n%s" % d,
                      duration=5000)
            return
        self.open_requested.emit(os.path.normpath(d))

    def _filter(self, text):
        self._filt = text or ""
        self._page = 0
        self._refresh_view()

    def _on_batch_export(self):
        """批量导出：① 勾选工程 -> ② 导出设置 -> ③ 发信号给主窗排队。

        v3.10.3（用户：「在欢迎页右下角做一个批量导出功能，具体实现为点击
        按钮后，对保存的工程进行勾选，勾选完成后进行导出设置，设置完成后
        进行排队导出，先导出总时长短的」）。

        三步拆成三个对话框而不是塞一个：
          · 勾选时用户要看**时长/帧数/体积**才能判断选哪几个
          · 设置与工程无关（分辨率/帧率/编码），复用在批量里更省事
          · 排队要能看进度并随时取消，所以回到工作台显示

        为什么不直接在这里导出：欢迎页没有渲染泵、没有工程上下文，
        导出必须进工作台。所以只算好计划后 emit 信号。
        """
        try:
            import batch_export as BE
        except Exception as e:
            InfoBar.error("批量导出不可用", repr(e), parent=self,
                          position=InfoBarPosition.TOP, duration=5000)
            return

        # ---- ① 扫描可导出的工程（只收有 video_project.json 的）----
        dirs = []
        for it in self.items:
            d = it.get("dir") or ""
            if d and os.path.isdir(d):
                dirs.append(d)
        # 去重（同一个目录可能在最近列表里出现多次）
        seen = set()
        uniq = []
        for d in dirs:
            k = os.path.normcase(os.path.abspath(d))
            if k in seen:
                continue
            seen.add(k)
            uniq.append(d)
        projs = BE.scan_projects(uniq)
        if not projs:
            InfoBar.warning(
                "没有可导出的工程",
                "最近列表里没有含 video_project.json 的工程目录。",
                parent=self, position=InfoBarPosition.TOP, duration=5000)
            return

        # ---- ② 勾选 ----
        dlg = BE._BatchPickDialog(projs, self)
        try:
            if not dlg.exec():
                return
        finally:
            with contextlib.suppress(Exception):
                dlg.deleteLater()
        picked = dlg.selected()
        if not picked:
            return

        # ---- ③ 设置 ----
        dlg2 = BE._BatchExportDialog(picked, self)
        try:
            if not dlg2.exec():
                return
            opts = dlg2.values()
        finally:
            with contextlib.suppress(Exception):
                dlg2.deleteLater()

        # ---- ④ 交给主窗排队 ----
        self.batch_export_requested.emit([p["dir"] for p in picked], opts)
        with contextlib.suppress(Exception):
            self.hide()

    def _on_assets(self):
        """「资产管理」：弹全量可下载包清单（惰性 import，未用时不拖启动）。

        asset_manager 只依赖 asset_catalog / asset_downloader / asset_paths，
        不 import 主模块，所以欢迎页调它不会把工作室和 torch 一起拖起来。
        """
        try:
            import asset_manager as AM
        except Exception as e:
            TOAST.toast_warn(self, "资产管理", "模块加载失败: %s" % e, duration=5000)
            return
        try:
            dlg = AM.AssetManagerDialog(self)
            dlg.exec()
        except Exception as e:
            TOAST.toast_warn(self, "资产管理", "打开失败: %s" % e, duration=5000)

    def _on_appearance(self):
        """「外观设置」：主题 / 磨砂壁纸 / 自定义背景（v3.8.5）。

        **复用主窗口同一个入口**（`l2d_rig_qt._open_settings_panel`），
        所以：
          · 打开的是同一个 `SettingsDialog`，改的偏好也同一份
            （%APPDATA%/MuppetStudio/ui_theme.json + glass_backdrop.json）
          · 改完 `ui_theme` 会通过 `TH.register(...)` 回调重刷**所有**已注册
            窗口 —— 整个木偶生效，不是只影响欢迎页。
          · scope 用 "rig"：那是完整的一套（外观 + 快捷键），
            视频窗那边用 "video" 只是裁剪显示，偏好是同一份。

        惰性 import：settings_dialog 只依赖 PySide6 + ui_theme + glass_backdrop，
        不拖 torch / l2d_rig_qt，所以欢迎页调它启动代价很小。
        """
        # 欢迎页启动时主模块可能还没 import（l2d_rig_qt 里那个 helper 依赖
        # 它）。这里直接调 settings_dialog，避免把主模块拖起来。
        try:
            import settings_dialog as SD
        except Exception as e:
            TOAST.toast_warn(self, "外观设置", "模块加载失败: %s" % e,
                             duration=5000)
            return
        try:
            SD.open_settings(self.window(), "all")      # v3.8.5: 展示全部 scope
        except Exception as e:
            TOAST.toast_warn(self, "外观设置", "打开失败: %s" % e,
                             duration=5000)

    # ---------------- 检查更新（task-13，点击才发网络请求，不阻塞启动） ----------------
    def _on_check_update(self):
        th = self._upd_thread
        if th is not None and th.isRunning():
            return                       # 已在检查/下载：忽略重复点击
        # v3.5.3：增量包优先。已下好增量包时再点按钮 = 想马上装
        pp = _UC.pending_patch()
        if pp:
            self._ask_apply_patch(pp)
            return
        p = _UC.pending_installer()
        if p:
            TOAST.toast_ok(self, "新版已下载", "退出后自动安装\n%s" % p, duration=6000)
            return
        # task-71：点更新按钮时，**先**比 git 源码版本（本地 VERSION vs 远端），
        # 远端更新才提示拉取；这一层是纯本地+一次 fetch，失败自动静默跳过，
        # 不影响下面的安装包更新检查（两层可并存）。
        self._try_git_sync_then_package_update()

    # ---------------- git 源码同步（task-71，仅在点击后触发） ----------------
    def _try_git_sync_then_package_update(self):
        """先跑 git 版本比对（后台线程），再决定是否继续安装包检查。

        - git_sync 不可用 / 非仓库 / 网络失败 -> 静默跳过，直接走安装包检查
        - 本地已是最新/更新 -> 仅在状态栏提示，继续安装包检查
        - 远端更新 + 工作区干净 -> 弹确认框，确认后后台覆盖；取消则走安装包检查
        - 远端更新 + 工作区有未提交改动 -> 明确提示先提交，**不提供强制覆盖**
        """
        if _GS is None:
            self._start_package_update()
            return

        self.btn_update.setEnabled(False)
        self.update_lbl.setText("检查源码版本…")

        class _GitCheckThread(QThread):
            done = Signal(object)

            def run(self):
                try:
                    st = _GS.state()
                except Exception as e:
                    st = {"ok": False, "msg": "检测异常：%s" % e}
                self.done.emit(st)

        def on_done(st):
            self.btn_update.setEnabled(True)
            self.update_lbl.setText("")
            try:
                self._handle_git_state(st)
            except Exception:
                self._start_package_update()

        th = _GitCheckThread(self)
        th.done.connect(on_done)
        self._git_thread = th
        th.start()

    def _handle_git_state(self, st):
        """处理 git 检测结果，必要时弹确认框，最后接续安装包更新。"""
        rel = st.get("relation")
        lv, rv = st.get("local_version"), st.get("remote_version")
        dirty = st.get("dirty_files") or []
        if not st.get("ok"):
            # 非仓库/无网/git 缺失：静默降级，不打扰用户
            self._start_package_update()
            return
        if rel in ("same", "local_newer"):
            self.update_lbl.setText("源码已是 v%s" % (lv or "?"))
            QTimer.singleShot(4000, lambda: self.update_lbl.setText(""))
            self._start_package_update()
            return
        if rel != "remote_newer":
            self._start_package_update()
            return
        # ---- 远端更新 ----
        if dirty:
            names = "、".join(os.path.basename(x) for x in dirty[:5])
            more = " 等 %d 个文件" % len(dirty) if len(dirty) > 5 else ""
            TOAST.toast_warn(self, "源码有新版本 v%s，但本地有未提交改动" % (rv or "?"), "检测到 %d 个未提交改动（%s%s）。\n"
                "为保护在途工作，未做任何覆盖。请先提交或暂存后再更新。"
                % (len(dirty), names, more),
                       duration=10000)
            self.update_lbl.setText("源码有新版本，本地有未提交改动")
            QTimer.singleShot(6000, lambda: self.update_lbl.setText(""))
            self._start_package_update()
            return
        box = MessageBoxBase(self)
        box.titleLabel.setText("源码有新版本")
        box.contentLabel.setText(
            "本地 v%s → 远端 v%s\n\n"
            "将备份后覆盖 %s 等改动文件（只动有差异的文件）。\n"
            "备份目录：%%TEMP%%\\muppet_gitsync\\，覆盖后重启应用生效。\n\n"
            "是否现在更新源码？" % (lv or "?", rv or "?",
                                  (st.get("_first_file") or "远端改动文件")))
        box.yesButton.setText("更新源码")
        box.cancelButton.setText("暂不更新")
        if not box.exec():
            self._start_package_update()
            return
        # 确认更新：后台执行覆盖
        self.update_lbl.setText("正在更新源码…")

        class _GitPullThread(QThread):
            done = Signal(bool, str, object)

            def run(self):
                try:
                    ok, msg, rep = _GS.pull_overwrite()
                except Exception as e:
                    ok, msg, rep = False, "更新异常：%s" % e, {}
                self.done.emit(ok, msg, rep)

        def on_pulled(ok, msg, rep):
            self.update_lbl.setText("")
            if ok:
                TOAST.toast_ok(self, "源码已更新到 v%s" % (rv or "?"), msg + "\n重启应用后生效", duration=10000)
            else:
                TOAST.toast_err(self, "源码更新未完成", msg, duration=10000)
            # 源码更新与安装包更新互不冲突，继续走安装包检查
            self._start_package_update()

        th = _GitPullThread(self)
        th.done.connect(on_pulled)
        self._git_pull_thread = th
        th.start()

    def _start_package_update(self):
        """原有安装包更新链路（task-13），从 _on_check_update 抽出来复用。"""
        self.btn_update.setEnabled(False)
        self.update_lbl.setText("检查中…")
        self._reset_upd_bar()              # 上一轮 ready 的 100% 残留/定时器作废
        th = _UC.UpdateThread(self._version, parent=self)
        self._upd_thread = th
        th.status.connect(self._on_upd_status)
        th.progressed.connect(self._on_upd_progress)
        th.uptodate.connect(self._on_upd_uptodate)
        th.ready.connect(self._on_upd_ready)
        th.patch_ready.connect(self._on_upd_patch_ready)
        th.failed.connect(self._on_upd_failed)
        th.finished.connect(lambda: self.btn_update.setEnabled(True))
        th.start()

    def _on_upd_status(self, text):
        self.update_lbl.setText(text)

    def _on_upd_progress(self, done, total):
        pct = int(done * 100 / total) if total else 0
        self.btn_update.setToolTip("下载中 %d%%" % pct)
        # 可见进度（task-19）：按钮下方细条 + 右侧百分比文字
        self.update_bar.setVisible(True)
        self.upd_pct_lbl.setVisible(True)
        self.update_bar.setValue(pct)
        self.upd_pct_lbl.setText("%d%%" % pct)

    def _on_upd_uptodate(self, ver):
        self._hide_upd_bar()
        self.update_lbl.setText("已是最新版本 v%s" % ver)
        self.btn_update.setToolTip("检查更新")
        QTimer.singleShot(6000, lambda: self.update_lbl.setText("")
                          if self.update_lbl.text().startswith("已是最新版本")
                          else None)

    def _on_upd_ready(self, path):
        self.update_lbl.setText("新版已下载，退出后自动安装")
        self.btn_update.setToolTip("检查更新")
        # 先满格停留 1.5s 给用户“下完了”的确认感，再收起（带代次保护）
        self.update_bar.setVisible(True)
        self.upd_pct_lbl.setVisible(True)
        self.update_bar.setValue(100)
        self.upd_pct_lbl.setText("100%")
        gen = self._upd_gen
        QTimer.singleShot(1500, lambda: self._hide_upd_bar(gen))
        TOAST.toast_ok(self, "新版已下载", "退出后自动安装\n%s" % path, duration=8000)

    # ---------------- 增量包就绪（v3.5.3 单跳 / v3.5.8 链式） ----------------
    def _on_upd_patch_ready(self, path, to_ver, hops=None):
        """增量链下好 → 进度条满格 → 问「现在重启」还是「退出时自动更新」。"""
        hops = [h for h in (hops or []) if isinstance(h, dict)]
        n = len(hops)
        self.update_bar.setVisible(True)
        self.upd_pct_lbl.setVisible(True)
        self.update_bar.setValue(100)
        self.upd_pct_lbl.setText("100%")
        gen = self._upd_gen
        QTimer.singleShot(1500, lambda: self._hide_upd_bar(gen))
        self.update_lbl.setText(
            "增量包%s已下载，重启后生效" % (" %d 个" % n if n > 1 else ""))
        self.btn_update.setToolTip("检查更新")
        try:
            size = _UC.human_size(os.path.getsize(path))
        except OSError:
            size = "?"
        TOAST.toast_ok(self, "增量包已下载", "更新到 v%s（%s%s），重启应用即生效\n"
                        "点右下角更新按钮可随时重启应用更新"
                        % (to_ver or "?", size,
                           "，%d 个包" % n if n > 1 else ""),
                 duration=8000)
        st = hops or _UC.pending_patch() or []
        self._ask_apply_patch(st, to_ver, size)

    def _ask_apply_patch(self, hops, to_ver=None, size=None):
        """确认框：立即重启应用增量链 / 稍后（退出时自动应用）。
        hops 是按序链节点 list（v3.5.8；单跳 = 长度 1）。"""
        hops = [h for h in (hops or []) if isinstance(h, dict)]
        if hops:
            to_ver = to_ver or hops[-1].get("to") or "?"
            n_files = sum(int(h.get("files") or 0) for h in hops)
            if size is None:
                total = 0
                ok = False
                for h in hops:
                    with contextlib.suppress(OSError):
                        total += os.path.getsize(h.get("zip") or "")
                        ok = True
                size = _UC.human_size(total) if ok else "?"
        else:
            to_ver = to_ver or "?"
            n_files = 0
            size = size or "?"
        n_hops = len(hops)
        box = MessageBoxBase(self)
        box.titleLabel.setText("增量包已下载")
        if n_hops > 1:
            path_str = " → ".join("v%s" % h.get("to") for h in hops)
            box.contentLabel.setText(
                "%s\n共 %d 个增量包（%s，%d 个文件），将按序逐个安装，"
                "装完自动删除下载的包。\n\n"
                "只覆盖改动过的文件，不用重装整个程序。\n"
                "现在重启应用即可生效；选「稍后」则退出程序时自动更新。\n\n"
                "是否现在重启应用？" % (path_str, n_hops, size, n_files))
        else:
            box.contentLabel.setText(
                "v%s（%s，%d 个文件）\n\n"
                "只覆盖改动过的文件，不用重装整个程序。\n"
                "现在重启应用即可生效；选「稍后」则退出程序时自动更新。\n\n"
                "是否现在重启应用？" % (to_ver, size, n_files))
        box.yesButton.setText("立即重启更新")
        box.cancelButton.setText("稍后（退出时自动更新）")
        if box.exec(): self._restart_to_apply()
        else:
            self.update_lbl.setText("增量包已下载，退出时自动更新")
            self.btn_update.setToolTip("检查更新")

    def _restart_to_apply(self):
        """拉起退出后覆盖的脚本并关闭应用（脚本会在覆盖完成后自动重启程序）。"""
        if not _UC.launch_patch(_V2):
            # 脚本没起来：保留待应用状态，退出时 _run_pending_update 会再试一次
            TOAST.toast_warn(self, "重启更新未完成", "覆盖脚本拉起失败，退出程序时会再试一次", duration=8000)
            return
        # 已交给脚本：清掉待应用状态，免得退出钩子重复拉起第二个脚本
        _UC.clear_pending_patch()
        self.update_lbl.setText("正在重启应用…")
        self.btn_update.setEnabled(False)
        from PySide6.QtWidgets import QApplication
        QTimer.singleShot(200, QApplication.quit)

    def _on_upd_failed(self, msg):
        self._hide_upd_bar()
        self.update_lbl.setText("")
        self.btn_update.setToolTip("检查更新")
        TOAST.toast_warn(self, "检查更新", msg, duration=5000)

    def _reset_upd_bar(self):
        """新一轮检查开始：进度条清零隐藏，旧 ready 的延迟隐藏定时器作废。"""
        self._upd_gen += 1
        self._hide_upd_bar()

    def _hide_upd_bar(self, gen=None):
        if gen is not None and gen != self._upd_gen:
            return                      # 迟到的 1.5s 定时器：别碰新一轮的状态
        self.update_bar.setVisible(False)
        self.upd_pct_lbl.setVisible(False)
        self.update_bar.setValue(0)
        self.upd_pct_lbl.setText("")
