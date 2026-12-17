# -*- coding: utf-8 -*-
"""P2-9 门禁：默认视频编码必须是 H.264，不是 mpeg4 Simple Profile。

## 用户实测报的

    导出 stream: mpeg4 (Simple Profile) (mp4v), 1920x1080, 10268 kb/s
    30 秒 30MB

同画质 H.264 能省 50~60%。

## 根因

不是不能用 avc1，是**默认值选了 mp4v**。

早期探测用 16x16 试写时 OpenH264 起不来（`tag avc1 is not supported`
+ openh264 DLL 缺失），于是 `avc1` 被判「不可用」，`_pick_video_codec`
默认退回 mp4v。后来探测改成 64x64 了，但**默认值没跟着改**。

## 实测收益（1920x1080 同一批 90 帧）

    mp4v   40,203,355 字节   mpeg4 (Simple Profile)
    avc1   20,757,679 字节   h264 (Constrained Baseline)
    -> 省 48%
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name
          + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def probe_video_codec(path):
    """读视频流的编码名。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ff = os.path.join(root, "tools", "ffmpeg", "ffmpeg.exe")
    if not os.path.isfile(ff):
        return ""
    try:
        r = subprocess.run([ff, "-hide_banner", "-i", path],
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30)
        for ln in (r.stderr or "").splitlines():
            if "Stream #" in ln and "Video" in ln:
                return ln
    except Exception:
        pass
    return ""


def main():
    import numpy as np
    import cv2
    import video_export as VE

    print("=" * 76)
    print("① ★ 默认 codec 必须是 H.264 系")
    print("=" * 76)
    opts = VE.video_encoder_options()
    print("  本机可用 fourcc: %r" % (opts,))
    d = VE._pick_video_codec()
    print("  _pick_video_codec() 默认 -> %r" % (d,))
    check("★ 默认不是 mp4v", d != "mp4v", "%r" % (d,))
    check("★ 默认在 avc1/H264 里", d in ("avc1", "H264"), "%r" % (d,))

    print()
    print("=" * 76)
    print("② 显式指定仍优先（用户能选回 mp4v 兼容档）")
    print("=" * 76)
    check("prefer='mp4v' 生效",
          VE._pick_video_codec("mp4v") == "mp4v",
          "%r" % (VE._pick_video_codec("mp4v"),))
    check("prefer='avc1' 生效",
          VE._pick_video_codec("avc1") == "avc1",
          "%r" % (VE._pick_video_codec("avc1"),))

    print()
    print("=" * 76)
    print("③ ★ 端到端：写出来的文件流真的是 h264")
    print("=" * 76)
    tmp = os.path.join(os.environ.get("TEMP", "."), "_p29gate")
    os.makedirs(tmp, exist_ok=True)
    rng = np.random.default_rng(5)
    base = rng.integers(30, 200, (360, 640, 3), dtype=np.uint8)

    sizes = {}
    for cc in ("mp4v", "avc1"):
        p = os.path.join(tmp, "g_%s.mp4" % cc)
        vw = cv2.VideoWriter(p, cv2.VideoWriter_fourcc(*cc), 30.0,
                             (640, 360))
        if not vw.isOpened():
            print("  %s 打不开，跳过" % cc)
            continue
        for i in range(40):
            vw.write(np.roll(base, i % 10, axis=1))
        vw.release()
        if os.path.isfile(p):
            sizes[cc] = os.path.getsize(p)
            line = probe_video_codec(p)
            print("  %-5s %7d 字节  %s" % (cc, sizes[cc], line[:60]))
            if cc == "avc1":
                check("★ avc1 产物流是 h264", "h264" in line.lower(),
                      line[:60])
            else:
                check("mp4v 产物流是 mpeg4", "mpeg4" in line.lower(),
                      line[:60])
            os.remove(p)

    if "mp4v" in sizes and "avc1" in sizes and sizes["mp4v"]:
        r = sizes["avc1"] / float(sizes["mp4v"])
        print("  avc1 / mp4v = %.0f%%" % (r * 100))
        check("★ avc1 比 mp4v 小（省 30% 以上）", r < 0.70,
              "%.0f%%" % (r * 100))

    print()
    print("=" * 76)
    print("④ 探测结果与实际可用性一致（不能出现「探测可用但真写失败」）")
    print("=" * 76)
    for cc in opts:
        p = os.path.join(tmp, "probe_%s.mp4" % cc)
        try:
            vw = cv2.VideoWriter(p, cv2.VideoWriter_fourcc(*cc), 10.0,
                                 (1920, 1080))
            opened = vw.isOpened()
            wrote = False
            if opened:
                vw.write(np.zeros((1080, 1920, 3), np.uint8))
                wrote = True
            vw.release()
            sz = os.path.getsize(p) if os.path.isfile(p) else 0
            real_ok = opened and wrote and sz > 0
            check("1920x1080 下 %s 真能写" % cc, real_ok,
                  "opened=%r wrote=%r size=%d" % (opened, wrote, sz))
            if os.path.isfile(p):
                os.remove(p)
        except Exception as e:
            check("1920x1080 下 %s 真能写" % cc, False, repr(e)[:40])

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
