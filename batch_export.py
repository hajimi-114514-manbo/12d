# -*- coding: utf-8 -*-
"""欢迎页「批量导出」：勾选工程 -> 设置 -> 按总时长升序排队导出。

## 用户需求（2026-12-10 原话）

> 「在欢迎页右下角做一个批量导出功能，具体实现为点击按钮后，对保存的工程
>   进行勾选，勾选完成后进行导出设置，设置完成后进行排队导出，
>   先导出总时长短的」

## 三个步骤

    ① 勾选     _BatchPickDialog  工程列表（名字/时长/大小），带排序与全选
    ② 设置     _BatchExportDialog 复用 _ExportDialog 的字段，但路径按工程自动生成
    ③ 排队     BatchExportRunner  按总时长升序逐个导，完成一个起下一个

## 为什么「先导总时长短的」

短工程先完成 -> 用户能更早拿到可用产物；长工程放最后，即使中途出问题
（崩溃/关机）也只损失最后一个。这与 OS 调度里 SJF（最短作业优先）
的平均等待时间最小化是同一个道理。

## 与单工程导出的关系

不新造导出链路 —— 复用 `VideoWorkbench._start_export()`。
批量只是「依次调用它，等上一个的 done 信号再发下一个」。
"""
import os
import time

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget,
)

from qfluentwidgets import (
    BodyLabel, CaptionLabel, ComboBox, LineEdit, MessageBoxBase, ProgressBar,
    PushButton, PrimaryPushButton, StrongBodyLabel, SubtitleLabel, TableWidget,
    CheckBox, IconWidget,
)

import ui_theme as TH


# ---------------- 工程信息扫描 ----------------

def scan_projects(dirs):
    """扫描工程目录 -> [{dir, name, dur, frames, size, ok, err}]。

    只收**有 video_project.json** 的目录（视频工程才能导出）。
    时长用 video_model.project_duration 现算（与导出用同一口径）。

    参数：
        dirs  工程目录列表（欢迎页的 items 里已有）

    返回按**时长升序**排好的列表（用户要求的「先导短的」）。
    """
    out = []
    for d in dirs:
        d = str(d or "")
        if not d or not os.path.isdir(d):
            continue
        pj = os.path.join(d, "video_project.json")
        if not os.path.isfile(pj):
            continue
        item = {"dir": d, "name": os.path.basename(d.rstrip("\\/")),
                "dur": 0.0, "frames": 0, "size": 0,
                "ok": True, "err": ""}
        try:
            import json
            import video_model as V
            with open(pj, encoding="utf-8") as f:
                proj = json.load(f)
            dur = float(V.project_duration(proj, None) or 0.0)
            fps = float(proj.get("fps") or 30.0) or 30.0
            item["dur"] = dur
            item["frames"] = int(round(dur * fps))
            item["fps"] = fps
            if dur <= 0:
                item["ok"] = False
                item["err"] = "时长为 0"
        except Exception as e:
            item["ok"] = False
            item["err"] = "读工程失败: %r" % (e,)
        try:
            item["size"] = sum(
                os.path.getsize(os.path.join(r, f))
                for r, _ds, fs in os.walk(d) for f in fs
                if os.path.isfile(os.path.join(r, f)))
        except Exception:
            item["size"] = 0
        out.append(item)
    # 用户要求：先导总时长短的
    out.sort(key=lambda x: (not x["ok"], x["dur"], x["name"]))
    return out


def _human_dur(sec):
    sec = float(sec or 0)
    if sec < 60:
        return "%.1f 秒" % sec
    m, s = divmod(int(round(sec)), 60)
    if m < 60:
        return "%d 分 %02d 秒" % (m, s)
    h, m = divmod(m, 60)
    return "%d 时 %02d 分" % (h, m)


def _human_size(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return ("%.1f %s" % (n, u)) if u != "B" else ("%d B" % int(n))
        n /= 1024.0
    return "%.1f GB" % n


# ---------------- ① 勾选对话框 ----------------

class _BatchPickDialog(MessageBoxBase):
    """勾选要批量导出的工程。按总时长升序显示，带「全选/反选」与合计。"""

    COLS = ("", "工程", "总时长", "帧数", "体积")

    def __init__(self, projects, parent=None):
        super().__init__(parent)
        self._projects = list(projects or [])
        self.viewLayout.addWidget(SubtitleLabel("批量导出 · 选择工程"))
        tip = CaptionLabel(
            "将按**总时长从短到长**依次导出（短工程先完成，长工程放最后，"
            "中途出问题只影响最后一个）。", self)
        tip.setWordWrap(True)
        tip.setStyleSheet("color:%s;" % TH.t("text_dim"))
        self.viewLayout.addWidget(tip)

        # 工具行
        bar = QHBoxLayout()
        self.btn_all = PushButton("全选", self)
        self.btn_none = PushButton("全不选", self)
        self.btn_rev = PushButton("反选", self)
        for b in (self.btn_all, self.btn_none, self.btn_rev):
            b.setFixedHeight(30)
            bar.addWidget(b)
        bar.addStretch(1)
        self.lbl_sum = CaptionLabel("", self)
        self.lbl_sum.setStyleSheet("color:%s;" % TH.t("text"))
        bar.addWidget(self.lbl_sum)
        self.viewLayout.addLayout(bar)

        # 表格
        self.table = TableWidget(self)
        self.table.setColumnCount(len(self.COLS))
        self.table.setHorizontalHeaderLabels(list(self.COLS))
        self.table.verticalHeader().hide()
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setMinimumHeight(320)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(1, hh.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 40)
        self.table.setColumnWidth(2, 110)
        self.table.setColumnWidth(3, 90)
        self.table.setColumnWidth(4, 100)
        self.viewLayout.addWidget(self.table)

        self._checks = []
        self._fill()

        self.btn_all.clicked.connect(lambda: self._set_all(True))
        self.btn_none.clicked.connect(lambda: self._set_all(False))
        self.btn_rev.clicked.connect(self._invert)

        self.yesButton.setText("下一步：导出设置")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(720)
        self._update_sum()

    def _fill(self):
        self.table.setRowCount(len(self._projects))
        self._checks = []
        for r, p in enumerate(self._projects):
            cb = CheckBox(self.table)
            cb.setChecked(bool(p.get("ok")))
            cb.setEnabled(bool(p.get("ok")))
            holder = QWidget(self.table)
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setAlignment(Qt.AlignCenter)
            hl.addWidget(cb)
            self.table.setCellWidget(r, 0, holder)
            self._checks.append(cb)

            name = p.get("name") or ""
            if not p.get("ok"):
                name = "%s（%s）" % (name, p.get("err") or "不可导出")
            self.table.setItem(r, 1, _cell(name, ok=p.get("ok")))
            self.table.setItem(r, 2, _cell(_human_dur(p.get("dur"))))
            self.table.setItem(r, 3, _cell(str(p.get("frames") or 0)))
            self.table.setItem(r, 4, _cell(_human_size(p.get("size"))))
            cb.stateChanged.connect(lambda _s: self._update_sum())
        self.table.resizeRowsToContents()

    def _set_all(self, on):
        for cb in self._checks:
            if cb.isEnabled():
                cb.setChecked(bool(on))

    def _invert(self):
        for cb in self._checks:
            if cb.isEnabled():
                cb.setChecked(not cb.isChecked())

    def _update_sum(self):
        n = 0
        dur = 0.0
        for cb, p in zip(self._checks, self._projects):
            if cb.isChecked() and p.get("ok"):
                n += 1
                dur += float(p.get("dur") or 0)
        self.lbl_sum.setText("已选 %d 个 · 合计 %s" % (n, _human_dur(dur)))
        self.yesButton.setEnabled(n > 0)

    def selected(self):
        """返回勾选的工程（已按时长升序）。"""
        out = [p for cb, p in zip(self._checks, self._projects)
               if cb.isChecked() and p.get("ok")]
        out.sort(key=lambda x: (x["dur"], x["name"]))
        return out


def _cell(text, ok=True):
    """表格单元格。用 Qt 原生 QTableWidgetItem ——
    qfluentwidgets 没有 TableWidgetItem（实测 hasattr 为 False），
    项目其他地方（welcome_window 的最近列表）也是用 Qt 原生的。"""
    from PySide6.QtWidgets import QTableWidgetItem
    it = QTableWidgetItem(str(text))
    it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
    if not ok:
        it.setForeground(QColor(TH.t("text_dim")))
    return it


# ---------------- ② 导出设置对话框 ----------------

class _BatchExportDialog(MessageBoxBase):
    """批量导出的设置：只放**与工程无关**的项。

    保存路径不在这里设 —— 每个工程自动输出到
    `<工程目录>/<工程名>.mp4`，避免 30 个工程手填 30 次路径。
    重名自动加 `_2` `_3` 后缀。
    """

    _RES_SCALES = [1.0, 0.6667, 0.5, 0.4444]
    _RES_TAGS = ["跟工程", "720p", "540p", "480p"]
    _FPS_VALS = [None, 60, 30, 24, 15]

    def __init__(self, projects, parent=None):
        super().__init__(parent)
        self._projects = list(projects or [])
        self.viewLayout.addWidget(SubtitleLabel("批量导出 · 设置"))

        n = len(self._projects)
        tot = sum(float(p.get("dur") or 0) for p in self._projects)
        head = CaptionLabel(
            "共 %d 个工程，合计时长 %s。将按**从短到长**依次导出。"
            % (n, _human_dur(tot)), self)
        head.setWordWrap(True)
        head.setStyleSheet("color:%s;" % TH.t("text"))
        self.viewLayout.addWidget(head)

        # 读联动表默认值（与单工程导出同一个源）
        try:
            import motion_table as _MT
            ed = _MT.export_defaults()
        except Exception:
            ed = {}
        self._defs = ed

        # ① 输出位置：工程目录（推荐）/ 统一目录
        r0 = QHBoxLayout()
        r0.addWidget(BodyLabel("输出到"))
        self.cmb_where = ComboBox(self)
        self.cmb_where.addItems(["每个工程的目录（推荐）", "统一输出到一个目录…"])
        self.cmb_where.setCurrentIndex(0)
        r0.addWidget(self.cmb_where, 1)
        self.viewLayout.addLayout(r0)

        r0b = QHBoxLayout()
        r0b.addWidget(CaptionLabel("统一目录"))
        self.ed_dir = LineEdit(self)
        self.ed_dir.setPlaceholderText("选择「统一输出」后填这里的目录")
        self.ed_dir.setEnabled(False)
        r0b.addWidget(self.ed_dir, 1)
        self.btn_dir = PushButton("浏览…", self)
        r0b.addWidget(self.btn_dir)
        self.viewLayout.addLayout(r0b)

        def _on_where(i):
            uni = (i == 1)
            self.ed_dir.setEnabled(uni)
            self.btn_dir.setEnabled(uni)
        self.cmb_where.currentIndexChanged.connect(_on_where)
        _on_where(0)
        self.btn_dir.clicked.connect(self._pick_dir)

        # ② 分辨率
        r1 = QHBoxLayout()
        r1.addWidget(BodyLabel("分辨率"))
        self.cmb_res = ComboBox(self)
        self.cmb_res.addItems(
            ["跟工程"] + ["%s×…" % t for t in self._RES_TAGS[1:]])
        with_suppress = __import__("contextlib").suppress
        with with_suppress(Exception):
            sc = float(ed.get("scale") if ed.get("scale") is not None else 1.0)
            for i, s in enumerate(self._RES_SCALES):
                if abs(s - sc) < 1e-6:
                    self.cmb_res.setCurrentIndex(i)
                    break
        r1.addWidget(self.cmb_res, 1)
        self.viewLayout.addLayout(r1)

        # ③ 帧率
        r2 = QHBoxLayout()
        r2.addWidget(BodyLabel("帧率"))
        self.cmb_fps = ComboBox(self)
        lbls = ["跟工程"] + ["%dfps" % f for f in self._FPS_VALS[1:]]
        self.cmb_fps.addItems(lbls)
        with with_suppress(Exception):
            fv = ed.get("fps")
            if fv is None:
                self.cmb_fps.setCurrentIndex(0)
            else:
                for i, v in enumerate(self._FPS_VALS):
                    if v is not None and abs(v - float(fv)) < 1e-6:
                        self.cmb_fps.setCurrentIndex(i)
                        break
        r2.addWidget(self.cmb_fps, 1)
        self.viewLayout.addLayout(r2)

        # ④ 线程 / 编码 / 动画
        r3 = QHBoxLayout()
        r3.addWidget(BodyLabel("并行线程"))
        self.cmb_workers = ComboBox(self)
        try:
            import video_export as _VE
            dw, uw = _VE.export_worker_limits()
            dw, uw = int(dw), int(uw)
        except Exception:
            dw, uw = 1, max(1, int(os.cpu_count() or 1))
        self._worker_dw, self._worker_uw = dw, uw
        self.cmb_workers.addItems(
            ["%d 线程%s" % (i, "（推荐）" if i == dw else "")
             for i in range(1, uw + 1)])
        self.cmb_workers.setCurrentIndex(max(0, dw - 1))
        with with_suppress(Exception):
            wv = ed.get("workers")
            if wv is not None:
                self.cmb_workers.setCurrentIndex(
                    max(0, min(uw, int(wv)) - 1))
        r3.addWidget(self.cmb_workers, 1)
        self.viewLayout.addLayout(r3)

        r4 = QHBoxLayout()
        r4.addWidget(BodyLabel("编码"))
        self.cmb_enc = ComboBox(self)
        self._enc_opts = []
        try:
            import video_export as _VE2
            avail = _VE2.video_encoder_options()
            for cc, lb in _VE2.VIDEO_ENCODERS:
                if cc in avail:
                    self._enc_opts.append((cc, lb))
        except Exception:
            self._enc_opts = [("mp4v", "兼容（小体积）")]
        if not self._enc_opts:
            self._enc_opts = [("mp4v", "兼容（小体积）")]
        self.cmb_enc.addItems([lb for _c, lb in self._enc_opts])
        with with_suppress(Exception):
            cv = ed.get("codec")
            want = str(cv).lower() if cv else "mp4v"
            for i, (cc, _lb) in enumerate(self._enc_opts):
                if str(cc).lower() == want:
                    self.cmb_enc.setCurrentIndex(i)
                    break
        r4.addWidget(self.cmb_enc, 1)
        self.viewLayout.addLayout(r4)

        r5 = QHBoxLayout()
        r5.addWidget(BodyLabel("立绘动画"))
        self.cmb_anim = ComboBox(self)
        self.cmb_anim.addItems(["逐帧动画（较慢，人物会动）", "定格（快）"])
        self.cmb_anim.setCurrentIndex(0 if ed.get("animate", True) else 1)
        r5.addWidget(self.cmb_anim, 1)
        self.viewLayout.addLayout(r5)

        r6 = QHBoxLayout()
        self.chk_noaudio = CheckBox("不含音轨（只导画面）", self)
        with with_suppress(Exception):
            self.chk_noaudio.setChecked(not bool(ed.get("with_audio", True)))
        r6.addWidget(self.chk_noaudio)
        r6.addStretch(1)
        self.viewLayout.addLayout(r6)

        # ⑤ 排队顺序说明
        order = self._projects[:6]
        txt = " → ".join("%s(%s)" % (p["name"], _human_dur(p["dur"]))
                         for p in order)
        if len(self._projects) > 6:
            txt += " → …（共 %d 个）" % len(self._projects)
        lbl = CaptionLabel("导出顺序：" + txt, self)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color:%s;" % TH.t("text_dim"))
        self.viewLayout.addWidget(lbl)

        self.yesButton.setText("开始排队导出")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(560)

    def _pick_dir(self):
        from PySide6.QtWidgets import QFileDialog
        d = QFileDialog.getExistingDirectory(self, "选择统一输出目录",
                                            self.ed_dir.text() or "")
        if d:
            self.ed_dir.setText(d)

    def values(self):
        return {
            "uniform_dir": (self.ed_dir.text().strip()
                            if self.cmb_where.currentIndex() == 1 else ""),
            "scale": self._RES_SCALES[max(0, self.cmb_res.currentIndex())],
            "fps": self._FPS_VALS[max(0, self.cmb_fps.currentIndex())],
            "workers": max(1, self.cmb_workers.currentIndex() + 1),
            "codec": (self._enc_opts[max(0, self.cmb_enc.currentIndex())][0]
                      if self._enc_opts else "mp4v"),
            "animate": self.cmb_anim.currentIndex() == 0,
            "with_audio": not self.chk_noaudio.isChecked(),
        }


# ---------------- ③ 排队执行器 ----------------

class BatchExportRunner(object):
    """按顺序导出工程：导完一个，自动起下一个。

    不自己渲染 —— 每次调用 `wb._start_export(...)` 复用单工程链路，
    然后等 `wb._export_done` 被调用来判断完成。

    ## 为什么用「轮询 + 回调包装」而不是信号

    `_export_done` 是普通方法（不是 Signal），批量里不能直接 connect。
    两种做法：
      · 猴子补丁替换 wb._export_done  -> 侵入性强、易残留
      · 轮询 `wb._export_worker` 是否还在跑 -> 简单、可取消

    这里用轮询（QTimer 500ms）：`_export_worker.isRunning()` 为 False
    且已过短冷却，就算这一项结束。
    """

    def __init__(self, on_item_done=None, on_all_done=None, parent=None):
        self.items = []          # [{dir, name, dur, path}]
        self.opts = {}
        self.idx = -1
        self.results = []        # [{name, ok, path, msg, elapsed}]
        self.cancelled = False
        self._finished = False   # _finish 幂等标志
        # v3.10.4：取消时等线程退出的结果 (stopped, waited)，供消息展示
        self._cancel_note = None
        self._t0 = 0.0
        self._armed = False      # 是否已观察到**这一项**真的在产出/在跑
        self._sig0 = None        # 这一项开始时的产物指纹（(mtime,size) 或 None）
        self.on_item_done = on_item_done
        self.on_all_done = on_all_done
        self._timer = None
        self._parent = parent
        self._wb = None

    # 启动宽限期：_start_export 的同步准备（立绘预渲染 + processEvents）
    # 实测在 4话/5话 这类有立绘的工程上要几秒；给足 90 秒防止误判。
    # 真起不来的情况（工程损坏、模块缺失）也会在这之后报明确错误。
    START_GRACE = 90.0

    # ---- 规划输出路径 ----
    @staticmethod
    def plan_paths(items, opts):
        """给每个工程算输出路径；重名自动加 _2 _3。"""
        uni = (opts.get("uniform_dir") or "").strip()
        used = set()
        out = []
        for p in items:
            d = p["dir"]
            stem = p.get("name") or os.path.basename(d.rstrip("\\/"))
            base_dir = uni if uni else d
            cand = os.path.join(base_dir, stem + ".mp4")
            k = 2
            while cand.lower() in used or os.path.isfile(cand):
                cand = os.path.join(base_dir, "%s_%d.mp4" % (stem, k))
                k += 1
            used.add(cand.lower())
            q = dict(p)
            q["path"] = cand
            out.append(q)
        return out

    # ---- 启动 ----
    def start(self, wb, items, opts):
        from PySide6.QtCore import QTimer
        self._wb = wb
        self.opts = dict(opts or {})
        self.items = self.plan_paths(list(items or []), self.opts)
        self.idx = -1
        self.results = []
        self.cancelled = False
        self._finished = False
        if not self.items:
            if self.on_all_done:
                self.on_all_done(self.results)
            return False
        self._timer = QTimer()
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._next()
        return True

    def cancel(self):
        """取消批量：停当前项 + 不再起新项 + 立刻通知结束。

        ## 三步都要做

        ① **停掉正在跑的导出** —— `VideoExportWorker.cancel()` 会置
           `_cancel=True` 并 `pump().abort()`（叫醒卡在泵上的合成线程）。
           不调它的话，用户点了取消导出还在后台跑，程序退出时会出现
           `QThread: Destroyed while thread is still running`（实测）。

        ② 置 cancelled 让 `_next()` 不再起新项

        ③ `_finish()` 立刻回调 —— 初版只停 timer 等下一次 `_tick`，
           但 timer 停了 `_tick` 永不再来，`on_all_done` 就永远不触发。
        """
        self.cancelled = True
        w = getattr(self._wb, "_export_worker", None)
        if w is not None:
            with __import__("contextlib").suppress(Exception):
                w.cancel()          # 置 _cancel + abort 泵，立即生效
        # v3.10.4（GPT 审查指出 P2-A）：**等线程真的退出再上报结束**。
        #
        # 初版只调 w.cancel() 就立刻 _finish() —— cancel() 只是置标志
        # + abort 泵，线程要用几帧时间收尾（关 writer、存 manifest、
        # 释放 cv2）。这期间：
        #   · 界面已显示「全部结束」
        #   · 用户可能立刻改工程/再点导出（两个导出撞同一目录）
        #   · 程序退出会看到 QThread: Destroyed while thread is running
        #
        # 这里做「尽力等待」：主线程不能真的阻塞（否则界面冻住），
        # 所以用一个**短超时的轮询**：最多等 CANCEL_WAIT 秒，每轮让出
        # 事件循环。超时了也照常上报，但在消息里说明「仍在收尾」。
        _waited = self._wait_worker_stop(w)
        self._cancel_note = _waited
        self._finish()

    # 取消时最多等多久（秒）。取 8 秒：正常收尾 < 1 秒，
    # 8 秒足够覆盖最坏情况（大 manifest 写盘 + 释放大缓冲）。
    CANCEL_WAIT = 8.0

    def _wait_worker_stop(self, w, timeout=None):
        """轮询等导出线程退出。返回 (stopped, waited_seconds)。

        主线程**不能**用 QThread.wait() 长时间阻塞（界面会假死），
        所以这里每 50ms 让出一次事件循环再检查。
        """
        if w is None:
            return True, 0.0
        timeout = self.CANCEL_WAIT if timeout is None else float(timeout)
        t0 = time.time()
        try:
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance()
        except Exception:
            app = None
        while time.time() - t0 < timeout:
            with __import__("contextlib").suppress(Exception):
                if not w.isRunning():
                    return True, time.time() - t0
            if app is not None:
                with __import__("contextlib").suppress(Exception):
                    app.processEvents()
            time.sleep(0.05)
        return False, time.time() - t0

    def _stop_timer(self):
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
            self._timer = None

    def _busy(self):
        """当前是否有导出线程在跑。

        ## 为什么不能只看 isRunning()

        实测（2026-12-10 端到端测试）：第一项 0.5 秒就被判定「完成」，
        然后立刻起第二项 —— 因为 `_start_export()` 里有同步准备工作
        （立绘预渲染、processEvents），worker 对象还没创建，`isRunning()`
        无从判断，轮询看到「没有 worker」就当成结束了。

        修法：加了 `_armed` 状态机 ——
          · _next() 开始时 _armed=False
          · 只有**观察到过** worker 在跑，才置 _armed=True
          · _tick 里：_armed 为 False 时，若已超过宽限期仍没见到 worker，
            视为「启动失败」；见到 worker 则转 _armed=True
        这样既不误判「还没起来」，也不会永远等下去。
        """
        w = getattr(self._wb, "_export_worker", None)
        if w is None:
            return False
        try:
            return bool(w.isRunning())
        except Exception:
            return False

    def _next(self):
        """开始下一个。

        ## 关键：必须先 load_dir 换工程

        `_start_export` 导出的是 **wb.proj 的当前状态**。批量里每个工程
        内容不同，不换就成了「同一个工程导 N 次」。

        `VideoWorkbench.load_dir(d)` 会替换 self.proj / proj_dir / _sources，
        并且 seek(0) —— 所以必须在每次 _start_export 之前调。

        第一个工程的 load_dir 由调用方（_on_batch_export）在进视频窗时
        已经做过，这里**仍然再调一次**：保持所有项走同一条路径，
        避免「第一个用打开时的状态、其余用 reload 后的状态」这种不对称。
        """
        if self.cancelled:
            self._finish()
            return
        self.idx += 1
        if self.idx >= len(self.items):
            self._finish()
            return
        it = self.items[self.idx]
        self._t0 = time.time()
        self._armed = False          # 每项重新武装
        self._sig0 = self._file_sig(it.get("path") or "")   # 记录起始指纹
        o = self.opts
        try:
            # ① 换工程
            ld = getattr(self._wb, "load_dir", None)
            if callable(ld):
                if not ld(it["dir"]):
                    self._record(False, "加载工程失败")
                    self._next()
                    return
            # ② 起导出
            self._wb._start_export(
                it["path"], float(o.get("scale") or 1.0),
                o.get("fps"), int(o.get("workers") or 4),
                bool(o.get("animate", True)),
                o.get("codec"), 0.0, None,
                bool(o.get("with_audio", True)))
        except Exception as e:
            self._record(False, "启动失败: %r" % (e,))
            self._next()

    def _record(self, ok, msg=""):
        it = self.items[self.idx] if 0 <= self.idx < len(self.items) else {}
        rec = {"name": it.get("name", "?"), "path": it.get("path", ""),
               "ok": ok, "msg": msg,
               "elapsed": round(time.time() - self._t0, 1)}
        self.results.append(rec)
        if self.on_item_done:
            try:
                self.on_item_done(self.idx, len(self.items), rec)
            except Exception:
                pass

    def _tick(self):
        """每 500ms 看一次当前项是否结束。

        ## 为什么不能只看 worker.isRunning()（2026-12-10 实测两次踩到）

        `wb._export_worker` 是**同一个属性**，`_start_export` 只是把它替换成
        新对象。于是「起下一项」之后、新 worker 赋值之前的那一小段时间里，
        轮询看到的还是**上一个工程的 worker**：

            实测时序（20ms 密轮询）：
              t=5.59  idx=1  armed=False  running=True   <- 上一个还在跑
              t=5.61  idx=1  armed=True   running=True   <- 误当成第2项起来了
              t=6.03  idx=2  armed=False  running=True   <- 第3项同样

        结果是第 2、3 项都在 0.4 秒就被判「完成」（其实上一个刚巧停了），
        产物没写出来。而正式跑时 500ms 的粒度又恰好错过启动窗口，
        于是每项都等满 START_GRACE(90s) 才判失败。

        ## 现在的判据：看**产物文件**

        每项开始时记下产物路径与它的 mtime/size（可能不存在）。
        判定「这一项真的跑过」的条件是二选一：
          · 产物是新出现/变大  -> 已经在写，armed
          · worker 在跑且产物路径匹配当前项（用 wb 的 path 属性对照）

        比 isRunning() 可靠得多，因为它直接对应「这一项有没有产出」。
        """
        if self.cancelled:
            self._finish()
            return

        it = self.items[self.idx] if 0 <= self.idx < len(self.items) else {}
        path = it.get("path") or ""
        sig = self._file_sig(path)

        if sig != self._sig0:
            # 产物出现/变大 -> 这项在写（或已写完）
            self._armed = True

        w = getattr(self._wb, "_export_worker", None)
        running = False
        if w is not None:
            try:
                running = bool(w.isRunning())
            except Exception:
                running = False

        if running:
            # worker 在跑。只有它属于**当前项**才算 armed。
            # 用 wb.path 对照：_start_export 会把 self.path 设成当前输出。
            wpath = ""
            with __import__("contextlib").suppress(Exception):
                wpath = str(getattr(w, "path", "") or "")
            if not wpath or not path or \
                    os.path.normcase(os.path.abspath(wpath)) == \
                    os.path.normcase(os.path.abspath(path)):
                self._armed = True
            return

        if not self._armed:
            # 没见过这一项的任何迹象：给准备阶段留时间
            if time.time() - self._t0 < self.START_GRACE:
                return
            self._record(False, "导出未启动（超过 %.0f 秒无产物、无 worker）"
                         % self.START_GRACE)
            self._next()
            return

        # armed 且 worker 停了 -> 这一项结束
        ok, why = self._verify_media(path)
        self._record(ok, why)
        self._next()

    @staticmethod
    def _verify_media(path):
        """校验产物是**能解码的真视频**（v3.10.4，修 P2-B）。

        ## 为什么不能只看「文件非空」

        初版是 ok = sig[1] > 0 —— 只要文件有字节就算成功。
        但导出中途崩溃/取消时写出的 mp4 **没有 moov atom**
        （实测：p2_r1.mp4 32.69 MB，cv2.VideoCapture 报
        moov atom not found，帧数 -1）。那种文件播放器打不开，
        却被批量导出报成「成功」。

        ## 校验什么

        用 cv2.VideoCapture 打开并读帧数：
          · 打不开 / 帧数 <= 0  -> 失败（moov 缺失或编码器没写头）
          · 读第一帧失败         -> 失败（有头但数据坏）
          · 都通过               -> 成功，返回真实帧数

        代价：每个产物一次 open + 一帧解码（几十毫秒），
        相对一个工程几分钟的导出可忽略。

        返回 (ok, 说明)。
        """
        if not path or not os.path.isfile(path):
            return False, "未产出文件"
        try:
            sz = os.path.getsize(path)
        except OSError:
            return False, "读不到文件大小"
        if sz <= 0:
            return False, "产物 0 字节"
        try:
            import cv2
            cap = cv2.VideoCapture(str(path))
            try:
                if not cap.isOpened():
                    return False, ("产物无法打开（%d 字节，可能是" 
                                   "moov 缺失的未完成文件）" % sz)
                n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                if n <= 0:
                    return False, ("产物帧数为 0（%d 字节，可能是" 
                                   "moov 缺失的未完成文件）" % sz)
                okf, _frame = cap.read()
                if not okf:
                    return False, "产物读不到首帧（数据损坏）"
                return True, "%d 帧 / %.1f MB" % (n, sz / 1048576.0)
            finally:
                with __import__("contextlib").suppress(Exception):
                    cap.release()
        except ImportError:
            # 没有 cv2 时退回「非空即成功」，但要在消息里说明降级
            return True, "%d 字节（无法校验，cv2 不可用）" % sz
        except Exception as e:
            return False, "产物校验异常: %r" % (e,)

    @staticmethod
    def _file_sig(path):
        """(mtime_ns, size) 或 None。用于判断产物是否有变化。"""
        if not path:
            return None
        try:
            st = os.stat(path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _finish(self):
        """结束并回调。**幂等** —— 只回调一次。

        v3.10.3：`cancel()` 会直接调它，而 `_tick` 里发现 `cancelled`
        也会调 —— 不防重的话 `on_all_done` 会被调两次
        （调用方弹两个「完成」提示）。
        """
        if self._finished:
            return
        self._finished = True
        self._stop_timer()
        if self.on_all_done:
            try:
                self.on_all_done(self.results)
            except Exception:
                pass
