# -*- coding: utf-8 -*-
"""验证背景轨 alpha：导出（fx=True）与预览（fx=False）现在**都**生效。

修复前：fx=False 生效、fx=True 完全丢失（alpha 只注入 elif is_fig 分支）。
断言：
  ① 两侧都随 alpha 单调变亮
  ② 两侧均值的走向一致（不要求逐位相同，路径本就不同）
  ③ alpha=0 时 fx=True 的帧接近纯黑（背景被完全擦掉，且无立绘）
  ④ 缓存键含 alpha —— 同一静态背景 + 不同 alpha 必须产出不同画面

见记忆卡 bug #11。用法：
    python tests/test_bg_alpha.py
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAIL = []


def chk(name, cond, detail=""):
    if cond:
        print("  PASS  %s %s" % (name, detail))
    else:
        print("  FAIL  %s %s" % (name, detail))
        FAIL.append(name)


def main():
    import numpy as np
    import video_model as VM
    import video_export as VE

    # 单条视频轨，一个 cover（背景）clip，用一个真实存在的背景图
    proj = VM.new_project(320, 180, 30)
    tr = proj["tracks"][0]
    tr["name"] = "BG"
    # 造一张 320x180 的纯亮色 PNG 当背景（亮度差异好观察）
    tmpdir = os.path.join(os.environ.get("TEMP", r"D:\scripts\temp"), "bg_alpha")
    os.makedirs(tmpdir, exist_ok=True)
    png = os.path.join(tmpdir, "bg.png")
    try:
        import cv2
        img = np.zeros((180, 320, 3), np.uint8)
        img[:, :] = (200, 200, 200)
        cv2.imwrite(png, img)
    except Exception as e:
        print("造图失败：%r" % (e,))
        return 2
    src = {"kind": "image", "path": png, "src_dur": 100.0}
    c = VM.new_clip(src, 0.0, 4.0, clip_id="bg1")
    c["layout"] = {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0,
                   "cover": True}
    c["alpha_keyframes"] = [{"t": 0, "v": 0.0}, {"t": 3000, "v": 1.0}]
    tr["clips"] = [c]
    proj["tracks"] = [tr]

    _cache = {}

    def src_get(sd):
        k = str((sd or {}).get("path"))
        s = _cache.get(k)
        if s is None:
            import video_source as VS
            s = VS.open_source(sd)
            _cache[k] = s
        return s

    print("clip alpha_keyframes = %s" % (c["alpha_keyframes"],))
    print()
    print("  %-8s %8s %14s %14s %10s"
          % ("局部t", "alpha", "导出(fx=T)", "预览(fx=F)", "差"))
    print("  " + "-" * 60)
    rows = []
    for tl in (0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0):
        a = VM.alpha_at(c, tl)
        f1 = VE.compose_frame(proj, tl, src_get, canvas=None, aid=None,
                              subtitle=False, fx=True)
        f2 = VE.compose_frame(proj, tl, src_get, canvas=None, aid=None,
                              subtitle=False, fx=False)
        m1 = float(np.asarray(f1).mean()) if f1 is not None else -1
        m2 = float(np.asarray(f2).mean()) if f2 is not None else -1
        rows.append((tl, a, m1, m2))
        print("  %-8.2f %8.4f %14.3f %14.3f %10.3f"
              % (tl, a, m1, m2, abs(m1 - m2)))
    print()

    # ① 单调性
    mono1 = all(rows[i][2] <= rows[i + 1][2] + 1e-6
                for i in range(len(rows) - 1))
    mono2 = all(rows[i][3] <= rows[i + 1][3] + 1e-6
                for i in range(len(rows) - 1))
    chk("导出(fx=True) 随 alpha 单调变亮", mono1,
        "%s" % [round(r[2], 2) for r in rows])
    chk("预览(fx=False) 随 alpha 单调变亮", mono2,
        "%s" % [round(r[3], 2) for r in rows])

    # ② 导出侧确实「不是全黑到底」——修复前的症状是导出完全不响应
    span1 = rows[-1][2] - rows[0][2]
    span2 = rows[-1][3] - rows[0][3]
    chk("导出侧 alpha 有实际动态范围（>20 灰阶）", span1 > 20.0,
        "span=%.2f" % span1)
    chk("预览侧 alpha 有实际动态范围（>20 灰阶）", span2 > 20.0,
        "span=%.2f" % span2)

    # ③ alpha≈0 时导出帧应接近纯黑
    chk("alpha=0 时导出接近纯黑", rows[0][2] < 8.0,
        "mean=%.3f" % rows[0][2])

    # ④ 缓存键隔离：同一静态背景不同 alpha 必须不同画面
    k0 = VE._bg_cache_key(
        [(_cache[png].frame(0.0) if hasattr(_cache[png], "frame") else None,
          {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0, "cover": True,
           "alpha": 0.2}, src)], 320, 180)
    k1 = VE._bg_cache_key(
        [(_cache[png].frame(0.0) if hasattr(_cache[png], "frame") else None,
          {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0, "cover": True,
           "alpha": 0.9}, src)], 320, 180)
    if k0 is None or k1 is None:
        chk("缓存键可计算", False, "k0=%r k1=%r" % (k0, k1))
    else:
        chk("缓存键含 alpha（不同 alpha -> 不同键）", k0 != k1,
            "k0==k1? %s" % (k0 == k1))
        # 无 alpha 时保持旧行为（键里 None，与历史键等价）
        k2 = VE._bg_cache_key(
            [(_cache[png].frame(0.0) if hasattr(_cache[png], "frame") else None,
              {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0, "cover": True},
              src)], 320, 180)
        chk("无 alpha 时键里为 None（不改变旧命中行为）",
            k2 is not None and k2[2][0][-1] is None,
            "tail=%r" % (k2[2][0][-1] if k2 else None,))

    for s in _cache.values():
        try:
            s.close()
        except Exception:
            pass
    print()
    print("=" * 70)
    print("结果：%s" % ("全部通过 ✅" if not FAIL else "%d 项失败 -> %s"
                      % (len(FAIL), FAIL)))
    print("=" * 70)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
