# -*- coding: utf-8 -*-
"""工作台普通预览：磁盘分段预渲染缓存 端到端门禁（真实 9话 工程）。

守的是用户 2026-12-24 的要求：
  ① 取消内存淘汰缓存 -> 30 秒一段的预渲染 mp4 放硬盘（480p / 10fps）；
  ② 播放时直接读硬盘（读盘帧主导，播放头按真实时间前进）；
  ③ 修改的分段**删除旧文件并重新渲染**，没改动的分段保留复用；
  ④ 关闭/换工程时渲染线程与读句柄清理干净。

注意：会真实渲染（9话 第 0 段约 12 秒、第 1 段重渲约 20 秒），所以超时给得宽。
分段目录被重定向到临时目录，不会动到真实缓存。
"""
import json
import os
import shutil
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name
          + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    proj_dir = os.path.join(root, "projects", "9话")
    if not os.path.isdir(proj_dir):
        print("  跳过（没有 9话 工程）")
        return 0

    tmp = tempfile.mkdtemp(prefix="pvseg_wb_")
    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    # 分段目录重定向到临时目录（强制从零渲染，也不碰真实缓存）
    wb._pv_segments_dir = lambda: os.path.join(tmp, "9话_segments")
    if not wb.load_dir(proj_dir):
        print("load 失败")
        return 1
    app.processEvents()

    print("=" * 76)
    print("① 480p / 10fps 分段缓存初始化")
    print("=" * 76)
    size = wb._pv_preview_size()
    check("预览尺寸 480p（16:9 -> 852x480）", size == (852, 480), repr(size))
    check("分段网格 10fps", abs(wb._pv_grid_fps() - 10.0) < 1e-6,
          repr(wb._pv_grid_fps()))
    store = wb._pv_store
    check("分段 store 已建", store is not None)
    if store is None:
        return 1
    check("分段目录是临时目录", os.path.normcase(store.dir).startswith(
        os.path.normcase(tmp)), store.dir)
    check("manifest 已写盘",
          os.path.isfile(os.path.join(store.dir, "manifest.json")))

    print()
    print("=" * 76)
    print("② 第 0 段（0~30s）后台渲染落盘")
    print("=" * 76)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 120:
        app.processEvents()
        time.sleep(0.05)
        if store.is_ready(0):
            break
    dt = time.monotonic() - t0
    check("第 0 段渲染完成", store.is_ready(0), "%.1fs" % dt)
    p0 = os.path.join(store.dir, "seg_0000.mp4")
    check("seg_0000.mp4 存在", os.path.isfile(p0))
    with open(os.path.join(store.dir, "manifest.json"), encoding="utf-8") as f:
        man = json.load(f)
    seg0 = (man.get("segments") or {}).get("0") or {}
    check("manifest: 第 0 段 300 帧 @10fps",
          seg0.get("frames") == 300, repr(seg0.get("frames")))
    arr = store.read_frame(0.0, mode="exact")
    check("读盘帧 480p RGB", arr is not None and arr.shape == (480, 852, 3),
          repr(None if arr is None else arr.shape))

    print()
    print("=" * 76)
    print("③ 播放直接读硬盘（5 秒实测）")
    print("=" * 76)
    stats = {"disk": 0, "disk_t": [], "live": 0, "live_t": []}
    orig_disk = wb._pv_advance_from_disk

    def _disk(nt):
        tt = time.perf_counter()
        r = orig_disk(nt)
        dd = time.perf_counter() - tt
        if r:
            stats["disk"] += 1
            stats["disk_t"].append(dd)
        return r

    wb._pv_advance_from_disk = _disk
    orig_render = wb.render_frame

    def _render(t):
        tt = time.perf_counter()
        orig_render(t)
        stats["live"] += 1
        stats["live_t"].append(time.perf_counter() - tt)

    wb.render_frame = _render
    wb.seek(0.0)
    app.processEvents()
    wall0 = time.monotonic()
    t_before = wb._t
    wb.toggle_play()
    while time.monotonic() - wall0 < 5.0:
        app.processEvents()
        time.sleep(0.005)
    wall = time.monotonic() - wall0
    t_after = wb._t
    wb.stop_play()
    app.processEvents()
    wb._pv_advance_from_disk = orig_disk
    wb.render_frame = orig_render
    ticks = stats["disk"] + stats["live"]
    print("  wall=%.2fs playhead=%.2f->%.2f  disk=%d live=%d"
          % (wall, t_before, t_after, stats["disk"], stats["live"]))
    check("播放有足够 tick", ticks >= 25, "%d" % ticks)
    check("读盘帧主导（≥80% tick）",
          stats["disk"] >= 0.8 * max(1, ticks),
          "%d/%d" % (stats["disk"], ticks))
    check("播放头按真实时间前进",
          0.8 * wall <= (t_after - t_before) <= 1.2 * wall,
          "%.2fs / %.2fs" % (t_after - t_before, wall))
    if stats["disk_t"]:
        med = statistics.median(stats["disk_t"])
        print("  读盘 tick 中位 %.2fms 最大 %.2fms"
              % (med * 1000, max(stats["disk_t"]) * 1000))
        check("读盘单帧不慢（中位 < 40ms）", med < 0.040,
              "%.2fms" % (med * 1000))

    print()
    print("=" * 76)
    print("④ 改第 1 段：只删该段旧文件并重渲，第 0 段保留")
    print("=" * 76)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 120:
        app.processEvents()
        time.sleep(0.05)
        if store.is_ready(1):
            break
    check("第 1 段初始已渲染", store.is_ready(1))
    p1 = os.path.join(store.dir, "seg_0001.mp4")
    mtime0 = os.stat(p0).st_mtime_ns
    mtime1 = os.stat(p1).st_mtime_ns if os.path.isfile(p1) else None
    target = None
    for tr in wb.proj.get("tracks") or []:
        if tr.get("kind") != "video":
            continue
        for c in tr.get("clips") or []:
            st = float(c.get("start") or 0.0)
            if 30.5 <= st <= 55.0:
                target = c
                break
        if target is not None:
            break
    if target is None:
        check("找到第 1 段里的 clip", False)
        return 1
    old_sig0, old_sig1 = store.sig_of(0), store.sig_of(1)
    target["layout"]["x"] = float(target["layout"].get("x") or 0.5) + 0.01
    wb._after_edit()
    app.processEvents()
    store = wb._pv_store
    check("第 0 段保留（文件还在 + 已就绪）",
          os.path.isfile(p0) and store.is_ready(0))
    check("第 0 段文件未被重写", os.stat(p0).st_mtime_ns == mtime0)
    check("第 0 段签名未变", store.sig_of(0) == old_sig0)
    check("第 1 段旧文件已删除", not os.path.exists(p1), p1)
    check("第 1 段待重渲（未就绪）", not store.is_ready(1))
    check("第 1 段签名已变", store.sig_of(1) != old_sig1)
    with open(os.path.join(store.dir, "manifest.json"), encoding="utf-8") as f:
        man = json.load(f)
    keys = sorted((man.get("segments") or {}).keys())
    check("manifest 只留第 0 段", "0" in keys and "1" not in keys, repr(keys))

    print()
    print("=" * 76)
    print("⑤ 第 1 段按新签名重新渲染")
    print("=" * 76)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 120:
        app.processEvents()
        time.sleep(0.05)
        if store.is_ready(1):
            break
    dt = time.monotonic() - t0
    check("第 1 段重新渲染完成", store.is_ready(1), "%.1fs" % dt)
    check("seg_0001.mp4 重新生成且已更新",
          os.path.isfile(p1) and os.stat(p1).st_mtime_ns != mtime1)
    arr1 = store.read_frame(31.0, mode="exact")
    check("重渲后读盘帧可用", arr1 is not None and arr1.shape == (480, 852, 3))

    print()
    print("=" * 76)
    print("⑥ 关闭清理")
    print("=" * 76)
    wb._pv_l2d_close()
    app.processEvents()
    check("close 后渲染线程引用已清", getattr(wb, "_pv_prefetch_thread", None) is None)
    check("close 后 store 已释放", getattr(wb, "_pv_store", None) is None)
    wb2 = None
    shutil.rmtree(tmp, ignore_errors=True)

    print()
    if FAILS:
        print("失败 %d 项:" % len(FAILS))
        for f in FAILS:
            print("  - " + f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
