# -*- coding: utf-8 -*-
r"""模型编辑器的中心舞台：嵌一个 L2D 实时预览。

用户 2026-12-06：「选择模型后...将在舞台中显示l2d组装后的模型,
选择动作后,自动应用舞台」。

== 用的哪条通道 ==

`webgal_preview.WebPreviewView` 是**预览链路**（给交互用），
页面里 pixi-live2d 已经跑起来，换动作只下发一条 `playMotion`。

下发方式（读源码确认，不是猜的）：

    WebPreviewView._send(cmd, args)
      -> bridge.cmdReceived.emit(json)          # Qt WebChannel
      -> 页面 __bridge.cmdReceived.connect(...)
      -> window.__muppetOnCmd(json)             # stage_preview.html 的入口

`_send` 是私有方法，但它就是这个类唯一的下发口（`apply_state` /
`clear_all` 都走它）。这里直接用一个薄封装**复用**它，而不是自己
再开一条 JS 通道 —— 后者要绕 bridge 协议，等于重造一遍。

== 为什么不走 l2d_renderer ==

那是**导出链路**（离屏渲染 + 逐帧抓图），设计目标是「逐位可复现」，
一次 18~100ms，且是进程级单例 —— 和导出抢资源。预览必须用预览链路。

== 生命周期 ==

`WebPreviewView` 内部有一个 QWebEngineView + 匿名 profile，占 GPU。
编辑窗口关闭时必须 `release_stage()`，否则后续导出会遇到资源争用。
"""
import contextlib
import json
import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

import ui_theme as TH

MODEL_ID = "stage"       # 舞台上唯一的槽位名


class ModelStage(QWidget):
    """中心舞台：显示 L2D 模型 + 实时应用动作/表情。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._model_dir = ""
        self._view = None           # WebPreviewView
        self._started = False
        self._ready = False
        self._pending = []          # 模型就绪前排队的下发
        self._cur_motion = ""
        self._cur_expr = ""
        self.on_view = None         # 视图创建后的回调（编辑器接信号用）

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self._hint = QLabel("从左边选一个模型", self)
        self._hint.setAlignment(Qt.AlignCenter)
        self._hint.setWordWrap(True)
        self._hint.setMinimumHeight(80)
        self._hint.setStyleSheet(
            "color:%s;background:transparent;" % TH.t("text_dim"))
        lay.addWidget(self._hint)

        self._host = QWidget(self)
        self._host.setStyleSheet("background:transparent;")
        lay.addWidget(self._host, 1)
        self._host.hide()

    # ---------- 内部 ----------
    def _ensure_view(self):
        """懒建 WebPreviewView 并 start()。失败显示原因，返回 False。"""
        if self._view is not None:
            return True
        try:
            import webgal_preview as WP
        except Exception as e:
            self._hint.setText("预览模块不可用：%r" % (e,))
            return False
        if getattr(WP, "WebPreviewView", None) is None:
            self._hint.setText(
                "舞台不可用：需要 WebEngine（PySide6-WebEngine）。\n"
                "模型浏览 / 导入 / 缩略图补全不受影响。")
            return False
        try:
            v = WP.WebPreviewView(parent=self._host)
        except Exception as e:
            self._hint.setText("舞台初始化失败：%r" % (e,))
            return False
        lay = self._host.layout()
        if lay is None:
            lay = QVBoxLayout(self._host)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(0)
        lay.addWidget(v)
        self._view = v
        # 页面就绪 -> 冲刷排队命令
        with contextlib.suppress(Exception):
            v.pageReady.connect(self._on_page_ready)
        with contextlib.suppress(Exception):
            v.start()
        self._started = True
        self._host.show()
        self._hint.setText("正在装载预览引擎…")
        # v3.8.5：视图是懒建的（第一次 set_model 才有），所以外部**不能**
        # 在 _build 里接 eventReceived —— 那时 view() 还是 None。
        # 改成创建完立刻回调出去，让编辑器在这里接信号。
        cb = getattr(self, "on_view", None)
        if callable(cb):
            with contextlib.suppress(Exception):
                cb(v)
        return True

    def _on_page_ready(self, ok):
        if not ok:
            self._hint.setText("预览页装载失败（runtime / SDK 未就位）")
            return
        # 页面起来了就重发 loadModel（首帧可能在页面就绪前被丢掉）。
        # 注意仍要走 register_model_dir —— 不能拿绝对路径当 ref。
        if self._model_dir:
            ref = ""
            with contextlib.suppress(Exception):
                ref = self._view.register_model_dir(self._model_dir) or ""
            if not ref:
                self._hint.setText("模型注册失败（不在素材库白名单根内）")
                return
            self._send("loadModel", {
                "modelId": MODEL_ID,
                "modelRef": ref,
                "poseParams": [],
            })
            self._poll_ready(60)

    def _send(self, cmd, args):
        """下发一条命令。未就绪则排队（页面订阅是有时序的）。"""
        if self._view is None:
            return
        if not self._ready and cmd not in ("loadModel",):
            self._pending.append((cmd, args))
            return
        try:
            self._view._send(cmd, args)
        except Exception:
            # _send 是私有口；万一改名了，退回到 bridge 直发
            with contextlib.suppress(Exception):
                env = {"v": 1, "id": 1, "cmd": cmd, "args": args}
                self._view.bridge.cmdReceived.emit(
                    json.dumps(env, ensure_ascii=False))

    def _flush(self):
        pend, self._pending = self._pending, []
        for cmd, args in pend:
            self._send(cmd, args)

    def _poll_ready(self, tries):
        """轮询页面：本槽位的模型进场了就把 _ready 置真。"""
        if self._view is None:
            return
        ok = False
        with contextlib.suppress(Exception):
            ok = MODEL_ID in (self._page_models() or [])
        if ok:
            self._ready = True
            if self._hint.isVisible():
                self._hint.hide()
            self._flush()
            return
        if tries <= 0:
            self._hint.setText("模型加载超时（SDK 或模型文件可能有问题）")
            return
        QTimer.singleShot(80, lambda: self._poll_ready(tries - 1))

    def _page_models(self):
        """读页面 __muppetState().models。没有 JS 通道时返回空。"""
        # WebPreviewView 没有暴露 eval_js。这里退化为「看事件」：
        # 页面 loadModel 成功会发 ready 事件（含 modelId），
        # 由 ready 事件驱动就绪判定（见 mark_ready）。
        return []

    # ---------- 对外 ----------
    def set_model(self, model_dir, thumb=None):
        """换模型。同一模型重复调用不重载。

        v3.8.5 修正（第一次实机跑舞台全黑）：
        原来把**绝对路径**直接当 modelRef 传给页面。但页面是通过
        `muppet://model/<key>/<rel>` 这个协议取模型的 —— scheme handler
        只认 `_model_roots` 里注册过的 key，绝对路径一律 404，于是舞台空白。

        正确做法是 `register_model_dir()`：它把「素材库根 + 相对子路径」
        登记进 `_model_roots`，返回 `model/<key>/<rel>`。
        页面拿到这个引用才知道去哪儿取 model.json / 贴图 / 动作。
        """
        model_dir = os.path.normpath(str(model_dir or ""))
        if not model_dir or not os.path.isdir(model_dir):
            self.clear()
            return
        if model_dir == self._model_dir and self._view is not None:
            return
        self._model_dir = model_dir
        self._cur_motion = ""
        self._cur_expr = ""
        self._ready = False
        self._pending = []
        if not self._ensure_view():
            return
        if not self._started:
            return
        # 注册到 scheme handler，拿到页面认的引用
        ref = ""
        with contextlib.suppress(Exception):
            ref = self._view.register_model_dir(model_dir) or ""
        if not ref:
            self._hint.setText(
                "模型注册失败：无法把该目录映射成 muppet:// 资源。\n"
                "（素材库外的模型可能不在白名单根内）")
            return
        self._hint.setText("正在加载模型…")
        self._send("loadModel", {
            "modelId": MODEL_ID,
            "modelRef": ref,
            "poseParams": [],
        })
        self._poll_ready(60)

    def mark_ready(self, model_id=""):
        """由外部（编辑器接 eventReceived）驱动：页面报 ready 就置就绪。"""
        if model_id and model_id != MODEL_ID:
            return
        self._ready = True
        if self._hint.isVisible():
            self._hint.hide()
        self._flush()

    def play_motion(self, name):
        self._cur_motion = str(name or "")
        self._send("playMotion", {"modelId": MODEL_ID,
                                  "name": self._cur_motion,
                                  "fadeMs": 200})

    def set_expression(self, name):
        self._cur_expr = str(name or "")
        self._send("setExpression", {"modelId": MODEL_ID,
                                     "name": self._cur_expr,
                                     "fadeMs": 200})

    def current(self):
        return (self._model_dir, self._cur_motion, self._cur_expr)

    def view(self):
        """暴露内部 WebPreviewView（编辑器用来接 eventReceived 信号）。"""
        return self._view

    def clear(self):
        self._model_dir = ""
        self._ready = False
        self._pending = []
        self._cur_motion = ""
        self._cur_expr = ""
        if self._view is not None:
            self._send("clearModel", {"modelId": ""})
        self._hint.setText("从左边选一个模型")
        self._hint.show()

    def shutdown(self):
        """释放 WebEngine（窗口关闭必须调，否则占 GPU 影响导出）。

        v3.8.5：**释放顺序很关键**。压测时出现过
        `Release of profile requested but WebEnginePage still not deleted.
        Expect troubles !` —— 说明 profile 比 page 先销毁了。

        Qt 的父子关系：page 的父是 profile（见 webgal_preview 的
        `_Page(self.profile, self.profile)`），所以要销毁 profile，
        必须先显式 deleteLater(page)，再 deleteLater(view)，
        最后才到 profile。全交给 deleteLater 排队，顺序不保证。
        """
        v, self._view = self._view, None
        self._ready = False
        self._started = False
        self._pending = []
        if v is None:
            return
        # ① 先把 page 从 view 上摘下并销毁（否则 profile 先走会告警）
        page = getattr(v, "page", None)
        if page is not None:
            with contextlib.suppress(Exception):
                v.view.setPage(None)
            with contextlib.suppress(Exception):
                page.deleteLater()
        # ② view 脱离父窗口再销毁
        with contextlib.suppress(Exception):
            v.setParent(None)
        with contextlib.suppress(Exception):
            v.deleteLater()
        # ③ profile 最后
        prof = getattr(v, "profile", None)
        if prof is not None:
            with contextlib.suppress(Exception):
                prof.deleteLater()
