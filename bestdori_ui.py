# -*- coding: utf-8 -*-
"""Bestdori 导入对话框（v3.8.2 UI 集成）。

为什么是「对话框 + 后台线程」而不是简单函数：
  ① 拉一个角色要下 50~60 个文件（动作/表情/贴图），几十秒到几分钟，
     必须放后台线程，否则主窗口假死；
  ② 用户要在下载期间看到进度、能取消；
  ③ 完成后要能直接装进素材库（调 character_library.add_model）。

职责边界：本模块只管 UI 与线程编排；网络与文件布局全在
bestdori_import（可脱离 Qt 单独跑，脚本/CI 用同一套逻辑）。
"""
import contextlib
import os
import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QFileDialog)
from qfluentwidgets import (MessageBoxBase, PushButton, PrimaryPushButton,
                            StrongBodyLabel, CaptionLabel, ComboBox, CheckBox,
                            LineEdit, ProgressBar)

import ui_theme as TH


class _BestdoriWorker(QThread):
    """后台拉取一个角色的模型 + 动作池，然后可选地装进素材库。"""

    progress = Signal(str)          # 人话进度
    finished_ok = Signal(str, dict)   # (消息, 统计)
    failed = Signal(str)

    def __init__(self, chara_id, slug, costume_key, out_dir, install,
                 parent=None):
        super().__init__(parent)
        self._cid = chara_id
        self._slug = slug
        self._ck = costume_key
        self._out = out_dir
        self._install = install
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            import bestdori_import as BI
            os.makedirs(self._out, exist_ok=True)

            def _prog(s):
                if self._cancel:
                    return
                self.progress.emit(
                    "动作 %d / 表情 %d" % (s.get("motions", 0),
                                           s.get("expressions", 0)))

            self.progress.emit("① 拉取共享动作/表情池（%s）…" % self._slug)
            pool = BI.pull_motions(self._cid, self._slug, self._out,
                                   progress=_prog)
            if self._cancel:
                self.failed.emit("已取消")
                return
            self.progress.emit(
                "   动作 %d / 表情 %d（跳过 %d）"
                % (pool["motions"], pool["expressions"], len(pool["skipped"])))

            st = {"motions": pool["motions"],
                  "expressions": pool["expressions"],
                  "costume": "", "installed": False}
            if self._ck:
                self.progress.emit("② 下载服装 %s（含共享包依赖）…" % self._ck)
                cs = BI.build_costume(self._ck, self._cid, self._slug,
                                      self._out)
                st["costume"] = cs.get("costume") or ""
                st["textures"] = cs.get("textures", 0)
                self.progress.emit("   贴图 %d / 动作 %d / 表情 %d"
                                   % (cs.get("textures", 0),
                                      cs.get("motions", 0),
                                      cs.get("expressions", 0)))
                if self._cancel:
                    self.failed.emit("已取消")
                    return

                if self._install:
                    self.progress.emit("③ 安装进素材库…")
                    ok, msg, _e = self._install_to_library(cs)
                    st["installed"] = bool(ok)
                    self.progress.emit("   " + (msg or ""))
                    if not ok:
                        # 装库失败不算致命：文件已经下好了，告诉用户路径
                        self.finished_ok.emit(
                            "已下载但未能自动安装：%s\n文件在：%s"
                            % (msg, self._out), st)
                        return

            self.finished_ok.emit("完成", st)
        except Exception as e:
            self.failed.emit("%s: %s" % (type(e).__name__, e))

    def _install_to_library(self, cs):
        """把下载好的角色目录装进素材库（复用 add_model 的共享池逻辑）。"""
        import character_library as CL
        model_dir = cs.get("dir") or ""
        if not model_dir or not os.path.isdir(model_dir):
            return False, "下载目录不存在", None
        # add_model 期望「单个模型目录」，且会自动把同级 .mtn_exp 一起复制
        return CL.add_model(model_dir, self._slug, author="",
                            costume=cs.get("costume") or "默认",
                            thumb_mode="none")


class BestdoriImportDialog(MessageBoxBase):
    """选择角色与服装 -> 下载 -> 装进素材库。"""

    def __init__(self, parent, preset_role=""):
        # MessageBoxBase 需要非 None 父窗口（构造里会读 parent.width()）。
        # 测试/无父调用时给个临时 QWidget 兜底（与 close_guard 同款处理）。
        _fallback = None
        if parent is None:
            _fallback = QWidget()
            parent = _fallback
        super().__init__(parent)
        self._fallback_parent = _fallback
        self.viewLayout.addWidget(StrongBodyLabel("从 Bestdori 导入", self))
        _sub = CaptionLabel(
            "邦邦 Live2D 素材的非官方来源。会自动补齐动作/表情所在的"
            "共享包（只下主包会得到残模型）。需要联网。", self)
        _sub.setStyleSheet("color:%s;" % TH.t("text_dim"))
        _sub.setWordWrap(True)
        self.viewLayout.addWidget(_sub)

        self.yesButton.setText("开始导入")
        self.cancelButton.setText("关闭")
        self.widget.setMinimumWidth(560)
        self._worker = None
        self._installed_any = False

        # ① 角色
        r = QHBoxLayout()
        r.addWidget(CaptionLabel("角色"))
        self.cmb_role = ComboBox(self)
        self._roles = []
        r.addWidget(self.cmb_role, 1)
        self.viewLayout.addLayout(r)

        # ② 服装
        r = QHBoxLayout()
        r.addWidget(CaptionLabel("服装"))
        self.cmb_costume = ComboBox(self)
        self.cmb_costume.addItem("（只拉动作/表情，不下模型）")
        self.cmb_costume.setToolTip(
            "只拉动作/表情也很有用：能给已导入的模型补全动作集")
        r.addWidget(self.cmb_costume, 1)
        self.viewLayout.addLayout(r)

        # ③ 选项
        r = QHBoxLayout()
        self.chk_install = CheckBox("下载后自动装进素材库", self)
        self.chk_install.setChecked(True)
        r.addWidget(self.chk_install)
        r.addStretch(1)
        self.viewLayout.addLayout(r)

        # ④ 进度
        self.pb = ProgressBar(self)
        self.pb.setRange(0, 0)          # 0,0 = 不确定进度（来回跑）
        self.pb.setVisible(False)
        self.viewLayout.addWidget(self.pb)
        self.lbl_prog = CaptionLabel("", self)
        self.lbl_prog.setWordWrap(True)
        self.lbl_prog.setStyleSheet("color:%s;" % TH.t("text_dim"))
        self.viewLayout.addWidget(self.lbl_prog)

        self.yesButton.clicked.connect(self._start)
        self.cancelButton.clicked.connect(self._on_close)
        # 角色变了 -> 重载服装列表
        self.cmb_role.currentIndexChanged.connect(self._reload_costumes)
        # **最后**才填数据：_load_roles 会触发 _reload_costumes，
        # 那时 cmb_costume / lbl_prog 必须已经存在（踩过这个顺序坑）
        self._load_roles(preset_role)

    # ---------- 数据 ----------
    def _load_roles(self, preset_role=""):
        """角色下拉：先用内置表（离线可用），联网后再补全。"""
        import bestdori_import as BI
        self.cmb_role.clear()
        self._roles = []
        preset = str(preset_role or "").strip().lower()
        sel = 0
        for cid in sorted(BI.ROLE_IDS):
            slug, cn = BI.ROLE_IDS[cid]
            self._roles.append(cid)
            self.cmb_role.addItem("%s  %s（%s）" % (cn, slug, cid))
            if preset and (preset == slug.lower() or preset == cn):
                sel = len(self._roles) - 1
        if self._roles:
            self.cmb_role.setCurrentIndex(sel)
            self._reload_costumes()

    def _reload_costumes(self):
        """按当前角色列出服装（联网失败就只留「只拉动作」）。"""
        import bestdori_import as BI
        self.cmb_costume.clear()
        self.cmb_costume.addItem("（只拉动作/表情，不下模型）")
        i = self.cmb_role.currentIndex()
        if i < 0 or i >= len(self._roles):
            return
        cid = self._roles[i]
        self.lbl_prog.setText("正在获取 %s 的服装列表…" % cid)
        try:
            keys = BI.costumes_of(cid)
        except Exception as e:
            self.lbl_prog.setText("获取服装列表失败（可只拉动作）：%s"
                                  % str(e)[:80])
            return
        for k in keys:
            costume = k.split("_", 1)[1] if "_" in k else k
            self.cmb_costume.addItem(costume)
        self.lbl_prog.setText("该角色共 %d 套服装" % len(keys))

    # ---------- 动作 ----------
    def _start(self):
        if self._worker is not None and self._worker.isRunning():
            return
        import bestdori_import as BI
        i = self.cmb_role.currentIndex()
        if i < 0 or i >= len(self._roles):
            self.lbl_prog.setText("请先选角色")
            return
        cid = self._roles[i]
        slug, cn = BI.role_of(cid)
        ci = self.cmb_costume.currentIndex()
        costume_key = ""
        if ci > 0:
            text = self.cmb_costume.currentText()
            costume_key = "%s_%s" % (cid, text)
        out = os.path.join(os.path.expanduser("~"), ".muppet_bestdori", cid)
        self.chk_install.setEnabled(False)
        self.cmb_role.setEnabled(False)
        self.cmb_costume.setEnabled(False)
        self.pb.setVisible(True)
        self.yesButton.setEnabled(False)
        self._worker = _BestdoriWorker(cid, slug, costume_key, out,
                                       self.chk_install.isChecked(), self)
        self._worker.progress.connect(self._on_prog)
        self._worker.finished_ok.connect(self._on_ok)
        self._worker.failed.connect(self._on_fail)
        self._worker.start()

    def _reset_controls(self):
        self.chk_install.setEnabled(True)
        self.cmb_role.setEnabled(True)
        self.cmb_costume.setEnabled(True)
        self.pb.setVisible(False)
        self.yesButton.setEnabled(True)

    def _on_prog(self, text):
        self.lbl_prog.setText(text)

    def _on_ok(self, msg, st):
        self._reset_controls()
        tail = ""
        if st.get("installed"):
            self._installed_any = True
            tail = "\n已装进素材库，切到「角色」页即可看到。"
        elif st.get("costume"):
            tail = "\n文件已下载，可用「导入模型」手动安装。"
        self.lbl_prog.setText("%s\n动作 %d / 表情 %d%s"
                              % (msg, st.get("motions", 0),
                                 st.get("expressions", 0), tail))

    def _on_fail(self, msg):
        self._reset_controls()
        self.lbl_prog.setText("失败：%s" % msg)

    def _on_close(self):
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(3000)
        self.reject()

    def install_done(self):
        """外部据此决定要不要刷新角色页。"""
        return self._installed_any
