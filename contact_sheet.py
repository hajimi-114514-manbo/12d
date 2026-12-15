# -*- coding: utf-8 -*-
"""contact_sheet.py —— 整片缩略图概览（v3.11.20）。

## 存在理由

Agent 想「看懂整片结构」，现在的办法只有反复调 `snapshot` 或
`timeline.sample` —— 5 分钟的片子按 2 秒一个点就是 150 次调用，
每次都取一张全尺寸图。**既慢又费上下文**。

参考方案里说得很准：

> Agent 读取 5 分钟视频，不必取 9000 张图片，而是每隔 2～5 秒生成
> 缩略图，先观察整体结构，再针对异常位置读取原分辨率画面。

本模块做这件事：一次生成 **N 张缩略图拼成一整张图**，
并附**结构化数据**（每格的时间、亮暗、有无背景、人物数）。

## 为什么同时给图和数字

Agent 绝大多数时候看不到图（`read_image` 只返回元数据 —— 2026-12-15
实测确认）。所以**光给拼图没有用**，必须同时给可读的量化信息：

    · 每格时间戳
    · 每格平均亮度（判断黑场/白闪）
    · 每格是否真有背景（黑底 = 掉素材）
    · 每格在场人物数
    · 相邻格的画面差异（判断硬切/慢变）

这样 Agent 不看图也能判断全片结构。

## 缓存/命名（照 snapshot 的教训）

`snapshot` 曾因文件名只精确到秒，同一秒连拍两次覆盖同一文件、
两次拿到同一个 md5（实测踩过）。这里用 秒+毫秒+uuid，并保证不重名。
"""

import contextlib
import os
import tempfile
import time


def _frame_at(wb, proj, t, w, h):
    """渲染 t 时刻的缩略帧（RGB uint8 ndarray）或 None。"""
    import copy
    import numpy as np
    import video_export as VE
    p = copy.copy(proj)
    p["width"], p["height"] = w, h
    # 子图/字幕：概览不需要，省时间也免得字糊成一团
    with contextlib.suppress(Exception):
        p["subtitle"] = False
    try:
        arr = VE.compose_frame(p, t, wb._sources.get,
                               canvas=np.zeros((h, w, 3), np.uint8),
                               aid=getattr(wb, "_cur_aid", None),
                               subtitle=False)
    except Exception:
        return None
    if arr is None:
        return None
    a = np.asarray(arr)
    if a.ndim == 2:
        a = np.stack([a] * 3, -1)
    return a[:, :, :3].astype(np.uint8) if a.shape[2] >= 3 else a


def _stats_of(arr):
    """一帧的量化指标。"""
    import numpy as np
    a = np.asarray(arr, np.float32)
    if a.size == 0:
        return {}
    lum = a.mean(axis=2) if a.ndim == 3 else a
    return {
        "mean": round(float(lum.mean()), 2),
        "min": round(float(lum.min()), 2),
        "max": round(float(lum.max()), 2),
        "black_pct": round(float((lum < 8.0).mean() * 100), 1),
    }


def build(wb, proj, aid=None, samples=24, cols=6, cell_w=None,
          span=None, label=True):
    """生成缩略图总览。

    参数：
      samples  均匀取几张（2~240）
      cols     每行几张（决定网格形状）
      cell_w   每格像素宽（缺省按 samples 自动挑，见下）
      span     [起, 止] 秒（缺省 = 整片）
      label    是否在每格左上角画时间戳

    返回 dict：
      {ok, grid:[{i,t,cell:{row,col},stats:{...},has_bg,figures,note}],
       image_path, image_size, cols, rows, samples, span, duration,
       summary, warnings:[...]}
    """
    import video_model as V

    try:
        dur = float(V.project_duration(proj, aid))
    except Exception:
        dur = 0.0
    if dur <= 0.05:
        return {"ok": False, "error": "工程时长太短（%.3fs）" % dur}

    lo, hi = 0.0, dur
    if isinstance(span, (list, tuple)) and len(span) >= 2:
        with contextlib.suppress(Exception):
            a, b = float(span[0]), float(span[1])
            lo = max(0.0, min(a, b))
            hi = min(dur, max(a, b))
    total = hi - lo
    if total <= 0.05:
        return {"ok": False, "error": "区间太短（%.3f ~ %.3f）" % (lo, hi)}

    try:
        n = int(samples or 24)
    except (TypeError, ValueError):
        n = 24
    n = max(2, min(240, n))

    # ★ 每格至少要有可观的时间跨度，否则「缩略图」看的还是同一帧。
    # 0.05s 的区间能过上面的检查，但若不加这条，span=[8.9,9.0] 会
    # 生成 4 格全是同一画面 —— 既没用又浪费渲染。
    # 阈值取 `min_gap`：默认 0.1s（10fps @30fps 也够看出一帧差别），
    # 且**随 samples 自动放宽**：240 格时每格至少 0.1s 意味着区间要 ≥24s。
    MIN_GAP = 0.1
    if total / float(n) < MIN_GAP:
        # 区间最多能容几格（每格 >= MIN_GAP）
        cap = int(total / MIN_GAP)
        if cap < 2:
            # ★ 连 2 格都放不下 —— 必须报错，不能靠 max(2, cap) 硬凑。
            # 0.06s 分成 2 格 = 每格 0.03s，同一帧渲染两次，纯浪费。
            return {"ok": False,
                    "error": ("区间 %.3fs 太短：至少要 %.1fs 才能分出 2 格"
                              "（当前每格仅 %.3fs）"
                              % (total, MIN_GAP * 2, total / 2.0))}
        max_n = cap
        _note_squeeze = ("%d 格在 %.3fs 区间内每格不足 %.1fs，"
                         "已降为 %d 格" % (n, total, MIN_GAP, max_n))
        n = max_n
    else:
        _note_squeeze = ""
    try:
        cols = int(cols or 6)
    except (TypeError, ValueError):
        cols = 6
    cols = max(1, min(20, cols))
    rows = (n + cols - 1) // cols

    # ---- 每格尺寸：总宽控制在 ~1600px 内，避免图太大不好传 ----
    if cell_w:
        try:
            cw = int(cell_w)
        except (TypeError, ValueError):
            cw = 0
    else:
        cw = 0
    if cw <= 0:
        cw = max(120, min(360, int(1600 / max(1, cols))))
    try:
        pw = int(proj.get("width") or 1920)
        ph = int(proj.get("height") or 1080)
    except (TypeError, ValueError):
        pw, ph = 1920, 1080
    ratio = (ph / float(pw)) if pw > 0 else 9 / 16.0
    ch = max(2, int(round(cw * ratio)) & ~1)   # 偶数高，便于编码

    # ---- 采样时刻：**取每格的中心**，避免第一张永远是 t=0 的黑帧 ----
    step = total / float(n)
    times = [round(lo + step * (i + 0.5), 3) for i in range(n)]

    grid = []
    frames = []
    for i, t in enumerate(times):
        arr = _frame_at(wb, proj, t, cw, ch)
        st = _stats_of(arr) if arr is not None else {}
        # 背景 / 人物：走数据层（比看图更可靠）
        has_bg = None
        figs = -1
        with contextlib.suppress(Exception):
            import video_export as VE
            has_bg = False
            for tr in V._tracks_of(proj, aid):
                if tr.get("kind") != "video" or tr.get("hidden"):
                    continue
                c = VE._track_clip_at(tr, t)
                if c is None:
                    continue
                tn = str(tr.get("name") or "").upper()
                if tn.startswith("BG") or (c.get("layout") or {}).get("cover"):
                    has_bg = True
                    break
        with contextlib.suppress(Exception):
            figs = len(V.figure_clips_at(proj, t))
        grid.append({
            "i": i, "t": t,
            "row": i // cols, "col": i % cols,
            "stats": st,
            "has_bg": has_bg,
            "figures": figs,
            "cell": {"w": cw, "h": ch},
        })
        frames.append(arr)

    # ---- 相邻格差异（判断硬切/慢变） ----
    import numpy as np
    for i in range(1, len(frames)):
        a, b = frames[i - 1], frames[i]
        if a is None or b is None:
            grid[i]["diff_prev"] = None
            continue
        if a.shape != b.shape:
            grid[i]["diff_prev"] = None
            continue
        d = np.abs(a.astype(np.float32) - b.astype(np.float32))
        grid[i]["diff_prev"] = round(float(d.mean()), 2)

    # ---- 诊断 ----
    warn = []
    if _note_squeeze:
        warn.append(_note_squeeze)
    blanks = [g for g in grid if g.get("has_bg") is False]
    if blanks:
        warn.append("%d/%d 个采样点没有背景（会是黑底）：%s"
                    % (len(blanks), len(grid),
                       [round(g["t"], 1) for g in blanks[:8]]))
    blacks = [g for g in grid
              if (g.get("stats") or {}).get("black_pct", 0) > 99.0]
    if blacks:
        warn.append("%d 个采样点几乎全黑：%s"
                    % (len(blacks), [round(g["t"], 1) for g in blacks[:8]]))
    # 大跳变 = 硬切
    cuts = [g for g in grid
            if isinstance(g.get("diff_prev"), (int, float))
            and g["diff_prev"] > 40.0]
    if cuts:
        warn.append("%d 处画面大跳变（可能是硬切）：%s"
                    % (len(cuts), [round(g["t"], 2) for g in cuts[:10]]))

    # ---- 拼图 ----
    image_path = ""
    image_size = None
    try:
        from PIL import Image, ImageDraw
        sheet = Image.new("RGB", (cols * cw, rows * ch), (18, 18, 18))
        for g, arr in zip(grid, frames):
            if arr is None:
                continue
            im = Image.fromarray(arr)
            if im.size != (cw, ch):
                im = im.resize((cw, ch), Image.NEAREST)
            sheet.paste(im, (g["col"] * cw, g["row"] * ch))
        if label:
            d = ImageDraw.Draw(sheet)
            for g in grid:
                x = g["col"] * cw + 3
                y = g["row"] * ch + 2
                txt = "%d" % int(g["t"]) if g["t"] >= 1 else "%.1f" % g["t"]
                # 描边（黑底白字、亮底黑字都能看清）
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    d.text((x + dx, y + dy), txt, fill=(0, 0, 0))
                d.text((x, y), txt, fill=(255, 255, 0))
        # 文件名：照 snapshot 的教训 —— 秒+毫秒+uuid，保证不重名
        stem = time.strftime("muppet_sheet_%Y%m%d_%H%M%S",
                             time.localtime())
        ms = int((time.time() % 1) * 1000)
        path = os.path.join(
            tempfile.gettempdir(),
            "%s_%03d_%s.png" % (stem, ms, os.urandom(4).hex()))
        k = 0
        while os.path.exists(path) and k < 8:
            path = os.path.join(
                tempfile.gettempdir(),
                "%s_%03d_%s%d.png" % (stem, ms, os.urandom(4).hex(), k))
            k += 1
        sheet.save(path)
        image_path = path
        image_size = {"w": sheet.size[0], "h": sheet.size[1]}
    except Exception as e:
        warn.append("拼图保存失败（数据仍可用）：%r" % (e,))

    # ---- 摘要 ----
    means = [g["stats"].get("mean") for g in grid if g.get("stats")]
    summ = "%d 格（%d×%d），%.1f~%.1fs" % (
        n, cols, rows, lo, hi)
    if means:
        summ += "，亮度 %.0f~%.0f" % (min(means), max(means))

    return {
        "ok": True,
        "grid": grid,
        "image_path": image_path,
        "image_size": image_size,
        "cols": cols, "rows": rows, "samples": n,
        "span": [round(lo, 3), round(hi, 3)],
        "duration": round(dur, 3),
        "step_sec": round(step, 3),
        "summary": summ,
        "warnings": warn,
    }
