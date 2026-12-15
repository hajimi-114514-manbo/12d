# -*- coding: utf-8 -*-
"""端到端验证 ②：**导出成 mp4** 后缓动是否真的在画面里。

不满足于 compose_frame 级别的验证 —— 要真跑导出、真解码 mp4、
逐帧量出位置差异。
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.pop("QT_QPA_PLATFORM", None)

import contextlib
import time

FAILS = []
FF = r"D:\work\puppet\muppet_studio\tools\ffmpeg\ffmpeg.exe"


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def probe(path):
    """用 ffmpeg -i 读时长/分辨率（本机没有 ffprobe）。

    ⚠ 有输出无文件也算失败 —— ffmpeg 对坏输入也会打印信息。
    """
    if not os.path.isfile(path) or os.path.getsize(path) < 1024:
        return None
    r = subprocess.run([FF, "-i", path], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    txt = (r.stderr or "") + (r.stdout or "")
    out = {"size": os.path.getsize(path)}
    for ln in txt.splitlines():
        if "Duration:" in ln:
            try:
                hms = ln.split("Duration:")[1].split(",")[0].strip()
                h, m, s = hms.split(":")
                out["dur"] = int(h) * 3600 + int(m) * 60 + float(s)
            except Exception:
                pass
        if "Video:" in ln and "x" in ln:
            import re
            m = re.search(r"(\d{2,5})x(\d{2,5})", ln)
            if m:
                out["w"], out["h"] = int(m.group(1)), int(m.group(2))
    return out


def decode_gray(path, w=320, h=180):
    """解码成 numpy（灰度），用于量位置。"""
    import numpy as np
    r = subprocess.run(
        [FF, "-v", "error", "-i", path, "-vf",
         "scale=%d:%d,format=gray" % (w, h), "-f", "rawvideo", "-"],
        capture_output=True)
    raw = r.stdout
    if not raw:
        return None
    n = len(raw) // (w * h)
    if n <= 0:
        return None
    arr = np.frombuffer(raw[:n * w * h], np.uint8).reshape(n, h, w)
    return arr


def bright_centroid_x(frame):
    """亮块的水平质心（归一化 0~1）。画面里只有背景 + 一个亮块。"""
    import numpy as np
    a = frame.astype(np.float32)
    # 扣掉暗背景（背景 < 60），只留亮块
    m = a > 100.0
    if not m.any():
        return None
    ys, xs = np.nonzero(m)
    return float(xs.mean()) / float(frame.shape[1])


def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import numpy as np
    import cv2

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_exp_ease")
    os.makedirs(tmp, exist_ok=True)
    # 明显亮块（纯白），背景纯黑 —— 质心能精确反映位置
    box = os.path.join(tmp, "box.png")
    a = np.zeros((80, 80, 3), np.uint8)
    a[:, :] = (255, 255, 255)
    cv2.imwrite(box, a)

    def make(ease=None):
        kfs = [{"duration": 0, "x": 0.15, "y": 0.5, "scale": 0.6},
               {"duration": 1000, "x": 0.85, "y": 0.5, "scale": 0.6}]
        if ease:
            kfs[0]["ease"] = ease
        proj = V.new_project(320, 180, 30.0)
        proj["tracks"] = [
            {"id": "bg", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": [{
                 "id": "bg0", "start": 0.0, "dur": 2.0, "src_in": 0.0,
                 "source": {"kind": "color", "path": "color:#000000",
                            "color": "#000000", "w": 320, "h": 180},
                 "layout": dict(V.default_layout(), cover=True)}]},
            {"id": "fv", "kind": "video", "name": "FIG-t",
             "hidden": False, "locked": False, "clips": [{
                 "id": "fig1", "start": 0.0, "dur": 2.0, "src_in": 0.0,
                 "source": {"kind": "image", "path": box, "w": 80,
                            "h": 80},
                 "layout": {"x": 0.15, "y": 0.5, "scale": 0.6, "rot": 0.0,
                            "keyframes": kfs}}]},
            {"id": "au", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ]
        proj["effects"] = []
        wb.proj = proj
        wb.proj_dir = tmp
        wb._cur_aid = None
        app.processEvents()

    def do_export(tag):
        """真跑导出 -> mp4（VideoExportWorker + done 信号）。"""
        out = os.path.join(tmp, "out_%s.mp4" % tag)
        if os.path.isfile(out):
            os.remove(out)
        import video_export as VE
        from PySide6.QtWidgets import QApplication
        res = {}

        wk = VE.VideoExportWorker(wb.proj, out, aid=None,
                                  with_audio=False, burn_subtitle=False)
        wk.done.connect(lambda o, m: res.update(ok=o, msg=m))
        wk.start()
        t0 = time.time()
        while ("ok" not in res) and time.time() - t0 < 300:
            QApplication.processEvents()
            time.sleep(0.02)
        with contextlib.suppress(Exception):
            wk.wait(5000)
        if "ok" not in res:
            return False, "导出超时（300s 未收到 done）", out
        return bool(res["ok"]), str(res.get("msg"))[:160], out

    print("=" * 74)
    print("① 导出 linear 版")
    print("=" * 74)
    make(None)
    ok, msg, f_lin = do_export("lin")
    check("导出成功", ok, msg)
    pi = probe(f_lin) if ok else None
    print("  文件: %s" % (os.path.basename(f_lin) if ok else "-"))
    if pi:
        print("  %.2f MB  %rs  %sx%s"
              % (pi["size"] / 1048576.0, pi.get("dur"), pi.get("w"),
                 pi.get("h")))
    check("是有效 mp4", bool(pi and pi.get("dur", 0) > 1.0),
          "%r" % (pi and pi.get("dur"),))

    print()
    print("=" * 74)
    print("② 导出 easeIn 版")
    print("=" * 74)
    make("easeIn")
    ok2, msg2, f_ein = do_export("ein")
    check("导出成功", ok2, msg2)
    pi2 = probe(f_ein) if ok2 else None
    check("是有效 mp4", bool(pi2 and pi2.get("dur", 0) > 1.0),
          "%r" % (pi2 and pi2.get("dur"),))

    print()
    print("=" * 74)
    print("③ 解码两个 mp4，逐帧量亮块位置")
    print("=" * 74)
    lin = decode_gray(f_lin)
    ein = decode_gray(f_ein)
    print("  linear 解码 %s 帧, easeIn 解码 %s 帧"
          % (len(lin) if lin is not None else None,
             len(ein) if ein is not None else None))
    check("两个都能解码", lin is not None and ein is not None)
    if lin is not None and ein is not None:
        n = min(len(lin), len(ein))
        step = max(1, n // 12)
        print("  %-8s %-12s %-12s %s" % ("帧", "linear_x", "easeIn_x", "差"))
        diffs = []
        for i in range(0, n, step):
            xl = bright_centroid_x(lin[i])
            xe = bright_centroid_x(ein[i])
            if xl is None or xe is None:
                continue
            diffs.append(abs(xl - xe))
            print("  %-8d %-12.4f %-12.4f %.4f" % (i, xl, xe, abs(xl - xe)))
        check("有可比对帧", len(diffs) >= 5, "%d" % len(diffs))
        if diffs:
            mx = max(diffs)
            avg = sum(diffs) / len(diffs)
            print("  位置差：最大 %.4f  平均 %.4f（归一化 0~1）"
                  % (mx, avg))
            check("★ 导出成片里缓动真的改变了位置",
                  mx > 0.03, "最大差 %.4f" % mx)

    print()
    print("=" * 74)
    print("④ 末帧应一致（曲线只影响过程）")
    print("=" * 74)
    if lin is not None and ein is not None:
        xl = bright_centroid_x(lin[-2])
        xe = bright_centroid_x(ein[-2])
        print("  倒数第 2 帧: linear=%.4f  easeIn=%.4f  差 %.4f"
              % (xl, xe, abs(xl - xe)))
        check("末段基本重合", abs(xl - xe) < 0.02,
              "差 %.4f" % abs(xl - xe))

    print()
    print("=" * 74)
    print("⑤ 运镜缓动也进成片（scale 变大 -> 亮块变大）")
    print("=" * 74)
    def make_cam(ease=None):
        proj = V.new_project(320, 180, 30.0)
        proj["tracks"] = [
            {"id": "bg", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "clips": [{
                 "id": "bg0", "start": 0.0, "dur": 2.0, "src_in": 0.0,
                 "source": {"kind": "color", "path": "color:#000000",
                            "color": "#000000", "w": 320, "h": 180},
                 "layout": dict(V.default_layout(), cover=True)}]},
            {"id": "fv", "kind": "video", "name": "FIG-t",
             "hidden": False, "locked": False, "clips": [{
                 "id": "fig1", "start": 0.0, "dur": 2.0, "src_in": 0.0,
                 "source": {"kind": "image", "path": box, "w": 80,
                            "h": 80},
                 "layout": {"x": 0.5, "y": 0.5, "scale": 0.5, "rot": 0.0}}]},
            {"id": "au", "kind": "audio", "name": "音频轨 1",
             "hidden": False, "locked": False, "clips": []},
        ]
        kf = [{"duration": 0, "scale": {"x": 1.0, "y": 1.0}},
              {"duration": 1000, "scale": {"x": 2.2, "y": 2.2}}]
        if ease:
            kf[0]["ease"] = ease
        proj["effects"] = [{
            "t": 0.0,
            "cmd": __import__("camera_path").build_cmd(
                kf, target="fig-center")}]
        wb.proj = proj
        wb.proj_dir = tmp
        wb._cur_aid = None
        app.processEvents()

    def bright_area(frame):
        m = frame.astype(np.float32) > 100.0
        return float(m.mean()) * 100.0     # 占画面百分比

    make_cam(None)
    okA, msgA, fA = do_export("cam_lin")
    check("运镜 linear 导出", okA, msgA)
    make_cam("easeIn")
    okB, msgB, fB = do_export("cam_ein")
    check("运镜 easeIn 导出", okB, msgB)
    if okA and okB:
        dA = decode_gray(fA)
        dB = decode_gray(fB)
        if dA is not None and dB is not None:
            n = min(len(dA), len(dB))
            idx = [max(1, n // 5), max(2, n // 3), max(3, n // 2)]
            print("  %-8s %-14s %-14s" % ("帧", "linear面积%", "easeIn面积%"))
            diffs = []
            for i in idx:
                aA = bright_area(dA[i])
                aB = bright_area(dB[i])
                diffs.append(abs(aA - aB))
                print("  %-8d %-14.2f %-14.2f" % (i, aA, aB))
            mx = max(diffs) if diffs else 0.0
            print("  面积差最大 %.2f 个百分点" % mx)
            check("★ 运镜缓动在成片里有差异", mx > 0.3,
                  "%.2f%%" % mx)

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
