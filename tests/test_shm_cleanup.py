# -*- coding: utf-8 -*-
"""回归：L2D 共享内存 .shm 文件不得泄漏（2026-12-23）。

背景：TEMP 里曾堆了 579 个 muppet_l2d_*.shm 共 5.58GB。
根因两个：
  ① NodeL2DRenderer.close() 只杀子进程，从未调 _shm_close()
     （它只在尺寸变化/异常分支里被调）→ 每次关闭渲染器漏一个文件。
  ② _ensure_shm 里 mkstemp 后先建文件、成功后才把路径赋给 _shm_path；
     中间失败(truncate/mmap/shm_open)时 except 里的 _shm_close 不知道
     文件路径 → 文件永久残留。
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

_PY_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "l2d_native", "python")
sys.path.insert(0, _PY_DIR)

import node_l2d_renderer as NL


class ShmLeakTest(unittest.TestCase):
    def test_close_removes_shm_file(self):
        """close() 必须关闭并删除它持有的 .shm 文件。"""
        fd, path = tempfile.mkstemp(prefix="muppet_l2d_", suffix=".shm")
        os.close(fd)
        rd = object.__new__(NL.NodeL2DRenderer)
        rd._proc = None
        rd._ready = True
        rd._shm_path = path
        rd._shm_file = None
        rd._shm_mm = None
        rd._shm_inited = True
        rd._shm_payload = 1
        rd.close()
        self.assertFalse(os.path.exists(path), "close() 后 .shm 文件应被删除")

    def test_sweep_removes_stale_shm_files(self):
        """启动时的残留清扫应删除 TEMP 里死掉的 muppet_l2d_*.shm。"""
        fd, path = tempfile.mkstemp(prefix="muppet_l2d_", suffix=".shm")
        os.close(fd)
        try:
            NL._SHM_SWEEP_ONCE = False
            NL.sweep_stale_shm_files()
            self.assertFalse(os.path.exists(path), "残留 .shm 应被清扫")
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_init_failure_cleans_up_created_file(self):
        """_ensure_shm 中途失败（shm_open 被拒）也必须删掉刚建的文件。"""
        fd, path = tempfile.mkstemp(prefix="muppet_l2d_", suffix=".shm")
        os.close(fd)
        rd = object.__new__(NL.NodeL2DRenderer)
        rd._proc = None
        rd._ready = True
        rd._shm_on = True
        rd._shm_path = None
        rd._shm_file = None
        rd._shm_mm = None
        rd._shm_inited = False
        rd._shm_payload = 0
        rd._shm_fails = 0
        rd._send = lambda cmd: None
        rd._recv_json = lambda timeout=30: {"ok": False, "err": "simulated"}
        fake = lambda *a, **k: (os.open(path, os.O_RDWR), path)
        try:
            with mock.patch("tempfile.mkstemp", side_effect=fake):
                self.assertFalse(rd._ensure_shm(64, 64))
            self.assertFalse(os.path.exists(path),
                             "初始化失败后刚创建的 .shm 应被删除")
        finally:
            if os.path.exists(path):
                os.remove(path)


if __name__ == "__main__":
    unittest.main()
