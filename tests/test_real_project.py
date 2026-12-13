# -*- coding: utf-8 -*-
"""真实工程端到端回归：确认 alpha / 磁吸等改动没有破坏正常合成路径。

用 projects/5话 真实工程抽若干帧，对比 fx=True / fx=False 两条路径：
  ① 都能出帧、尺寸正确、非全黑
  ② 对没有 alpha 的 clip，改动前后必须**零影响**
     （用「显式把 alpha 相关键全部移除」当基线）
  ③ alpha≥0.999 时与无 alpha 完全等价（证明 <0.999 的短路没漏）

工程不存在时**跳过**（`projects/5话` 不是每台机器都有，别让回归假红）。
可用环境变量 `MUPPET_TEST_PROJECT` 指定别的工程名。

用法：
    python tests/test_real_project.py
"""
import contextlib
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.pop("QT_QPA_PLATFORM", None)
os.environ["MUPPET_L2D_BACKEND"] = "node"
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PROJ = os.path.join(ROOT, "projects",
                    os.environ.get("MUPPET_TEST_PROJECT") or "5话")
FAIL = []


def chk(name, cond, detail=""):
    if cond:
        print("  PASS  %s %s" % (name, detail))
    else:
        print("  FAIL  %s %s" % (name, detail))
        FAIL.append(name)


if not os.path.isfile(os.path.join(PROJ, "video_project.json")):
    print("SKIP：找不到工程 %s（设 MUPPET_TEST_PROJECT 可换）" % PROJ)
    sys.exit(0)


def main():
    import numpy as np
    import video_model as VM
    import video_export as VE
    import video_source as VS

    pj = json.load(open(os.path.join(PROJ, "video_project.json"),
                        encoding="utf8"))
    dur = VM.project_duration(pj)
    print("工程 5话：时长 %.2fs  %dx%d @ %sfps"
          % (dur, pj.get("width", 0), pj.get("height", 0), pj.get("fps")))

    _cache = {}

    def src_get(sd):
        k = json.dumps(sd, sort_keys=True, ensure_ascii=False)
        s = _cache.get(k)
        if s is None:
            s = VS.open_source(sd)
            _cache[k] = s
        with contextlib.suppress(Exception):
            s.set_size(480, 270)          # 缩小加快抽帧
        return s

    # ---------- ① 基本出帧 ----------
    print()
    print("① 抽取真实帧（fx=True / fx=False）")
    times = [0.0, dur * 0.17, dur * 0.5, dur * 0.83]
    frames = []
    for t in times:
        f1 = VE.compose_frame(pj, t, src_get, canvas=None, aid=None,
                              subtitle=False, fx=True)
        f2 = VE.compose_frame(pj, t, src_get, canvas=None, aid=None,
                              subtitle=False, fx=False)
        m1 = float(np.asarray(f1).mean()) if f1 is not None else -1
        m2 = float(np.asarray(f2).mean()) if f2 is not None else -1
        frames.append((t, f1, f2, m1, m2))
        print("  t=%-8.2f fx=T %.2f (%s)  fx=F %.2f (%s)"
              % (t, m1, "出帧" if f1 is not None else "None",
                 m2, "出帧" if f2 is not None else "None"))
    chk("所有 fx=True 帧都能出", all(f[1] is not None for f in frames))
    chk("所有 fx=False 帧都能出", all(f[2] is not None for f in frames))
    # compose_frame 按**工程分辨率**出帧（source 的 set_size 只影响素材解码），
    # 所以这里期望 1080x1920 而不是 270x480。
    want = (int(pj.get("height") or 1080), int(pj.get("width") or 1920))
    chk("帧尺寸 == 工程分辨率 %s" % (want,),
        all(f[1].shape[:2] == want for f in frames if f[1] is not None),
        "%s" % [f[1].shape[:2] for f in frames if f[1] is not None][:2])
    chk("没有全黑帧", all(f[3] > 1.0 for f in frames),
        "%s" % [round(f[3], 2) for f in frames])

    # ---------- ② 无 alpha 的 clip：alpha≥0.999 与「完全没有 alpha 键」等价 ----------
    #
    # 找一个有 clip 的轨，给它的 clip 加 alpha_keyframes = [{t:0,v:1},{t:9999,v:1}]
    # （恒定 1.0）——必须与不加任何 alpha 键逐位相同。
    print()
    print("② alpha 恒 = 1.0 时与无 alpha 键逐位等价")
    tgt = None
    for tr in VM._tracks_of(pj):
        if tr.get("kind") != "video" or tr.get("hidden"):
            continue
        for c in (tr.get("clips") or []):
            if float(c.get("dur") or 0) >= 2.0:
                tgt = (tr, c)
                break
        if tgt:
            break
    if tgt is None:
        chk("找到可用 clip", False)
    else:
        tr, c = tgt
        t0 = float(c["start"]) + 0.3
        base1 = VE.compose_frame(pj, t0, src_get, canvas=None, aid=None,
                                subtitle=False, fx=True)
        c["alpha_keyframes"] = [{"t": 0, "v": 1.0}, {"t": 999900, "v": 1.0}]
        try:
            got_a = VM.alpha_at(c, 0.3)
            now1 = VE.compose_frame(pj, t0, src_get, canvas=None, aid=None,
                                    subtitle=False, fx=True)
            d = int(np.abs(np.asarray(base1, np.int16)
                           - np.asarray(now1, np.int16)).max())
            print("     clip=%s  alpha_at(0.3)=%.6f" % (c.get("id"), got_a))
            chk("alpha=1.0 时 fx=True 逐位一致（maxdiff=0）", d == 0,
                "maxdiff=%d" % d)
        finally:
            c.pop("alpha_keyframes", None)

    # ---------- ③ alpha=0 应把该 clip 完全擦掉 ----------
    print()
    print("③ alpha = 0 时该 clip 完全不参与合成")
    if tgt is not None:
        tr, c = tgt
        t0 = float(c["start"]) + 0.3
        base = VE.compose_frame(pj, t0, src_get, canvas=None, aid=None,
                                subtitle=False, fx=False)
        c["alpha_keyframes"] = [{"t": 0, "v": 0.0}, {"t": 999900, "v": 0.0}]
        try:
            zero = VE.compose_frame(pj, t0, src_get, canvas=None, aid=None,
                                    subtitle=False, fx=False)
            dm = float(np.abs(np.asarray(base, np.int16)
                              - np.asarray(zero, np.int16)).mean())
            print("     clip=%s  alpha_at(0.3)=%.6f  与不透明基线平均差 %.4f"
                  % (c.get("id"), VM.alpha_at(c, 0.3), dm))
            chk("alpha=0 与 alpha=1 有可见差异（>0.5 灰阶）", dm > 0.5,
                "mean diff=%.4f" % dm)
        finally:
            c.pop("alpha_keyframes", None)

    for s in _cache.values():
        with contextlib.suppress(Exception):
            s.close()
    print()
    print("=" * 70)
    print("结果：%s" % ("全部通过 ✅" if not FAIL else "%d 项失败 -> %s"
                      % (len(FAIL), FAIL)))
    print("=" * 70)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
