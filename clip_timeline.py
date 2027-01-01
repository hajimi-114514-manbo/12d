# -*- coding: utf-8 -*-
"""clip 多轨时间轴面板（v3.0.0 剪辑工作台第一阶段）。

数据模型唯一事实源是 video_model.py：面板**从不直接改 clip 数据**，
所有编辑一律走 VM.move_clip / trim_clip / split_clip / remove_clip
（吸附查询走 VM.snap_points / snap_time）。模型原地改 + 校验拒绝，
校验失败时数据未被改动，面板静默回弹（清掉预览偏移重画即可）。

布局：
    ┌───────────────────────────────────────────────┐
    │ [切分] [删除] [跟随]  80px/s   ...提示 │  ← 34px 工具条（FluentIcon 图标）
    ├──────────┬────────────────────────────────────┤
    │ (头列)   │  0s   1s   2s   3s  ← 22px 刻度尺  │
    │ 视频轨1  │ ▓▓clip▓▓   ▓▓clip▓▓    │  44px/行  │
    │   👁 🔒  │  ← 150px 固定轨道头列（v3.4.7 起为矢量自绘图标）             │
    │ 音频轨1  │ ▒▒▒波形▒▒▒             │  26px/行  │
    └──────────┴────────────────────────────────────┘

交互（与规格一致）：
  - 刻度尺 / 空白按下：播放头 scrub，连续发 seeked（吸附 0.01s），
    松手发 playhead_drag_stopped
  - 点 clip：选中（单选）；点空白：取消选中 + scrub
  - 拖 clip 主体：move_clip（实时预览位移，吸附到邻 clip 边界，
    命中时画 #ffd166 竖直辅助线；失败静默回弹）
  - 拖 clip 左右 6px 边缘：trim_clip('start'/'end')，同样吸附
  - 双击 clip：clip_activated(str)（重命名/属性由外层做）
  - Delete 键 / [🗑]：remove_clip 选中项
  - [✂]：在播放头处 split_clip 选中 clip（播放头不在内部则无变化）
  - [▶]：follow_playhead 开关；set_time 时自动横向跟随
  - Ctrl+滚轮：pixels_per_second 0.5~400 缩放，以鼠标时刻为锚
  - 锁定轨：clip 可选中但不可拖 / 不可 trim / 不可删
  - 隐藏轨：整行半透明（alpha 0.35），不可交互

约定：任何**成功**的模型操作后发一次 edit_committed()，
外层负责 push history + 重绘其它视图（先改数据、后 push）。

横向滚动条由外层负责（面板提供 content_width()/maybe_scroll_to）；
若外层把面板塞进 QScrollArea 内（宽度 > 视口），跟随滚动直接调
外层水平滚动条；否则用面板内部 view_t0 偏移。
"""
import os
import copy

from PySide6.QtCore import Qt, QPoint, QPointF, QRectF, QSize, Signal
from PySide6.QtGui import (QPainter, QColor, QPen, QBrush, QPainterPath,
                           QFont)
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout,
                               QSizePolicy, QAbstractScrollArea, QScrollBar)

import video_model as VM
import timeline_panel as TP          # 复用配色 / _nice_step，无循环依赖
import ui_theme as TH
import contextlib

# ---------------- 配色（跟随 ui_theme：深色 / 浅色磨砂白） ----------------
# 这些模块级名字由 _refresh_colors() 在切主题时整体重新赋值，
# 自绘代码每帧读全局名，自动跟随。
C_BG = TP.C_BG
C_ROW_A = TP.C_ROW_A
C_ROW_B = TP.C_ROW_B
C_HEAD_BG = TP.C_HEAD
C_LANE = TP.C_LANE
C_GRID = TP.C_GRID
C_TEXT = TP.C_TEXT
C_TEXT_HI = TP.C_TEXT_HI
C_PLAYHEAD = TP.C_PLAYHEAD
C_SNAP = QColor("#ffd166")           # 吸附辅助线
C_SEL_EDGE = QColor("#f2f6fa")       # 选中描边（主选中）
C_SEL_EDGE_DIM = QColor(242, 246, 250, 130)   # 多选非主选中（旧：已弃用）
# ★ v3.11.17：多选的**形态区分**颜色
# 蓝紫：与所有 clip 底色（橙/蓝/绿/紫）都不同色相，靠色相而非透明度区分
C_SEL_EDGE_MULTI = QColor("#7cc4ff")          # 多选描边（2.4px）
C_SEL_FILL = QColor(124, 196, 255, 64)        # 多选蒙层（25% 蓝紫）
C_MARQUEE = QColor(120, 170, 255)    # 框选矩形
C_MARQUEE_FILL = QColor(120, 170, 255, 36)
C_WAVE = QColor("#bfe3cc")           # 波形折线
C_CLIP_EDGE = QColor("#10151d")      # clip 暗描边
C_OTHER = QColor("#5b6b82")          # 未知类型 clip 的兜底色
C_ICON = QColor("#f2f6fa")           # 轨道头图标（眼/锁）主色
C_ICON_LOCK = QColor("#ffd166")      # 锁定态金色
C_ICON_CUT = QColor("#ff7878")       # 隐藏态红斜杠
C_ICON_HOVER = QColor(255, 255, 255, 36)       # hover 底色
C_ICON_LOCK_FILL = QColor(255, 209, 102, 60)   # 锁体的淡金色填充
C_LOCKED_ROW = QColor(255, 209, 102, 18)       # 锁定行淡金底
C_GRID_SUB = QColor(58, 67, 86, 110)           # 秒内次刻度网格线
C_ICON_HOVER_A = 36                  # (保留给外部引用)
C_LOCKED_ROW_A = 18

# source.kind -> clip 底色
CLIP_COLORS = {
    "video": QColor("#3d6dbf"),
    "image": QColor("#c97b3d"),
    "puppet": QColor("#8a5fc0"),
    "audio": QColor("#3fa06b"),
    # 语音：与音频轨（绿）区分开 —— 用青蓝，一眼看出这是「角色在说话」
    "voice": QColor("#2f8f9d"),
}


def _refresh_colors():
    """按当前主题重算配色，并重刷所有存活面板。"""
    global C_BG, C_ROW_A, C_ROW_B, C_HEAD_BG, C_LANE, C_GRID, C_TEXT
    global C_TEXT_HI, C_PLAYHEAD, C_SNAP, C_SEL_EDGE, C_SEL_EDGE_DIM
    global C_SEL_EDGE_MULTI, C_SEL_FILL
    global C_MARQUEE, C_MARQUEE_FILL, C_WAVE, C_CLIP_EDGE, C_OTHER
    global C_ICON, C_ICON_LOCK, C_ICON_CUT, C_ICON_HOVER, C_ICON_LOCK_FILL
    global C_LOCKED_ROW, C_GRID_SUB, C_ICON_HOVER_A, C_LOCKED_ROW_A
    C_BG = TP.C_BG
    C_ROW_A = TP.C_ROW_A
    C_ROW_B = TP.C_ROW_B
    C_HEAD_BG = TP.C_HEAD
    C_LANE = TP.C_LANE
    C_GRID = TP.C_GRID
    C_TEXT = TP.C_TEXT
    C_TEXT_HI = TP.C_TEXT_HI
    C_PLAYHEAD = TP.C_PLAYHEAD
    C_SNAP = TH.qcolor("tl_snap")
    C_SEL_EDGE = TH.qcolor("tl_sel_edge")
    _se = TH.qcolor("tl_sel_edge")
    C_SEL_EDGE_DIM = QColor(_se.red(), _se.green(), _se.blue(), 130)
    # ★ v3.11.17：多选形态色。用「强调色」（accent）而不是白 ——
    # 白与橙/绿底色的**色相**接近，靠亮度差在细线上不够；
    # accent 是蓝紫系，与所有视频/图片 clip 底色都不同色相。
    _ac = TH.qcolor("accent")
    C_SEL_EDGE_MULTI = QColor(_ac.red(), _ac.green(), _ac.blue())
    C_SEL_FILL = QColor(_ac.red(), _ac.green(), _ac.blue(), 64)
    C_MARQUEE = TH.qcolor("accent")
    C_MARQUEE_FILL = QColor(C_MARQUEE.red(), C_MARQUEE.green(),
                            C_MARQUEE.blue(), 36)
    C_WAVE = TH.qcolor("tl_wave")
    C_CLIP_EDGE = TH.qcolor("tl_clip_edge")
    C_OTHER = TH.qcolor("tl_link")
    C_ICON = TH.qcolor("tl_icon")
    C_ICON_LOCK = TH.qcolor("tl_icon_lock")
    C_ICON_CUT = TH.qcolor("tl_icon_cut")
    C_ICON_HOVER_A = int(TH.t("tl_icon_hover"))
    C_LOCKED_ROW_A = int(TH.t("tl_locked_row"))
    C_ICON_HOVER = QColor(C_ICON.red(), C_ICON.green(), C_ICON.blue(),
                          C_ICON_HOVER_A)
    C_ICON_LOCK_FILL = QColor(C_ICON_LOCK.red(), C_ICON_LOCK.green(),
                              C_ICON_LOCK.blue(), 60)
    C_LOCKED_ROW = QColor(C_ICON_LOCK.red(), C_ICON_LOCK.green(),
                          C_ICON_LOCK.blue(), C_LOCKED_ROW_A)
    C_GRID_SUB = QColor(C_GRID.red(), C_GRID.green(), C_GRID.blue(), 110)
    for k, tok in (("video", "clip_video"), ("image", "clip_image"),
                   ("puppet", "clip_puppet"), ("audio", "clip_audio")):
        CLIP_COLORS[k] = TH.qcolor(tok)
    for p in _PANELS:
        with contextlib.suppress(Exception): p._apply_theme()


_PANELS = []
TH.register(_refresh_colors)
_refresh_colors()

# ---------------- 尺寸基准 ----------------
HEAD_H = 34                 # 工具条高度
RULER_H = 22                # 刻度尺高度
NAME_W = 150                # 左侧轨道头列宽（固定）
HSCROLL_H = 12              # v3.5.2：水平滚动条高度（内容超视口时出现）
ROW_VIDEO = 44              # 视频轨行高基准（×ui_scale）
ROW_AUDIO = 26              # 音频轨行高基准（×ui_scale）
EDGE_GRAB = 6               # clip 两端 trim 命中宽度（px，×ui_scale）
EYE_W = 24                  # 头列按钮宽度（v3.4.7：20→24，点击更好命中）
# ★ v3.11.16：不透明度关键帧圆点
KF_R = 3.2                  # 圆点半径（px，×ui_scale）
KF_HIT = 7.0                # 命中半径（px，×ui_scale）——比视觉大一圈，好点
KF_MIN_GAP_PX = 7.0         # 两个圆点最小绘制间距（px），挤在一起时抽稀
PPS_DEFAULT = 80.0
PPS_MIN = 0.5
PPS_MAX = 400.0
WHEEL_UP_FACTOR = 1.25
WHEEL_DOWN_FACTOR = 0.8
WHEEL_SCROLL_FACTOR = 3.0      # v3.5.2：无 Ctrl 滚轮的横向滚动速度（像素/格）
DRAG_THRESHOLD = 2          # 超过 2px 才算拖动（区分点选）
SNAP_EPS = VM.SNAP_STEP * 3     # 与 video_model.snap_time 默认 eps 一致

_HIDDEN_ALPHA = 90              # 隐藏轨 clip 透明度（0.35×255）


def _fmt_sec(t):
    """刻度文字：1.50 -> '1.5s'，2.00 -> '2s'。"""
    return ("%.2f" % t).rstrip("0").rstrip(".") + "s"


def _base_color(clip):
    return CLIP_COLORS.get(clip.get("source", {}).get("kind"), C_OTHER)


def _wave_of(clip):
    w = clip.get("source", {}).get("wave")
    return w if isinstance(w, (list, tuple)) and len(w) >= 2 else None


# ---- 语音轨：把 dialogue 的 voice 投影成可渲染的 clip --------------------
# video_model.voice_clips() 给的是**语义**数据（t/dur/path/detach），
# 渲染器要的是 source.kind + source.wave。这里做适配，并缓存波形
# （每次重绘都读 wav 会卡）。

_VOICE_WAVE_CACHE = {}          # (abs_path, mtime) -> [0..1 的波形]
_VOICE_WAVE_MAX = 512           # 波形点数上限
# v3.8.3：缓存容量。原来是硬编码 64，第 4 话 100 个语音 > 64 ->
# 每次遍历都淘汰，缓存永远留不住（实测热缓存仍 149ms）。
# 留 512 条（每条约 512 个 float ≈ 4KB，合计 ~2MB，可接受）。
_VOICE_WAVE_CACHE_MAX = 512


def _voice_wave(path, proj_dir=""):
    """读 wav 的包络（归一化到 0..1），带缓存。读不出返回 None。"""
    p = str(path or "")
    if not p:
        return None
    import os as _os
    if not _os.path.isabs(p) and proj_dir:
        p = _os.path.join(proj_dir, p)
    try:
        mt = _os.path.getmtime(p)
    except OSError:
        return None
    key = (p, mt)
    if key in _VOICE_WAVE_CACHE:
        return _VOICE_WAVE_CACHE[key]
    try:
        import struct
        with open(p, "rb") as f:
            raw = f.read()
        if len(raw) < 44 or raw[:4] != b"RIFF":
            return None
        # 找 data 块
        i, sr, ch, bits = 12, 32000, 1, 16
        body = b""
        while i + 8 <= len(raw):
            cid = raw[i:i + 4]
            csz = int.from_bytes(raw[i + 4:i + 8], "little")
            if cid == b"fmt " and csz >= 16:
                fmt = raw[i + 8:i + 8 + csz]
                ch = int.from_bytes(fmt[2:4], "little")
                sr = int.from_bytes(fmt[4:8], "little")
                bits = int.from_bytes(fmt[14:16], "little")
            elif cid == b"data":
                body = raw[i + 8:i + 8 + csz]
                break
            i += 8 + csz + (csz & 1)
        if not body or bits != 16:
            return None
        n = len(body) // 2
        # v3.8.3（用户：「木偶进第四话就卡」，py-spy 栈：mouseMove ->
        #   _hit_clip -> _row_at -> row_h -> _tracks -> voice_clips_for_render
        #   -> _voice_wave:228）：
        #
        # 原来这里 `struct.unpack("<%dh" % n, body)` **一次性解包全部采样**。
        # 一个 5 秒 44.1kHz 立体声 wav = 44 万个采样 -> torch 之外最贵的
        # 操作就是它：要创建 44 万个 Python int 对象，实测 200~400ms/文件。
        # 而第 4 话有 63 个语音，**鼠标每动一下都可能触发整批重算** ——
        # Qt 主线程被占死几十秒，表现就是"进去就卡"。
        #
        # 波形只需要**峰值包络**（几十个点），根本不需要读完所有采样。
        # 改成按桶**直接跳读**：每个桶只取固定几个采样点算峰值。
        # 对 4 万个点的包络来说视觉上没有区别，耗时从 O(n) 降到 O(buckets)。
        buckets = min(_VOICE_WAVE_MAX, max(2, n // 64))
        step = max(1, n // buckets)
        out = []
        peak = 1
        # 每个桶最多采样 PER_BUCKET 个点（均匀铺开，避免只取桶首导致
        # 静音段误判）。PER_BUCKET=8 时 4 万采样/桶 也只解 8 个。
        PER_BUCKET = 8
        ch_step = 2 if ch == 2 else 1        # 立体声隔一个取左声道
        for b in range(buckets):
            start = b * step
            end = min(n, start + step)
            if end <= start:
                out.append(0.0)
                continue
            span = end - start
            take = min(PER_BUCKET, span)
            # 均匀取点（含首尾），避开"整桶都是静音但取点落在噪声上"的偏差
            m = 0
            if take == 1:
                idxs = [start]
            else:
                idxs = [start + (span - 1) * k // (take - 1)
                        for k in range(take)]
            for idx in idxs:
                off = idx * ch_step * 2     # 字节偏移（每次采样 2 字节）
                if off + 2 > len(body):
                    break
                v = int.from_bytes(body[off:off + 2], "little",
                                   signed=True)
                av = -v if v < 0 else v
                if av > m:
                    m = av
            peak = max(peak, m)
            out.append(float(m))
        if peak <= 1:
            return None
        out = [min(1.0, v / float(peak)) for v in out]
        _VOICE_WAVE_CACHE[key] = out
        # 缓存别无限涨。
        #
        # v3.8.3：原写法「超 64 就丢最旧 32 条」在语音多的工程里是**自毁**：
        # 第 4 话 100 个语音 > 64，于是每次遍历都触发淘汰，
        # 走完一轮缓存里只剩 40 条左右，下一个 mousemove 又要重算 60 条
        # （实测 100 条全量 154ms，而热缓存本该是 0ms —— 因为根本没留住）。
        # 改成按**容量上限 4 倍**才淘汰、且一次只丢最旧的 1/4，
        # 让常规工程的语音全部留得住。
        if len(_VOICE_WAVE_CACHE) > _VOICE_WAVE_CACHE_MAX:
            drop = max(8, len(_VOICE_WAVE_CACHE) // 4)
            for k in list(_VOICE_WAVE_CACHE)[:drop]:
                _VOICE_WAVE_CACHE.pop(k, None)
        return out
    except Exception:
        return None


def voice_clips_for_render(proj, aid=None, proj_dir=""):
    """把 voice_clips() 的语义数据转成渲染器认识的 clip 列表。"""
    import video_model as V
    out = []
    for c in V.voice_clips(proj, aid):
        wave = _voice_wave(c.get("path"), proj_dir)
        src = {"kind": "voice", "path": c.get("path") or ""}
        if wave is not None:
            src["wave"] = wave
        # 标题用「角色：台词前 N 字」，比文件名好认
        role = c.get("role") or ""
        text = (c.get("text") or "").strip()
        if text and len(text) > 10:
            text = text[:10] + "…"
        label = ("%s：%s" % (role, text)) if role else text
        is_mute = bool(c.get("mute"))
        if is_mute:
            label = "[静音] " + (label or "口型驱动")
        out.append({
            "id": c["id"],
            "start": c["t"],
            "dur": c["dur"],
            "source": src,
            "voice_projection": True,
            "detach": c.get("detach", False),
            "mute": is_mute,
            "src_index": c.get("src_index", -1),
            "_label": label,
        })
    return out


def _in(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


class ClipTimelinePanel(QWidget):
    """clip 多轨时间轴面板。编辑全部委托 video_model。"""

    seeked = Signal(float)                 # 播放头跳转（已吸附 0.01s）
    selection_changed = Signal(object)     # clip id (str) 或 None
    edit_committed = Signal()              # 任何成功的模型操作
    playhead_drag_stopped = Signal()       # scrub 结束
    clip_activated = Signal(str)           # 双击 clip（外层可接重命名/属性）
    scale_changed = Signal(float)          # pps 变了（外层可同步滚动条范围）
    track_flags_changed = Signal(str)      # 轨道 hidden/locked 被点击切换
    # ★ v3.11.16：不透明度关键帧被点选 (clip_id, t_ms)；取消选中发 ("", -1.0)
    kf_selected = Signal(str, float)

    def __init__(self, parent=None, proj=None, wb=None):
        super().__init__(parent)
        # wb：外层工作台引用（当前仅存储，数据一律走 self.proj + video_model）
        self.wb = wb
        # 复制剪贴板：[{kind: "clip", data: <clip dict>} | {kind: "voice",
        # index: <台词下标>}]。粘贴 clip 深拷贝 + 新 id；语音粘贴 = 把
        # 同一段配音挂到播放头处（复制台词引用，不复制音频文件）。
        self._clipboard = []
        # 存引用不拷贝：外层改数据后 refresh() 即可
        self.proj = proj if isinstance(proj, dict) else VM.new_project()
        self.pps = float(PPS_DEFAULT)          # pixels_per_second
        # 工程目录（语音轨读 wav 波形要用绝对路径）。工作台在打开/新建工程时
        # 同步过来；留空则语音 clip 只画色块不画波形。
        self.proj_dir = ""
        # 语音轨开关：用户可能不想让它常驻占一行
        self._voice_track_on = True
        self.ui_scale = 1.0
        self.view_t0 = 0.0                     # 内部视图起点（秒）
        self.follow_playhead = False
        self._t = 0.0                          # 播放头时刻
        # 选择模型：_sels = 有序集合（可多选，框选/Ctrl 加选/Shift 连选），
        # _sel = 主选中（_sels 最后一个）。**保留 _sel 是给既有调用点**：
        # 外层 _on_selection、属性面板、paint 单选描边、测试断言都读它，
        # 单选场景下两者等价，多选时 _sel 仍是"最后操作的那个"。
        self._sels = []
        self._sel = None                       # 选中 clip id
        # ★ v3.11.16：当前选中的**不透明度关键帧** {"clip_id", "t"(ms)}
        # 点时间轴上的圆点会设它（实心显示），属性面板据此编辑该帧的值。
        # 取消选中 clip / 点空白 / 点别的 clip 时清空。
        self.kf_sel = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # ---- 34px 工具条 ----
        # v3.4.7：emoji（✂🗑▶）在部分 Windows 字体配置下渲染成方块或黑白
        # 单色字形，与 Fluent 按钮风格不齐；统一换成 FluentIcon 图标按钮。
        from qfluentwidgets import PushButton, CaptionLabel, FluentIcon
        head = QWidget(self)
        head.setObjectName("clipTlHead")
        head.setStyleSheet("QWidget#clipTlHead{background:%s;}" % C_HEAD_BG.name())
        self._head = head
        hl = QHBoxLayout(head)
        hl.setContentsMargins(8, 0, 8, 0)
        hl.setSpacing(8)

        f_btn = QFont()
        f_btn.setPixelSize(11)
        self.btn_split = PushButton(FluentIcon.CUT, "切分", head)
        self.btn_split.setToolTip("在播放头位置切分选中的 clip")
        self.btn_split.clicked.connect(self.split_selected_at_playhead)
        self.btn_copy = PushButton(FluentIcon.COPY, "复制", head)
        self.btn_copy.setToolTip("复制选中的 clip（Ctrl+C）；右键粘贴（Ctrl+V）到播放头")
        self.btn_copy.clicked.connect(self.copy_selected)
        self.btn_paste = PushButton(FluentIcon.PASTE, "粘贴", head)
        self.btn_paste.setToolTip("把剪贴板里的 clip 粘贴到播放头处（Ctrl+V）")
        self.btn_paste.clicked.connect(self.paste_at_playhead)
        self.btn_delete = PushButton(FluentIcon.DELETE, "删除", head)
        self.btn_delete.setToolTip("删除选中的 clip")
        self.btn_delete.clicked.connect(self.remove_selected)
        self.btn_follow = PushButton(FluentIcon.PLAY, "跟随", head)
        self.btn_follow.setCheckable(True)
        self.btn_follow.setToolTip("播放头移动时自动横向滚动跟随")
        self.btn_follow.toggled.connect(self._on_follow_toggled)
        for b in (self.btn_split, self.btn_copy, self.btn_paste,
                  self.btn_delete, self.btn_follow):
            # v3.8.0（UI 审计 S4）：原来 setFixedHeight(22) 把按钮钉死在 22px，
            # 而 Fluent PushButton 的自然高度是 28px，图标+文字被竖向压扁。
            # 改成最小高度：布局按 sizeHint 给到 28，空间不够时才回落到 22。
            b.setMinimumHeight(22)
            b.setFont(f_btn)
            hl.addWidget(b)

        hl.addSpacing(6)
        self.lbl_pps = CaptionLabel("%.0f px/s" % self.pps, head)
        hl.addWidget(self.lbl_pps)

        hl.addStretch(1)
        # v3.5.2：hint 文案**不能长**——它是最小宽度的隐形推手（实测：
        # 加长到 80 字后 sizeHint 宽从 1100 涨到 1506，把整个窗口撑宽，
        # 连带 clip_timeline_test 的 grab 宽度断言红）。快捷键明细放
        # tooltip，标题行只留最要紧的几个。
        self.hint = CaptionLabel(
            "拖播放头 ｜ 拖 clip 移动 ｜ Ctrl+滚轮缩放 ｜ ←→ 帧 ｜ Del 删除",
            head)
        self.hint.setStyleSheet("color:%s;" % C_TEXT.name())
        self.hint.setToolTip(
            "拖播放头 scrub；拖 clip 移动；拖两端 trim；Ctrl+滚轮缩放；\n"
            "无 Ctrl 滚轮 / 底部滑块 = 横向滚动（内容超视口时出现）；\n"
            "← → = 前后 1 帧；Shift+← → = 前后 1 秒；Home / End = 首尾；\n"
            "Del / Backspace = 删除选中 clip；空格 = 播放/暂停。")
        hl.addWidget(self.hint)

        lay.addWidget(head)

        # ---- 自绘时间区 ----
        self.area = _ClipArea(self)
        lay.addWidget(self.area, 1)

        # ---- v3.5.2：水平滚动条（滑块）----
        # 之前注释写"横向滚动由外层负责"，但工作台里时间轴是直接放在
        # QSplitter 上的，**根本没有外层滚动容器** —— 内容超过视口时
        # 既没有滑块可拖，无 Ctrl 滚轮也滚不动（实测 bug）。
        # 现在面板自带一条水平滚动条：内容宽超过视口宽时出现，
        # 值域 0..(content_width - viewport)，单位像素。
        from PySide6.QtWidgets import QStyle, QStyleFactory
        self.hbar = QScrollBar(Qt.Horizontal, self)
        self.hbar.setStyle(QStyleFactory.create("Fusion"))
        self.hbar.setFixedHeight(HSCROLL_H)
        self.hbar.setRange(0, 0)            # 内容不足时整条隐藏/禁用
        self.hbar.valueChanged.connect(self._on_hscroll)
        lay.addWidget(self.hbar)
        self._hbar_busy = False             # 防递归（程序设置时同步回来）

        head.setFixedHeight(HEAD_H)
        self._update_height()
        # v3.2.1：垂直 Preferred（旧 Fixed 会让 QSplitter 拒绝把空间给时间轴，
        # 上下把手完全拖不动）；理想高度由 sizeHint 提供。
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._sync_buttons()
        # v3.10.3：接收过渡卡片拖放（用户：「拖动到 clip 上应用于这个 clip」）。
        # 必须显式开 —— Qt 的 QWidget 默认 acceptDrops=False，
        # 不开的话 dragEnterEvent 根本不会被调。
        self.setAcceptDrops(True)
        _PANELS.append(self)
        self._apply_theme()

    def _apply_theme(self):
        """重刷跟随主题的 QSS（切主题时由模块级 _refresh_colors 调用）。"""
        try:
            self._head.setStyleSheet(
                "QWidget#clipTlHead{background:%s;}" % C_HEAD_BG.name())
            self.hint.setStyleSheet("color:%s;" % C_TEXT.name())
            # v3.8.0（S3 附带）：5 个头部按钮原用 Fluent 默认文字色，
            # 在深色主题下与深底对比仅 3.13:1（<4.5），显式下发主题正文色。
            _fg = QColor(C_TEXT.name())
            for _b in (self.btn_split, self.btn_copy, self.btn_paste,
                       self.btn_delete, self.btn_follow):
                with contextlib.suppress(Exception):
                    _b.setTextColor(_fg)
                with contextlib.suppress(Exception):
                    _b.setStyleSheet("PushButton{color:%s;}" % _fg.name())
        except Exception:
            pass
        with contextlib.suppress(Exception): self.update()

    # ================= 数据 / 状态 =================
    def set_project(self, proj):
        """存引用不拷贝；重置选择，保留播放头时刻（越界由 set_time 钳）。"""
        if isinstance(proj, dict) and proj.get("type") == VM.PROJECT_TYPE:
            self.proj = proj
        self._sels = []
        self._sel = None
        self.view_t0 = 0.0
        self._sync_buttons()
        self.refresh()

    def set_proj_dir(self, d):
        """工程目录（语音轨读 wav 波形用）。工作台在打开/新建工程时同步。"""
        self.proj_dir = str(d or "")
        self.refresh()

    def set_voice_track_visible(self, on):
        """显示/隐藏语音轨（用户可能不想让它常驻占一行）。"""
        self._voice_track_on = bool(on)
        self.refresh()

    def voice_track_visible(self):
        return bool(getattr(self, "_voice_track_on", True))

    def has_voice(self):
        """当前幕有没有语音（决定菜单项是否可用）。"""
        try:
            return bool(VM.voice_clips(self.proj, getattr(self, "_aid", None)))
        except Exception:
            return False

    def selected_voice_index(self):
        """当前选中的是不是语音 clip；是就返回台词下标，否则 -1。"""
        s = str(self._sel or "")
        if not s.startswith("vc:"):
            return -1
        try:
            return int(s[3:])
        except Exception:
            return -1

    def _voice_index_of(self, clip_id):
        """任意 clip id -> 台词下标（语音 clip）；非语音返回 -1。

        _ClipArea 上有同款（自绘事件用）；面板这侧的 copy/remove 也要用，
        面板不该为这事反向依赖 area。"""
        s = str(clip_id or "")
        if not s.startswith("vc:"):
            return -1
        try:
            return int(s[3:])
        except Exception:
            return -1

    def voice_detach_selected(self, detach=True):
        """把选中的语音 clip 脱离/绑回台词。返回 (ok, msg)。"""
        idx = self.selected_voice_index()
        if idx < 0:
            return False, "先选中一段语音"
        ok, msg, _d = VM.voice_set_detach(
            self.proj, idx, detach,
            aid=getattr(self, "_aid", None))
        if ok:
            self.edit_committed.emit()
            self.refresh()
        return ok, msg

    def set_act(self, aid):
        """F2-L5（v3.5）：切当前幕（多幕工程的幕游标）。

        时间轴只显示**当前幕**的轨道 —— 一幕一条独立时间轴（设计 §2.2）。
        单幕工程（v1）传什么都无影响（act_view 投影回顶层 tracks）。"""
        self._aid = aid
        self._sels = []
        self._sel = None
        self.refresh()

    def _tracks(self):
        """当前幕的轨道列表（v1 = 顶层 tracks，v2 = act_view 投影）。

        **必须走 act_view**：v2 多幕工程顶层没有 tracks，直接
        `proj.get("tracks")` 会拿到空列表 -> 时间轴整个空白。
        act_view 对 v1 返回顶层**原引用**（旧行为全等），对 v2 返回
        该幕的真实 list（写入即生效）。"""
        try:
            base = VM.act_view(self.proj, getattr(self, "_aid", None))["tracks"]
        except Exception:
            base = self.proj.get("tracks")
        if not isinstance(base, list):
            base = []
        # ---- 语音轨：投影到轨道列表末尾（不写进 proj["tracks"]）----
        # 只读投影，不存数据。数据真相在 dialogue[i]["voice"]，
        # 这样「跟台词」永远对齐，不会出现两份真相。
        #
        # v3.8.3（用户：「木件进第四话就卡」）：**加缓存**。
        # 这个方法在 row_h() 里被调用，而 row_h 被 row_geometry/_row_at/
        # _hit_clip 调用 —— 也就是说**鼠标每移动一次**都会走到这里，
        # 重建整个语音片段列表（含逐个读 wav 算波形）。
        # 第 4 话 63 个语音时这是致命的。
        #
        # 缓存键用「便宜且足以反映变化」的三元组：
        #   dialogue 的条数 + 语音总数 + 语音轨显示状态/隐藏状态
        # 任一变化就重建。条款数变化（增删台词）、语音绑定变化、
        # 工程切换（proj id 变）都能覆盖；不追求 100% 精确命中，
        # 只要求"不该变的别重算"。
        if self._show_voice_track():
            try:
                _dlg = self.proj.get("dialogue") or []
                _nv = 0
                for _d in _dlg:
                    if isinstance(_d, dict) and _d.get("voice"):
                        _nv += 1
                ck = (id(self.proj), getattr(self, "_aid", None),
                      len(_dlg), _nv, bool(getattr(self, "_voice_hidden",
                                                   False)))
                cached = getattr(self, "_vcache", None)
                if cached is not None and cached[0] == ck:
                    clips = cached[1]
                else:
                    clips = voice_clips_for_render(
                        self.proj, getattr(self, "_aid", None),
                        getattr(self, "proj_dir", "") or "")
                    self._vcache = (ck, clips)
                if clips:
                    base = base + [{
                        "id": VM.VOICE_TRACK_ID,
                        "kind": "voice",
                        "name": "语音轨",
                        "clips": clips,
                        "voice_projection": True,
                        # 隐藏/静音沿用轨道通用字段
                        "hidden": bool(getattr(self, "_voice_hidden", False)),
                    }]
            except Exception:
                pass
        return base

    def _show_voice_track(self):
        """语音轨是否显示（用户可关掉，避免常驻占一行）。"""
        return bool(getattr(self, "_voice_track_on", True))

    def refresh(self):
        self._update_height()
        self._sync_hbar()           # v3.5.2：内容/视口变化后重算滑块
        self._sync_buttons()
        self.area.update()

    def set_time(self, t):
        self._t = max(0.0, float(t))
        if self.follow_playhead: self.maybe_scroll_to(self._t)
        self.area.update()          # 只 update，量小

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._sync_hbar()           # 视口宽变了，滑块范围/可见性要重算

    def current_time(self):
        return float(self._t)

    def selected_clip_id(self):
        return self._sel

    # ================= 缩放 / 坐标 =================
    def set_pixels_per_second(self, v):
        v = _in(float(v), PPS_MIN, PPS_MAX)
        if abs(v - self.pps) < 1e-9: return
        self.pps = v
        self.lbl_pps.setText("%.0f px/s" % v)
        self.scale_changed.emit(v)
        self._sync_hbar()           # 缩放后内容宽变了，滑块跟着重算
        self.area.update()

    def set_ui_scale(self, s):
        self.ui_scale = _in(float(s), 0.5, 2.0)
        self._update_height()
        self.area.update()

    def scaled_ruler_h(self):
        return max(16, int(round(RULER_H * self.ui_scale)))

    def row_h(self, track):
        h = self._row_h_default(track)
        # v3.2.1：面板可用高度不足时按比例压缩行高（下限 14px），
        # 让 splitter 拖小高度后内容自适应，而不是钉死把手。
        #
        # v3.8.3：**这里原本每次都调 self._tracks()**，而 row_geometry /
        # _row_at / _hit_clip 又对每个 track 各调一次 row_h —— 鼠标一移动
        # 就是 O(轨道数²) 次 _tracks()，每次重建语音投影。
        # 用短生命周期缓存：同一次绘制/命中检测里 tracks 不会变。
        tracks = self._tracks_cached()
        if len(tracks) > 1:
            # v3.5.2：可用高度扣掉水平滚动条（12px），别把它挤进行里
            avail = (self.height() - HEAD_H - self.scaled_ruler_h()
                     - HSCROLL_H - 4)
            total = sum(self._row_h_default(t) for t in tracks)
            if avail > 0 and total > avail: h = max(14, int(round(h * avail / total)))
        return h

    def _tracks_cached(self):
        """row_h 专用的 tracks 缓存（同一次事件处理内复用）。

        只缓存**极短时间**（一次 events 处理），因为 row_h 会被
        row_geometry 对每个轨道各调一次 —— 不缓存就是 O(n²)。
        用 time 做门限而不是 dirty 标记：改动方太多，标记容易漏。
        """
        import time as _t
        now = _t.monotonic()
        c = getattr(self, "_trk_cache", None)
        if c is not None and (now - c[0]) < 0.2:
            return c[1]
        v = self._tracks()
        self._trk_cache = (now, v)
        return v

    def _row_h_default(self, track):
        base = ROW_VIDEO if track.get("kind") == "video" else ROW_AUDIO
        return max(14, int(round(base * self.ui_scale)))

    def edge_grab_px(self):
        return max(4.0, EDGE_GRAB * self.ui_scale)

    def row_geometry(self):
        """[(y0, h, track)] —— y 为 area 坐标（刻度尺下方按序铺行）。"""
        y = self.scaled_ruler_h()
        out = []
        for tr in self._tracks():
            h = self.row_h(tr)
            out.append((y, h, tr))
            y += h
        return out

    def rows_bottom(self):
        g = self.row_geometry()
        return g[-1][0] + g[-1][1] if g else self.scaled_ruler_h()

    def ideal_height(self):
        """全部行按默认（未压缩）行高铺开的理想高度——只作 sizeHint。"""
        return (HEAD_H + self.scaled_ruler_h() + HSCROLL_H
                + sum(self._row_h_default(t)
                      for t in self._tracks()) + 4)

    def sizeHint(self):
        return QSize(600, self.ideal_height())

    def _update_height(self):
        # v3.2.1：高度交给 splitter/用户拖。minimumHeight 只保证
        # 「工具条+刻度尺+滚动条+一行(14px)」可读；不再强制 resize 回
        # 内容高度（旧逻辑把 splitter 把手钉死，时间轴完全拖不动）。
        self.setMinimumHeight(HEAD_H + self.scaled_ruler_h()
                              + HSCROLL_H + 14 + 4)

    def t_to_x(self, t):
        return NAME_W + (float(t) - self.view_t0) * self.pps

    def x_to_t(self, x):
        return (float(x) - NAME_W) / self.pps + self.view_t0

    def content_width(self):
        """外层放滚动容器时建议的面板宽。"""
        return int(NAME_W + (VM.project_duration(
            self.proj, getattr(self, "_aid", None)) + 2.0) * self.pps)

    def zoom_range_seconds(self):
        """当前视口能容纳的秒数。"""
        return max(0.5, (max(1, self.area.width()) - NAME_W) / self.pps)

    def scroll_host(self):
        """兼容保留：横向滚动现在由面板自带的 hbar 负责。"""
        p = self.parentWidget()
        while p is not None:
            if isinstance(p, QAbstractScrollArea): return p
            p = p.parentWidget()
        return None

    # ================= v3.5.2：水平滚动条（滑块） =================
    def _viewport_w(self):
        """视口宽 = 面板宽。未布局（宽度 0/未 show）时退回 sizeHint 宽度，
        否则 hbar 的 span 恒为 0（脱机测试/刚构造时滚不动）。"""
        w = self.width()
        if w < NAME_W + 40: w = max(int(self.sizeHint().width()), NAME_W + 600)
        return w

    def _sync_hbar(self):
        """把 view_t0 / 内容宽同步到滚动条（程序设置，不触发回环）。"""
        bar = getattr(self, "hbar", None)
        if bar is None: return
        cw = self.content_width()
        vw = self._viewport_w()
        span = max(0, cw - vw)
        self._hbar_busy = True
        try:
            bar.setRange(0, span)
            bar.setPageStep(max(1, vw * 3 // 4))
            bar.setSingleStep(max(1, int(self.pps)))     # 一秒一格
            bar.setValue(int(round(self.view_t0 * self.pps)))
            bar.setVisible(span > 0)
        finally:
            self._hbar_busy = False

    def _on_hscroll(self, v):
        """拖滑块 -> view_t0 跟着走。"""
        if getattr(self, "_hbar_busy", False): return
        self.view_t0 = max(0.0, v / max(1e-9, self.pps))
        self.area.update()

    def _hscroll_px(self, dx):
        """滚轮/外部的像素级横向滚动（dx>0 右移）。带值域钳位。"""
        bar = getattr(self, "hbar", None)
        if bar is None: return
        bar.setValue(int(_in(bar.value() + int(dx),
                             bar.minimum(), bar.maximum())))

    def maybe_scroll_to(self, t):
        """把时刻 t 滚进可视区（follow 模式下 set_time 自动调）。

        v3.5.2：走自带 hbar。注意**先算目标 view_t0 再套到滑块**，
        不要反过来用 bar.value() 反推 —— 未布局时 width 为 0，
        hbar 的 max 会被算成 0，反推会把 view_t0 截回原值（滚不动）。"""
        t = max(0.0, float(t))
        bar = getattr(self, "hbar", None)
        if bar is not None:
            vw = self._viewport_w()
            # 可用内容宽 = 面板宽 - 左侧轨道头列（NAME_W）。忘了减它会让
            # 播放头停在视口右侧外（实测：x=1210 > 宽 1100）。
            lane = max(1.0, vw - NAME_W)
            x = self.t_to_x(t)                 # 屏坐标（已含 view_t0）
            new_t0 = self.view_t0
            if x > vw - 40: new_t0 = max(0.0, t - (lane - 40) / self.pps)
            elif x < NAME_W + 40: new_t0 = max(0.0, t - 40 / self.pps)
            # 不越内容末尾（避免滚到空白区）
            max_t0 = max(0.0, (self.content_width() - vw) / self.pps)
            new_t0 = min(new_t0, max_t0)
            if abs(new_t0 - self.view_t0) < 1e-9: return
            self.view_t0 = new_t0
            self._sync_hbar()                  # 滑块跟上（含值域重算）
            self.area.update()
            return
        # 兜底：无 hbar 的旧形态（外部滚动宿主）
        host = self.scroll_host()
        win = self.zoom_range_seconds()
        edge = win * 0.1
        if host is not None and host.width() > 0:
            hb = host.horizontalScrollBar()
            if hb is not None:
                x = self.t_to_x(t)
                if x > hb.value() + host.viewport().width() - 40:
                    hb.setValue(int(x - host.viewport().width() + 40))
                elif x < hb.value() + 40: hb.setValue(max(0, int(x - 40)))
                return
        if t > self.view_t0 + win - edge: self.view_t0 = max(0.0, t - win + edge)
        elif t < self.view_t0 + edge: self.view_t0 = max(0.0, t - edge)
        self.area.update()

    def clip_at_point(self, pt):
        """命中测试（面板坐标 QPoint -> clip dict | None），供外层/测试。"""
        return self.area.hit_clip(float(pt.x()),
                                  float(pt.y()) - self._head.height())

    # ================= v3.10.3：接收过渡卡片拖放 =================
    #
    # 用户需求：「使过渡卡片能够拖动，拖动到 clip 上应用于这个 clip」
    #
    # 落点定位用已有的 clip_at_point()（内部走 area.hit_clip，
    # 已经算好了表头高度偏移，不用重复处理）。
    #
    # 写入的是 **clip 级**字段（clip["fade_in"] / clip["fade_out"]），
    # 导出侧 _fade_of 的取值链第一级就是它 —— 比工程级更具体，优先生效。
    # 所以拖上去之后，这一段就不会再吃工程级 bgm_fade 的值。

    # 与 _TemplateCard.MIME 一致
    FX_MIME = "application/x-muppet-fx"

    def setAcceptDrops(self, on):
        super().setAcceptDrops(on)
        # 子控件也要开，否则拖到 area 上收不到事件
        with __import__("contextlib").suppress(Exception):
            self.area.setAcceptDrops(on)

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasFormat(self.FX_MIME):
            ev.acceptProposedAction()
        else:
            super().dragEnterEvent(ev)

    def dragMoveEvent(self, ev):
        if ev.mimeData().hasFormat(self.FX_MIME):
            ev.acceptProposedAction()
        else:
            super().dragMoveEvent(ev)

    def dropEvent(self, ev):
        """把拖来的过渡应用到落点 clip。

        payload 形如：
            {"kind": "bgm_fade", "which": "fade_in"|"fade_out", "ms": 2000}
        """
        md = ev.mimeData()
        if not md.hasFormat(self.FX_MIME):
            return super().dropEvent(ev)
        try:
            import json as _json
            payload = _json.loads(
                bytes(md.data(self.FX_MIME)).decode("utf-8"))
        except Exception as e:
            print("[拖放] payload 解析失败: %r" % (e,))
            ev.ignore()
            return

        # 落点 clip：优先用面板坐标（更准），拿不到再用 area 坐标
        clip = None
        with __import__("contextlib").suppress(Exception):
            pt = ev.position().toPoint()
            # dropEvent 的坐标是相对**接收控件**的。如果接收方是 area，
            # 要补上表头高度；如果是面板本身，clip_at_point 已经处理了。
            try:
                if ev.position() is not None and self.area is not None:
                    # 先试面板坐标系
                    clip = self.clip_at_point(pt)
            except Exception:
                clip = None
            if clip is None and self.area is not None:
                # 退到 area 坐标：area 的原点不含表头
                clip = self.area.hit_clip(
                    float(pt.x()), float(pt.y()))
        if clip is None:
            ev.ignore()
            return

        ok = self._apply_fx_to_clip(clip, payload)
        if ok:
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def _apply_fx_to_clip(self, clip, payload):
        """把一条过渡写到单个 clip 上。返回是否成功（用于 accept/ignore）。"""
        kind = str((payload or {}).get("kind") or "")

        # ★ v3.11.1：**滤镜**拖到单个 clip 上。
        #
        # 三类（v3.11.21 从两类扩到三类）：
        #   kind == "filter_scene"  -> 只接受背景 clip
        #   kind == "filter_role"   -> 只接受角色 clip
        #   kind == "filter_common" -> **任何 clip 都接受**（通用滤镜：
        #                              高斯模糊、暗角、胶片、故障、柔光）
        #
        # 为什么通用类要单独一个 kind 而不是复用 filter_scene：那些效果
        # 与作用层无关，强行要求「拖到背景」会误导用户以为模糊只能给
        # 背景用。
        #
        # 为什么不做「拖哪都套」的静默降级：滤镜改的是画面观感，如果拖到
        # 错误类型上悄悄生效（或悄悄不生效），用户看到的画面不对却不知道
        # 为什么。这里一律给明确提示。
        if kind in ("filter_scene", "filter_role", "filter_common"):
            _params = payload.get("params")
            if not isinstance(_params, dict) or not _params:
                return False
            _name = str(payload.get("name") or "")
            _tr = self._track_of_clip(clip)
            # 背景判定与导出/工作台同口径（三处必须一致，否则会出现
            # 「拖到某个片段提示成功、导出却按另一层处理」）：
            #   ① 轨名以 BG 开头
            #   ② layout.cover 为真（满幅铺盖语义）
            #   ③ 音频轨永远不是背景
            _sd = (clip or {}).get("source") or {}
            _nm = str((_tr or {}).get("name") or "")
            _nm_u = _nm.upper()
            _lay = (clip or {}).get("layout") or {}
            _is_bg = (_nm_u.startswith("BG")
                      or bool(_lay.get("cover")))
            # 角色判定：FIG 轨或 puppet 源
            _is_fig = (_nm_u.startswith("FIG")
                       or _sd.get("kind") == "puppet")

            if kind == "filter_scene" and not _is_bg:
                with __import__("contextlib").suppress(Exception):
                    from qfluentwidgets import InfoBar, InfoBarPosition
                    InfoBar.warning(
                        "场景滤镜只能用在背景上",
                        "「%s」是场景滤镜，请拖到背景（BG）片段上。"
                        "要给角色调色请用人物滤镜；"
                        "模糊/暗角这类通用效果请用通用滤镜。" % _name,
                        parent=self, position=InfoBarPosition.TOP,
                        duration=4000)
                return False
            if kind == "filter_role" and not _is_fig:
                with __import__("contextlib").suppress(Exception):
                    from qfluentwidgets import InfoBar, InfoBarPosition
                    InfoBar.warning(
                        "人物滤镜只能用在立绘上",
                        "「%s」是人物滤镜，请拖到 FIG（立绘）片段上。"
                        "要给背景调色请用场景滤镜。" % _name,
                        parent=self, position=InfoBarPosition.TOP,
                        duration=4000)
                return False
            # filter_common 不做层校验 —— 任何片段都接受

            # 写工程（走与 UI 一致的校验，非法键丢弃但整体仍写入有效部分）
            try:
                import video_model as _V
                _clean = _V._sanitize_filter(dict(_params))
            except Exception:
                _clean = dict(_params)
            if not _clean:
                return False
            clip["filter"] = dict(_clean)
            _wb = getattr(self, "wb", None)
            if _wb is not None:
                with __import__("contextlib").suppress(Exception):
                    _wb.push_history()
                with __import__("contextlib").suppress(Exception):
                    _wb._after_edit()
            with __import__("contextlib").suppress(Exception):
                self.refresh()
            with __import__("contextlib").suppress(Exception):
                from qfluentwidgets import InfoBar, InfoBarPosition
                InfoBar.success(
                    "已应用%s滤镜" % ("场景" if kind == "filter_scene"
                                     else "角色"),
                    "「%s」（%d 个参数，只作用于这一段）"
                    % (_name, len(_clean)),
                    parent=self, position=InfoBarPosition.TOP,
                    duration=2500)
            return True

        # ★ v3.11.8：人物 clip 的淡入淡出（与 bgm_fade 平行的另一条分支）
        if kind == "fig_fade":
            _which = str(payload.get("which") or "")
            if _which not in ("fade_in", "fade_out"):
                return False
            try:
                _ms = max(0, int(payload.get("ms") or 0))
            except (TypeError, ValueError):
                return False
            # 只允许 FIG / 立绘轨
            _tr = self._track_of_clip(clip)
            _nm = str((_tr or {}).get("name") or "")
            _sd = (clip or {}).get("source") or {}
            _is_fig = (_nm.upper().startswith("FIG")
                       or _sd.get("kind") == "puppet")
            if not _is_fig:
                with __import__("contextlib").suppress(Exception):
                    from qfluentwidgets import InfoBar, InfoBarPosition
                    InfoBar.warning(
                        "只能拖到立绘轨",
                        "人物淡入淡出只对 FIG（立绘）片段生效",
                        parent=self, position=InfoBarPosition.TOP,
                        duration=3000)
                return False
            _key = ("fade_in_ms" if _which == "fade_in"
                    else "fade_out_ms")
            if _ms <= 0:
                clip.pop(_key, None)
            else:
                clip[_key] = int(_ms)
            _wb = getattr(self, "wb", None)
            if _wb is not None:
                with __import__("contextlib").suppress(Exception):
                    _wb.push_history()
                with __import__("contextlib").suppress(Exception):
                    _wb._after_edit()
            with __import__("contextlib").suppress(Exception):
                self.refresh()
            with __import__("contextlib").suppress(Exception):
                from qfluentwidgets import InfoBar, InfoBarPosition
                InfoBar.success(
                    "已应用到该片段",
                    "人物%s %dms（只作用于这一段）" % (
                        "淡入" if _which == "fade_in" else "淡出", _ms),
                    parent=self, position=InfoBarPosition.TOP,
                    duration=2500)
            return True

        if kind != "bgm_fade":
            return False
        which = str(payload.get("which") or "")
        if which not in ("fade_in", "fade_out"):
            return False
        try:
            ms = max(0, int(payload.get("ms") or 0))
        except (TypeError, ValueError):
            return False

        # 只允许 BGM / 音乐轨（与 _fade_of 的 is_bgm 口径一致），
        # 否则配音轨也会被加淡入 —— 那明显不是用户想要的。
        tr = self._track_of_clip(clip)
        nm = str((tr or {}).get("name") or "").upper()
        is_bgm = ("BGM" in nm) or ("音乐" in str((tr or {}).get("name") or ""))
        if not is_bgm:
            with __import__("contextlib").suppress(Exception):
                from qfluentwidgets import InfoBar, InfoBarPosition
                InfoBar.warning(
                    "只能拖到 BGM 轨", "淡入淡出只对 BGM / 音乐轨生效",
                    parent=self, position=InfoBarPosition.TOP, duration=3000)
            return False

        if ms <= 0:
            clip.pop(which, None)          # 0 = 去掉这个 clip 的覆盖
        else:
            clip[which] = int(ms)
        # 走工作台的编辑入口（历史 + 重绘），别绕过 undo
        wb = getattr(self, "wb", None)
        if wb is not None:
            with __import__("contextlib").suppress(Exception):
                wb.push_history()
            with __import__("contextlib").suppress(Exception):
                wb._after_edit()
        with __import__("contextlib").suppress(Exception):
            self.refresh()
        with __import__("contextlib").suppress(Exception):
            from qfluentwidgets import InfoBar, InfoBarPosition
            InfoBar.success(
                "已应用到该片段",
                "%s %dms（只作用于这一段）" % (
                    "淡入" if which == "fade_in" else "淡出", ms),
                parent=self, position=InfoBarPosition.TOP, duration=2500)
        return True

    def _track_of_clip(self, clip):
        """这个 clip 属于哪条轨（遍历当前工程的轨道）。"""
        cid = (clip or {}).get("id")
        if cid is None:
            return None
        with __import__("contextlib").suppress(Exception):
            for tr in self._tracks():
                for c in (tr.get("clips") or []):
                    if c is clip or c.get("id") == cid:
                        return tr
        return None

    # ================= 选择 =================
    def _set_sel(self, cid, emit=True):
        """单选入口（点 clip / 外部调用）。多选集合跟着重置为这一个。"""
        self._sels = [] if cid is None else [cid]
        self._apply_sel(cid, emit)

    def _apply_sel(self, cid, emit=True):
        if self._sel == cid and list(self._sels) == ([] if cid is None else [cid]):
            return
        self._sel = cid
        # ★ v3.11.16：`_set_sel` 不走 set_selection（那条路径已在
        # set_selection 里处理），这里补一次关键帧选中清理。
        if self.kf_sel is not None and (
                cid is None or self.kf_sel.get("clip_id") != cid):
            self.kf_sel = None
            with __import__("contextlib").suppress(Exception):
                self.kf_selected.emit("", -1.0)
        self._sync_buttons()
        if emit: self.selection_changed.emit(cid)
        self.area.update()

    def set_selection(self, ids, primary=None, emit=True):
        """批量设置多选集合。primary 缺省取最后一个（= 主选中）。"""
        seen, out = set(), []
        for i in (ids or ()):
            if i is not None and i not in seen:
                seen.add(i)
                out.append(i)
        prim = primary if primary is not None else (out[-1] if out else None)
        # 框选每挪一像素都会回调这里；集合没变就不发信号（否则外层
        # 属性面板每秒被刷几十次，还会往 selection_changed 灌重复事件）
        if out == self._sels and prim == self._sel: return
        self._sels = out
        self._sel = prim
        # ★ v3.11.16：换选中对象 / 取消选中 -> 关键帧选中作废
        # （否则属性面板还标着上一个 clip 的实心点，滑块改的却是新 clip）
        if self.kf_sel is not None and (
                not out or self.kf_sel.get("clip_id") not in out):
            self.kf_sel = None
            with __import__("contextlib").suppress(Exception):
                self.kf_selected.emit("", -1.0)
        self._sync_buttons()
        if emit: self.selection_changed.emit(self._sel)
        self.area.update()

    def selected_clip_ids(self):
        """多选集合（顺序稳定）。单选调用点继续用 selected_clip_id()。"""
        return list(self._sels)

    def _toggle_sel(self, cid):
        """Ctrl+点：加选/去选。"""
        if cid in self._sels:
            self._sels = [i for i in self._sels if i != cid]
            prim = self._sels[-1] if self._sels else None
        else:
            self._sels = self._sels + [cid]
            prim = cid
        self.set_selection(self._sels, prim)

    def _select_range(self, cid):
        """Shift+点：连选。

        **同轨**时取时间区间内该轨全部 clip（剪映/PR 口径，最符合直觉）；
        主选中与被点 clip **不同轨**时只收这两个端点——跨轨按时间扫会
        莫名其妙捞进别的轨，用户很难预期。"""
        tr_c, c_t = VM.find_clip(self.proj, cid)
        if not self._sel or cid is None or cid == self._sel or c_t is None:
            self._set_sel(cid)
            return
        a = self._clip_start(self._sel)
        b = float(c_t["start"])
        lo, hi = (a, b) if a <= b else (b, a)
        tr_p, _c = VM.find_clip(self.proj, self._sel)
        if tr_p is not None and tr_p.get("id") == tr_c.get("id"):
            ids = [c["id"] for c in tr_c["clips"]
                   if lo - 1e-9 <= float(c["start"]) <= hi + 1e-9]
        else: ids = [self._sel, cid]
        if not ids:
            self._set_sel(cid)
            return
        self.set_selection(ids, cid)

    def _clip_start(self, cid):
        tr, c = VM.find_clip(self.proj, cid)
        return float(c["start"]) if c else 0.0

    def _sync_buttons(self):
        has = bool(self._sels) or self._sel is not None
        self.btn_split.setEnabled(has)
        self.btn_copy.setEnabled(has)
        self.btn_paste.setEnabled(bool(self._clipboard))
        self.btn_delete.setEnabled(has)

    # ================= 模型操作（全部走 video_model） =================
    def _selected_clip(self):
        if not self._sel: return None
        tr, c = VM.find_clip(self.proj, self._sel)
        return c

    def split_selected_at_playhead(self):
        """[✂] / 外部调用：在播放头处切分**所有**选中 clip。

        多选时逐个切（框选一批再切一刀是常见剪映用法）；任一成功只发
        **一次** edit_committed（外层据此 push 一条历史，撤销才能一步回到
        切分前 —— 每个 clip 发一次会把一次操作拆成 N 条历史）。
        失败（太短/锁定/越界）静默跳过，与单选语义一致。"""
        ids = self._sels or ([self._sel] if self._sel else [])
        if not ids: return False
        n = 0
        for cid in ids:
            ok, _msg, _rid = VM.split_clip(self.proj, cid, self._t)
            if ok: n += 1
        if n:
            self.edit_committed.emit()
            self.refresh()
        return bool(n)

    def remove_selected(self):
        """[🗑] / Delete：删除选中 clip（多选成组删），失败（锁定等）静默。"""
        ids = self._sels or ([self._sel] if self._sel else [])
        if not ids: return False
        # 语音 clip 不在 tracks 里（dialogue 投影），分流到 voice_remove
        vids = [self._voice_index_of(i) for i in ids]
        vidx = [v for v in vids if v >= 0]
        rest = [i for i, v in zip(ids, vids) if v < 0]
        ok = False
        if rest:
            ok2, _msg = VM.remove_clips(self.proj, rest)
            ok = ok or ok2
        for vi in vidx:
            ok3, _m3 = VM.voice_remove(self.proj, vi,
                                       aid=getattr(self, "_aid", None))
            ok = ok or ok3
        if ok:
            self._set_sel(None)
            self.edit_committed.emit()
            self.refresh()
        return ok

    # ================= 复制 / 粘贴 =================
    def copy_selected(self):
        """Ctrl+C / [复制]：选中 clip 进剪贴板（深拷贝快照）。

        语音 clip 记台词下标（粘贴 = 引用同一段配音）；普通 clip 记
        clip dict 深拷贝（粘贴 = 新 id 新实例）。"""
        ids = self._sels or ([self._sel] if self._sel else [])
        if not ids: return False
        items = []
        for cid in ids:
            vi = self._voice_index_of(cid)
            if vi >= 0:
                items.append({"kind": "voice", "index": vi})
                continue
            tr, c = VM.find_clip(self.proj, cid)
            if c is None: continue
            items.append({"kind": "clip", "data": copy.deepcopy(c),
                          "_src_track_id": tr.get("id") if tr else None})
        if not items: return False
        self._clipboard = items
        self._sync_buttons()
        return True

    def _paste_target_track(self, kind):
        """粘贴落轨：剪贴板片段的源轨还活着就落到源轨（保持轨道语义），
        否则找同 kind 的第一条可用轨；都没有则自动建一条。"""
        tracks = self._tracks()
        # 语音轨投影不可作为落轨目标
        real = [t for t in tracks if not t.get("voice_projection")]
        for t in real:
            if t.get("id") == kind.get("_src_track_id"):
                return t
        for t in real:
            if t.get("kind") == kind.get("kind"): return t
        return real[0] if real else None

    def paste_at_playhead(self, delta=None):
        """Ctrl+V / [粘贴]：把剪贴板内容放到播放头处（错位 0.15s/条）。

        clip：深拷贝 -> 新 id -> 落到同 kind 轨（找不到就自动建）；
        语音：把该段配音挂到播放头（走 voice_move 的 detach 语义，
        不复制音频文件——同一段配音贴多份没有意义）。
        多条依次右移，避免全部叠在同一起点互相判撞。"""
        if not self._clipboard:
            return False
        t0 = max(0.0, float(self._t))
        n_clip = 0
        n_voice = 0
        msgs = []
        aid = getattr(self, "_aid", None)
        for k, item in enumerate(self._clipboard):
            if item.get("kind") == "voice":
                vi = item.get("index")
                view = VM.act_view(self.proj, aid)
                dl = view.get("dialogue") or []
                if not isinstance(dl, list) or not (0 <= vi < len(dl)):
                    continue
                it = dl[vi]
                v = it.get("voice")
                if not isinstance(v, dict) or not v.get("path"):
                    continue
                t = round(t0 + k * 0.15, 3)
                # 已脱离 -> 直接挪 t；未脱离 -> 先脱离再落到目标时刻
                # （未脱离时 voice_move 改的是台词本身，会把原台词拖走）
                if v.get("detach") is not True:
                    ok1, _m1, _d = VM.voice_set_detach(
                        self.proj, vi, True, t=t, aid=aid)
                    if not ok1: continue
                ok2, m2, _d = VM.voice_move(self.proj, vi, t, aid=aid)
                if ok2:
                    n_voice += 1
                    msgs.append(m2)
                continue
            src = item.get("data")
            if not isinstance(src, dict): continue
            tr = self._paste_target_track({
                "kind": (src.get("source") or {}).get("kind"),
                "_src_track_id": item.get("_src_track_id")})
            if tr is None:
                okc, mc, tid = VM.add_track(
                    self.proj, "video" if (src.get("source") or {}).get(
                        "kind") in ("video", "image", "puppet") else "audio",
                    None, aid=aid)
                if not okc:
                    continue
                tr = VM.find_track(self.proj, tid, aid)
            if tr is None or tr.get("voice_projection"): continue
            t = round(t0 + k * 0.15, 3)
            # 粘贴落点被占 -> 顺延到该轨末尾（比静默失败友好）
            if VM._clash(self.proj, tr, t, float(src.get("dur") or 0.0)):
                t = VM.project_duration(self.proj, aid)
            # add_clip 用 clip["start"] 判撞与落数据 —— 落点必须写回副本
            data = copy.deepcopy(src)
            data["start"] = t
            data["src_in"] = round(max(0.0, float(data.get("src_in") or 0.0)), 3)
            ok, msg = VM.add_clip(self.proj, tr["id"], data, aid=aid)
            if ok:
                n_clip += 1
                msgs.append(msg)
        if n_clip or n_voice:
            self.edit_committed.emit()
            self.refresh()
        return True if (n_clip or n_voice) else False

    def select_all(self):
        """Ctrl+A：选中当前幕全部可见轨的 clip（隐藏轨排除）。"""
        ids = [c["id"] for tr in self._tracks() if not tr.get("hidden")
               for c in tr["clips"]]
        if not ids: return False
        self.set_selection(ids, ids[-1] if ids else None)
        return True

    def _on_follow_toggled(self, checked):
        self.follow_playhead = bool(checked)
        if self.follow_playhead: self.maybe_scroll_to(self._t)

    # ================= 轨道级操作 =================
    def duplicate_track(self, track_id):
        """复制整条轨道（右键轨道头 -> 复制轨道）。"""
        ok, msg, _tid = VM.duplicate_track(
            self.proj, track_id, aid=getattr(self, "_aid", None))
        if ok:
            self.edit_committed.emit()
            self.refresh()
        return ok, msg

    def remove_track(self, track_id):
        """删除整条轨道（右键轨道头 -> 删除轨道）。"""
        ok, msg = VM.remove_track(
            self.proj, track_id, aid=getattr(self, "_aid", None))
        if ok:
            # 删掉的轨上若有选中 clip，清掉选择
            tr = VM.find_track(self.proj, track_id)
            if tr is None and self._sel:
                tr2, _c = VM.find_clip(self.proj, self._sel)
                if tr2 is None:
                    self._set_sel(None)
            self.edit_committed.emit()
            self.refresh()
        return ok, msg

    def voice_delete_selected(self):
        """删除选中的语音段（台词保留）。"""
        idx = self.selected_voice_index()
        if idx < 0:
            return False, "先选中一段语音"
        ok, msg = VM.voice_remove(self.proj, idx,
                                  aid=getattr(self, "_aid", None))
        if ok:
            self._set_sel(None)
            self.edit_committed.emit()
            self.refresh()
        return ok, msg

    def move_track(self, track_id, delta):
        """上移/下移轨道叠放顺序（delta=-1 靠底层 / +1 靠顶层）。"""
        ok, msg, _ni = VM.move_track(
            self.proj, track_id, delta=delta, aid=getattr(self, "_aid", None))
        if ok:
            self.edit_committed.emit()
            self.refresh()
        return ok, msg

    def voice_toggle_mute_selected(self):
        """切换选中语音段的静音口型状态（仅动嘴不出声）。"""
        idx = self.selected_voice_index()
        if idx < 0:
            return False, "先选中一段语音"
        aid = getattr(self, "_aid", None)
        dl = VM.act_view(self.proj, aid).get("dialogue") or []
        cur = False
        if 0 <= idx < len(dl) and isinstance(dl[idx].get("voice"), dict):
            cur = bool(dl[idx]["voice"].get("mute") is True)
        ok, msg = VM.voice_set_mute(self.proj, idx, not cur, aid=aid)
        if ok:
            self.edit_committed.emit()
            self.refresh()
        return ok, msg

    def clear_selected_fades(self):
        """清除选中片段上的淡入淡出设置（alpha_keyframes / fade_in_ms / fade_out_ms）。"""
        cid = self._sel
        if not cid:
            return False, "先选中一个片段"
        ok, msg = VM.clear_clip_fades(
            self.proj, cid, aid=getattr(self, "_aid", None))
        if ok:
            self.edit_committed.emit()
            self.refresh()
        return ok, msg

    def snap_guide_x(self):
        """当前吸附辅助线 x（area 坐标），无则 None。"""
        d = getattr(self.area, "_drag", None)
        return d.get("snap_x") if d else None

    # ================= 键盘 =================
    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.remove_selected()
            ev.accept()
            return
        if ev.key() == Qt.Key_A and ev.modifiers() & Qt.ControlModifier:
            self.select_all()           # Ctrl+A：全选当前幕可见 clip
            ev.accept()
            return
        if ev.key() == Qt.Key_C and ev.modifiers() & Qt.ControlModifier:
            self.copy_selected()        # Ctrl+C：复制选中 clip
            ev.accept()
            return
        if ev.key() == Qt.Key_V and ev.modifiers() & Qt.ControlModifier:
            self.paste_at_playhead()    # Ctrl+V：粘贴到播放头
            ev.accept()
            return
        super().keyPressEvent(ev)


class _ClipArea(QWidget):
    """自绘时间区：刻度尺 + 轨道行（头列 + lane）+ clip + 播放头 + 辅助线。"""

    EDGE_MOVE = "move"
    EDGE_START = "trim_start"
    EDGE_END = "trim_end"

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self._drag = None                # 拖拽状态 dict
        self._scrub = False
        # 框选状态：{"x0","y0","x1","y1","active","add"}。
        # **按下时不 active**：空白处按下后若没移动就松手，按老语义
        # 走「取消选中 + scrub 播放头」（测试 3d/11f/17a 锁的就是这个）；
        # 移动超过阈值才升级为框选。
        self._marquee = None
        # v3.4.7：头列眼睛/锁按钮 hover 反馈（"eye"/"lock"，None=无）
        self._hover_icon = None
        self._hover_row = None           # (y0, h) hover 所在行
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(60)

    # ---------------- 几何 ----------------
    def t_to_x(self, t):
        return self.panel.t_to_x(t)

    def x_to_t(self, x):
        return self.panel.x_to_t(x)

    def _row_at(self, y):
        """(track, y0, h) 或 None（刻度尺/行以下）。"""
        if y < self.panel.scaled_ruler_h(): return None
        for y0, h, tr in self.panel.row_geometry():
            if y0 <= y < y0 + h: return tr, y0, h
        return None

    def _icon_rects(self, y0, h):
        """头列 👁 / 🔒 命中矩形。"""
        x = NAME_W - 2 * EYE_W
        return (QRectF(x, y0, EYE_W, h), QRectF(x + EYE_W, y0, EYE_W, h))

    def _hover_at(self, x, y):
        """悬停点落在哪个头列按钮上 -> ("eye"/"lock", (y0,h))；无则 (None,None)。"""
        if x >= NAME_W: return None, None
        row = self._row_at(y)
        if row is None: return None, None
        tr, y0, h = row
        r_eye, r_lock = self._icon_rects(y0, h)
        if r_eye.contains(QPointF(x, y)): return "eye", (y0, h)
        if r_lock.contains(QPointF(x, y)): return "lock", (y0, h)
        return None, None

    def leaveEvent(self, ev):
        self._hover_icon = None
        self._hover_row = None
        self.update()
        super().leaveEvent(ev)

    def _hit_clip(self, x, y):
        """命中 clip（不筛 hidden/locked）-> (track, clip, zone) 或 None。"""
        row = self._row_at(y)
        if row is None: return None
        tr, y0, h = row
        if x < NAME_W: return None
        for c in tr["clips"]:
            cx0 = self.t_to_x(c["start"])
            cx1 = cx0 + c["dur"] * self.panel.pps
            if cx0 - 1.0 <= x <= cx1 + 1.0:
                eg = self.panel.edge_grab_px()
                if x <= cx0 + eg: zone = self.EDGE_START
                elif x >= cx1 - eg: zone = self.EDGE_END
                else: zone = self.EDGE_MOVE
                return tr, c, zone
        return None

    def hit_clip(self, x, y):
        """供外层/测试：只返回 clip dict 或 None。"""
        h = self._hit_clip(x, y)
        return h[1] if h else None

    # ---------------- 不透明度关键帧选中（v3.11.16） ----------------
    def _select_alpha_kf(self, c, t_ms):
        """选中某个不透明度关键帧：置 kf_sel + 播放头跳到该帧。

        为什么要挪播放头：属性面板的滑块读的是「播放头处采样值」
        （`_refresh_alpha_ui` -> `alpha_at(c, tl)`）。不挪过去的话，
        用户点了第 5 秒的圆点，滑块显示的却是播放头（比如第 1 秒）的值，
        拖动滑块就会改错帧。挪过去之后「看到的值 = 正在编辑的帧」。
        """
        cid = (c or {}).get("id")
        try:
            t_ms = float(t_ms)
            st = float(c.get("start") or 0.0)
        except (TypeError, ValueError):
            return
        self.panel.kf_sel = {"clip_id": cid, "t": t_ms}
        # 播放头跳过去（绝对时间 = clip 起点 + 帧相对毫秒/1000）
        #
        # ★ 必须**同时**设面板自己的 _t 并 seeked 发信号：
        #   · `seeked` 是给外层的（工作台会 seek 到 stage/预览），
        #     但外层不一定连了（无工作台的场景 / 测试）
        #   · 面板自己画播放头用的是 `self._t`
        # 只发信号的话，面板里的播放头**没动** —— 实测就是这个原因导致
        # 「点了圆点播放头还在 0」。
        _t_abs = round(st + t_ms / 1000.0, 3)
        with __import__("contextlib").suppress(Exception):
            self.panel.set_time(_t_abs)
        with __import__("contextlib").suppress(Exception):
            self.panel.seeked.emit(_t_abs)
        self.update()
        # 通知外层刷新属性面板（让它按新播放头重新读值）
        with __import__("contextlib").suppress(Exception):
            self.panel.kf_selected.emit(cid or "", t_ms)

    def clear_alpha_kf_sel(self):
        """取消关键帧选中（点空白/换选别的 clip 时调）。"""
        if self.panel.kf_sel is not None:
            self.panel.kf_sel = None
            self.update()
            with __import__("contextlib").suppress(Exception):
                self.panel.kf_selected.emit("", -1.0)

    def alpha_kf_at(self, x, y):
        """供测试/外部：命中圆点 -> (clip_id, t_ms) 或 None。"""
        r = self._alpha_kf_hit(x, y)
        return ((r[0].get("id"), r[1]) if r else None)

    def _voice_index_of(self, clip_id):
        """vc:<台词下标> -> 下标；不是语音 clip 返回 -1。"""
        s = str(clip_id or "")
        if not s.startswith("vc:"):
            return -1
        try:
            return int(s[3:])
        except Exception:
            return -1

    def _move_one(self, proj, clip_id, new_t, aid=None, obj=None):
        """移动一个 clip：语音轨走 voice_move，其余走 move_clip。

        语音 clip 不在 proj["tracks"] 里（是 dialogue 的投影），所以
        move_clip 找不到它。这里分流到 voice_move —— 它也负责「未脱离时
        改台词本身」的语义，外面不用管。

        v3.11.13：`obj` 传入 clip 对象，按身份定位（id 重复时不错移）。
        """
        idx = self._voice_index_of(clip_id)
        if idx >= 0:
            return VM.voice_move(
                proj, idx, new_t,
                aid if aid is not None else getattr(self, "_aid", None))
        return VM.move_clip(proj, clip_id, new_t, obj=obj)

    def _preview_geom(self, c):
        """拖拽中：返回该 clip 的预览 (start, dur)；否则返回实际数据。"""
        d = self._drag
        if d is None or not d.get("moved"): return float(c["start"]), float(c["dur"])
        # 成组拖动：组内成员整体平移同一个 delta（dur 不变）
        if d.get("group") and c["id"] in d["group"]:
            s0, dur0 = d["group"][c["id"]]
            return s0 + d["delta"], dur0
        if d.get("pv") is None or d["id"] != c["id"]:
            return float(c["start"]), float(c["dur"])
        if d["kind"] == self.EDGE_MOVE: return d["pv"], d["dur0"]
        if d["kind"] == self.EDGE_START:
            end = d["start0"] + d["dur0"]
            return d["pv"], max(0.05, end - d["pv"])
        return d["start0"], max(0.05, d["pv"] - d["start0"])

    # ---------------- 事件 ----------------
    def mousePressEvent(self, ev):
        if ev.button() != Qt.LeftButton: return
        if self._drag is not None or self._scrub: self._finish_drag()
        self._marquee = None            # 新按下作废上一发挂起的空白点击
        x, y = ev.position().x(), ev.position().y()
        ruler_h = self.panel.scaled_ruler_h()

        # 刻度尺：scrub
        if y < ruler_h:
            if x >= NAME_W: self._begin_scrub(x)
            return

        # 头列：👁 / 🔒
        if x < NAME_W:
            row = self._row_at(y)
            if row is None: return
            tr, y0, h = row
            r_eye, r_lock = self._icon_rects(y0, h)
            if r_eye.contains(QPointF(x, y)):
                tr["hidden"] = not tr.get("hidden", False)
                self.panel.track_flags_changed.emit(tr["id"])
                self.panel.refresh()
            elif r_lock.contains(QPointF(x, y)):
                tr["locked"] = not tr.get("locked", False)
                self.panel.track_flags_changed.emit(tr["id"])
                self.panel.refresh()
            return

        hit = self._hit_clip(x, y)
        if hit is None:
            # 空白（含行以下）：**先挂起**，不立刻取消/scrub。
            # 没移动就松手 -> 老语义（取消选中 + scrub 播放头）；
            # 移动超阈值 -> 升级为框选。隐藏轨整行完全不可交互。
            row = self._row_at(y)
            if row is not None and row[0].get("hidden"): return
            self._marquee = {"x0": x, "y0": y, "x1": x, "y1": y,
                             "active": False,
                             "add": bool(ev.modifiers() & Qt.ControlModifier)}
            return
        tr, c, zone = hit
        if tr.get("hidden"): return                       # 隐藏轨不可交互
        mods = ev.modifiers()
        if mods & Qt.ControlModifier:
            self.panel._toggle_sel(c["id"])   # 加选/去选，不进拖拽
            return
        if mods & Qt.ShiftModifier:
            self.panel._select_range(c["id"])
            return

        # ★ v3.11.16：**关键帧圆点优先于拖动**。
        #
        # 圆点落在 clip 的 EDGE_MOVE 区域中间，若不先判就会变成「按下开始
        # 拖 clip」——用户点一下圆点就把 clip 挪了。所以先命中圆点：
        #   · 选中该 clip（属性面板要显示它）
        #   · 记住选中的是哪个关键帧 -> 实心显示
        #   · 播放头跳到该关键帧时刻（属性面板的滑块立刻反映它的值）
        # 命中后 **不进拖拽**（_drag 保持 None），松手也不会移动 clip。
        _kf = self._alpha_kf_hit(x, y)
        if _kf is not None:
            _kfc, _kft = _kf
            self.panel._set_sel(_kfc["id"])
            self._select_alpha_kf(_kfc, _kft)
            return

        if c["id"] in self.panel._sels and len(self.panel._sels) > 1:
            # 组内点击（未按修饰键）：保持整组选中可成组拖，但把被点的
            # 提为主选中 -> 属性面板跟着显示它（剪映/PR 一致）
            self.panel.set_selection(self.panel._sels, c["id"])
        else: self.panel._set_sel(c["id"])
        if tr.get("locked"): return                       # 锁定轨：可选中，不可拖/trim
        grp = {}
        if zone == self.EDGE_MOVE and len(self.panel._sels) > 1 \
                and c["id"] in self.panel._sels:
            # 成组拖动：只收**可动**成员（锁定轨/隐藏轨的留在原地）
            for cid in self.panel._sels:
                t2, c2 = VM.find_clip(self.panel.proj, cid)
                if c2 is None or t2.get("locked") or t2.get("hidden"): continue
                grp[cid] = (float(c2["start"]), float(c2["dur"]))
        self._drag = {
            "kind": zone, "id": c["id"], "c": c,
            "x0px": x, "t0": self.x_to_t(x),
            "start0": float(c["start"]), "dur0": float(c["dur"]),
            "pv": None, "snap_x": None, "moved": False,
            "group": grp,
        }

    def _begin_scrub(self, x):
        self._scrub = True
        self.panel.seeked.emit(self._scrub_t(x))
        self.panel.area.update()

    def _marquee_select(self, mods):
        """框选命中：矩形与 clip 矩形**相交**即选中（剪映/PR 口径，
        比"完全包含"好用——长 clip 拖一小段也能捞进来）。
        Ctrl 按住 = 并集（在已有选择上追加），否则整盘替换。"""
        mq = self._marquee
        rx0, rx1 = sorted((mq["x0"], mq["x1"]))
        ry0, ry1 = sorted((mq["y0"], mq["y1"]))
        hit_ids = []
        for y0, rh, tr in self.panel.row_geometry():
            if tr.get("hidden"): continue
            if ry1 < y0 or ry0 > y0 + rh:      # 矩形没盖到这一行
                continue
            for c in tr["clips"]:
                cx0 = self.t_to_x(c["start"])
                cx1 = cx0 + float(c["dur"]) * self.panel.pps
                if cx1 >= rx0 and cx0 <= rx1: hit_ids.append(c["id"])
        if mods & Qt.ControlModifier:
            merged = list(self.panel._sels)
            for i in hit_ids:
                if i not in merged: merged.append(i)
            self.panel.set_selection(merged,
                                     hit_ids[-1] if hit_ids else
                                     (merged[-1] if merged else None))
        else:
            self.panel.set_selection(hit_ids,
                                     hit_ids[-1] if hit_ids else None)

    def _edge_autoscroll(self, x):
        """v3.5.2：拖拽/scrub 中光标贴左右缘 -> 内容自动横向滚。

        返回 True 表示滚了（调用方随后基于新 view_t0 重算时刻）。"""
        w = self.width()
        edge = 24
        if x >= w - edge:
            self.panel._hscroll_px(12)
            return True
        if x <= NAME_W + edge:
            self.panel._hscroll_px(-12)
            return True
        return False

    def _scrub_t(self, x):
        return round(max(0.0, self.x_to_t(x)), 2)   # 吸附到 0.01

    def mouseMoveEvent(self, ev):
        x, y = ev.position().x(), ev.position().y()
        mq = self._marquee
        if mq is not None and self._drag is None and not self._scrub:
            if not mq["active"] and (abs(x - mq["x0"]) > DRAG_THRESHOLD
                                     or abs(y - mq["y0"]) > DRAG_THRESHOLD):
                mq["active"] = True      # 升级为框选（此前的 scrub 挂起作废）
            if mq["active"]:
                self._edge_autoscroll(x)
                mq["x1"], mq["y1"] = x, y
                self._marquee_select(ev.modifiers())
                self.update()
            return
        d = self._drag
        if d is not None:
            if not d["moved"] and abs(x - d["x0px"]) > DRAG_THRESHOLD: d["moved"] = True
            if d["moved"]:
                # v3.5.2：贴边自动横滚（光标在左/右缘时内容跟着走，
                # 否则拖超出视口的 clip 根本看不见 -> 必须有滑块+自动滚）
                self._edge_autoscroll(x)
                self._update_preview(d, x)
            return
        if self._scrub:
            self._edge_autoscroll(x)
            self.panel.seeked.emit(self._scrub_t(x))
            self.update()
            return
        # v3.4.7：头列按钮 hover 反馈（眼睛/锁高亮）
        key, row = self._hover_at(x, y)
        if key != self._hover_icon or row != self._hover_row:
            self._hover_icon = key
            self._hover_row = row
            self.update()
        # 悬停光标
        hit = self._hit_clip(x, y)
        # ★ v3.11.16：悬停在关键帧圆点上 -> 手型（提示可点）
        if hit is not None and self._alpha_kf_hit(x, y) is not None:
            self.setCursor(Qt.PointingHandCursor)
        elif hit is not None and not hit[0].get("hidden") and not hit[0].get("locked") \
                and hit[2] in (self.EDGE_START, self.EDGE_END):
            self.setCursor(Qt.SizeHorCursor)
        elif hit is not None and not hit[0].get("hidden"):
            self.setCursor(Qt.PointingHandCursor)
        else: self.unsetCursor()

    def _update_preview(self, d, x):
        p = self.panel
        dt = p.x_to_t(x) - d["t0"]
        if d.get("group"):
            # 成组移动：吸附整组的**公共位移 delta**，而不是逐条各自吸附
            # （逐条吸会把组内相对间距打散，用户摆好的错位就没了）。
            # 候选吸点 = 组内每个成员的左/右边界，delta 取使其中某个边界
            # 落到组外吸点上的最小调整量。
            ids = set(d["group"])
            pts = VM.snap_points_multi(p.proj, exclude_ids=ids)
            raw = dt
            best, bd = raw, SNAP_EPS
            for cid, (s0, du0) in d["group"].items():
                for edge in (s0 + raw, s0 + raw + du0):
                    for q in pts:
                        cand = raw + (q - edge)
                        if abs(cand - raw) <= bd: best, bd = cand, abs(cand - raw)
            best = round(best, 3)
            d["delta"] = best
            d["pv"] = round(max(0.0, d["start0"] + best), 3)
            d["snap_x"] = None
            if bd <= SNAP_EPS:
                for cid, (s0, du0) in d["group"].items():
                    for q in pts:
                        if abs((s0 + best) - q) <= 1e-6:
                            d["snap_x"] = p.t_to_x(q)
                            break
                    if d["snap_x"] is not None: break
            self.update()
            return
        pts = VM.snap_points(p.proj, exclude_id=d["id"])
        if d["kind"] == self.EDGE_MOVE:
            raw = d["start0"] + dt
            a = VM.snap_time(pts, raw)
            b = VM.snap_time(pts, raw + d["dur0"]) - d["dur0"]

            # ★ v3.11.11：**吸附候选必须不重叠**
            #
            # 用户报：「拖动 clip 和前面 clip 重合时，会贴在前方 clip 的末尾，
            #          而不是拖动失败」。
            #
            # 原因：snap_points 含前方 clip 的结束时刻；往前拖时 raw 常离它
            # 很近 -> 被吸过去 -> 视觉上「贴上去」。而数据层 move_clip 会
            # 正确判重叠失败，于是变成「贴住再弹回」，体验很怪。
            #
            # 修法：吸附前先校验该位置是否与别的 clip 重叠；
            #       重叠的候选作废（退回 raw），让 clip 跟着鼠标走。
            _tr_d = p._track_of_clip(d.get("c")) if hasattr(
                p, "_track_of_clip") else None
            if _tr_d is None:
                with __import__("contextlib").suppress(Exception):
                    _tr_d, _c_d = VM.find_clip(p.proj, d["id"])
            _dur_d = float(d.get("dur0") or 0.0)
            _self_c = d.get("c")

            def _is_self(c):
                """这个 clip 是不是**正在拖的那个**。

                ★ v3.11.13：**必须优先按对象身份排除，不能只按 id**。

                原写法用 `VM._clash(..., exclude_id=d["id"])`，它按 id
                跳过。但 clip id 是可能重复的：手改工程、旧版本写入、
                任何绕过 add_clip 直接 append 的路径都会造出重名 id
                （实测：两次 `VM.new_clip()` 默认 id 都是 "c1"）。
                重名时 exclude_id 会把**别的 clip 一起排除**，
                重叠检查恒为合法 -> 磁吸钳制静默失效，
                表现为「往前拖直接穿过前方 clip」。
                """
                if _self_c is not None:
                    # 有身份可比就只认身份：宁可漏排除自己（会误判重叠、
                    # 少钳一次），也不要误排除别人（钳制彻底失灵）。
                    return c is _self_c
                return c.get("id") == d["id"]

            def _clash_at(pos):
                """pos 处放本 clip 时的冲突 clip（None=放得下）。

                自己按身份排除，不复用 VM._clash 的 exclude_id
                （原因见 _is_self）。重叠判定与 video_model._overlap 同式。
                """
                if _tr_d is None:
                    return None
                try:
                    lo = float(pos)
                    hi = lo + _dur_d
                    eps = VM.EPS
                    for _c in (_tr_d.get("clips") or []):
                        if _is_self(_c):
                            continue
                        c0 = float(_c.get("start") or 0.0)
                        c1 = c0 + float(_c.get("dur") or 0.0)
                        if lo + eps < c1 - eps and c0 + eps < hi - eps:
                            return _c
                except Exception:
                    return None
                return None

            def _ok_pos(pos):
                """pos 处放这个 clip 是否不重叠。"""
                return _clash_at(pos) is None

            # ★ v3.11.12（用户明确要求）：**重叠时磁吸到最近合法位置**
            #
            # 用户原话：「拖动 clip 和前面 clip 重合时，会贴在前方 clip 的
            # 末尾」——这就是想要的行为，不是 bug。
            #
            # 所以不能「拒绝吸附让 clip 跟鼠标走」，而要「钳制到最近合法」：
            #   候选 = raw + 每个其它 clip 的 末尾 / (开头 - 本时长)
            #   过滤放得下且 >= 0，取距 raw 最近的
            #
            # 效果：往前拖撞到前一个 clip -> 自动贴住它的末尾，拖不过去。
            _cands = [raw]
            try:
                for _c in (_tr_d.get("clips") or []):
                    if _is_self(_c):
                        continue
                    _cs = float(_c.get("start") or 0.0)
                    _ce = _cs + float(_c.get("dur") or 0.0)
                    _cands.append(round(_ce, 3))              # 贴它后面
                    _cands.append(round(_cs - _dur_d, 3))     # 贴它前面
            except Exception:
                pass
            _legal = [x for x in _cands if x >= -1e-9 and _ok_pos(x)]
            if _legal:
                best = min(_legal, key=lambda x: abs(x - raw))
            else:
                best = max(0.0, raw)
            _moved = abs(best - raw) > 1e-9
            d["pv"] = round(max(0.0, best), 3)
            # 吸附线：钳制生效时画一条提示线（贴在哪个边界上）
            if _moved:
                d["snap_x"] = p.t_to_x(d["pv"])
            else:
                # 没钳制时仍保留常规吸附提示（吸到别的边界）
                da = abs(a - raw)
                db = abs(b - raw)
                if da <= SNAP_EPS and da <= db and _ok_pos(a):
                    d["snap_x"] = p.t_to_x(a)
                elif db <= SNAP_EPS and _ok_pos(b):
                    d["snap_x"] = p.t_to_x(b + d["dur0"])
                else:
                    d["snap_x"] = None
            # 钳制后一定合法；保留标记以备将来（当前恒 False）
            d["bad"] = not _ok_pos(d["pv"])
        elif d["kind"] == self.EDGE_START:
            raw = d["start0"] + dt
            a = VM.snap_time(pts, raw)
            d["pv"] = a
            d["snap_x"] = p.t_to_x(a) if abs(a - raw) <= SNAP_EPS else None
        else:  # trim_end
            end0 = d["start0"] + d["dur0"]
            raw = end0 + dt
            a = VM.snap_time(pts, raw)
            d["pv"] = a
            d["snap_x"] = p.t_to_x(a) if abs(a - raw) <= SNAP_EPS else None
        d["pv"] = round(max(0.0, d["pv"]), 3)
        self.update()

    def mouseReleaseEvent(self, ev):
        mq, self._marquee = self._marquee, None
        if mq is not None and self._drag is None:
            if mq["active"]:
                self.update()            # 框选结果已在 move 中实时生效
                return
            # 没移动 = 空白处点击：走老语义（取消选中 + scrub 播放头）
            x = mq["x0"]
            self.panel._set_sel(None)
            self._begin_scrub(x)
        if self._scrub:
            self._scrub = False
            self.panel.playhead_drag_stopped.emit()
        self._finish_drag()

    def _finish_drag(self):
        d, self._drag = self._drag, None
        if d is None or not d.get("moved"):
            self.update()
            return
        p = self.panel
        if d.get("group"):
            # 成组移动：任一成员撞组外 -> 整组回弹（move_clips 原子）
            delta = d.get("delta")
            if delta is not None and abs(delta) > 1e-9:
                # 组里若有语音 clip，先摘出来单独处理（它不在 tracks 里）
                ids = list(d["group"])
                vids = [i for i in ids if self._voice_index_of(i) >= 0]
                rest = [i for i in ids if self._voice_index_of(i) < 0]
                changed = False
                if rest:
                    ok, _msg = VM.move_clips(p.proj, rest, delta)
                    changed = changed or ok
                for vid in vids:
                    s0, _dur0 = d["group"][vid]
                    ok2, _m2 = self._move_one(p.proj, vid, s0 + delta)
                    changed = changed or ok2
                if changed:
                    p.edit_committed.emit()
            p.refresh()
            return
        if not d.get("moved") or d.get("pv") is None:
            self.update()
            return
        if d["kind"] == self.EDGE_MOVE:
            if abs(d["pv"] - d["start0"]) > 1e-9:
                ok, _msg = self._move_one(p.proj, d["id"], d["pv"],
                                          obj=d.get("c"))
                if ok:
                    p.edit_committed.emit()
                else:
                    # ★ v3.11.11：明确告诉用户为什么失败（原来静默回弹）
                    with __import__("contextlib").suppress(Exception):
                        from qfluentwidgets import InfoBar, InfoBarPosition
                        InfoBar.warning(
                            "移动失败",
                            _msg or "位置非法（可能与其他片段重叠）",
                            parent=p, position=InfoBarPosition.TOP,
                            duration=3000)
        else:
            side = "start" if d["kind"] == self.EDGE_START else "end"
            cur = d["start0"] if side == "start" else d["start0"] + d["dur0"]
            if abs(d["pv"] - cur) > 1e-9:
                ok, _msg = VM.trim_clip(p.proj, d["id"], side, d["pv"],
                                        obj=d.get("c"))
                if ok: p.edit_committed.emit()
        # 失败：模型未改数据 -> 静默回弹（清掉预览重画即可）
        p.refresh()

    def mouseDoubleClickEvent(self, ev):
        x, y = ev.position().x(), ev.position().y()
        hit = self._hit_clip(x, y)
        if hit is not None and not hit[0].get("hidden"):
            self.panel.clip_activated.emit(hit[1]["id"])

    # ---------------- 右键菜单（复制/粘贴/轨道操作） ----------------
    def contextMenuEvent(self, ev):
        """右键菜单：clip 上 = 复制/粘贴/删除；头列 = 轨道复制/删除；
        语音 clip 额外给「删除语音」（台词保留）。"""
        from PySide6.QtWidgets import QMenu
        if hasattr(ev, "position"):
            _pos = ev.position()
            x, y = float(_pos.x()), float(_pos.y())
        else:
            x, y = float(ev.x()), float(ev.y())
        p = self.panel
        menu = QMenu(self)

        # 头列：轨道菜单
        if x < NAME_W:
            row = self._row_at(y)
            if row is None:
                return
            tr, _y0, _h = row
            if tr.get("voice_projection"):
                a = menu.addAction("语音轨由台词生成，无轨道操作")
                a.setEnabled(False)
            else:
                a_up = menu.addAction("上移轨道（叠到下层）")
                a_dn = menu.addAction("下移轨道（叠到上层）")
                menu.addSeparator()
                a_dup = menu.addAction("复制轨道")
                a_del = menu.addAction("删除轨道")
                act = menu.exec(ev.globalPos())
                if act == a_up:
                    p.move_track(tr["id"], -1)
                elif act == a_dn:
                    p.move_track(tr["id"], +1)
                elif act == a_dup:
                    p.duplicate_track(tr["id"])
                elif act == a_del:
                    p.remove_track(tr["id"])
            return

        # clip 区域：复制/粘贴/删除
        hit = self._hit_clip(x, y)
        is_voice = hit is not None and self._voice_index_of(hit[1]["id"]) >= 0
        a_copy = menu.addAction("复制（Ctrl+C）")
        a_copy.setEnabled(bool(p._sels) or p._sel is not None)
        a_paste = menu.addAction("粘贴到播放头（Ctrl+V）")
        a_paste.setEnabled(bool(p._clipboard))
        menu.addSeparator()
        if is_voice:
            _is_mute = bool(hit[1].get("mute"))
            a_vmute = menu.addAction(
                "取消静音口型（恢复出声）" if _is_mute
                else "静音口型（仅动嘴不出声）")
            a_vdel = menu.addAction("删除语音（台词保留）")
            a_del = menu.addAction("删除")
            a_del.setEnabled(False)   # 投影 clip 走上面的专用项
            act = menu.exec(ev.globalPos())
            if act == a_copy:
                p.copy_selected()
            elif act == a_paste:
                p.paste_at_playhead()
            elif act == a_vmute:
                p.voice_toggle_mute_selected()
            elif act == a_vdel:
                p.voice_delete_selected()
            return
        a_clrfade = menu.addAction("清除淡入淡出（alpha / fade）")
        a_clrfade.setEnabled(hit is not None)
        a_del = menu.addAction("删除（Del）")
        a_del.setEnabled(bool(p._sels) or p._sel is not None)
        act = menu.exec(ev.globalPos())
        if act == a_copy:
            p.copy_selected()
        elif act == a_paste:
            p.paste_at_playhead()
        elif act == a_clrfade:
            p.clear_selected_fades()
        elif act == a_del:
            p.remove_selected()

    def wheelEvent(self, ev):
        """Ctrl+滚轮：以鼠标时刻为锚缩放 pps（0.5~400）。
        v3.5.2：无 Ctrl = 横向滚动（内容超视口时；以前这句被"交给外层
        滚动容器"注释接住，但外层根本没有滚动容器 -> 白滚）。"""
        if ev.modifiers() & Qt.ControlModifier:
            dy = ev.angleDelta().y()
            if dy == 0: return
            x = ev.position().x()
            if x < NAME_W: x = float(NAME_W)
            t_anchor = self.panel.x_to_t(x)
            f = WHEEL_UP_FACTOR if dy > 0 else WHEEL_DOWN_FACTOR
            new_pps = _in(self.panel.pps * f, PPS_MIN, PPS_MAX)
            if abs(new_pps - self.panel.pps) < 1e-9:
                ev.accept()
                return
            self.panel.pps = new_pps
            self.panel.view_t0 = max(0.0, t_anchor - (x - NAME_W) / new_pps)
            self.panel.lbl_pps.setText("%.0f px/s" % new_pps)
            self.panel.scale_changed.emit(new_pps)
            self.panel.refresh()
            ev.accept()
            return
        # v3.5.2：横向滚动（Shift 竖滚轮 / 触摸板横滚 / 普通竖滚轮都算）
        dy = ev.angleDelta().y()
        dx = ev.angleDelta().x()
        px = int((dx if abs(dx) >= abs(dy) else dy)
                 * WHEEL_SCROLL_FACTOR * -1)
        self.panel._hscroll_px(px)
        ev.accept()

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.panel.remove_selected()
            ev.accept()
            return
        super().keyPressEvent(ev)

    # ---------------- 绘制 ----------------
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pal = self.panel
        s = pal.ui_scale
        w, h = self.width(), self.height()
        ruler_h = pal.scaled_ruler_h()

        p.fillRect(QRectF(0, 0, w, h), C_BG)

        t_vis0 = pal.view_t0
        t_vis1 = pal.x_to_t(max(w, NAME_W + 1))

        # ---- 轨道行：底色 + 头列 ----
        rows = pal.row_geometry()
        p.fillRect(QRectF(0, ruler_h, NAME_W, h - ruler_h), C_LANE)
        for i, (y0, rh, tr) in enumerate(rows):
            if y0 > h: break
            p.fillRect(QRectF(NAME_W, y0, w - NAME_W, rh),
                       C_ROW_A if i % 2 == 0 else C_ROW_B)

        # ---- 刻度尺 + 竖向网格 ----
        p.fillRect(QRectF(0, 0, w, ruler_h), C_HEAD_BG)
        self._draw_ruler(p, w, ruler_h, t_vis0, t_vis1, s)

        # ---- clip ----
        for y0, rh, tr in rows:
            self._draw_row_clips(p, tr, y0, rh, s)

        # ---- 行分隔 / 头列分隔 ----
        p.setPen(QPen(C_GRID, 1))
        for y0, rh, tr in rows:
            p.drawLine(QPointF(0, y0 + rh - 0.5), QPointF(w, y0 + rh - 0.5))
        p.drawLine(QPointF(NAME_W - 0.5, ruler_h), QPointF(NAME_W - 0.5, h))

        # ---- 吸附辅助线 ----
        d = self._drag
        if d is not None and d.get("moved") and d.get("snap_x") is not None:
            p.setPen(QPen(C_SNAP, 1))
            p.drawLine(QPointF(d["snap_x"], ruler_h), QPointF(d["snap_x"], h))

        # ---- 框选矩形（画在 clip 之上、播放头之下）----
        mq = self._marquee
        if mq is not None and mq.get("active"):
            rx0, rx1 = sorted((mq["x0"], mq["x1"]))
            ry0, ry1 = sorted((mq["y0"], mq["y1"]))
            p.setPen(QPen(C_MARQUEE, 1))
            p.setBrush(QBrush(C_MARQUEE_FILL))
            p.drawRect(QRectF(rx0, ry0, rx1 - rx0, ry1 - ry0))

        # ---- 播放头 ----
        px = pal.t_to_x(pal._t)
        if 0 <= px <= w:
            p.setPen(QPen(C_PLAYHEAD, max(1.5, 1.8 * s)))
            p.drawLine(QPointF(px, 0), QPointF(px, h))
            tri = max(5.0, 5.5 * s)
            path = QPainterPath()
            path.moveTo(px - tri, 0)
            path.lineTo(px + tri, 0)
            path.lineTo(px, tri * 1.4)
            path.closeSubpath()
            p.setBrush(QBrush(C_PLAYHEAD))
            p.setPen(Qt.NoPen)
            p.drawPath(path)

        p.end()

    def _draw_ruler(self, p, w, ruler_h, t0, t1, s):
        pal = self.panel
        f = QFont()
        f.setPixelSize(max(9, int(round(11 * s))))
        p.setFont(f)
        fm = p.fontMetrics()
        major = TP._nice_step(max(0.05, 90.0 / pal.pps))
        minor = major / 5.0
        draw_minor = minor * pal.pps >= 6.0

        t = max(0.0, (t0 // minor) * minor)
        while t <= t1 + minor:
            if t < 0:
                t += minor
                continue
            x = pal.t_to_x(t)
            if NAME_W - 1 <= x <= w:
                is_major = abs(t / major - round(t / major)) < 1e-6
                p.setPen(QPen(C_GRID if is_major else C_GRID_SUB, 1))
                if is_major:
                    p.drawLine(QPointF(x, ruler_h - 6), QPointF(x, self.height()))
                    p.setPen(QPen(TP.C_TICK_MAJOR if abs(t - round(t)) < 1e-6 else C_TEXT))
                    txt = _fmt_sec(t)
                    tw = fm.horizontalAdvance(txt)
                    p.drawText(QPointF(min(x + 3, w - tw - 2), ruler_h - 7), txt)
                elif draw_minor:
                    p.drawLine(QPointF(x, ruler_h - 4), QPointF(x, ruler_h))
            if t > t1: break
            t += minor if draw_minor else major
        p.setPen(QPen(C_GRID, 1))
        p.drawLine(QPointF(0, ruler_h - 0.5), QPointF(w, ruler_h - 0.5))

    def _draw_row_clips(self, p, tr, y0, rh, s):
        pal = self.panel
        hidden = bool(tr.get("hidden"))
        w = self.width()
        inset = 3.0 * s if rh >= 30 else 1.5 * s
        cy = y0 + inset
        ch = rh - 2 * inset
        name_font = pal.lbl_pps.font()          # CaptionLabel 字号
        fm = pal.lbl_pps.fontMetrics()

        p.save()
        p.setClipRect(QRectF(NAME_W, y0, max(1.0, w - NAME_W), rh))
        for c in tr["clips"]:
            st, du = self._preview_geom(c)
            x0 = pal.t_to_x(st)
            wpx = du * pal.pps
            if x0 + wpx < NAME_W or x0 > w: continue
            kind = c.get("source", {}).get("kind")
            col = QColor(_base_color(c))
            if hidden: col.setAlpha(_HIDDEN_ALPHA)
            radius = min(4.0 * s, ch / 2.0, max(1.0, wpx / 2.0))
            rect = QRectF(x0, cy, max(2.0, wpx), ch)
            path = QPainterPath()
            path.addRoundedRect(rect, radius, radius)

            # ★ v3.11.17：**多选标识重做**（用户报「只有单选的框，多选看不出来」）
            #
            # 原来多选只是把单选的白描边调成 alpha=130、宽度 1.2。实测：
            #   · 白 alpha=255 画在橙底(#c97b3d, L=139)上，理论对比 +106
            #   · 但左边缘只有 1~2 物理像素宽，抗锯齿后实测峰值仅 144（+5）
            #   · 再乘 alpha 0.51 -> 多选时更淡，肉眼确实看不见
            # 上边缘之所以看起来明显，是因为它横贯 200px 形成连续长线。
            #
            # 结论：「靠透明度区分同样粗细的线」这个思路不成立。改成
            # **形态区分**，让多选在任何 clip 尺寸上都一眼可辨：
            #   · 多选（非主选中）：蓝紫**半透明蒙层** + 2.4px 蓝紫描边
            #   · 主选中：保持原有更亮的白框（不动，用户已习惯）
            #
            # 蒙层是「盖在底色之上的纯色矩形」，不依赖线宽，小 clip 也看得见。
            _is_main = (pal._sel == c["id"])
            _is_multi = (not _is_main) and (c["id"] in pal._sels)
            _multi_on = _is_multi and not hidden

            # 1) 底色
            p.setPen(QPen(C_CLIP_EDGE, 1))
            p.setBrush(QBrush(col))
            p.drawPath(path)
            # 2) 多选蒙层（叠在底色上）
            if _multi_on:
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(C_SEL_FILL))
                p.drawPath(path)
            # 3) 描边
            if _is_main:
                p.setPen(QPen(C_SEL_EDGE, 1.5))
                p.setBrush(Qt.NoBrush)
                p.drawPath(path)
            elif _is_multi:
                p.setPen(QPen(C_SEL_EDGE_MULTI, 2.4))
                p.setBrush(Qt.NoBrush)
                p.drawPath(path)

            # video/puppet：左上角文件名（画不下降级省略）
            if kind in ("video", "puppet") and not hidden and wpx > 26:
                p.setPen(QPen(C_TEXT_HI))
                p.setFont(name_font)
                label = os.path.basename(str(c.get("source", {}).get("path", "")))
                avail = wpx - 8
                if avail > 6 and label:
                    p.drawText(QRectF(x0 + 4, cy + 1, avail, ch * 0.5),
                               Qt.AlignLeft | Qt.AlignVCenter,
                               fm.elidedText(label, Qt.ElideRight, max(0, int(avail))))

            # audio：波形（无 wave 字段则纯色，上面已画）
            wave = _wave_of(c)
            if kind == "audio" and wave is not None and wpx > 3:
                n = len(wave)
                path2 = QPainterPath()
                mid = cy + ch / 2.0
                for i, v in enumerate(wave):
                    try:
                        fv = _in(float(v), 0.0, 1.0)
                    except (TypeError, ValueError):
                        fv = 0.5
                    vx = x0 + (wpx - 1.0) * (i / (n - 1.0))
                    vy = mid - (fv - 0.5) * (ch - 3.0)
                    if i == 0: path2.moveTo(vx, vy)
                    else: path2.lineTo(vx, vy)
                wc = QColor(C_WAVE)
                if hidden: wc.setAlpha(_HIDDEN_ALPHA)
                p.setPen(QPen(wc, max(1.0, 1.2 * s)))
                p.setBrush(Qt.NoBrush)
                p.drawPath(path2)

            # v3.11.8：淡入/淡出三角标记（立绘等所有 clip 都适用）
            # 只在真正有 fade 字段时画，无 fade 的 clip 零开销
            if not hidden:
                self._draw_fade_marks(
                    p, rect, c, x0, x0 + max(2.0, wpx), s)

            # ★ v3.11.16：不透明度关键帧圆点（空心=未选中 / 实心=选中）
            # 与淡入淡出标记互斥：有关键帧时就以关键帧为准（alpha_at 的
            # 优先级也是关键帧 > fade），所以此时不画三角，避免两个指示
            # 同时出现让用户搞不清哪个在生效。
            if not hidden:
                self._draw_alpha_kf_dots(
                    p, rect, c, x0, max(2.0, wpx), s)

            # ★ v3.11.11：拖到重叠位置时画红框（剪映同款提示）
            # 用户报「拖到和前面 clip 重合会贴上去而不是失败」——
            # 现在不吸附了，但要让他一眼看到「这里放不下」。
            _dr = self._drag
            if (not hidden and _dr is not None and _dr.get("bad")
                    and _dr.get("id") == c.get("id")):
                p.setPen(QPen(QColor(232, 76, 76), max(1.5, 2.0 * s)))
                p.setBrush(Qt.NoBrush)
                p.drawPath(path)
        p.restore()

        # ---- 头列：轨名 + 👁 + 🔒 ----
        if tr.get("locked"): p.fillRect(QRectF(0, y0, NAME_W, rh), C_LOCKED_ROW)
        f = QFont()
        f.setPixelSize(max(10, int(round(12 * s))))
        p.setFont(f)
        fm2 = p.fontMetrics()
        p.setPen(QPen(C_TEXT_HI))
        label = str(tr.get("name") or tr.get("id") or "")
        _dep = tr.get("depth")
        if _dep is not None and rh >= 28:
            try:
                _dep_txt = "d=%.2f" % float(_dep)
            except (TypeError, ValueError):
                _dep_txt = ""
            p.drawText(QRectF(8, y0 + 2, NAME_W - 58, rh * 0.52),
                       Qt.AlignVCenter | Qt.AlignLeft,
                       fm2.elidedText(label, Qt.ElideRight, NAME_W - 62))
            if _dep_txt:
                df = QFont(f)
                df.setPixelSize(max(8, int(round(9 * s))))
                p.setFont(df)
                dc = QColor(C_TEXT)
                dc.setAlpha(180)
                p.setPen(QPen(dc))
                p.drawText(QRectF(8, y0 + rh * 0.5, NAME_W - 58, rh * 0.44),
                           Qt.AlignVCenter | Qt.AlignLeft, _dep_txt)
                p.setFont(f)
                p.setPen(QPen(C_TEXT_HI))
        else:
            p.drawText(QRectF(8, y0, NAME_W - 58, rh),
                       Qt.AlignVCenter | Qt.AlignLeft,
                       fm2.elidedText(label, Qt.ElideRight, NAME_W - 62))
        r_eye, r_lock = self._icon_rects(y0, rh)
        # v3.4.7：emoji（👁🔒）换成矢量自绘——不依赖系统 emoji 字体，
        # 状态对比更清晰；hover 行画淡色圆角底 + 图标提亮。
        hover_key, hover_row = self._hover_icon, self._hover_row
        on_row = (hover_row == (y0, rh))
        # 眼睛 active = 轨道可见（hidden=False）——睁眼亮态；隐藏时暗态+红斜杠
        self._draw_track_icon(p, r_eye, "eye", not hidden,
                              "eye" if on_row else None)
        self._draw_track_icon(p, r_lock, "lock", bool(tr.get("locked")),
                              "lock" if on_row else None)

    def _draw_fade_marks(self, p, rect, c, t_x0, t_x1, s):
        """给有淡入/淡出的 clip 画三角标记（v3.11.8）。

        Args:
            p:      QPainter（已设好 clip 区域外的坐标系）
            rect:   clip 的绘制矩形
            c:      clip dict（含 fade_in_ms / fade_out_ms / dur）
            t_x0:   clip 起始时间的 x 坐标
            t_x1:   clip 结束时间的 x 坐标
            s:      每秒像素数
        """
        try:
            from PySide6.QtCore import QPointF
            from PySide6.QtGui import QPolygonF, QColor, QBrush, QPen
        except Exception:
            return
        if not isinstance(c, dict):
            return
        try:
            dur = float(c.get("dur") or 0.0)
        except (TypeError, ValueError):
            return
        if dur <= 0:
            return
        w = float(rect.width())
        if w <= 2:
            return

        def _ms(key):
            try:
                v = float(c.get(key) or 0)
            except (TypeError, ValueError):
                return 0.0
            return v if v >= 16 else 0.0

        fi = _ms("fade_in_ms")
        fo = _ms("fade_out_ms")
        if fi <= 0 and fo <= 0:
            return
        # 重叠压缩（与 video_model.fade_alpha_at 同口径）
        total = fi + fo
        if total > dur * 1000.0:
            k = dur * 1000.0 / total
            fi *= k
            fo *= k

        y0 = float(rect.top())
        y1 = float(rect.bottom()) + 1.0
        h = y1 - y0
        if h <= 2:
            return

        # 白色半透明填充
        col = QColor(255, 255, 255, 90)
        pen = QPen(QColor(255, 255, 255, 150))
        pen.setWidth(1)
        p.setPen(pen)
        p.setBrush(QBrush(col))

        x0 = float(rect.left())
        x1 = float(rect.right()) + 1.0

        # 淡入：左下角到右上角的三角（区域在左边界内）
        if fi > 0:
            fw = min(w, w * (fi / (dur * 1000.0)))
            if fw >= 1.5:
                poly = QPolygonF([
                    QPointF(x0, y1),          # 左下
                    QPointF(x0 + fw, y0),     # 右上（不透明）
                    QPointF(x0, y0),          # 左上
                ])
                p.drawPolygon(poly)

        # 淡出：右侧的三角
        if fo > 0:
            fw = min(w, w * (fo / (dur * 1000.0)))
            if fw >= 1.5:
                poly = QPolygonF([
                    QPointF(x1 - fw, y0),     # 左上（不透明）
                    QPointF(x1, y1),          # 右下
                    QPointF(x1, y0),          # 右上
                ])
                p.drawPolygon(poly)
        p.setBrush(QBrush())

    def _kf_dots_of(self, c, x0, wpx):
        """算出该 clip 的不透明度关键帧圆点：[(t_ms, v01, cx), ...]。

        只返回**能画**的（落在 clip 矩形内、按最小间距抽稀后）。
        `c` 没有关键帧（<2 帧）时返回 []。

        **为什么 <2 帧就不画**：`video_model.alpha_at` 的语义是
        「alpha_keyframes 且 **>=2 帧** 才走插值」，1 帧等同于静态、
        完全不影响渲染（实测 `alpha_at(c, 5.0)` 返回 1.0 而不是 0.5）。
        画一个不影响画面的圆点会让用户「点了却看不到变化」，
        所以和渲染口径保持一致：少于 2 帧不画。
        """
        try:
            kfs = VM.alpha_keyframes(c)
        except Exception:
            return []
        if not kfs or len(kfs) < 2:
            return []
        try:
            dur = float(c.get("dur") or 0.0)
        except (TypeError, ValueError):
            return []
        if dur <= 0 or wpx <= 2:
            return []
        gap = KF_MIN_GAP_PX * max(0.5, self.panel.ui_scale)
        out = []
        last_x = None
        for (t_ms, v) in kfs:
            cx = x0 + wpx * (float(t_ms) / (dur * 1000.0))
            # 裁剪到 clip 矩形内（端点帧正好贴边）
            cx = max(x0, min(x0 + wpx, cx))
            if last_x is not None and abs(cx - last_x) < gap:
                # 太挤：保留下一个（末尾帧更重要），跳过当前
                continue
            out.append((float(t_ms), float(v), cx))
            last_x = cx
        return out

    def _draw_alpha_kf_dots(self, p, rect, c, x0, wpx, s):
        """画不透明度关键帧圆点（v3.11.16）。

        视觉约定（用户要求）：
          · **空心**小圆点 = 该处有关键帧，但**当前没选中**
          · **实心**小圆点 = 该处是关键帧，且**当前选中**（属性面板正在编辑它）
          · 选中的那个额外描一圈光晕，方便在密集的点里找到

        圆点画在 clip 底部内侧（不遮挡文件名/波形），垂直位置固定。
        """
        dots = self._kf_dots_of(c, x0, wpx)
        if not dots:
            return
        sel = self.panel.kf_sel
        # 选中的关键帧是否属于本 clip
        sel_t = None
        if sel and sel.get("clip_id") == c.get("id"):
            sel_t = sel.get("t")
        r = max(2.0, KF_R * s)
        cy = float(rect.bottom()) - r - max(1.0, 1.5 * s)
        if cy < float(rect.top()) + r:
            cy = float(rect.top()) + float(rect.height()) / 2.0
        p.setRenderHint(QPainter.Antialiasing, True)
        for (t_ms, v, cx) in dots:
            is_sel = (sel_t is not None and abs(t_ms - float(sel_t)) <= 40.0)
            # 光晕（仅选中）
            if is_sel:
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(QColor(255, 215, 90, 110)))
                p.drawEllipse(QPointF(cx, cy), r * 2.3, r * 2.3)
            if is_sel:
                # 实心
                p.setPen(QPen(QColor(60, 45, 0), 1))
                p.setBrush(QBrush(QColor(255, 214, 64)))
                p.drawEllipse(QPointF(cx, cy), r, r)
            else:
                # 空心：白描边 + clip 底色填充
                p.setPen(QPen(QColor(250, 250, 250), max(1.0, 1.4 * s)))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(cx, cy), r, r)
        p.setBrush(QBrush())
        p.setPen(Qt.NoPen)

    def _alpha_kf_hit(self, x, y):
        """命中不透明度关键帧圆点 -> (clip, t_ms) 或 None。

        只有选中/可见的 clip 才参与；优先返回距离最近的一个。
        y 必须落在对应行内，避免跨行误点。
        """
        row = self._row_at(y)
        if row is None:
            return None
        tr, y0, h = row
        if x < NAME_W:
            return None
        inset = 3.0 * self.panel.ui_scale if h >= 30 else 1.5 * self.panel.ui_scale
        ch = h - 2 * inset
        if ch <= 2:
            return None
        hit_r = max(4.0, KF_HIT * self.panel.ui_scale)
        best = None
        for c in tr.get("clips") or []:
            # 拖拽预览中的位置（拖动时圆点跟着走）
            st, du = self._preview_geom(c)
            x0 = self.t_to_x(st)
            wpx = du * self.panel.pps
            if x < x0 - hit_r or x > x0 + wpx + hit_r:
                continue
            for (t_ms, _v, cx) in self._kf_dots_of(c, x0, wpx):
                d = abs(cx - x)
                if d <= hit_r and (best is None or d < best[0]):
                    best = (d, c, t_ms)
        if best is None:
            return None
        return best[1], best[2]

    def _draw_track_icon(self, p, rect, key, active, hover):
        """轨道头按钮矢量图标。active=该状态生效；hover="eye"/"lock" 时画底。"""
        s = self.panel.ui_scale
        if hover:
            p.fillRect(QRectF(rect.x() + 2, rect.y() + 3,
                              rect.width() - 4, rect.height() - 6),
                       C_ICON_HOVER)
        cx = rect.x() + rect.width() / 2.0
        cy = rect.y() + rect.height() / 2.0
        r = 5.5 * s                      # 图标基准半径
        if key == "eye":
            # 眼形：两条二次贝塞尔构成的杏仁形 + 实心瞳孔；隐藏态降透明
            # 并画一条「闭眼」斜杠，与睁眼对比明显（不依赖 emoji 字体）。
            base = QColor(C_ICON)
            base.setAlpha(235 if active else 120)
            pen = QPen(base, max(1.2, 1.3 * s))
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            w, hh = r * 1.25, r * 0.95
            eye = QPainterPath()
            eye.moveTo(cx - w, cy)
            eye.quadTo(cx, cy - hh * 2.0, cx + w, cy)
            eye.quadTo(cx, cy + hh * 2.0, cx - w, cy)
            p.drawPath(eye)
            if active:
                p.setBrush(QBrush(base))
                p.drawEllipse(QPointF(cx, cy), r * 0.42, r * 0.42)
            else:
                cut = QPen(C_ICON_CUT, max(1.2, 1.3 * s))
                cut.setCapStyle(Qt.RoundCap)
                p.setPen(cut)
                p.drawLine(QPointF(cx - w * 0.85, cy + r * 0.75),
                           QPointF(cx + w * 0.85, cy - r * 0.75))
        else:
            # 锁：上半圆锁梁 + 圆角锁体；锁定态金色，未锁灰且锁体开口
            # （描边不填充），一眼区分。
            body_w = r * 1.5
            body_h = r * 1.15
            body_y = cy - r * 0.15
            col = C_ICON_LOCK if active else C_ICON
            col.setAlpha(235 if active else 130)
            pen = QPen(col, max(1.2, 1.3 * s))
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            shank_w = r * 0.85
            shank = QRectF(cx - shank_w / 2.0, cy - r * 1.35,
                           shank_w, r * 1.35)
            p.drawArc(shank, 0, 180 * 16)
            body = QRectF(cx - body_w / 2.0, body_y, body_w, body_h)
            path = QPainterPath()
            path.addRoundedRect(body, 2.2 * s, 2.2 * s)
            if active:
                p.setBrush(QBrush(C_ICON_LOCK_FILL))
                p.drawPath(path)
                keyhole = QPointF(cx, body_y + body_h * 0.5)
                p.setBrush(QBrush(col))
                p.drawEllipse(keyhole, r * 0.16, r * 0.16)
            else: p.drawPath(path)


