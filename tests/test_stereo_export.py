# -*- coding: utf-8 -*-
"""端到端：声道/音量关键帧 -> 真实 mp4 的音轨是不是立体声且声像正确。

验证链条：
  proj_uses_pan 判定 -> mix_audio(channels=2) -> write_wav(双声道)
  -> ffmpeg 封装 -> 用 ffprobe 确认 channel=2
"""
import os
import sys
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def make_wav(path, secs=3.0, sr=44100, amp=0.3, freq=440.0):
    import math
    import struct
    n = int(secs * sr)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        buf = bytearray()
        for i in range(n):
            buf += struct.pack(
                "<h", int(amp * 32767 * math.sin(2 * math.pi * freq * i / sr)))
        w.writeframes(bytes(buf))


def mkproj(wav, extra=None):
    import video_model as V
    clip = {
        "id": "a1", "start": 0.0, "dur": 3.0, "src_in": 0.0,
        "source": {"kind": "audio", "path": wav, "w": 0, "h": 0},
        "layout": dict(V.default_layout()),
    }
    clip.update(extra or {})
    return {
        "type": "muppet_video", "version": 1,
        "width": 320, "height": 180, "fps": 30.0, "dialogue": [],
        "tracks": [
            {"id": "v1", "kind": "video", "name": "视频轨 1",
             "hidden": False, "locked": False, "clips": []},
            {"id": "a1", "kind": "audio", "name": "BGM",
             "hidden": False, "locked": False, "clips": [clip]},
        ],
    }


def wav_channels(path):
    with wave.open(path, "rb") as w:
        return w.getnchannels()


def main():
    import numpy as np
    import video_export as VE

    tmp = os.path.join(os.environ.get("TEMP", "."), "_audiostereo")
    os.makedirs(tmp, exist_ok=True)
    wav = os.path.join(tmp, "tone.wav")
    make_wav(wav)

    print("== ① proj_uses_pan 判定 ==")
    p_plain = mkproj(wav)
    p_pan = mkproj(wav, {"pan": 0.5})
    p_kf = mkproj(wav, {"pan_keyframes": [{"t": 0, "v": -0.5},
                                          {"t": 3000, "v": 0.5}]})
    check("无声道 -> False", VE.proj_uses_pan(p_plain) is False)
    check("静态声道 -> True", VE.proj_uses_pan(p_pan) is True)
    check("声道关键帧 -> True", VE.proj_uses_pan(p_kf) is True)

    print()
    print("== ② export_audio_only 产物声道数 ==")
    for tag, proj, want_ch in (("无声道", p_plain, 1),
                               ("有声道", p_pan, 2)):
        out = os.path.join(tmp, "out_%s.wav" % tag)
        ok, msg, real = VE.export_audio_only(proj, out, sr=44100, aid=None)
        if not ok:
            check("%s 导出成功" % tag, False, msg)
            continue
        nch = wav_channels(real)
        check("%s -> %d 声道" % (tag, want_ch), nch == want_ch,
              "实际 %d（%s）" % (nch, tag))

    print()
    print("== ③ 立体声 wav 的 L/R 分离度 ==")
    out2 = os.path.join(tmp, "sweep.wav")
    ok, msg, real2 = VE.export_audio_only(p_kf, out2, sr=44100)
    check("导出成功", ok, msg)
    if ok:
        with wave.open(real2, "rb") as w:
            n = w.getnframes()
            raw = w.readframes(n)
        a = np.frombuffer(raw, np.int16).reshape(-1, 2).astype(np.float32)
        q = len(a) // 4
        L0, R0 = a[:q, 0], a[:q, 1]
        L1, R1 = a[3 * q:, 0], a[3 * q:, 1]
        r0 = np.sqrt(np.mean(L0 ** 2)) / max(1e-9, np.sqrt(np.mean(R0 ** 2)))
        r1 = np.sqrt(np.mean(L1 ** 2)) / max(1e-9, np.sqrt(np.mean(R1 ** 2)))
        print("  首段 L/R=%.2f   末段 L/R=%.2f" % (r0, r1))
        check("开头偏左", r0 > 1.3, "%.2f" % r0)
        check("结尾偏右", r1 < 0.77, "%.2f" % r1)
        check("两段确实不同（扫过声道）", abs(r0 - r1) > 0.8,
              "差 %.2f" % abs(r0 - r1))

    print()
    print("== ④ mp4 封装后 ffprobe 确认声道数 ==")
    ff = VE.ffmpeg_path()
    print("  ffmpeg: %s" % ff)
    if ff and os.path.isfile(real2):
        mp4 = os.path.join(tmp, "with_audio.mp4")
        # 造一段黑视频再封装音轨
        import subprocess
        cmd = [ff, "-y", "-f", "lavfi", "-i", "color=c=black:s=320x180:d=3:r=30",
               "-i", real2, "-c:v", "mpeg4", "-c:a", "aac", "-shortest", mp4]
        r = subprocess.run(cmd, capture_output=True, timeout=180)
        if os.path.isfile(mp4):
            pr = subprocess.run(
                [ff, "-i", mp4], capture_output=True, text=True,
                encoding="utf-8", errors="replace")
            blob = pr.stderr
            import re
            m = re.search(r"Audio:.*?, (\d+) Hz, (\w+)", blob)
            line = [x for x in blob.splitlines() if "Audio:" in x]
            print("  %s" % (line[0].strip() if line else "?"))
            is_stereo = "stereo" in blob
            check("mp4 音轨是立体声", is_stereo,
                  "未检测到 stereo 字样")
        else:
            check("mp4 封装成功", False)
    else:
        print("  跳过（缺 ffmpeg 或产物）")

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
