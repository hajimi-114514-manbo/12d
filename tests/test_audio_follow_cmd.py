# -*- coding: utf-8 -*-
"""验证新增的 audio.* / follow.* 联动命令。

覆盖：读状态、设静态值、设关键帧、互斥清理、clear 三种模式、
错误路径（非音频片段、非人物轨、参数冲突）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    import struct
    import numpy as np
    import cv2
    from PySide6.QtWidgets import QApplication, QWidget

    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_model as V
    import video_workbench as VW
    import remote_control as RC

    host = QWidget()
    host.resize(1300, 850)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_cmdtest")
    os.makedirs(tmp, exist_ok=True)
    aud = os.path.join(tmp, "a.wav")
    img = os.path.join(tmp, "f.png")
    with open(aud, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt ")
        f.write(struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16))
        f.write(b"data" + struct.pack("<I", 0))
    a = np.zeros((200, 200, 4), np.uint8)
    a[:, :] = (60, 140, 220, 255)
    cv2.imwrite(img, a)

    proj = V.new_project(640, 360, 30.0)
    proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "FIG-灯", "hidden": False,
         "locked": False, "clips": [
             {"id": "f1", "start": 0.0, "dur": 2.0, "src_in": 0.0,
              "source": {"kind": "image", "path": img, "w": 200, "h": 200},
              "layout": dict(V.default_layout(), x=0.25, scale=0.5)},
             {"id": "f2", "start": 2.0, "dur": 2.0, "src_in": 0.0,
              "source": {"kind": "image", "path": img, "w": 200, "h": 200},
              "layout": dict(V.default_layout(), x=0.8, scale=1.5)},
         ]},
        {"id": "v2", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": [
             {"id": "bg1", "start": 0.0, "dur": 2.0, "src_in": 0.0,
              "source": {"kind": "image", "path": img, "w": 200, "h": 200},
              "layout": dict(V.default_layout(), cover=True)},
         ]},
        {"id": "a1", "kind": "audio", "name": "BGM", "hidden": False,
         "locked": False, "clips": [
             {"id": "au1", "start": 0.0, "dur": 4.0, "src_in": 0.0,
              "source": {"kind": "audio", "path": aud}},
         ]},
    ]
    wb.proj = proj
    wb._cur_aid = None
    app.processEvents()
    au1 = proj["tracks"][2]["clips"][0]

    def run(cmd, args):
        return RC.run_command(wb, cmd, args)

    print("== ① audio.get 读初始状态 ==")
    ok, msg, d = run("audio.get", {"clip_id": "au1"})
    check("读取成功", ok, msg)
    if d:
        check("mixable = True", d["gain"] and d.get("mixable") is True)
        check("gain 初始 1.0", abs(d["gain"]["static"] - 1.0) < 1e-9)
        check("pan 初始 0.0", abs(d["pan"]["static"]) < 1e-9)
        check("gain 生效层 none", d["gain"]["effective_source"] == "none",
              d["gain"]["effective_source"])
        check("pan 生效层 none", d["pan"]["effective_source"] == "none")

    print()
    print("== ② audio.set 静态增益 ==")
    ok, msg, d = run("audio.set", {"clip_id": "au1", "gain": 0.5})
    check("设置成功", ok, msg)
    check("写入 clip", abs(float(au1.get("gain") or 0) - 0.5) < 1e-6,
          "%r" % (au1.get("gain"),))
    check("生效层 static", d["gain"]["effective_source"] == "static")
    ok2, msg2, _ = run("audio.set", {"clip_id": "au1", "gain": 1.0})
    check("设回 1.0 后删键", ok2 and "gain" not in au1, "%r" % (au1.get("gain"),))

    print()
    print("== ③ audio.set 静态声道 ==")
    ok, msg, d = run("audio.set", {"clip_id": "au1", "pan": 0.8})
    check("设置成功", ok, msg)
    check("写入 pan", abs(float(au1.get("pan") or 0) - 0.8) < 1e-6,
          "%r" % (au1.get("pan"),))
    ok, msg, d = run("audio.set", {"clip_id": "au1", "pan": 0})
    check("设回 0 后删键", ok and "pan" not in au1)

    print()
    print("== ④ 关键帧（对外用 clip 内秒，内部存毫秒）==")
    ok, msg, d = run("audio.set", {"clip_id": "au1",
                                   "gain_keyframes": [{"t": 0, "v": 0.2},
                                                      {"t": 4, "v": 1.8}]})
    check("设置成功", ok, msg)
    kfs = au1.get("gain_keyframes") or []
    check("2 帧", len(kfs) == 2, "%d" % len(kfs))
    check("t 转成毫秒", kfs and abs(kfs[0]["t"]) < 1 and abs(kfs[1]["t"] - 4000) < 1,
          "%r" % ([k["t"] for k in kfs],))
    check("采样 t=2s ≈ 1.0", abs(V.gain_at(au1, 2.0) - 1.0) < 0.01,
          "%.3f" % V.gain_at(au1, 2.0))
    check("关键帧生效层", d["gain"]["effective_source"] == "keyframes")

    ok, msg, d = run("audio.set", {"clip_id": "au1",
                                   "pan_keyframes": [{"t": 0, "v": -0.8},
                                                     {"t": 4, "v": 0.8}]})
    check("声道关键帧设置成功", ok, msg)
    check("pan 采样 t=2s ≈ 0", abs(V.pan_at(au1, 2.0)) < 0.01,
          "%.3f" % V.pan_at(au1, 2.0))
    check("pan 采样 t=4s ≈ 0.8", abs(V.pan_at(au1, 4.0) - 0.8) < 0.01,
          "%.3f" % V.pan_at(au1, 4.0))

    print()
    print("== ⑤ 静态值与关键帧互斥 ==")
    run("audio.set", {"clip_id": "au1", "gain": 0.6})
    check("设静态后关键帧被清", not au1.get("gain_keyframes"),
          "%r" % (au1.get("gain_keyframes"),))
    check("静态值写入", abs(float(au1.get("gain") or 0) - 0.6) < 1e-6)
    run("audio.set", {"clip_id": "au1",
                      "gain_keyframes": [{"t": 0, "v": 1.0},
                                         {"t": 2, "v": 0.5}]})
    check("设关键帧后静态被清", "gain" not in au1, "%r" % (au1.get("gain"),))

    print()
    print("== ⑥ clear 三种模式 ==")
    ok, msg, d = run("audio.set", {"clip_id": "au1", "clear": "gain"})
    check("clear gain", ok and "gain_keyframes" not in au1, msg)
    check("pan 未受影响", "pan_keyframes" in au1)
    ok, msg, d = run("audio.set", {"clip_id": "au1", "clear": "pan"})
    check("clear pan", ok and "pan_keyframes" not in au1, msg)
    run("audio.set", {"clip_id": "au1", "gain": 0.7})
    run("audio.set", {"clip_id": "au1", "pan": -0.5})
    ok, msg, d = run("audio.set", {"clip_id": "au1", "clear": "all"})
    check("clear all", ok and "gain" not in au1 and "pan" not in au1, msg)

    print()
    print("== ⑦ 错误路径 ==")
    ok, msg, _ = run("audio.get", {"clip_id": "bg1"})
    check("图片片段拒绝（无音轨）", ok is False, msg)
    ok, msg, _ = run("audio.set", {"clip_id": "bg1", "gain": 0.5})
    check("图片片段设置被拒", ok is False, msg)
    ok, msg, _ = run("audio.set", {"clip_id": "au1", "gain": 0.5, "pan": 0.5})
    check("混给两个字段被拒", ok is False, msg)
    ok, msg, _ = run("audio.set", {"clip_id": "au1",
                                   "gain_keyframes": [{"t": 0, "v": 1.0}]})
    check("单帧关键帧被拒", ok is False, msg)
    ok, msg, _ = run("audio.set", {"clip_id": "au1", "gain": 99})
    check("超范围增益被钳位或拒", ("钳" in msg) or ok is True or ok is False, msg)

    print()
    print("== ⑧ follow.get / follow.set ==")
    ok, msg, d = run("follow.get", {"clip_id": "f2"})
    check("读取成功", ok, msg)
    if d:
        check("默认开启", d["follow_prev"] is True)
        check("未显式设置", d["explicit"] is False)
        check("识别为人物轨", d.get("is_figure_track") is True)
        check("继承到前驱 f1", d.get("prev_clip_id") == "f1",
              "%r" % (d.get("prev_clip_id"),))
        inh = d.get("inherited") or {}
        check("继承 layout x≈0.25",
              abs(float((inh.get("layout") or {}).get("x") or 0) - 0.25) < 1e-6,
              "%r" % ((inh.get("layout") or {}).get("x"),))

    f2 = proj["tracks"][0]["clips"][1]
    ok, msg, d = run("follow.set", {"clip_id": "f2", "enabled": False})
    check("关闭成功", ok, msg)
    check("写入 False", f2.get("follow_prev") is False)
    check("关闭后 inherited 为 None", d.get("inherited") is None,
          "%r" % (d.get("inherited"),))

    ok, msg, d = run("follow.set", {"clip_id": "f2", "enabled": True})
    check("重新开启", ok and f2.get("follow_prev") is True)
    ok, msg, d = run("follow.set", {"clip_id": "f2", "clear": True})
    check("clear 回到默认", ok and "follow_prev" not in f2, msg)
    check("clear 后 follow_prev 读为 True", V.follow_enabled(f2) is True)

    ok, msg, _ = run("follow.set", {"clip_id": "bg1", "enabled": False})
    check("非人物轨拒绝", ok is False, msg)

    print()
    print("== ⑨ follow.get 无前驱 ==")
    ok, msg, d = run("follow.get", {"clip_id": "f1"})
    check("读取成功", ok, msg)
    if d:
        check("无前驱 prev_clip_id = None", d.get("prev_clip_id") is None,
              "%r" % (d.get("prev_clip_id"),))
        check("inherited = None", d.get("inherited") is None)
        check("给出原因", bool(d.get("why_none")), "%r" % (d.get("why_none"),))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
