# -*- coding: utf-8 -*-
"""preview_cache.PreviewFrameCache 回归：存取、近邻命中、预算淘汰、清空。"""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import preview_cache as PC


def _arr(val):
    return np.full((60, 100, 3), int(val), np.uint8)


class PreviewFrameCacheTest(unittest.TestCase):
    def test_put_and_exact_get(self):
        c = PC.PreviewFrameCache(max_bytes=10**7)
        self.assertTrue(c.put(5, _arr(42), center_k=5))
        arr, k = c.get_near(5, max_dist=1)
        self.assertIsNotNone(arr)
        self.assertEqual(k, 5)
        self.assertEqual(int(arr[0, 0, 0]), 42)

    def test_get_near_prefers_exact_then_nearest(self):
        c = PC.PreviewFrameCache()
        c.put(10, _arr(10))
        c.put(12, _arr(12))
        arr, k = c.get_near(11, max_dist=1)
        self.assertEqual(k, 10)      # 同距离取先扫到的
        arr, k = c.get_near(12, max_dist=1)
        self.assertEqual(k, 12)      # 精确命中优先
        arr, k = c.get_near(20, max_dist=1)
        self.assertIsNone(arr)
        self.assertIsNone(k)

    def test_nearest_available(self):
        c = PC.PreviewFrameCache()
        self.assertEqual(c.nearest_available(3), (None, None))
        c.put(10, _arr(1))
        c.put(30, _arr(2))
        arr, k = c.nearest_available(18)
        self.assertEqual(k, 10)
        arr, k = c.nearest_available(25)
        self.assertEqual(k, 30)

    def test_eviction_keeps_near_center(self):
        # 单帧 100*60*3 = 18000 字节；预算 4 帧大小
        c = PC.PreviewFrameCache(max_bytes=4 * 18000, max_frames=4)
        for k in range(20):
            c.put(k, _arr(k), center_k=10)
        ks = sorted(c._cache.keys())
        self.assertLessEqual(len(ks), 4)
        self.assertIn(10, ks)

    def test_clear_resets(self):
        c = PC.PreviewFrameCache()
        c.put(1, _arr(1))
        self.assertEqual(len(c), 1)
        c.clear()
        self.assertEqual(len(c), 0)
        self.assertEqual(c.stats["size_bytes"], 0)

    def test_missing_in_range_order(self):
        c = PC.PreviewFrameCache()
        c.put(11, _arr(11))
        miss = c.missing_in_range([10, 11, 12, 13], limit=2)
        self.assertEqual(miss, [10, 12])


if __name__ == "__main__":
    unittest.main()
