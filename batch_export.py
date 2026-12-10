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
        self._t0 = 0.0
        self._armed = False      # 是否已观察到导出线程真的跑起来过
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
        self.cancelled = True
        self._stop_timer()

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
        self._armed = False          # 每项重新武装：离开 STARTING 状态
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

        v3.10.3 修：初版只看 `_busy()`，而 `_start_export()` 有同步准备阶段
        （立绘预渲染 + processEvents），worker 还没创建时 `_busy()` 返回 False
        -> 第一项 0.5 秒就被判「完成」，然后立刻起下一项，
        两个工程画面串成一个（实测产物中间帧完全相同）。

        现在用三态：
          STARTING  还没见到 worker —— 宽限期内继续等
          RUNNING   见到过 worker —— 等它 isRunning() 变 False
          DONE      结束
        """
        if self.cancelled:
            self._finish()
            return

        w = getattr(self._wb, "_export_worker", None)
        running = False
        if w is not None:
            try:
                running = bool(w.isRunning())
            except Exception:
                running = False

        if running:
            self._armed = True
            return                       # 正在跑，继续等

        if not self._armed:
            # 还没见过 worker：给 _start_export 的准备阶段留时间
            if time.time() - self._t0 < self.START_GRACE:
                return
            # 宽限期过了仍没起来 -> 视为启动失败
            self._record(False, "导出未启动（超过 %.0f 秒无 worker）"
                         % self.START_GRACE)
            self._next()
            return

        # 见过 worker，现在停了 -> 这一项结束
        it = self.items[self.idx] if 0 <= self.idx < len(self.items) else {}
        p = it.get("path") or ""
        ok = os.path.isfile(p) and os.path.getsize(p) > 0
        self._record(ok, "" if ok else "未产出文件")
        self._next()

    def _finish(self):
        self._stop_timer()
        if self.on_all_done:
            try:
                self.on_all_done(self.results)
            except Exception:
                pass
