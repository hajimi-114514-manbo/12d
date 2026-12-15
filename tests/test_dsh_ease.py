# -*- coding: utf-8 -*-
"""端到端验证 ①：DSH 联运服务能不能真用上缓动。

不止测 Python 函数，而是**起真实 HTTP 服务 + POST /cmd**。
"""
import json
import os
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.pop("QT_QPA_PLATFORM", None)


def _free_port():
    """Pick a free port."""
    import socket
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


# MUST use an isolated port, and MUST be set before importing remote_control.
#
# The default 8765 is often held by the USER running Muppet Studio.
# 2026-12-15: user had the 8话 project open ->
#   remote_control.PortInUseByMuppet: port 8765 is held by another instance
# Even if grabbed, requests can hit THAT process and see its environment.
# test_voice_commands.py already had this guard; I missed it here.
os.environ["MUPPET_REMOTE_PORT"] = str(_free_port())

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def post(port, cmd, args=None, timeout=60):
    """POST /cmd。

    ⚠ 必须在**后台线程**发，同时主线程跑事件循环 —— 因为
    `_NEEDS_MAIN` 里的命令要主线程执行，而 HTTP handler 在另一线程等结果。
    早期版本直接在主线程 post，事件循环没机会转，命令永远排不上，
    最终 504 Gateway Timeout（这个 504 是 RC 自己的超时回复，不是网络）。
    """
    out = {}

    def _work():
        try:
            body = json.dumps({"cmd": cmd, "args": args or {}},
                              ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                "http://127.0.0.1:%d/cmd" % port, data=body, method="POST",
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out["v"] = json.loads(r.read().decode("utf-8"))
        except Exception as e:
            out["e"] = e

    th = threading.Thread(target=_work, daemon=True)
    th.start()
    # 主线程转事件循环，让 QTimer.singleShot 投递的命令真正执行
    from PySide6.QtWidgets import QApplication
    t0 = time.time()
    while th.is_alive() and time.time() - t0 < timeout + 5:
        QApplication.processEvents()
        time.sleep(0.01)
    th.join(timeout=2)
    if "e" in out:
        raise out["e"]
    return out.get("v") or {}


def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import remote_control as RC

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    wb.proj = V.new_project(1920, 1080, 30.0)
    wb.proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": []},
        {"id": "a1", "kind": "audio", "name": "音频轨 1",
         "hidden": False, "locked": False, "clips": []},
    ]
    wb.proj["effects"] = []
    wb._cur_aid = None
    wb._t = 5.0
    app.processEvents()

    print("=" * 74)
    print("① 启动真实 HTTP 联动服务")
    print("=" * 74)
    RC.attach(wb)
    ok = RC.start(wb)
    port = RC.port() if callable(getattr(RC, "port", None)) else None
    if port is None:
        port = getattr(RC, "_port", lambda: 0)()
    print("  start() -> %r   端口 %r" % (ok, port))
    check("服务启动", bool(ok) and port, "port=%r" % (port,))
    app.processEvents()
    time.sleep(0.5)

    try:
        print()
        print("=" * 74)
        print("② 通过 HTTP 调 ease.list")
        print("=" * 74)
        d = post(port, "ease.list")
        check("HTTP 200 + ok", d.get("ok") is True, str(d.get("msg"))[:60])
        data = d.get("data") or {}
        cs = data.get("curves") or []
        bs = data.get("bezier_presets") or []
        print("  固定曲线 %d 条  贝塞尔预设 %d 条" % (len(cs), len(bs)))
        check("有固定曲线", len(cs) == 14, "%d" % len(cs))
        check("有贝塞尔预设", len(bs) == 8, "%d" % len(bs))

        print()
        print("=" * 74)
        print("③ 通过 HTTP 调 camera.apply（带 ease）")
        print("=" * 74)
        kfs = [{"duration": 0, "scale": {"x": 1.0, "y": 1.0}},
               {"duration": 1000, "scale": {"x": 2.0, "y": 2.0}}]
        d = post(port, "camera.apply", {
            "preset": "", "keyframes": kfs, "target": "fig-center",
            "t": 5.0, "ease": "easeIn"})
        print("  ok=%r msg=%s" % (d.get("ok"), str(d.get("msg"))[:70]))
        check("camera.apply 成功", d.get("ok") is True)
        cmd = ((d.get("data") or {}).get("paths") or [{}])[0].get("cmd", "")
        print("  指令: %s" % cmd[:120])
        check("指令带 ease", "ease" in cmd)

        print()
        print("=" * 74)
        print("④ 通过 HTTP 用 preset 模板 + ease")
        print("=" * 74)
        wb.proj["effects"] = []
        d = post(port, "camera.apply", {
            "preset": "缓慢推进", "target": "fig-center", "t": 0.0,
            "ease": "easeInOut"})
        print("  ok=%r msg=%s" % (d.get("ok"), str(d.get("msg"))[:80]))
        check("模板 + ease 成功", d.get("ok") is True)
        if d.get("ok"):
            kk = ((d.get("data") or {}).get("paths") or [{}])[0].get(
                "keyframes") or []
            eased = [k.get("ease") for k in kk if k.get("ease")]
            print("  加进模板的 ease: %r" % (eased,))
            check("模板关键帧也带 ease", len(eased) >= 1, "%r" % (eased,))

        print()
        print("=" * 74)
        print("⑤ 通过 HTTP 调 figure.ease（bezier）")
        print("=" * 74)
        import numpy as np
        import cv2
        tmp = os.path.join(os.environ.get("TEMP", "."), "_dsh_e2e")
        os.makedirs(tmp, exist_ok=True)
        img = os.path.join(tmp, "b.png")
        a = np.zeros((100, 100, 3), np.uint8)
        a[:, :] = (255, 80, 80)
        cv2.imwrite(img, a)
        wb.proj["tracks"].append({
            "id": "fv", "kind": "video", "name": "FIG-t", "hidden": False,
            "locked": False, "clips": [{
                "id": "fig1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
                "source": {"kind": "image", "path": img, "w": 100,
                           "h": 100},
                "layout": {"x": 0.1, "y": 0.5, "scale": 0.5, "rot": 0.0,
                           "keyframes": [
                               {"duration": 0, "x": 0.1, "y": 0.5,
                                "scale": 0.5},
                               {"duration": 3000, "x": 0.9, "y": 0.5,
                                "scale": 0.5}]}}]})
        app.processEvents()
        d = post(port, "figure.ease", {"clip_id": "fig1",
                                       "ease": "bezier(0.4,0,0.2,1)",
                                       "all": True})
        print("  ok=%r msg=%s" % (d.get("ok"), str(d.get("msg"))[:70]))
        check("figure.ease 成功", d.get("ok") is True)
        kf = wb.proj["tracks"][-1]["clips"][0]["layout"]["keyframes"]
        print("  写进数据: %r" % (kf[0].get("ease"),))
        check("bezier 写进数据",
              kf[0].get("ease") == "bezier(0.4,0,0.2,1)",
              "%r" % (kf[0].get("ease"),))

        print()
        print("=" * 74)
        print("⑥ 非法参数通过 HTTP 也报错（不崩服务）")
        print("=" * 74)
        d = post(port, "camera.apply", {
            "preset": "", "keyframes": kfs, "target": "fig-center",
            "ease": "__nope__"})
        print("  ok=%r msg=%s" % (d.get("ok"), str(d.get("msg"))[:70]))
        check("非法 ease 被拒", d.get("ok") is False)
        # 服务还活着
        d2 = post(port, "ease.list")
        check("服务仍可用", d2.get("ok") is True)

    finally:
        try:
            RC.stop()
        except Exception:
            pass

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
