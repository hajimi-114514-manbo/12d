# -*- coding: utf-8 -*-
"""端到端验证：音量/声道关键帧在混音输出里真的平滑过渡。

设计（有反证能力）：
  · 造一个恒定振幅的 wav，放在音频轨上
  · 加音量关键帧 0.2 -> 1.8，导出立体声，量**逐段 RMS**
  · 应看到 RMS 随时间线性增长（平滑），不是阶跃
  · 声道 -0.8 -> +0.8，量 L/R 能量比应随中段从偏左变偏右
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


def make_wav(path, secs=4.0, sr=44100, amp=0.25, freq=440.0):
    import math
    import struct
    n = int(secs * sr)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        fr = bytearray()
        for i in range(n):
            v = int(amp * 32767 * math.sin(2 * math.pi * freq * i / sr))
            fr += struct.pack("<h", v)
        w.writeframes(bytes(fr))


def main():
    import numpy as np
    import video_model as V
    import video_export as VE

    tmp = os.path.join(os.environ.get("TEMP", "."), "_audiotest")
    os.makedirs(tmp, exist_ok=True)
    wav = os.path.join(tmp, "tone.wav")
    make_wav(wav, secs=4.0)
    print("测试音频 %.1f 秒 440Hz 恒定振幅" % 4.0)

    def mkproj(clip_extra=None):
        clip = {
            "id": "a1", "start": 0.0, "dur": 4.0, "src_in": 0.0,
            "source": {"kind": "audio", "path": wav, "w": 0, "h": 0},
            "layout": dict(V.default_layout()),
        }
        clip.update(clip_extra or {})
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

    def rms_curve(buf, secs=4.0, sr=44100, nseg=8):
        """把**有效时长**切成 nseg 段算 RMS。

        注意：`mix_audio` 的缓冲区末尾有 `sr//2` 的静音填充（设计如此，
        防止最后一个 clip 尾巴被切）。按 len(buf) 整体切会把填充算进
        最后一段，得到"最后一段突然很小"的假现象 —— 那是测试切分错误，
        不是实现问题。
        """
        x = np.asarray(buf, np.float32)
        if x.ndim == 2:
            x = x.mean(axis=1)
        n = min(len(x), int(secs * sr))
        step = max(1, n // nseg)
        return [float(np.sqrt(np.mean(x[i * step:(i + 1) * step] ** 2)))
                for i in range(nseg)]

    print()
    print("== ① 基线：无关键帧，RMS 应恒定 ==")
    base = VE.mix_audio(mkproj(), 44100)
    check("单声道返回一维", base is not None and base.ndim == 1,
          "ndim=%s" % (base.ndim if base is not None else "None"))
    c0 = rms_curve(base)
    spread0 = max(c0) / max(1e-9, min(c0))
    print("  RMS 曲线: %s" % " ".join("%.0f" % v for v in c0))
    check("RMS 恒定（比值 < 1.1）", spread0 < 1.1, "max/min=%.2f" % spread0)

    print()
    print("== ② 音量关键帧：0.2 -> 1.8，RMS 应递增 ==")
    p = mkproj()
    clip = p["tracks"][1]["clips"][0]
    ok1, _ = V.set_gain_keyframe(clip, 0, 0.2)
    ok2, _ = V.set_gain_keyframe(clip, 4000, 1.8)
    check("关键帧写入", ok1 and ok2)
    buf = VE.mix_audio(p, 44100)
    c1 = rms_curve(buf)
    print("  RMS 曲线: %s" % " ".join("%.0f" % v for v in c1))
    mono = all(c1[i] <= c1[i + 1] * 1.05 for i in range(len(c1) - 1))
    check("RMS 单调递增（平滑过渡）", mono)
    ratio = c1[-1] / max(1e-9, c1[0])
    check("末段/首段 ≈ 9（1.8/0.2）", 5.0 < ratio < 15.0, "%.2f" % ratio)
    # 中间段应该是渐变的（不是只有首末两档）
    mid = c1[len(c1) // 2]
    check("中段是中间值（非阶跃）",
          c1[0] * 1.5 < mid < c1[-1] * 0.8,
          "首 %.0f 中 %.0f 末 %.0f" % (c1[0], mid, c1[-1]))

    print()
    print("== ③ 立体声 + 声道关键帧：-0.8 -> +0.8 ==")
    p2 = mkproj({"pan_keyframes": [{"t": 0, "v": -0.8},
                                   {"t": 4000, "v": 0.8}]})
    buf2 = VE.mix_audio(p2, 44100, channels=2)
    check("立体声返回二维", buf2 is not None and buf2.ndim == 2,
          "shape=%r" % ((buf2.shape,) if buf2 is not None else None,))
    if buf2 is not None and buf2.ndim == 2:
        L = buf2[:, 0].astype(np.float32)
        R = buf2[:, 1].astype(np.float32)
        N = len(L)
        def seg_ratio(a, b):
            l = np.sqrt(np.mean(L[a:b] ** 2))
            r = np.sqrt(np.mean(R[a:b] ** 2))
            return l / max(1e-9, r)
        q = N // 4
        r_first = seg_ratio(0, q)
        r_last = seg_ratio(3 * q, N)
        print("  首段 L/R = %.2f   末段 L/R = %.2f" % (r_first, r_last))
        check("开头偏左（L/R > 1.5）", r_first > 1.5, "%.2f" % r_first)
        check("结尾偏右（L/R < 0.67）", r_last < 0.67, "%.2f" % r_last)
        # 中间应接近居中
        r_mid = seg_ratio(q, 2 * q)
        print("  中间段 L/R = %.2f" % r_mid)
        check("中间接近居中", 0.5 < r_mid < 2.0, "%.2f" % r_mid)

    print()
    print("== ④ 无声道工程仍输出单声道（零回归）==")
    p3 = mkproj()
    b3 = VE.mix_audio(p3, 44100)
    check("默认仍是单声道", b3 is not None and b3.ndim == 1)

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
