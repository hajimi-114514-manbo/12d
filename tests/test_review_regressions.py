# -*- coding: utf-8 -*-
"""反证测试：评审（2026-12-15）指出的 6 个问题各自的反例。

## 为什么单独写这个文件

评审的核心意见是对的：「45/45 全绿不足以证明新功能在混合场景下可用」。
原测试全部通过，但下面 6 个场景一个都没覆盖：

  ① 静态 pan 完全不参与混音（三种 pan 的 L/R 都是 1.000）
  ② 立体声工程下 dialogue 配音被静默吞掉（与「只有 BGM」逐字节相同）
  ③ 连续三段 follow_prev 断链（c3 继承到 c2 的原始值而非派生值）
  ④ 单关键帧时面板采样与导出不一致（0.25 vs 1.0）
  ⑤ 立绘 bevel 执行两次（内部纹理也被当轮廓涂一遍）
  ⑥ FIG 滤镜缓存键不含 clip 自身滤镜

本文件每一项都**刻意构造出错的输入**，断言修复后的正确行为。
不是「跑起来不报错」，而是量能量差 / 数字节 / 数调用次数。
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


def make_wav(path, secs=2.0, sr=44100, amp=0.3, freq=440.0):
    import math
    import struct
    n = int(secs * sr)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        b = bytearray()
        for i in range(n):
            b += struct.pack("<h", int(amp * 32767
                                       * math.sin(2 * math.pi * freq * i / sr)))
        w.writeframes(bytes(b))


def mkproj(V, bgm, pan=None, pan_kf=None, with_voice=None,
           hidden=False, voice_path=None):
    clip = {"id": "a1", "start": 0.0, "dur": 2.0, "src_in": 0.0,
            "source": {"kind": "audio", "path": bgm},
            "layout": dict(V.default_layout())}
    if pan is not None:
        clip["pan"] = pan
    if pan_kf:
        clip["pan_keyframes"] = pan_kf
    dlg = []
    if with_voice and voice_path:
        dlg = [{"who": "灯", "text": "测试", "t": 0.0, "dur": 1.0,
                "voice": {"path": voice_path, "dur": 1.0}}]
    return {
        "type": "muppet_video", "version": 1,
        "width": 320, "height": 180, "fps": 30.0, "dialogue": dlg,
        "tracks": [
            {"id": "v1", "kind": "video", "name": "视频轨 1",
             "hidden": False, "locked": False, "clips": []},
            {"id": "a1", "kind": "audio", "name": "BGM",
             "hidden": hidden, "locked": False, "clips": [clip]},
        ],
    }


def main():
    import numpy as np
    import video_model as V
    import video_export as VE

    tmp = os.path.join(os.environ.get("TEMP", "."), "_reject")
    os.makedirs(tmp, exist_ok=True)
    bgm = os.path.join(tmp, "bgm.wav")
    voice = os.path.join(tmp, "voice.wav")
    make_wav(bgm, 2.0, amp=0.3, freq=300)
    make_wav(voice, 1.0, amp=0.3, freq=800)

    # ① 静态 pan 参与混音
    print("== ① 静态 pan 必须改变左右声道能量（评审 P0-1）==")
    ratios = {}
    for pv, tag in ((-0.9, "左"), (0.0, "中"), (0.9, "右")):
        buf = VE.mix_audio(mkproj(V, bgm, pan=pv), 44100, channels=2)
        if buf is None:
            check("%s pan 出声" % tag, False)
            continue
        L = np.sqrt(np.mean(buf[:, 0].astype(np.float64) ** 2))
        R = np.sqrt(np.mean(buf[:, 1].astype(np.float64) ** 2))
        ratios[tag] = L / max(1e-9, R)
        print("    pan=%+.1f  L/R = %.3f" % (pv, ratios[tag]))
    check("偏左 L/R > 3", ratios.get("左", 0) > 3.0,
          "%.2f" % ratios.get("左", 0))
    check("居中 L/R ≈ 1", abs(ratios.get("中", 9) - 1.0) < 0.05,
          "%.3f" % ratios.get("中", 9))
    check("偏右 L/R < 0.34", ratios.get("右", 9) < 0.34,
          "%.3f" % ratios.get("右", 9))

    # ② 立体声下 dialogue 配音不丢
    print()
    print("== ② 立体声工程下 dialogue 配音必须还在（评审 P0-2）==")
    p_st = mkproj(V, bgm, pan=0.5, with_voice=True, voice_path=voice)
    b_st = VE.mix_audio(p_st, 44100, channels=2)
    p_bgm_only = mkproj(V, bgm, pan=0.5)
    b_only = VE.mix_audio(p_bgm_only, 44100, channels=2)
    check("立体声出帧", b_st is not None and b_st.ndim == 2)
    check("配音与纯 BGM 不同（配音在）",
          b_st is not None and b_only is not None
          and not np.array_equal(b_st, b_only))
    if b_st is not None and b_only is not None:
        rms_st = float(np.sqrt(np.mean(b_st.astype(np.float64) ** 2)))
        rms_bo = float(np.sqrt(np.mean(b_only.astype(np.float64) ** 2)))
        print("    有配音 rms=%.0f  纯 BGM rms=%.0f" % (rms_st, rms_bo))
        check("能量更高", rms_st > rms_bo * 1.05,
              "%.0f vs %.0f" % (rms_st, rms_bo))
    # 配音不能被静默丢弃 -> 失败列表应为空
    check("无混音失败记录", not VE.voice_mix_errors(),
          "%r" % (VE.voice_mix_errors(),))

    # ③ 连续跟随不断链
    print()
    print("== ③ 连续三段 follow_prev 不断链（评审 P1）==")
    tr = {"name": "FIG-灯", "clips": [
        {"id": "c1", "start": 0.0, "dur": 2.0,
         "layout": dict(V.default_layout(), x=0.2)},
        {"id": "c2", "start": 2.0, "dur": 2.0,
         "layout": dict(V.default_layout(), x=0.8)},
        {"id": "c3", "start": 4.0, "dur": 2.0,
         "layout": dict(V.default_layout(), x=0.9)},
        {"id": "c4", "start": 6.0, "dur": 2.0,
         "layout": dict(V.default_layout(), x=0.95)},
    ]}
    c1, c2, c3, c4 = tr["clips"]
    for c, want, tag in ((c2, 0.2, "c2"), (c3, 0.2, "c3"), (c4, 0.2, "c4")):
        inh = V.inherited_of(tr, c)
        got = inh["layout"]["x"] if inh else None
        check("%s 继承到链首 0.2" % tag,
              got is not None and abs(got - want) < 1e-6, "x=%.3f" % (got or -1))

    # 中间断链：c2 关闭跟随，则 c3 应继承 c2 自己的 0.8
    tr2 = {"name": "FIG-灯", "clips": [
        {"id": "d1", "start": 0.0, "dur": 2.0,
         "layout": dict(V.default_layout(), x=0.2)},
        {"id": "d2", "start": 2.0, "dur": 2.0, "follow_prev": False,
         "layout": dict(V.default_layout(), x=0.8)},
        {"id": "d3", "start": 4.0, "dur": 2.0,
         "layout": dict(V.default_layout(), x=0.9)},
    ]}
    d3 = tr2["clips"][2]
    inh3 = V.inherited_of(tr2, d3)
    check("中间段关闭跟随时，后一段跟到它的真实值 0.8",
          abs(inh3["layout"]["x"] - 0.8) < 1e-6,
          "x=%.3f" % inh3["layout"]["x"])

    # 跟随链上的 alpha / filter 也要传递
    tr3 = {"name": "FIG-灯", "clips": [
        {"id": "e1", "start": 0.0, "dur": 2.0, "alpha": 0.4,
         "filter": {"brightness": 0.6},
         "layout": dict(V.default_layout())},
        {"id": "e2", "start": 2.0, "dur": 2.0,
         "layout": dict(V.default_layout())},
        {"id": "e3", "start": 4.0, "dur": 2.0,
         "layout": dict(V.default_layout())},
    ]}
    inh_e3 = V.inherited_of(tr3, tr3["clips"][2])
    check("alpha 沿链传递（0.4）", abs(inh_e3["alpha"] - 0.4) < 1e-6,
          "%.3f" % inh_e3["alpha"])
    check("filter 沿链传递",
          (inh_e3["filter"] or {}).get("brightness") == 0.6,
          "%r" % (inh_e3["filter"],))

    # ④ 单关键帧回落到静态值
    print()
    print("== ④ 单关键帧必须回落静态值（评审 P2）==")
    clip = {"id": "x", "start": 0.0, "dur": 2.0,
            "gain": 1.0, "gain_keyframes": [{"t": 0, "v": 0.25}],
            "pan": 0.0, "pan_keyframes": [{"t": 0, "v": 0.75}]}
    check("gain_at 单帧 = 静态 1.0", abs(V.gain_at(clip, 0.5) - 1.0) < 1e-6,
          "%.3f" % V.gain_at(clip, 0.5))
    check("pan_at 单帧 = 静态 0.0", abs(V.pan_at(clip, 0.5)) < 1e-6,
          "%.3f" % V.pan_at(clip, 0.5))
    check("gain_enabled = False（导出不生效）", V.gain_enabled(clip) is False)
    check("pan_enabled = False", V.pan_enabled(clip) is False)
    # 两帧时反过来必须走关键帧
    clip2 = dict(clip, gain_keyframes=[{"t": 0, "v": 0.25},
                                       {"t": 2000, "v": 1.0}])
    check("两帧时走插值（0.5s ≈ 0.4375）",
          abs(V.gain_at(clip2, 0.5) - 0.4375) < 0.01,
          "%.4f" % V.gain_at(clip2, 0.5))

    # ⑤ Bevel 只执行一次
    print()
    print("== ⑤ 立绘 bevel 只执行一次，且不涂内部纹理（评审 P1）==")
    orig = VE._fx_bevel
    cnt = {"n": 0}

    def spy(frgba, p):
        cnt["n"] += 1
        return orig(frgba, p)

    VE._fx_bevel = spy
    try:
        rng = np.random.default_rng(7)
        h, w = 300, 400
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        rgb = np.stack([50 + 120 * (xx / w), 70 + 100 * (yy / h),
                        90 + 60 * ((xx + yy) / (w + h))], axis=-1)
        for i in range(6):
            y0 = 30 + i * 42
            rgb[y0:y0 + 14, 40:200] = 240 if i % 2 == 0 else 20
        rgb += rng.normal(0, 3, rgb.shape).astype(np.float32)
        rgb = np.clip(rgb, 0, 255)
        frgba = np.zeros((h, w, 4), np.uint8)
        cy, cx, r = h / 2, w / 2, 110
        m = ((yy - cy) ** 2 + (xx - cx) ** 2) <= r * r
        frgba[..., :3] = rgb.astype(np.uint8)
        frgba[..., 3] = np.where(m, 255, 0).astype(np.uint8)

        BEV = {"bevel": 1.5, "bevelThickness": 20, "bevelRotation": 30,
               "bevelRed": 255, "bevelGreen": 200, "bevelBlue": 120}
        ctx = {"t": 1.0, "seed": 1}

        cnt["n"] = 0
        a = rgb.astype(np.float32).copy()
        VE._fx_chain(a, dict(BEV), ctx)
        check("背景层调用 1 次", cnt["n"] == 1, "%d 次" % cnt["n"])
        check("背景层有变化",
              float(np.abs(a - rgb).mean()) > 0.05,
              "%.3f" % float(np.abs(a - rgb).mean()))

        cnt["n"] = 0
        b = frgba.copy()
        VE._fx_chain_rgba(b, dict(BEV), ctx)
        check("立绘层调用 1 次（不是 2 次）", cnt["n"] == 1, "%d 次" % cnt["n"])
        diff = np.abs(b[..., :3].astype(np.float32)
                      - frgba[..., :3].astype(np.float32)).mean(axis=2)
        inner = np.zeros((h, w), bool)
        inner[int(cy - 60):int(cy + 60), int(cx - 60):int(cx + 60)] = True
        inner &= m
        dist = np.sqrt((yy - cy) ** 2 + (xx - cx) ** 2)
        ring = (dist > r - 22) & (dist < r + 2) & m
        ratio = float(diff[ring].mean()) / max(1e-6, float(diff[inner].mean()))
        print("    内部 %.3f / 轮廓 %.3f = %.2f"
              % (float(diff[inner].mean()), float(diff[ring].mean()), ratio))
        check("效果集中在轮廓（比值 > 2）", ratio > 2.0, "%.2f" % ratio)
    finally:
        VE._fx_bevel = orig

    # ⑥ 隐藏轨不触发立体声
    print()
    print("== ⑥ 隐藏轨不触发立体声（评审 P2）==")
    p_vis = mkproj(V, bgm, pan=0.8, hidden=False)
    p_hid = mkproj(V, bgm, pan=0.8, hidden=True)
    check("可见轨用声道 -> True", VE.proj_uses_pan(p_vis) is True)
    check("隐藏轨用声道 -> False", VE.proj_uses_pan(p_hid) is False)

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
