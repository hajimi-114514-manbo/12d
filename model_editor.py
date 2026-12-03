# -*- coding: utf-8 -*-
"""模型编辑（v3.8.3）：独立的 Live2D 模型管理窗口。

为什么单独做一个窗口：

  用户要求「去除掉图片编辑功能，换成模型编辑」。欢迎页那张 `image_edit`
  卡片进去是旧版的「劈图 / 绑骨骼」工作台（把一张插画拆图层做伪 L2D），
  与现在的 Live2D 素材库是两套东西。而模型导入这块功能原本只藏在视频
  工作台素材页的「导入模型」按钮里（还得先切到 media 页才可见），入口太深。

  现在：欢迎页第一张卡片 = **模型编辑**，点进来就是这里 ——
  素材库总览 + 导入模型 + 批量补缩略图，不依赖任何 video_project 状态。

数据层复用 `character_library`（纯 Python，无 Qt 依赖）：
    CL.stats()              {"models", "roles", "with_author", "library"}
    CL.roles()              全部角色分类
    CL.models_of(slug)      某角色下的模型
    CL.models_all()         见下（本模块用 items()）
    CL.renderable_models()  **真正缺缩略图且可渲染**的模型列表
    CL.add_model(...)       导入（整份复制进库，与源目录解耦）
    CL.model_path(m)        模型绝对目录
    CL.display_name(m)      展示名

缩略图渲染复用 `model_thumb.crop_png_bytes/thumb_file` + `l2d_renderer`，
与 video_workbench._grab_model_thumb 同一套逻辑（那边受 UI 状态牵连，
不能直接调，所以在这里独立实现一份，逐行等价）。
"""
import contextlib
import io
import os

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QFrame,
                               QFileDialog, QGridLayout, QScrollArea, QLabel)
from qfluentwidgets import (PrimaryPushButton, PushButton, ComboBox,
                            StrongBodyLabel, BodyLabel, CaptionLabel,
                            LineEdit, MessageBoxBase, CardWidget)

import character_library as CL
import ui_theme as TH
import ui_toast as TOAST

_HERE = os.path.dirname(os.path.abspath(__file__))


# ======================================================================
# 渲染能力探测 + 单帧抓图（与 video_workbench 的实现逐行等价）
# ======================================================================
def render_capability():
    """-> (ok, 缺失项列表)。渲染缩略图需要 WebEngine / 运行时 / Cubism SDK 三者齐全。"""
    try:
        import webgal_preview as WP
        has_we = getattr(WP, "HAS_WEBENGINE", False)
        has_rt = bool(WP._find_runtime_es(WP.RUNTIME_DIR))
        has_sdk = bool(WP._find_lib_dir())
    except Exception:
        has_we = has_rt = has_sdk = False
    miss = []
    if not has_we:
        miss.append("WebEngine 能力包")
    if not has_rt:
        miss.append("WebGAL 运行时")
    if not has_sdk:
        miss.append("Cubism SDK")
    return (not miss), miss


def grab_model_thumb(model_dir):
    """渲染单帧存成 <model_dir>/_thumb.png。返回 (ok, msg)。

    **必须走 l2d_renderer，不能用 QWidget.grab()** —— grab() 抓的是控件
    画面，抓不到 WebGL canvas（实测拿到 1280x720 全是窗口底色，唯一色=1）。
    l2d_renderer 走页面侧 canvas.toDataURL()（宿主页 PIXI 开了
    preserveDrawingBuffer），拿到的是透明底立绘本体。

    渲染器是进程级单例，用 shared_renderer()，不自己 new。
    """
    try:
        import l2d_renderer as LR
        import model_thumb as MT
        from PIL import Image
    except Exception as e:
        return False, "模块不可用: %r" % (e,)

    try:
        r = LR.shared_renderer()
        if r is None:
            return False, "渲染器创建失败"
        ref = r.register(model_dir)
        if not ref:
            return False, "模型注册失败（model.json 无效？）"
        img = r.render({"ref": ref, "modelId": "thumb1",
                        "layout": (0.5, 0.5, 1.0, 0.0),
                        "motion": "", "expression": ""}, timeout=40.0)
        if img is None:
            return False, "抓图返回空"
        # 画面全透明 = 没渲染出来，不算成功
        if int((img[:, :, 3] > 8).sum()) < 100:
            return False, "画面为空（全透明）"
        buf = io.BytesIO()
        Image.fromarray(img, "RGBA").save(buf, "PNG")
        raw = MT.crop_png_bytes(buf.getvalue())
        with open(MT.thumb_file(model_dir), "wb") as f:
            f.write(raw)
        return (os.path.isfile(MT.thumb_file(model_dir)), "ok")
    except Exception as e:
        return False, repr(e)[:200]


# ======================================================================
# 导入对话框（从 video_workbench._ImportModelDialog 迁出）
# ======================================================================
class ImportModelDialog(MessageBoxBase):
    """导入模型：源目录 + 命名 + 角色分类 + 改模人 + 缩略图渠道。"""

    THUMB_RENDER, THUMB_PICK = 0, 1

    def __init__(self, parent, preset_role=""):
        super().__init__(parent)
        # 这个版本的 MessageBoxBase 只有 yesButton/cancelButton，
        # 没有 titleLabel/contentLabel —— 标题自己加。
        self.viewLayout.addWidget(StrongBodyLabel("导入模型", self))
        _sub = CaptionLabel("把模型复制进木偶素材库（复制后与源目录无关）", self)
        _sub.setStyleSheet("color:%s;" % TH.t("text_dim"))
        self.viewLayout.addWidget(_sub)
        self._src_dir = ""
        self._thumb_src = ""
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
        b = PushButton("浏览…", self)
        b.clicked.connect(self._pick_src)
        r.addWidget(b)
        self.viewLayout.addLayout(r)

        # ② 命名
        r = QHBoxLayout()
        r.addWidget(CaptionLabel("命名"))
        self.ed_name = LineEdit(self)
        self.ed_name.setPlaceholderText("服装名，例如：月之森JK")
        r.addWidget(self.ed_name, 1)
        self.viewLayout.addLayout(r)

        # ③ 角色分类
        r = QHBoxLayout()
        r.addWidget(CaptionLabel("角色分类"))
        self.cmb_role = ComboBox(self)
        self._reload_roles(preset_role)
        r.addWidget(self.cmb_role, 1)
        b = PushButton("新建…", self)
        b.clicked.connect(self._new_role)
        r.addWidget(b)
        self.viewLayout.addLayout(r)

        # ④ 改模人（qfluentwidgets 的 ComboBox 不可编辑，所以配一个「新建」按钮）
        r = QHBoxLayout()
        r.addWidget(CaptionLabel("改模人"))
        self.cmb_author = ComboBox(self)
        self.cmb_author.addItem("（未署名）")
        for a in self._known_authors():
            self.cmb_author.addItem(a)
        r.addWidget(self.cmb_author, 1)
        b = PushButton("新建…", self)
        b.clicked.connect(self._new_author)
        r.addWidget(b)
        self.viewLayout.addLayout(r)

        # ⑤ 缩略图渠道
        self.viewLayout.addWidget(CaptionLabel("缩略图"))
        r = QHBoxLayout()
        self.cmb_thumb = ComboBox(self)
        self.cmb_thumb.addItem("导入后渲染（需要 WebEngine + 运行时）")
        self.cmb_thumb.addItem("自己选一张图")
        r.addWidget(self.cmb_thumb, 1)
        self.btn_thumb = PushButton("选图…", self)
        self.btn_thumb.clicked.connect(self._pick_thumb)
        self.btn_thumb.setEnabled(False)
        r.addWidget(self.btn_thumb)
        self.cmb_thumb.currentIndexChanged.connect(
            lambda i: self.btn_thumb.setEnabled(i == self.THUMB_PICK))
        self.viewLayout.addLayout(r)

    # ---- 内部 ----
    def _pick_src(self):
        d = QFileDialog.getExistingDirectory(self, "选择模型目录（含 model.json）")
        if not d:
            return
        if not os.path.isfile(os.path.join(d, "model.json")):
            TOAST.toast_warn(self, "不是有效模型", "该目录里没有 model.json")
            return
        self._src_dir = d
        self.ed_src.setText(d)
        if not self.ed_name.text().strip():
            self.ed_name.setText(os.path.basename(d.rstrip("\\/")))

    def _role_pairs(self):
        """[(显示名, slug)]，与 character_library.roles() 对齐。"""
        out = []
        with contextlib.suppress(Exception):
            for r in CL.roles():
                disp = r.get("cn") or r.get("slug") or ""
                slug = r.get("slug") or ""
                if disp and slug:
                    out.append((disp, slug))
        return out

    def _reload_roles(self, preset=""):
        self.cmb_role.clear()
        pairs = self._role_pairs()
        for disp, _slug in pairs:
            self.cmb_role.addItem(disp)
        for i, (_disp, slug) in enumerate(pairs):
            if slug == preset:
                self.cmb_role.setCurrentIndex(i)
                break

    def _known_authors(self):
        out = set()
        with contextlib.suppress(Exception):
            for _disp, slug in self._role_pairs():
                with contextlib.suppress(Exception):
                    out.update(a for a in CL.authors_of(slug) if a)
        return sorted(out)

    def _new_role(self):
        w = MessageBoxBase(self)
        w.viewLayout.addWidget(StrongBodyLabel("新建角色分类", w))
        ed = LineEdit(w)
        ed.setPlaceholderText("角色名，例如：睦")
        w.viewLayout.addWidget(ed)
        w.yesButton.setText("创建")
        w.cancelButton.setText("取消")
        if not w.exec():
            return
        cn = ed.text().strip()
        if not cn:
            return
        try:
            ok, msg = CL.register_role(cn)
        except Exception as e:
            ok, msg = False, repr(e)
        if not ok:
            TOAST.toast_warn(self, "新建失败", str(msg))
            return
        self._reload_roles()
        self.cmb_role.setCurrentIndex(self.cmb_role.count() - 1)

    def _new_author(self):
        w = MessageBoxBase(self)
        w.viewLayout.addWidget(StrongBodyLabel("新建改模人", w))
        ed = LineEdit(w)
        ed.setPlaceholderText("改模人名字")
        w.viewLayout.addWidget(ed)
        w.yesButton.setText("创建")
        w.cancelButton.setText("取消")
        if not w.exec():
            return
        a = ed.text().strip()
        if not a:
            return
        self.cmb_author.addItem(a)
        self.cmb_author.setCurrentIndex(self.cmb_author.count() - 1)

    def _pick_thumb(self):
        p, _ = QFileDialog.getOpenFileName(
            self, "选一张缩略图", "", "图片 (*.png *.jpg *.jpeg *.webp)")
        if p:
            self._thumb_src = p

    # ---- 取值 ----
    def values(self):
        """-> (src, slug, author, costume, thumb_mode, thumb_src)"""
        pairs = self._role_pairs()
        i = self.cmb_role.currentIndex()
        slug = pairs[i][1] if 0 <= i < len(pairs) else ""
        author = self.cmb_author.currentText() or ""
        if author.startswith("（"):
            author = ""
        idx = self.cmb_thumb.currentIndex()
        tmode = "render" if idx == self.THUMB_RENDER else \
            ("pick" if idx == self.THUMB_PICK else "none")
        return (self._src_dir, slug, author,
                self.ed_name.text().strip(), tmode, self._thumb_src)


# ======================================================================
# 批量补缩略图线程
# ======================================================================
class _ThumbWorker(QThread):
    one_done = Signal(str, bool, str)
    all_done = Signal(int, int)

    def __init__(self, models, parent=None):
        super().__init__(parent)
        self._models = list(models)
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        ok = 0
        total = len(self._models)
        for m in self._models:
            if self._stop or self.isInterruptionRequested():
                break
            mid = str(m.get("id") or "")
            d = ""
            with contextlib.suppress(Exception):
                d = CL.model_path(m) or ""
            good, msg = (grab_model_thumb(d) if d else (False, "目录不存在"))
            if good:
                ok += 1
            self.one_done.emit(mid, good, msg)
        self.all_done.emit(ok, total)


# ======================================================================
# 主窗口
# ======================================================================
class ModelEditorWindow(QWidget):
    """模型编辑主窗口：素材库总览 + 导入 + 批量补缩略图。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("modelEditorRoot")
        self.setWindowTitle("模型编辑 - 木偶工作室")
        self.resize(1100, 740)
        self._thumb_worker = None
        self._build()

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.addWidget(StrongBodyLabel("模型编辑", self))
        self.lbl_stat = CaptionLabel("", self)
        self.lbl_stat.setStyleSheet("color:%s;" % TH.t("text_dim"))
        top.addWidget(self.lbl_stat)
        top.addStretch(1)

        top.addWidget(CaptionLabel("角色", self))
        self.cmb_role = ComboBox(self)
        self.cmb_role.setMinimumWidth(150)
        self.cmb_role.currentIndexChanged.connect(lambda _i: self._reload_cards())
        top.addWidget(self.cmb_role)

        self.btn_import = PrimaryPushButton("导入模型", self)
        self.btn_import.clicked.connect(self._on_import)
        top.addWidget(self.btn_import)

        self.btn_render = PushButton("补缩略图", self)
        self.btn_render.setToolTip("给缺缩略图的模型批量渲染（需要 WebEngine + 运行时 + SDK）")
        self.btn_render.clicked.connect(self._on_render_thumbs)
        top.addWidget(self.btn_render)

        self.btn_refresh = PushButton("刷新", self)
        self.btn_refresh.clicked.connect(self.reload_all)
        top.addWidget(self.btn_refresh)

        root.addLayout(top)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._host = QWidget()
        self._grid = QGridLayout(self._host)
        self._grid.setContentsMargins(0, 4, 0, 4)
        self._grid.setSpacing(10)
        self._grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self._scroll.setWidget(self._host)
        root.addWidget(self._scroll, 1)

        self.reload_all()

    # ---- 数据 ----
    def reload_all(self):
        with contextlib.suppress(Exception):
            CL.refresh(force=True)
        self._reload_roles()
        self._reload_cards()

    def _role_pairs(self):
        out = []
        with contextlib.suppress(Exception):
            for r in CL.roles():
                disp = r.get("cn") or r.get("slug") or ""
                slug = r.get("slug") or ""
                if disp and slug:
                    out.append((disp, slug))
        return out

    def _reload_roles(self):
        cur = self.cmb_role.currentText()
        self.cmb_role.blockSignals(True)
        self.cmb_role.clear()
        self.cmb_role.addItem("全部角色")
        for disp, _slug in self._role_pairs():
            self.cmb_role.addItem(disp)
        if cur:
            i = self.cmb_role.findText(cur)
            if i >= 0:
                self.cmb_role.setCurrentIndex(i)
        self.cmb_role.blockSignals(False)

    def _models(self):
        cur = self.cmb_role.currentText()
        try:
            if not cur or cur == "全部角色":
                return list(CL.items(force=True))
            for disp, slug in self._role_pairs():
                if disp == cur:
                    return list(CL.models_of(slug))
        except Exception as e:
            TOAST.toast_warn(self, "读取素材库失败", repr(e))
        return []

    def _reload_cards(self):
        while self._grid.count():
            it = self._grid.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

        models = self._models()
        st = {}
        with contextlib.suppress(Exception):
            st = CL.stats() or {}
        need = 0
        with contextlib.suppress(Exception):
            need = len(CL.renderable_models())
        self.lbl_stat.setText("共 %d 个 / %d 个角色 / %d 个待补缩略图"
                              % (st.get("models") or len(models),
                                 st.get("roles") or 0, need))

        if not models:
            self._grid.addWidget(
                CaptionLabel("这个分类下还没有模型。点右上角「导入模型」添加。", self),
                0, 0)
            return

        cols = 5
        for i, m in enumerate(models):
            self._grid.addWidget(self._card(m), i // cols, i % cols)

    def _card(self, m):
        c = CardWidget(self._host)
        c.setFixedSize(196, 216)
        lay = QVBoxLayout(c)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(4)

        thumb = QLabel(c)
        thumb.setFixedHeight(152)
        thumb.setAlignment(Qt.AlignCenter)
        tp = ""
        with contextlib.suppress(Exception):
            tp = CL.thumb_path(m) or ""
        if tp and os.path.isfile(tp):
            pm = QPixmap(tp)
            if not pm.isNull():
                thumb.setPixmap(pm.scaled(176, 150, Qt.KeepAspectRatio,
                                          Qt.SmoothTransformation))
            else:
                thumb.setText("图损坏")
        else:
            thumb.setText("缺缩略图")
            thumb.setStyleSheet("color:%s;" % TH.t("text_dim"))
        lay.addWidget(thumb)

        name = ""
        with contextlib.suppress(Exception):
            name = CL.display_name(m) or ""
        if not name:
            name = str(m.get("id") or "")
        nl = BodyLabel(name[:20], c)
        nl.setToolTip(name)
        lay.addWidget(nl)

        sub_txt = str(m.get("author_label") or m.get("author") or "")
        if not sub_txt:
            sub_txt = "未署名"
        sub = CaptionLabel(sub_txt[:22], c)
        sub.setStyleSheet("color:%s;" % TH.t("text_dim"))
        lay.addWidget(sub)
        return c

    # ---- 动作 ----
    def _on_import(self):
        preset = self.cmb_role.currentText()
        if preset == "全部角色":
            preset = ""
        else:
            for disp, slug in self._role_pairs():
                if disp == preset:
                    preset = slug
                    break
            else:
                preset = ""
        dlg = ImportModelDialog(self, preset_role=preset)
        if not dlg.exec():
            return
        src, slug, author, costume, tmode, tsrc = dlg.values()
        if not src:
            TOAST.toast_warn(self, "没选目录", "请先选一个含 model.json 的模型目录")
            return
        if not CL._slug_of(costume):
            TOAST.toast_warn(self, "命名不合法", "命名里没有可用字符，换一个")
            return
        try:
            ok, msg, entry = CL.add_model(src, slug, author, costume,
                                          thumb_mode=tmode, thumb_src=tsrc)
        except Exception as e:
            TOAST.toast_err(self, "导入失败", repr(e)[:160], duration=5000)
            return
        if not ok:
            TOAST.toast_err(self, "导入失败", str(msg), duration=5000)
            return
        self.reload_all()
        TOAST.toast_ok(self, "导入完成", str(msg), duration=3000)
        if tmode == "render" and entry:
            self._render_one(entry)

    def _render_one(self, entry):
        okc, miss = render_capability()
        if not okc:
            TOAST.toast_warn(self, "无法渲染缩略图",
                             "缺少：%s\n可在资产管理里补齐，或导入时直接选一张图"
                             % "、".join(miss), duration=5000)
            return
        d = ""
        with contextlib.suppress(Exception):
            d = CL.model_path(entry) or ""
        if not d or not os.path.isdir(d):
            TOAST.toast_warn(self, "无法渲染缩略图", "模型目录不存在")
            return
        good, msg = grab_model_thumb(d)
        if good:
            self.reload_all()
            TOAST.toast_ok(self, "缩略图已生成", "渲染完成", duration=2500)
        else:
            TOAST.toast_warn(self, "渲染未成功", str(msg)[:140], duration=4000)

    def _on_render_thumbs(self):
        if self._thumb_worker is not None and self._thumb_worker.isRunning():
            TOAST.toast_info(self, "正在渲染", "上一批还没跑完", duration=2500)
            return
        okc, miss = render_capability()
        if not okc:
            TOAST.toast_warn(self, "无法渲染缩略图",
                             "缺少：%s" % "、".join(miss), duration=5000)
            return
        try:
            todo = list(CL.renderable_models() or [])
        except Exception as e:
            TOAST.toast_warn(self, "读取失败", repr(e))
            return
        if not todo:
            TOAST.toast_ok(self, "都齐了", "没有缺缩略图的模型", duration=2500)
            return
        self.btn_render.setEnabled(False)
        TOAST.toast_info(self, "开始渲染",
                         "共 %d 个待补，可能需要几分钟" % len(todo), duration=3000)
        self._thumb_worker = _ThumbWorker(todo, self)
        self._thumb_worker.all_done.connect(self._on_thumbs_done)
        self._thumb_worker.start()

    def _on_thumbs_done(self, ok, total):
        self.btn_render.setEnabled(True)
        self.reload_all()
        TOAST.toast_ok(self, "补缩略图结束", "成功 %d / 共 %d" % (ok, total),
                       duration=4000)

    def closeEvent(self, ev):
        if self._thumb_worker is not None and self._thumb_worker.isRunning():
            self._thumb_worker.stop()
            self._thumb_worker.requestInterruption()
            self._thumb_worker.wait(3000)
        # 通知外部「这个窗口关了」，让 l2d_rig_qt 的单例引用及时失效。
        # 为什么不用 Qt 的 destroyed 信号：close() 只是隐藏，不销毁 C++ 对象，
        # destroyed 不会触发 —— 那样 l2d_rig_qt._MODEL_EDITOR_WIN 会一直挂着
        # 一个已关闭的窗口，下次点「模型」菜单调 isVisible() 才失败，绕一圈。
        cb = getattr(self, "on_closed", None)
        if callable(cb):
            with contextlib.suppress(Exception):
                cb()
        super().closeEvent(ev)
