# -*- coding: utf-8 -*-
"""preview_cache.py —— 普通预览的预渲染帧缓存（纯内存、线程安全）。

## 解决什么问题

普通预览播放时如果现场渲染一帧（含 L2D 立绘逐帧渲染 + 滤镜 + 合成），
即使 15 FPS 也会一卡一卡。用户提议用**预渲染缓存**：后台提前把未来
的帧渲染好存进内存，播放时已经渲染完的部分直接从内存贴图，完全不卡。

## 设计要点

1. **按量化帧号 k 存取**：普通预览 15 FPS，把时间 `t` 量化成
   `k = round(t * fps)`，预渲染与播放查同一套键。
2. **按字节预算淘汰，优先淘汰离播放头最远的帧**：
   正在看的附近片段留得住（重看/回拖也不卡），远处的不占内存。
3. **绝不阻塞播放主线程**：
   播放端只调 `get_near` / `nearest_available`（纯字典查询，微秒级），
   拿不到新帧就先用最近一张已渲染好的帧过渡，由后台线程追赶。
   **渲染**本身由调用方串行执行（workbench 层有独立的渲染锁），
   本类只管理缓存数据结构。
"""
import threading
from collections import OrderedDict


class PreviewFrameCache(object):
    def __init__(self, max_bytes=200 * 1024 * 1024, max_frames=360):
        self._cache = OrderedDict()     # k -> ndarray
        self._lock = threading.RLock()
        self._max_bytes = int(max_bytes)
        self._max_frames = int(max_frames)
        self._bytes = 0
        self.stats = {"hits": 0, "misses": 0, "pre_rendered": 0,
                      "evicted": 0, "size_bytes": 0, "frames": 0}

    def put(self, k, arr, center_k=None):
        """写入一帧；超预算时优先淘汰离 center_k 最远的帧。"""
        if arr is None or getattr(arr, "size", 0) == 0:
            return False
        try:
            nb = int(arr.nbytes)
        except Exception:
            return False
        k = int(k)
        with self._lock:
            old = self._cache.get(k)
            if old is not None:
                self._bytes -= int(old.nbytes)
            self._cache[k] = arr
            self._bytes += nb
            self.stats["pre_rendered"] += 1
            if center_k is None:
                center_k = k
            self._evict(center_k)
            self._sync_stats()
            return True

    def _evict(self, center_k):
        while (self._bytes > self._max_bytes or
               len(self._cache) > self._max_frames) and len(self._cache) > 1:
            # 淘汰离 center_k 最远的 k（并列时先淘汰更远的未来帧）
            far_k = max(self._cache.keys(),
                        key=lambda kk: (abs(kk - center_k),
                                        1 if kk > center_k else 0))
            arr = self._cache.pop(far_k)
            self._bytes -= int(arr.nbytes)
            self.stats["evicted"] += 1

    def get_near(self, k, max_dist=1):
        """取距离 k 在 max_dist 帧以内的已缓存帧，返回 (arr, k_hit)。

        优先精确命中，其次距离最近的。只读缓存锁，微秒级返回。
        """
        k = int(k)
        max_dist = int(max_dist)
        with self._lock:
            arr = self._cache.get(k)
            if arr is not None:
                self.stats["hits"] += 1
                return arr, k
            best_k, best_d = None, None
            for kk in self._cache:
                d = abs(kk - k)
                if d > max_dist:
                    continue
                if best_d is None or d < best_d:
                    best_k, best_d = kk, d
            if best_k is not None:
                self.stats["hits"] += 1
                return self._cache[best_k], best_k
            self.stats["misses"] += 1
            return None, None

    def nearest_available(self, k):
        """取离 k 最近的任意缓存帧（用于预渲染尚未跟上时平滑过渡）。"""
        k = int(k)
        with self._lock:
            if not self._cache:
                return None, None
            best_k = min(self._cache.keys(), key=lambda kk: abs(kk - k))
            return self._cache[best_k], best_k

    def missing_in_range(self, ks, limit=8):
        """从候选帧号序列里挑出未缓存的（按传入顺序优先）。"""
        with self._lock:
            out = []
            for k in ks:
                if int(k) not in self._cache:
                    out.append(int(k))
                    if len(out) >= limit:
                        break
            return out

    def clear(self):
        with self._lock:
            self._cache.clear()
            self._bytes = 0
            self._sync_stats()

    def __len__(self):
        with self._lock:
            return len(self._cache)

    def _sync_stats(self):
        self.stats["size_bytes"] = self._bytes
        self.stats["frames"] = len(self._cache)
