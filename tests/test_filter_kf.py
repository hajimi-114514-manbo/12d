# -*- coding: utf-8 -*-
"""验证滤镜关键帧：数据层 + 命令 + **导出像素真的渐变**。"""
import json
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
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import remote_control as RC
    import video_model as V
    import numpy as np

    host = QWidget()
    host.resize(1200, 800)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    # 造一个干净的单片段工程（避免真实工程的滤镜干扰）
    import cv2
    tmp = os.path.join(os.environ.get("TEMP", "."), "_fkf")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "bg.png")
    a = np.zeros((200, 320, 3), np.uint8)
    a[:, :] = (180, 180, 180)
    cv2.imwrite(img, a)

    proj = V.new_project(640, 360, 30.0)
    proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": [{
             "id": "bg1", "start": 0.0, "dur": 6.0, "src_in": 0.0,
             "source": {"kind": "image", "path": img, "w": 320, "h": 200},
             "layout": dict(V.default_layout(), scale=1.0, cover=True)}]},
        {"id": "a1", "kind": "audio", "name": "音频轨 1", "hidden": False,
         "locked": False, "clips": []},
    ]
    wb.proj = proj
    wb._cur_aid = None
    app.processEvents()

    def run(cmd, args):
        return RC.run_command(wb, cmd, args)

    print("=" * 74)
    print("① 命令：加两个关键帧（暗 -> 亮）")
    print("=" * 74)
    ok, msg, d = run("filter.keyframe",
                     {"clip_id": "bg1", "t": 0.0,
                      "params": {"brightness": 0.35}})
    check("加第 1 帧", ok, msg)
    ok, msg, d = run("filter.keyframe",
                     {"clip_id": "bg1", "t": 6.0,
                      "params": {"brightness": 1.8}})
    check("加第 2 帧", ok, msg)
    print("  count=%r effective=%r" % (d.get("count"), d.get("effective")))
    check("2 帧且生效", d.get("count") == 2 and d.get("effective") is True)

    print()
    print("=" * 74)
    print("② 数据层插值")
    print("=" * 74)
    clip = proj["tracks"][0]["clips"][0]
    vals = []
    for t in (0, 1.5, 3, 4.5, 6):
        f = V.filter_at(clip, t)
        vals.append(f.get("brightness"))
        print("    t=%.1fs  brightness=%.3f" % (t, f.get("brightness", 0)))
    check("从 0.35 单调升到 1.8",
          abs(vals[0] - 0.35) < 0.01 and abs(vals[-1] - 1.8) < 0.01
          and all(vals[i] <= vals[i + 1] + 1e-6 for i in range(len(vals) - 1)),
          "%r" % ([round(v, 2) for v in vals],))

    print()
    print("=" * 74)
    print("③ ★ 导出像素真的渐变（这是验收核心）")
    print("=" * 74)
    import video_export as VE

    def frame_mean(t):
        canvas = np.zeros((360, 640, 3), np.uint8)
        out = VE.compose_frame(wb.proj, t, wb._sources.get, canvas=canvas,
                               aid=None, subtitle=False, fx=True)
        if out is None:
            return None
        return float(np.asarray(out, np.float32).mean())

    means = []
    for t in (0.2, 1.5, 3.0, 4.5, 5.8):
        m = frame_mean(t)
        means.append(m)
        print("    t=%.1fs  画面均值 = %s" % (t, ("%.2f" % m) if m else None))
    check("都渲染成功", all(m is not None for m in means))
    if all(m is not None for m in means):
        check("画面**确实在渐变**（单调变亮）",
              all(means[i] <= means[i + 1] + 0.5
                  for i in range(len(means) - 1)),
              "%r" % ([round(m, 1) for m in means],))
        check("首末差距明显（>30）", means[-1] - means[0] > 30,
              "%.1f" % (means[-1] - means[0]))

    print()
    print("=" * 74)
    print("④ 删关键帧 / 单帧不生效")
    print("=" * 74)
    ok, msg, d = run("filter.keyframe", {"clip_id": "bg1", "t": 6.0,
                                         "remove": True})
    check("删第 2 帧", ok, msg)
    # ⚠ `remove_filter_keyframe` 的语义：删到不足 2 帧时**整组清空**
    # （而不是留 1 帧），因为 1 帧等于静态值、留着只会让人困惑
    # 「有帧为什么没效果」。这与 alpha/gain/pan 的处理一致。
    check("删到不足 2 帧时整组清空",
          len(V.filter_keyframes(clip)) == 0,
          "%d 帧" % len(V.filter_keyframes(clip)))
    check("清空后 enabled=False", V.filter_keyframes_enabled(clip) is False)
    f = V.filter_at(clip, 3.0)
    print("  清空后 filter_at(3.0) = %r（静态也已清）" % (f,))
    check("filter_at 回空", not f)

    # 再验证「只加 1 帧时确实不生效」
    ok, msg, d = run("filter.keyframe", {"clip_id": "bg1", "t": 1.0,
                                         "params": {"brightness": 0.5}})
    check("只加 1 帧", ok, msg)
    check("1 帧不生效（enabled=False）",
          V.filter_keyframes_enabled(clip) is False,
          "%d 帧" % len(V.filter_keyframes(clip)))

    print()
    print("=" * 74)
    print("⑤ 错误路径")
    print("=" * 74)
    ok, msg, _ = run("filter.keyframe", {"clip_id": "bg1", "t": 999,
                                         "params": {"brightness": 1}})
    check("t 超范围报错", ok is False, msg)
    ok, msg, _ = run("filter.keyframe", {"clip_id": "bg1", "t": 1.0})
    check("缺 params 报错", ok is False, msg)
    ok, msg, _ = run("filter.keyframe", {"clip_id": "bg1", "t": 1.0,
                                         "params": {"__bad__": 1}})
    check("参数全无效报错", ok is False, msg)

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
