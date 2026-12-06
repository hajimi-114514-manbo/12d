# -*- coding: utf-8 -*-
"""界面主题：深色 / 浅色（半透明磨砂白）。

设计要点
--------
磨砂走**视觉层**，不调用 DWM/Acrylic：
  · qfluentwidgets 的 FluentWindow 自己画不透明底，实测 Mica/Acrylic/
    SetWindowCompositionAttribute 都被盖住，透不出桌面（probe 已验证）；
  · 真模糊还得逐帧合成，工程一大就掉帧。
所以浅色主题 = 画一层柔和的浅色渐变窗底，再把面板画成半透明白
（rgba 0.66~0.86 的竖向渐变 + 白色描边），底下渐变透上来就是磨砂质感。
零额外开销，任何机器上效果一致。

用法
----
1) 启动时：`ui_theme.apply(app)`（内部 setTheme + 全局 QSS）。
2) 模块自己注册刷新函数：
       import ui_theme as TH
       def _apply_theme():
           w.setStyleSheet(...TH.t("panel_bg")...)
       TH.register(_apply_theme)
   切换主题时 TH 会依次调用所有注册函数，再刷新一遍所有控件。
3) 需要临时取色：`TH.t("text")` 取 QSS 串，`TH.qcolor("text")` 取 QColor。
"""
import contextlib
import io
import json
import os

from PySide6.QtCore import Qt, QObject, QEvent, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QWidget

import qfluentwidgets as qw
from qfluentwidgets import Theme, setTheme

# ---------------------------------------------------------------- 主题令牌
# 深色 = 现有的暗色工作台配色（保持原样，老用户零感知）
# 浅色 = 半透明磨砂白
PALETTES = {
    "dark": {
        # 窗口 / 面板
        "window_bg": "#1b1f27",
        "window_flat": "#1b1f27",
        "panel_bg": "rgba(32,35,42,0.94)",
        "panel_border": "rgba(58,63,74,0.9)",
        "card_bg": "#252a33",
        "canvas_bg": "#0d0f13",
        "thumb_bg": "#14161b",
        # 文字
        "text": "#c8d1dc",
        "text_dim": "#8a93a2",
        "text_hi": "#f2f6fa",
        # 强调
        "accent": "#4d88ff",
        "accent_hover": "#6a9bff",
        # 选中项淡底（左侧来源树选中行、列表高亮用）
        "accent_soft": "rgba(77,136,255,0.20)",
        "split_handle": "#3a3f4a",
        "row_bg": "#242935",
        "row_hover": "#262c38",
        "row_press": "#2a3142",
        "text_mute": "#6b7382",
        # 时间轴
        "tl_bg": "#1b1f27",
        "tl_row_a": "#20252e",
        "tl_row_b": "#1d222a",
        "tl_grid": "#3a4356",
        "tl_lane": "#171b21",
        "tl_head": "#252b35",
        "tl_text": "#c8d1dc",
        "tl_text_hi": "#f2f6fa",
        "tl_tick_major": "#8fa3bd",
        "tl_handle": "#3a3f4a",
        "tl_playhead": "#4d88ff",
        "tl_kf": "#ffd166",
        "tl_kf_sel": "#ff6b6b",
        "tl_wave": "#bfe3cc",
        "tl_snap": "#ffd166",
        "tl_clip_edge": "#10151d",
        "tl_sel_edge": "#f2f6fa",
        "tl_kf_inner": "#3a2f10",
        "tl_link": "#5b6b82",
        "tl_icon": "#f2f6fa",
        "tl_icon_lock": "#ffd166",
        "tl_icon_cut": "#ff7878",
        "tl_icon_hover": 36,
        "tl_locked_row": 18,
        # 剧本编辑器
        "ed_bg": "#1b1e24",
        "ed_border": "#262b34",
        "ed_head": "#23262e",
        "ed_sel": "#2f3d5c",
        "ed_sel_fg": "#f2f6fa",
        "ed_text": "#e8ecf4",
        "ed_text_dim": "#c8d1dc",
        # 欢迎页
        "wel_bg": "#1f2126",
        "wel_side": "#262932",
        "wel_card": "#24272e",
        "wel_card_sel": "#263042",
        "wel_card_border": "#2c3038",
        # 提示气泡
        "tooltip_bg": "#2b3140",
        "tooltip_fg": "#e6e6e6",
        "tooltip_border": "#3c4354",
        # 片段色（深色底上用亮一点的）
        "clip_video": "#3d6dbf",
        "clip_image": "#c97b3d",
        "clip_puppet": "#8a5fc0",
        "clip_audio": "#3fa06b",
    },
    "light": {
        # 窗口底：柔和斜向渐变（磨砂的"底"）。面板是半透明白叠上去，
        # 渐变从面板底下透出来才有层次 —— 纯 Qt 绘制，不依赖 DWM 模糊。
        "window_bg": ("qlineargradient(x1:0,y1:0,x2:1,y2:1,"
                      " stop:0 #c9d6e8, stop:0.35 #e2eaf4,"
                      " stop:0.62 #d6e2f0, stop:1 #cfdcee)"),
        "window_flat": "#dde6f1",
        # 面板：半透明白（alpha 必须够低才看得见底色渐变，否则一片死白）
        # 单一 rgba 纯色：QSS 里 gradient+rgba 与父控件合成不稳，
        # 纯 rgba 才稳定透出底下的窗口渐变（实测验证）
        "panel_bg": "rgba(255,255,255,0.72)",
        "panel_border": "rgba(255,255,255,0.92)",
        "panel_solid": "#eef3f9",
        "card_bg": "rgba(255,255,255,0.55)",
        "canvas_bg": "#dfe6f0",
        "thumb_bg": "#eef1f6",
        # 文字：白底必须够深
        "text": "#2b3240",
        "text_dim": "#5b6577",
        "text_hi": "#11151c",
        # 强调：白底上 #4d88ff 太浅，压深一档
        "accent": "#2f6fe0",
        "accent_hover": "#1f5ccb",
        # 选中项淡底（左侧来源树选中行、列表高亮用）
        "accent_soft": "rgba(47,111,224,0.14)",
        "split_handle": "#c6ccd8",
        "row_bg": "#ffffff",
        "row_hover": "#f0f4fa",
        "row_press": "#e6edf8",
        "text_mute": "#8b94a6",
        # 时间轴：浅灰底 + 白轨道
        "tl_bg": "#f3f6fb",
        "tl_row_a": "#fdfefe",
        "tl_row_b": "#f5f8fc",
        "tl_grid": "#d8dfea",
        "tl_lane": "#eaeff7",
        "tl_head": "#eef2f9",
        "tl_text": "#48505f",
        "tl_text_hi": "#12161d",
        "tl_tick_major": "#39424f",
        "tl_handle": "#c6ccd8",
        "tl_playhead": "#2f6fe0",
        "tl_kf": "#d99b12",
        "tl_kf_sel": "#d94141",
        "tl_wave": "#2e8b57",
        "tl_snap": "#d99b12",
        "tl_clip_edge": "#ffffff",
        "tl_sel_edge": "#1b1f27",
        "tl_kf_inner": "#fff6df",
        "tl_link": "#9aa5b8",
        "tl_icon": "#141821",
        "tl_icon_lock": "#b07d00",
        "tl_icon_cut": "#c0392b",
        "tl_icon_hover": 30,
        "tl_locked_row": 26,
        # 剧本编辑器
        "ed_bg": "#ffffff",
        "ed_border": "#dde1e9",
        "ed_head": "#eff3f8",
        "ed_sel": "#d7e5ff",
        "ed_sel_fg": "#12161d",
        "ed_text": "#1b1f26",
        "ed_text_dim": "#4a5364",
        # 欢迎页
        "wel_bg": "#f1f4f9",
        "wel_side": "rgba(255,255,255,0.80)",
        "wel_card": "rgba(255,255,255,0.82)",
        "wel_card_sel": "#e3edff",
        "wel_card_border": "#dbe0e9",
        # 提示气泡
        "tooltip_bg": "#ffffff",
        "tooltip_fg": "#1b1f26",
        "tooltip_border": "#d3d9e3",
        # 片段色（白底略压深，避免发飘）
        "clip_video": "#3563ad",
        "clip_image": "#b9682d",
        "clip_puppet": "#7b4fb0",
        "clip_audio": "#33935f",
    },
}

DEFAULT_MODE = "dark"        # 默认沿用原来的暗色，白主题由用户在菜单里选
MODES = ("dark", "light")

_mode = DEFAULT_MODE
_reloaders = []          # 各模块注册的「重刷自己的样式」函数
_prefs_path = None


# ---------------------------------------------------------------- 配置持久化
def _prefs_file():
    global _prefs_path
    if _prefs_path:
        return _prefs_path
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "MuppetStudio")
    with contextlib.suppress(Exception): os.makedirs(d, exist_ok=True)
    _prefs_path = os.path.join(d, "ui_theme.json")
    return _prefs_path


def load_mode():
    """读上次选的主题；文件坏了/没有就回默认。

    注意用 utf-8-sig：带 BOM 的文件（记事本/PowerShell 写的）直接
    utf-8 解会抛 JSONDecodeError，主题就会静默回退默认值。
    """
    for enc in ("utf-8-sig", "utf-8"):
        try:
            with io.open(_prefs_file(), encoding=enc) as f:
                d = json.load(f)
            m = d.get("mode")
            if m in MODES:
                return m
            break
        except Exception:
            continue
    return DEFAULT_MODE


def save_mode(mode):
    try:
        # newline="" + encoding 不带 BOM：文件给别的工具读也干净
        with io.open(_prefs_file(), "w", encoding="utf-8", newline="") as f:
            json.dump({"mode": mode}, f)
    except Exception:
        pass


# ---------------------------------------------------------------- 取色
def mode():
    return _mode


def is_light():
    return _mode == "light"


# ---------------------------------------------------------------- 磨砂壁纸联动
# v3.8.2（用户：「这些可以做半透明」，指左侧素材库 / 右侧工程属性 / 底部时间轴）
#
# 面板底色的 alpha 由这里统一控制：
#   · 没开磨砂壁纸  -> 原样（不透明，零感知）
#   · 开了磨砂壁纸  -> 按 _GLASS_ALPHA 压暗到半透明，壁纸从底下透上来
#
# 为什么放在 ui_theme 而不是各控件里改：这三块面板分别用
#   `TH.t("panel_bg")`（左右面板，QSS）和 `TH.qcolor("tl_bg")`（时间轴，
# paintEvent 自绘）取色，而且 timeline_panel 的模块级 QColor 是
# `_refresh_colors()` 整体重赋值的 —— 只要这里改，所有调用点自动跟随，
# 不用碰任何自绘代码。
_GLASS_ALPHA = 150          # 0.59，比 Workbench 的 tint 略透，让面板更明显
_glass_on = False


def set_glass_backdrop(on, alpha=None):
    """告诉主题层"壁纸已启用"，让面板底色自动变半透明。

    alpha: 0~255。None = 用默认 _GLASS_ALPHA。
    调用方：glass_backdrop.attach() / 卸载时。
    """
    global _glass_on, _GLASS_ALPHA
    if alpha is not None:
        _GLASS_ALPHA = max(0, min(255, int(alpha)))
    changed = (bool(on) != _glass_on)
    _glass_on = bool(on)
    if changed:
        _reapply_all()
    return _glass_on


def glass_backdrop_on():
    return bool(_glass_on)


def _with_alpha(s, alpha):
    """把 '#rrggbb' 或 'rgba(r,g,b,a)' 统一改成带指定 alpha 的 rgba(...)。

    alpha 是 0~255 的整数（Qt QSS 的 rgba 第四参是 0~255）。
    已经是 rgba 的只替换 alpha，保留 rgb；不是颜色就原样返回。
    """
    txt = str(s).strip()
    if txt.startswith("rgba(") and txt.endswith(")"):
        parts = [p.strip() for p in txt[5:-1].split(",")]
        if len(parts) >= 3:
            return "rgba(%s, %s, %s, %d)" % (parts[0], parts[1], parts[2],
                                             int(alpha))
        return txt
    if txt.startswith("#") and len(txt) == 7:
        try:
            r = int(txt[1:3], 16)
            g = int(txt[3:5], 16)
            b = int(txt[5:7], 16)
            return "rgba(%d, %d, %d, %d)" % (r, g, b, int(alpha))
        except ValueError:
            return txt
    return txt


# 开了磨砂后要跟着变半透明的键（都是"大块面"的底色；
# 卡片/按钮/文字颜色**不动**，否则可读性会崩）
# v3.8.5（用户：「桌面背景效果和拖动效果没有应用到欢迎页面」）：
# 加上欢迎页的两个大块面底色 —— 原来只有工作台/时间轴的键，欢迎页的
# `#welcomeRoot` / `QFrame#sideBar` 用的是 wel_bg / wel_side，
# 不在这张表里 -> 开了磨砂它们仍是不透明 -> 壁纸被完全盖住。
_GLASS_KEYS = ("panel_bg", "tl_bg", "tl_lane", "tl_head",
               "tl_row_a", "tl_row_b", "card_bg", "row_bg", "canvas_bg",
               "wel_bg", "wel_side")


def palette():
    """当前主题配色。开了磨砂时把大块面底色换成半透明版本。"""
    base = PALETTES[_mode]
    if not _glass_on:
        return base
    out = dict(base)
    for k in _GLASS_KEYS:
        v = out.get(k)
        if v is not None:
            out[k] = _with_alpha(v, _GLASS_ALPHA)
    return out


def _reapply_all():
    """重刷所有注册过的样式 + 重新套全局 QSS（磨砂开关切换时调）。"""
    app = QApplication.instance()
    with contextlib.suppress(Exception):
        _reapply_library_sheets()
    with contextlib.suppress(Exception):
        _apply_global_qss(app)
    for fn in list(_reloaders):
        with contextlib.suppress(Exception):
            fn()
    with contextlib.suppress(Exception):
        import timeline_panel
        timeline_panel._refresh_colors()
    with contextlib.suppress(Exception):
        if app is not None:
            app.processEvents()


def t(key):
    """取 QSS 可用的颜色串（可直接塞进 setStyleSheet）。"""
    return palette()[key]


def qcolor(key):
    """取 QColor（供 paintEvent 里画）。支持 rgba(...) 与 #rrggbb。"""
    return to_qcolor(t(key))


def to_qcolor(s):
    s = str(s).strip()
    if s.startswith("rgba(") and s.endswith(")"):
        parts = [p.strip() for p in s[5:-1].split(",")]
        try:
            r, g, b = (int(float(x)) for x in parts[:3])
            a = float(parts[3]) if len(parts) > 3 else 1.0
            if a <= 1.0:
                a = int(round(a * 255))
            else:
                a = int(a)
            return QColor(r, g, b, a)
        except Exception:
            return QColor("#000000")
    if s.startswith("qlineargradient"):
        # 渐变串没法变成单色：退到第一个 stop 的颜色，够用
        i = s.find("#")
        if i >= 0:
            return QColor(s[i:i + 7])
        return QColor("#ffffff")
    return QColor(s)


# ---------------------------------------------------------------- 注册 / 应用
def register(fn):
    """注册一个「重刷样式」回调（模块级），切主题时调用。"""
    if fn not in _reloaders:
        _reloaders.append(fn)


def apply(app=None):
    """启动时调用一次：套上 qfluentwidgets 主题 + 全局 QSS。

    tooltip 接管器由 _apply_global_qss 末尾统一装（在 setStyleSheet 之后，
    顺序正确且幂等），这里不再重复调用。"""
    global _mode
    _mode = load_mode()
    _set_qt_theme()
    _apply_global_qss(app)
    for fn in list(_reloaders):
        with contextlib.suppress(Exception): fn()
    # v3.8.0（S5）：统一可点击控件的手型光标
    install_pointer_cursor(app)


def set_mode(m, app=None, save=True):
    """切主题：改全局 → 重刷所有注册模块 → 全量重绘。"""
    global _mode
    if m not in MODES or m == _mode:
        return
    _mode = m
    if save:
        save_mode(m)
    _set_qt_theme()
    _apply_global_qss(app)
    for fn in list(_reloaders):
        with contextlib.suppress(Exception): fn()
    install_pointer_cursor(app)
    _repaint_all()


def _set_qt_theme():
    with contextlib.suppress(Exception): setTheme(Theme.LIGHT if _mode == "light" else Theme.DARK)
    # qfluentwidgets 的 setTheme 只推 qconfig，标题栏/导航栏这些库内
    # 自绘控件要重新 apply 各自的样式表才会换色（实测切主题后标题栏
    # 会残留上一个主题的底色）。
    _reapply_library_sheets()


def _reapply_library_sheets():
    """让 qfluentwidgets 的整体样式表按当前主题重刷一遍。"""
    try:
        from qfluentwidgets.common.style_sheet import FluentStyleSheet
        from qfluentwidgets import FluentWindow
        app = QApplication.instance()
        if app is None:
            return
        for w in app.allWidgets():
            if not isinstance(w, FluentWindow):
                continue
            with contextlib.suppress(Exception): FluentStyleSheet.FLUENT_WINDOW.apply(w)
            for attr in ("titleBar", "navigationInterface"):
                o = getattr(w, attr, None)
                if o is not None:
                    with contextlib.suppress(Exception):
                        o.update()
                        o.repaint()
    except Exception:
        pass


# ---------------------------------------------------------------- 自绘 tooltip
class _FrostToolTip(QWidget):
    """白底黑字的 tooltip 小窗口（自绘，不吃 style/QSS/palette）。"""

    def __init__(self, text=""):
        super().__init__(None,
                         Qt.ToolTip | Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._text = str(text or "")
        f = self.font()
        f.setPixelSize(12)
        self.setFont(f)
        self._pad_x = 9
        self._pad_y = 5
        self._resize_to_text()

    def _resize_to_text(self):
        fm = self.fontMetrics()
        lines = self._text.split("\n") or [""]
        w = max(fm.horizontalAdvance(ln) for ln in lines)
        h = fm.height() * len(lines)
        self.resize(int(w) + self._pad_x * 2 + 2,
                    int(h) + self._pad_y * 2 + 2)

    def setText(self, text):
        self._text = str(text or "")
        self._resize_to_text()
        self.update()

    def paintEvent(self, e):
        from PySide6.QtGui import QPainter, QColor, QPen
        from PySide6.QtCore import QRectF
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor("#c8ccd6"), 1.0))
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(r, 6.0, 6.0)
        p.setPen(QColor("#1b1f26"))
        p.drawText(r.adjusted(self._pad_x, self._pad_y,
                              -self._pad_x, -self._pad_y),
                   int(Qt.AlignLeft | Qt.AlignVCenter
                       | Qt.TextWordWrap), self._text)
        p.end()


class _ToolTipWatcher(QObject):
    """拦截 ToolTip 事件，用 _FrostToolTip 替代 Qt 原生 tooltip。

    只在控件确实有 toolTip() 文本时才接管（没文本的直接放过）。
    """

    def __init__(self, app):
        super().__init__(app)
        self._tip = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._show)
        self._pending = None
        self._app = app

    # ---- 事件过滤 ----
    def eventFilter(self, obj, e):
        try:
            et = e.type()
            if et == QEvent.ToolTip:
                # 原生 tooltip 一律吞掉，我们自己画
                if isinstance(obj, QWidget) and obj.toolTip():
                    self._pending = obj
                    self._timer.start(300)
                return True
            if et in (QEvent.Leave, QEvent.Hide, QEvent.MouseButtonPress):
                if obj is self._pending:
                    self._hide()
                    self._pending = None
        except Exception:
            pass
        return False

    def _show(self):
        w = self._pending
        if w is None:
            return
        try:
            txt = w.toolTip()
            if not txt:
                return
            if self._tip is None:
                self._tip = _FrostToolTip(txt)
            else:
                self._tip.setText(txt)
            self._tip.adjustSize()
            # 定位：鼠标下方偏右
            from PySide6.QtGui import QCursor
            pos = QCursor.pos()
            screen = self._app.screenAt(pos) or self._app.primaryScreen()
            g = screen.availableGeometry() if screen else None
            x, y = pos.x() + 14, pos.y() + 18
            if g is not None:
                if x + self._tip.width() > g.right():
                    x = pos.x() - self._tip.width() - 8
                if y + self._tip.height() > g.bottom():
                    y = pos.y() - self._tip.height() - 8
            self._tip.move(x, y)
            self._tip.show()
        except Exception:
            pass

    def _hide(self):
        self._timer.stop()
        if self._tip is not None:
            with contextlib.suppress(Exception): self._tip.hide()


_watcher = [None]


def install_tooltip_watcher(app=None):
    """装全局 tooltip 接管器（幂等）。"""
    app = app or QApplication.instance()
    if app is None:
        return
    if _watcher[0] is not None:
        return
    with contextlib.suppress(Exception):
        w = _ToolTipWatcher(app)
        app.installEventFilter(w)
        _watcher[0] = w


def _apply_global_qss(app=None):
    app = app or QApplication.instance()
    if app is None:
        return
    # tooltip 固定白底黑字（用户确认「默认白底黑字也可以」）。
    #
    # 踩过的坑（别回头）：
    #   · app.setStyleSheet("QToolTip{...}") 在这里**不可靠**：程序里大量
    #     控件各自调了 setStyleSheet（主题化改造留下的），Qt 样式表就近
    #     覆盖，祖先的 app 级 QSS 对那棵子树失效，QToolTip 也跟着不生效
    #     —— 实测改完仍是黑底灰字（用户截图）。
    #   · qfluentwidgets 的 Fluent ToolTip 是另一套组件（ToolTipFilter），
    #     本程序没装 filter，用的就是 Qt 原生 QToolTip。
    #
    # 可靠做法：直接改 QApplication 的 palette。Qt 原生 tooltip 读
    # ToolTipBase（背景）与 ToolTipText（文字），不吃样式表、也不吃
    # qfluentwidgets 主题，两套主题下都稳定白底黑字。
    app.setStyleSheet(
        "QToolTip { color:#1b1f26; background-color:#ffffff;"
        " border:1px solid #c8cdd6; padding:4px 6px; }")
    try:
        from PySide6.QtGui import QPalette, QColor
        pal = app.palette()
        pal.setColor(QPalette.ToolTipBase, QColor("#ffffff"))
        pal.setColor(QPalette.ToolTipText, QColor("#1b1f26"))
        # ToolTip 窗口用 Window/WindowText 画边框与文字，一并钉稳
        #
        # v3.8.0（UI 审计 M1）：Window/WindowText 原来硬编码成白底黑字，
        # 而原生控件的底色全都取自 palette —— 深色工作台里于是出现一堆
        # 白板（审计实测：时间轴 3 个原生输入控件 + 2 个内部 lineEdit
        # 全白，QMenu/QDialog/QMessageBox 底色全白）。改成按主题分支：
        # 浅色保持原样（零感知），深色跟随主题令牌。
        if _mode == "light":
            pal.setColor(QPalette.Window, QColor("#ffffff"))
            pal.setColor(QPalette.WindowText, QColor("#1b1f26"))
            # 浅色也要**显式写全**：palette 是从 app.palette() 拷来的，
            # 从深色切回浅色时若不覆盖，Base/Text 会残留深色值，
            # 表格/文本编辑框会突然变黑底（实测踩到）。
            pal.setColor(QPalette.Base, QColor("#ffffff"))
            pal.setColor(QPalette.AlternateBase, QColor("#f5f7fa"))
            pal.setColor(QPalette.Text, QColor("#000000"))
            pal.setColor(QPalette.PlaceholderText, QColor("#8a93a2"))
            pal.setColor(QPalette.Button, QColor("#f5f7fa"))
            pal.setColor(QPalette.ButtonText, QColor("#1b1f26"))
            pal.setColor(QPalette.Highlight, QColor("#2f6fe0"))
            pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
            pal.setColor(QPalette.Link, QColor("#2f6fe0"))
        else:
            _p = PALETTES["dark"]
            pal.setColor(QPalette.Window, QColor(_p["window_flat"]))
            pal.setColor(QPalette.WindowText, QColor(_p["text"]))
            # 输入类（QLineEdit/QSpinBox/QTextEdit/列表）底色 + 文字
            pal.setColor(QPalette.Base, QColor(_p["card_bg"]))
            pal.setColor(QPalette.AlternateBase, QColor(_p["row_bg"]))
            pal.setColor(QPalette.Text, QColor(_p["text"]))
            pal.setColor(QPalette.PlaceholderText, QColor(_p["text_dim"]))
            # 按钮类（QPushButton/QDialog 按钮条）
            pal.setColor(QPalette.Button, QColor(_p["row_bg"]))
            pal.setColor(QPalette.ButtonText, QColor(_p["text"]))
            # 选中态 / 链接
            pal.setColor(QPalette.Highlight, QColor(_p["accent"]))
            pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
            pal.setColor(QPalette.Link, QColor(_p["accent"]))
        app.setPalette(pal)
    except Exception:
        pass
    # 兜底：设 QSS 会重置 style，这里再装一次（install 内部有幂等检查）
    install_tooltip_watcher(app)


def fix_spinbox(sb):
    """修好 qfluentwidgets SpinBox/DoubleSpinBox 的**数字显示不出来**。

    根因（实测）：qfluentwidgets 的 InlineSpinBoxBase 只把上下箭头按钮
    放进 hBoxLayout，**内部 QLineEdit 从没被 addWidget**，于是它的
    geometry 永远是 (0,1,**1**,31) —— 宽度 1 像素，数字被挤成一条抗锯齿
    残影，看起来就是「框里有内容但读不出来」。
    样式表里那句 `padding: 0px 80px 0px 10px` 只影响 SpinBox 自身的
    绘制，不会给内部 QLineEdit 尺寸。

    修法：显式给 lineEdit 宽度，并随控件宽度自适应（右侧留出箭头区）。
    顺带把文字色钉成主题正文色（palette 本来就是黑的，但 QSS 的
    `color: black` 作用不到内部 lineEdit，会退化成 138 灰）。
    **切主题时文字色要跟着变**——注册一个重刷回调（否则深色主题下
    数字还是浅色主题的深色，白底白字看不见）。

    返回同一个 sb（可链式）。绝不抛。"""
    try:
        le = sb.lineEdit()
    except Exception:
        return sb
    try:
        # 宽度：左侧 10px 内边距，右侧留 44px 给上下箭头（按钮 26 + 间距）
        w = max(60, int(sb.width()) - 10 - 44)
        le.setMinimumWidth(60)
        le.setFixedWidth(w)
        le.move(10, 1)
        le.resize(w, max(1, int(sb.height()) - 2))
        _paint_spin_text(sb)
        # 宽度跟随控件变化
        _install_resize_hook(sb)
        # 文字色跟随主题切换
        _register_spin_repaint(sb)
    except Exception:
        pass
    return sb


def _paint_spin_text(sb):
    """按当前主题给 spinbox 设文字色 + 背景（幂等）。

    两处都要钉，缺一不可（实测）：
      · 内部 QLineEdit：qfluentwidgets 从没把它 addWidget 进布局，
        宽度恒 1px；且 QSpinBox 的 `color` 到不了它，文字退化成 138 灰。
      · SpinBox 自身背景：SPIN_BOX 样式表把 alpha 写成小数
        （`rgba(255,255,255,0.0605)`），Qt QSS 只认 0-1 浮点/百分比，
        深色主题下整个控件被画成**纯白**（实测 7920px 全白），把
        lineEdit 的正确深底浅字整个盖掉。必须换成实色。
    用实色而非 rgba——本项目 panel_bg 令牌也是小数 alpha，同样会踩坑。"""
    try:
        le = sb.lineEdit()
        col = t("text")
        bg = "#ffffff" if _mode == "light" else "#2b2f38"
        if col:
            le.setStyleSheet(
                "QLineEdit { color:%s; background:%s; border:none; }"
                % (col, bg))
        # SpinBox 自身：把所有 rgba(...,小数) 背景换成实色，避免盖住文字；
        # 同时把 color 钉成主题正文色（原表里 `color: black` / disabled 的
        # `rgba(0,0,0,92)` 都会让深色主题下的浅字变黑或变淡）。
        sheet = sb.styleSheet()
        if sheet:
            import re as _re
            fixed = _re.sub(
                r"background-color:\s*rgba\([^)]*\)\s*;",
                "background-color: %s;" % bg, sheet)
            fixed = _re.sub(r"(?<![-\w])color:\s*[^;]+;",
                            "color: %s;" % col, fixed)
            if fixed != sheet:
                sb.setStyleSheet(fixed)
    except Exception:
        pass


# 已修复的 spinbox 弱引用集合：切主题时统一重刷文字色。
# 用弱引用避免钉住已销毁的控件（面板重建后旧 spinbox 该被回收）。
import weakref as _weakref
_fixed_spins = []


def _register_spin_repaint(sb):
    """登记一个 spinbox，切主题时重刷它的文字色。"""
    ref = _weakref.ref(sb)
    if not any(r() is sb for r in _fixed_spins):
        _fixed_spins.append(ref)


def _repaint_fixed_spins():
    """主题刷新回调：重刷所有已修复 spinbox 的文字色（清理死引用）。"""
    alive = []
    for ref in _fixed_spins:
        sb = ref()
        if sb is None:
            continue
        with contextlib.suppress(Exception):
            _paint_spin_text(sb)
            alive.append(ref)
    _fixed_spins[:] = alive


register(_repaint_fixed_spins)


def _install_resize_hook(sb):
    """给 spinbox 装 resizeEvent 钩子：控件变宽时同步 lineEdit 宽度。"""
    if getattr(sb, "_muppet_resize_hooked", False):
        return
    try:
        orig = sb.resizeEvent

        def _ev(e, _sb=sb, _orig=orig):
            with contextlib.suppress(Exception):
                _orig(e)
                le = _sb.lineEdit()
                w = max(60, int(_sb.width()) - 10 - 44)
                if le.width() != w:
                    le.setFixedWidth(w)
                    le.move(10, 1)
                    le.resize(w, max(1, int(_sb.height()) - 2))
        sb.resizeEvent = _ev
        sb._muppet_resize_hooked = True
    except Exception:
        pass


def _repaint_all():
    """自绘控件不会因 palette 变化自动重画，统一 update 一遍。"""
    app = QApplication.instance()
    if app is None:
        return
    for w in app.allWidgets():
        with contextlib.suppress(Exception): w.update()


# ------------------------------------------------------------ 手型光标（S5）
# v3.8.0（UI 审计 S5）：可点击控件的手型光标散落在各模块里，漏设的很多
# （审计实测：主工作台 13 处、视频工作台 53 处可点击控件还停在箭头光标）。
# 与其在 66 个调用点逐个补 setCursor，不如在 UI 层统一兜住：
#   · install_pointer_cursor() 在启动 / 切主题时遍历一遍现有控件；
#   · 同时挂一个全局事件过滤器，控件 Show / Polish 时补设，覆盖后续新建的。
# 只对「仍是默认箭头」的控件生效，显式设过光标（如十字、禁止符）的不动。


def _is_clickable(w):
    """可点击类控件判定（按钮 / 下拉 / 滑块 / 标签页）。"""
    try:
        from PySide6.QtWidgets import (QAbstractButton, QComboBox,
                                       QAbstractSlider, QTabBar, QScrollBar)
    except Exception:
        return False
    # 滚动条不算「可点按钮」，给手型会很别扭
    if isinstance(w, QScrollBar):
        return False
    return isinstance(w, (QAbstractButton, QComboBox, QAbstractSlider, QTabBar))


def _apply_pointer_cursor(w):
    """给单个控件补手型光标（已设过光标的不动）。"""
    if not _is_clickable(w):
        return
    with contextlib.suppress(Exception):
        if w.cursor().shape() == Qt.ArrowCursor:
            w.setCursor(Qt.PointingHandCursor)


class _PointerCursorHelper(QObject):
    """全局事件过滤器：控件显示 / 抛光时补手型光标。"""

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.Show, QEvent.Polish):
            _apply_pointer_cursor(obj)
        return False


_pointer_helper = None


def install_pointer_cursor(app=None):
    """统一可点击控件的手型光标（幂等，可反复调用）。"""
    global _pointer_helper
    app = app or QApplication.instance()
    if app is None:
        return
    if _pointer_helper is None:
        _pointer_helper = _PointerCursorHelper(app)
        app.installEventFilter(_pointer_helper)
    for w in app.allWidgets():
        _apply_pointer_cursor(w)


def toggle():
    set_mode("light" if _mode == "dark" else "dark")
