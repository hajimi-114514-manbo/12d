# -*- coding: utf-8 -*-
"""preview_segments.py —— 普通预览的**磁盘分段预渲染缓存**。

## 为什么改成磁盘分段（用户要求 2026-12-24）

原来的 `preview_cache.PreviewFrameCache` 把预渲染帧放在内存里，按离播放头
最远淘汰（200MB / 360 帧）。问题是：
  · 内存装不下整片（16 分钟的片子按 480p 也要几百 MB），看过的地方一被
    淘汰，重看又要现场渲染；
  · 「淘汰」等于白渲染 —— 用户明确说「淘汰就不用了」。

现在改成：**30 秒一段，预渲染成 mp4 放到硬盘上的工程专属文件夹里**，
播放时直接读硬盘（顺序读只要几毫秒一帧）；工程改动后，**受影响分段的
旧文件删除并重新渲染**，没改动的分段继续复用。

## 目录结构

    <root>/<工程名>_<工程路径hash>/
        manifest.json        每段的签名 sig / 帧数 / 文件名 / 大小
        seg_0000.mp4         第 0 段（0~30s）
        seg_0001.mp4         第 1 段（30~60s）
        ...

`manifest.json` 的 `segments` 里只保留**当前有效**的分段；签名对不上或
文件缺失的段在 `refresh()` 里会被**删除旧文件**并进入待重渲列表。

## 线程模型

  · 主线程：`refresh()`（算签名、删旧段、更新 manifest）、`read_frame()`
    （播放读盘）、`close()`；
  · 后台渲染线程：`next_task()` 取任务 → 自己写临时文件 → `finish_render()`
    原子替换成正式文件。
  所有状态都由 `RLock` 保护；`read_frame()` 的顺序读在锁内完成（mp4v 480p
  单帧解码约 1~3ms，可接受）。

## 帧号口径

段 i 覆盖时间 `[i*seg_sec, min(duration, (i+1)*seg_sec))`。
在 `fps` 网格上帧号区间是 `[round(t0*fps), round(t1*fps))`，
mp4 里的第 `local` 帧对应绝对帧号 `k0 + local`、时间 `(k0+local)/fps`。
播放时 `t` 用 `floor(t*fps - k0)` 取「当前应显示的那一帧」（帧保持），
暂停定位用 `exact`（只有正好落在网格上才命中，否则返回 None 让调用方
现场渲染，保证暂停画面精确）。
"""
import contextlib
import json
import math
import os
import threading
import time

import cv2

SEGMENT_SEC = 30.0
MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1


def segment_count(duration, seg_sec=SEGMENT_SEC):
    """总时长 -> 分段数（0 时长 = 0 段）。"""
    try:
        d = float(duration)
        s = float(seg_sec)
    except (TypeError, ValueError):
        return 0
    if d <= 0 or s <= 0:
        return 0
    return int(math.ceil(d / s - 1e-9))


def segment_frame_range(idx, duration, fps, seg_sec=SEGMENT_SEC):
    """第 idx 段：返回 (t0, t1, k0, k1)。k0/k1 是 fps 网格上的绝对帧号。"""
    idx = int(idx)
    t0 = idx * float(seg_sec)
    t1 = min(float(duration), (idx + 1) * float(seg_sec))
    k0 = int(round(t0 * float(fps)))
    k1 = int(round(t1 * float(fps)))
    if k1 < k0:
        k1 = k0
    return t0, t1, k0, k1


def segment_filename(idx):
    return "seg_%04d.mp4" % int(idx)


class SegmentReader(object):
    """读单个分段 mp4。顺序读优先（`read()`），跳转才用 `set(POS_FRAMES)`。"""

    def __init__(self, path):
        self.path = str(path)
        self._lock = threading.Lock()
        self._cap = None
        self._ok = False
        self._next = 0
        self._frames = 0
        try:
            self._cap = cv2.VideoCapture(self.path)
            self._ok = bool(self._cap is not None and self._cap.isOpened())
            if self._ok:
                self._frames = int(round(
                    self._cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0))
        except Exception:
            self._ok = False
            self._frames = 0

    def ok(self):
        return bool(self._ok)

    def frame_count(self):
        return int(self._frames)

    def read_rgb(self, idx):
        """读第 idx 帧（0 基）-> RGB uint8 ndarray；失败 None。"""
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            return None
        if idx < 0:
            return None
        with self._lock:
            cap = self._cap
            if not self._ok or cap is None:
                return None
            try:
                # 往后跳太远 / 往前回退：seek；只差几帧就 grab 过去（更快）
                if idx < self._next or (idx - self._next) > 8:
                    with contextlib.suppress(Exception):
                        cap.set(cv2.CAP_PROP_POS_FRAMES, float(idx))
                    self._next = idx
                while self._next < idx:
                    if not cap.grab():
                        return None
                    self._next += 1
                ok, fr = cap.read()
                if not ok or fr is None or getattr(fr, "size", 0) == 0:
                    return None
                self._next = idx + 1
                if fr.ndim == 2:
                    return cv2.cvtColor(fr, cv2.COLOR_GRAY2RGB)
                if fr.shape[2] == 4:
                    return cv2.cvtColor(fr, cv2.COLOR_BGRA2RGB)
                return cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)
            except Exception:
                return None

    def close(self):
        with self._lock:
            cap = self._cap
            self._cap = None
            self._ok = False
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

class PreviewSegmentStore(object):
    """一个工程的磁盘分段缓存（manifest + 分段文件 + 读句柄 + 任务选择）。"""

    def __init__(self, root_dir, fps, width, height, seg_sec=SEGMENT_SEC):
        self.dir = os.path.abspath(str(root_dir))
        os.makedirs(self.dir, exist_ok=True)
        self.fps = float(fps)
        self.width = int(width)
        self.height = int(height)
        self.seg_sec = float(seg_sec)
        self._lock = threading.RLock()
        self._closed = False
        self._manifest_path = os.path.join(self.dir, MANIFEST_NAME)
        self._segments = {}       # idx -> {"sig","frames","file","size"}（有效段）
        self._sigs = {}           # idx -> 当前工程算出来的期望签名
        self._readers = {}        # idx -> SegmentReader
        self._duration = 0.0
        self.stats = {"rendered": 0, "invalidated": 0, "hits": 0, "misses": 0}
        self._load()

    # ---------------- manifest ----------------
    def _load(self):
        man = None
        try:
            with open(self._manifest_path, encoding="utf-8") as f:
                man = json.load(f)
        except Exception:
            man = None
        same = isinstance(man, dict) and man.get("version") == MANIFEST_VERSION
        if same:
            try:
                same = (abs(float(man.get("fps") or 0) - self.fps) < 1e-6
                        and int(man.get("width") or 0) == self.width
                        and int(man.get("height") or 0) == self.height
                        and abs(float(man.get("seg_sec") or 0) - self.seg_sec) < 1e-6)
            except (TypeError, ValueError):
                same = False
        if not same:
            # 分辨率 / 帧率 / 段长变了：旧视频全部作废（删掉）
            self._purge_media()
            man = {"version": MANIFEST_VERSION, "fps": self.fps,
                   "width": self.width, "height": self.height,
                   "seg_sec": self.seg_sec, "segments": {}}
        segs = man.get("segments")
        if not isinstance(segs, dict):
            segs = {}
        clean = {}
        for ks, ent in segs.items():
            try:
                idx = int(ks)
            except (TypeError, ValueError):
                continue
            if idx < 0 or not isinstance(ent, dict):
                continue
            fn = str(ent.get("file") or segment_filename(idx))
            path = os.path.join(self.dir, fn)
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
            if size <= 0:
                continue
            try:
                frames = int(ent.get("frames") or 0)
            except (TypeError, ValueError):
                frames = 0
            if frames <= 0:
                continue
            clean[idx] = {"sig": str(ent.get("sig") or ""), "frames": frames,
                          "file": fn, "size": int(size)}
        man["segments"] = clean
        self._manifest = man
        self._segments = clean
        # 清理上次异常退出留下的临时文件（超过 10 分钟的才算，避免误删
        # 另一个还活着的窗口正在写的 tmp）
        try:
            now = time.time()
            for fn in os.listdir(self.dir):
                if fn.startswith(".tmp_"):
                    p = os.path.join(self.dir, fn)
                    try:
                        if now - os.path.getmtime(p) > 600:
                            self._remove(p)
                    except OSError:
                        pass
        except OSError:
            pass
        self._save_manifest()

    def _purge_media(self):
        try:
            names = os.listdir(self.dir)
        except OSError:
            return
        for fn in names:
            if (fn.startswith("seg_") and fn.endswith(".mp4")) or \
                    fn.startswith(".tmp_"):
                self._remove(os.path.join(self.dir, fn))

    def _save_manifest(self):
        man = dict(self._manifest)
        man["segments"] = {str(k): dict(v) for k, v in self._segments.items()}
        tmp = self._manifest_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(man, f, ensure_ascii=False)
            os.replace(tmp, self._manifest_path)
        except Exception:
            try:
                os.remove(tmp)
            except Exception:
                pass

    def _remove(self, path):
        for _ in range(4):
            try:
                os.remove(path)
                return True
            except FileNotFoundError:
                return True
            except Exception:
                time.sleep(0.02)
        return False

    def _close_reader(self, idx):
        r = self._readers.pop(idx, None)
        if r is not None:
            try:
                r.close()
            except Exception:
                pass

    def _drop_segment(self, idx):
        """删除某段的磁盘文件与条目（先关读句柄，Windows 下才删得掉）。"""
        ent = self._segments.pop(idx, None)
        self._close_reader(idx)
        if ent is not None:
            self._remove(os.path.join(self.dir, str(ent.get("file")
                                                   or segment_filename(idx))))

    # ---------------- 主线程：校验签名 ----------------
    def refresh(self, duration, sigs):
        """按最新工程内容校验各段。

        `sigs`：按段号顺序的签名列表（长度 = 当前段数）。
        返回 **被作废/需要重新渲染** 的段号列表（旧文件已删除）。
        签名不变且文件完好的段保留（不重渲）。
        """
        with self._lock:
            if self._closed:
                return []
            dur = float(duration or 0.0)
            sigs = list(sigs or [])
            n = len(sigs)
            changed = []
            # 时长变短：多出来的段删掉
            for idx in list(self._segments.keys()):
                if idx >= n:
                    self._drop_segment(idx)
            for idx in list(self._sigs.keys()):
                if idx >= n:
                    self._sigs.pop(idx, None)
            # 逐段比对签名 + 帧数
            for idx, sig in enumerate(sigs):
                sig = str(sig)
                ent = self._segments.get(idx)
                t0, t1, k0, k1 = segment_frame_range(idx, dur, self.fps,
                                                     self.seg_sec)
                want_frames = k1 - k0
                if ent is not None and ent.get("sig") == sig and \
                        int(ent.get("frames") or 0) == want_frames and \
                        want_frames > 0:
                    self._sigs[idx] = sig
                    continue
                if ent is not None:
                    self._drop_segment(idx)
                self._sigs[idx] = sig
                if want_frames > 0:
                    changed.append(idx)
            self._duration = dur
            if changed:
                self.stats["invalidated"] += len(changed)
            self._save_manifest()
            return changed

    # ---------------- 后台线程：任务选择 / 提交 ----------------
    def sig_of(self, idx):
        with self._lock:
            return self._sigs.get(int(idx))

    def is_ready(self, idx):
        with self._lock:
            idx = int(idx)
            ent = self._segments.get(idx)
            return bool(ent is not None and ent.get("sig") == self._sigs.get(idx))

    def ready_indices(self):
        with self._lock:
            return sorted(i for i, ent in self._segments.items()
                          if ent.get("sig") == self._sigs.get(i))

    def missing_indices(self):
        with self._lock:
            return [i for i in range(len(self._sigs)) if i not in self._segments]

    def next_task(self, center_idx, ahead=3, behind=1):
        """按「当前段 → 前方 ahead 段 → 后方 behind 段」挑第一个待渲染段。"""
        with self._lock:
            if self._closed:
                return None
            n = len(self._sigs)
            if n <= 0:
                return None
            try:
                c = int(center_idx)
            except (TypeError, ValueError):
                c = 0
            c = max(0, min(n - 1, c))
            order = []
            for d in range(0, int(ahead) + 1):
                i = c + d
                if i < n:
                    order.append(i)
            for d in range(1, int(behind) + 1):
                i = c - d
                if i >= 0:
                    order.append(i)
            for i in order:
                if i not in self._segments:
                    return i
            return None

    def finish_render(self, idx, tmp_path, sig, nframes):
        """后台线程：把临时文件原子替换成正式分段并写 manifest。"""
        idx = int(idx)
        with self._lock:
            if self._closed or self._sigs.get(idx) != sig:
                self._remove(tmp_path)
                return False
            ent = self._segments.get(idx)
            if ent is not None and ent.get("sig") == sig:
                self._remove(tmp_path)
                return False
            try:
                size = os.path.getsize(tmp_path)
            except OSError:
                size = 0
            if size <= 0 or int(nframes) <= 0:
                self._remove(tmp_path)
                return False
            if ent is not None:
                self._drop_segment(idx)
            fn = segment_filename(idx)
            final = os.path.join(self.dir, fn)
            try:
                os.replace(tmp_path, final)
            except Exception:
                self._remove(tmp_path)
                return False
            self._segments[idx] = {"sig": str(sig), "frames": int(nframes),
                                   "file": fn, "size": int(size)}
            self._save_manifest()
            self.stats["rendered"] += 1
            return True

    # ---------------- 主线程：读盘 ----------------
    def _read_locked(self, idx, local, ent):
        r = self._readers.get(idx)
        if r is not None and not r.ok():
            self._close_reader(idx)
            r = None
        if r is not None and r.frame_count() and \
                abs(int(r.frame_count()) - int(ent.get("frames") or 0)) > 2:
            self._close_reader(idx)
            r = None
        if r is None:
            r = SegmentReader(os.path.join(self.dir, str(ent.get("file"))))
            if not r.ok():
                r.close()
                return None
            self._readers[idx] = r
            # 最多保留 4 个读句柄（播放一般只用到 1~2 个）
            while len(self._readers) > 4:
                oldest = next(iter(self._readers.keys()))
                if oldest == idx:
                    break
                self._close_reader(oldest)
        return r.read_rgb(local)

    def read_frame(self, t, mode="floor"):
        """读 t 时刻的预渲染帧（RGB）。

        mode:
          · "floor"   播放用：取 `t*fps` 处及之前最近的一帧（帧保持）
          · "nearest" 取时间最近的一帧
          · "exact"   只有 t 正好落在缓存帧网格上才返回，否则 None
        返回 None 表示该段未就绪/读取失败（调用方回退现场渲染）。
        """
        try:
            t = float(t)
        except (TypeError, ValueError):
            return None
        if t < 0:
            return None
        with self._lock:
            if self._closed:
                return None
            idx = int(t // self.seg_sec)
            ent = self._segments.get(idx)
            if ent is None:
                self.stats["misses"] += 1
                return None
            k0 = int(round(idx * self.seg_sec * self.fps))
            n = int(ent.get("frames") or 0)
            if n <= 0:
                self.stats["misses"] += 1
                return None
            pos = t * self.fps - k0
            if mode == "exact":
                i = int(round(pos))
                if abs(pos - i) > 1e-3:
                    self.stats["misses"] += 1
                    return None
            elif mode == "nearest":
                i = int(round(pos))
            else:
                i = int(math.floor(pos + 1e-6))
            if i < 0:
                i = 0
            if i >= n:
                i = n - 1
            arr = self._read_locked(idx, i, ent)
            if arr is None:
                # 句柄可能坏了：丢掉重建一次
                self._close_reader(idx)
                arr = self._read_locked(idx, i, ent)
            if arr is None:
                self.stats["misses"] += 1
                return None
            self.stats["hits"] += 1
            return arr

    def close(self):
        """关闭所有读句柄并拒绝后续读写（磁盘文件与 manifest 保留）。"""
        with self._lock:
            self._closed = True
            for idx in list(self._readers.keys()):
                self._close_reader(idx)
