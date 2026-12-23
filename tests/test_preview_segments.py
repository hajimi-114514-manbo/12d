# -*- coding: utf-8 -*-
"""preview_segments.PreviewSegmentStore 回归：

  · 30 秒一段的切段/帧号口径
  · 签名不变的段复用、签名变化的段**删除旧文件**并重渲
  · 播放读盘（floor / exact / nearest）
  · manifest 持久化（重开工程直接复用）
  · 分辨率/帧率变化 -> 旧视频全部作废
  · 时长变短 -> 多余段删除
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import preview_segments as PS


def _write_seg(store, idx, sig, base=10):
    """按 store 当前时长/fps 渲染一个测试分段并提交。返回 (ok, frames)。"""
    fps = store.fps
    t0, t1, k0, k1 = PS.segment_frame_range(idx, store._duration, fps,
                                            store.seg_sec)
    n = k1 - k0
    tmp = os.path.join(store.dir, ".tmp_" + PS.segment_filename(idx))
    vw = cv2.VideoWriter(tmp, cv2.VideoWriter_fourcc(*"mp4v"), fps,
                         (store.width, store.height))
    assert vw.isOpened()
    for i in range(n):
        v = int((base + i * 3) % 200 + 20)
        arr = np.full((store.height, store.width, 3), v, np.uint8)
        vw.write(arr)
    vw.release()
    return store.finish_render(idx, tmp, sig, n), n


class PreviewSegmentsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pvseg_")
        self.dur = 95.0
        self.sigs = ["s0", "s1", "s2", "s3"]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _store(self, fps=10.0, w=96, h=54, root=None):
        return PS.PreviewSegmentStore(root or self.tmp, fps=fps, width=w,
                                      height=h)

    def test_segment_count_and_ranges(self):
        self.assertEqual(PS.segment_count(0), 0)
        self.assertEqual(PS.segment_count(30.0), 1)
        self.assertEqual(PS.segment_count(30.01), 2)
        self.assertEqual(PS.segment_count(60.0), 2)
        self.assertEqual(PS.segment_count(962.31), 33)
        t0, t1, k0, k1 = PS.segment_frame_range(0, 962.31, 10.0)
        self.assertEqual((t0, t1, k0, k1), (0.0, 30.0, 0, 300))
        t0, t1, k0, k1 = PS.segment_frame_range(32, 962.31, 10.0)
        self.assertAlmostEqual(t0, 960.0)
        self.assertAlmostEqual(t1, 962.31)
        self.assertEqual(k0, 9600)
        self.assertEqual(k1, 9623)      # 23 帧

    def test_refresh_invalidates_and_keeps(self):
        st = self._store()
        self.assertEqual(st.refresh(self.dur, self.sigs), [0, 1, 2, 3])
        ok0, n0 = _write_seg(st, 0, "s0")
        ok1, n1 = _write_seg(st, 1, "s1")
        self.assertTrue(ok0 and ok1)
        self.assertEqual(n0, 300)
        self.assertEqual(n1, 300)
        # 已渲染的 0/1 保留；未渲染的 2/3 仍在待渲染列表里
        self.assertEqual(st.refresh(self.dur, self.sigs), [2, 3])
        self.assertTrue(st.is_ready(0) and st.is_ready(1))
        self.assertEqual(st.missing_indices(), [2, 3])
        f0 = os.path.join(st.dir, "seg_0000.mp4")
        f1 = os.path.join(st.dir, "seg_0001.mp4")
        self.assertTrue(os.path.isfile(f0) and os.path.isfile(f1))
        # 只改第 1 段 -> 第 1 段旧文件删除、第 0 段保留
        sigs2 = ["s0", "s1-changed", "s2", "s3"]
        changed = st.refresh(self.dur, sigs2)
        self.assertEqual(changed, [1, 2, 3])   # 1 被改 + 2/3 本来就没渲
        self.assertTrue(os.path.isfile(f0))
        self.assertFalse(os.path.exists(f1), "修改的分段必须删除旧文件")
        self.assertTrue(st.is_ready(0))
        self.assertFalse(st.is_ready(1))
        self.assertEqual(st.missing_indices(), [1, 2, 3])
        with open(os.path.join(st.dir, PS.MANIFEST_NAME), encoding="utf-8") as f:
            man = json.load(f)
        self.assertEqual(list(man["segments"].keys()), ["0"])
        self.assertEqual(man["segments"]["0"]["sig"], "s0")

    def test_read_frame_floor_exact_nearest(self):
        st = self._store()
        st.refresh(self.dur, self.sigs)
        ok, n = _write_seg(st, 0, "s0", base=30)
        self.assertTrue(ok)
        a0 = st.read_frame(0.0, mode="exact")
        self.assertIsNotNone(a0)
        self.assertEqual(a0.shape, (54, 96, 3))
        self.assertEqual(a0.dtype, np.uint8)
        # exact：不在 0.1s 网格上 -> None
        self.assertIsNone(st.read_frame(1.25, mode="exact"))
        # floor：1.25s -> 第 12 帧（1.2s）
        af = st.read_frame(1.25, mode="floor")
        self.assertIsNotNone(af)
        # nearest：1.26s -> 第 13 帧（1.3s）
        an = st.read_frame(1.26, mode="nearest")
        self.assertIsNotNone(an)
        # 用灰度均值粗验帧号（mp4v 有损，留容差）
        self.assertLess(abs(float(af.mean()) - (30 + 12 * 3)), 25.0)
        self.assertLess(abs(float(an.mean()) - (30 + 13 * 3)), 25.0)
        self.assertGreater(float(an.mean()), float(af.mean()))
        # 顺序读多帧（播放路径）
        vals = [float(st.read_frame(i / 10.0, mode="floor").mean())
                for i in range(5)]
        self.assertLess(vals[0], vals[4])
        # 越界 / 未就绪段 -> None
        self.assertIsNone(st.read_frame(95.0))
        self.assertIsNone(st.read_frame(40.0))
        self.assertIsNone(st.read_frame(-1.0))

    def test_manifest_persistence(self):
        st = self._store()
        st.refresh(self.dur, self.sigs)
        _write_seg(st, 0, "s0")
        _write_seg(st, 2, "s2")
        st.close()
        st2 = self._store()
        self.assertEqual(st2.refresh(self.dur, self.sigs), [1, 3])
        self.assertTrue(st2.is_ready(0) and st2.is_ready(2))
        self.assertEqual(st2.missing_indices(), [1, 3])
        a = st2.read_frame(0.5, mode="exact")
        self.assertIsNotNone(a)

    def test_param_change_wipes(self):
        st = self._store()
        st.refresh(self.dur, self.sigs)
        _write_seg(st, 0, "s0")
        self.assertTrue(os.path.isfile(os.path.join(st.dir, "seg_0000.mp4")))
        st.close()
        # 分辨率变了（480p 配置变化）-> 旧分段全部作废并删除
        st2 = PS.PreviewSegmentStore(self.tmp, fps=10.0, width=128, height=72)
        self.assertEqual(st2.ready_indices(), [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "seg_0000.mp4")))
        self.assertEqual(st2.refresh(self.dur, self.sigs), [0, 1, 2, 3])

    def test_next_task_priority(self):
        st = self._store()
        st.refresh(300.0, ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j"])
        self.assertEqual(st.next_task(4, ahead=2, behind=1), 4)
        for i in (4, 5, 6, 3):
            _write_seg(st, i, st.sig_of(i))
        self.assertEqual(st.next_task(4, ahead=2, behind=1), None)
        # 当前段未就绪时优先当前段
        st.refresh(300.0, ["a", "b", "c", "d", "e2", "f", "g", "h", "i", "j"])
        self.assertEqual(st.next_task(4, ahead=2, behind=1), 4)

    def test_finish_render_rejects_stale_sig(self):
        st = self._store()
        st.refresh(self.dur, self.sigs)
        tmp = os.path.join(st.dir, ".tmp_x.mp4")
        with open(tmp, "wb") as f:
            f.write(b"x" * 100)
        self.assertFalse(st.finish_render(0, tmp, "wrong-sig", 10))
        self.assertFalse(os.path.exists(tmp))
        self.assertEqual(st.ready_indices(), [])

    def test_shortened_project_drops_tail(self):
        st = self._store()
        st.refresh(120.0, ["a", "b", "c", "d"])
        _write_seg(st, 3, "d")
        self.assertTrue(os.path.isfile(os.path.join(st.dir, "seg_0003.mp4")))
        # 时长缩到 45 秒 -> 只剩 2 段，段 2/3 删除
        changed = st.refresh(45.0, ["a", "b"])
        self.assertEqual(changed, [0, 1])
        self.assertFalse(os.path.exists(os.path.join(st.dir, "seg_0003.mp4")))
        self.assertEqual(st.missing_indices(), [0, 1])

    def test_close_releases_reader(self):
        st = self._store()
        st.refresh(self.dur, self.sigs)
        _write_seg(st, 0, "s0")
        self.assertIsNotNone(st.read_frame(0.0, mode="exact"))
        path = os.path.join(st.dir, "seg_0000.mp4")
        st.close()
        self.assertIsNone(st.read_frame(0.0, mode="exact"))
        os.remove(path)     # 句柄已释放（Windows 下也能删）
        self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
