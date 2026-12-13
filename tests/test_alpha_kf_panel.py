# -*- coding: utf-8 -*-
"""验证属性面板侧的联动：点圆点后滑块/数值/提示都定位到那一帧。

时间轴侧已由 tests/test_alpha_kf_dots.py 覆盖；这里专测工作台侧：
  ① _alpha_kf_sel 能读到时间轴的 kf_sel
  ② _refresh_alpha_ui 在「选中关键帧」时把滑块设成**该帧的值**
     （而不是播放头处采样值 —— 两者在选中前可能不同，要能区分）
  ③ 提示文字指明「正在编辑关键帧」
  ④ 组标题变成「不透明度 · 编辑关键帧」
  ⑤ 取消选中后恢复普通显示
  ⑥ 拖滑块（_apply_clip_alpha）改的是被选中的那一帧，其它帧不动
"""
import json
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
    print(("  PASS  " if cond else "  FAIL  ") + name + (("  " + detail) if detail else ""))
    if not cond:
        FAIL.append(name)


class FakeWB:
    """只给 _refresh_alpha_ui 用到的最小工作台面。

    _refresh_alpha_ui 用到：_sel_clip_obj / _alpha_playhead_in_clip /
    _alpha_kf_sel / timeline.kf_sel / sld_alpha / spin_alpha /
    btn_alpha_kf / alpha_kf_hint / alpha_group
    """


def main():
    from PySide6.QtWidgets import QApplication, QWidget, QLabel
    app = QApplication.instance() or QApplication(sys.argv)

    import video_model as VM
    from qfluentwidgets import Slider, SpinBox

    class Probe(QWidget):
        """把 _refresh_alpha_ui / _apply_clip_alpha 的实现搬过来测，
        但不启动整个工作台（工作台构造太重，且会起 WebEngine）。

        做法：直接复用 VideoWorkbench 上的方法（unbound），把 self 换成
        本 Probe —— 方法内部只用到上面列的那些属性，不需要真窗口。
        """

        def __init__(self, proj, clip, t_abs):
            super().__init__()
            self.proj = proj
            self._clip = clip
            self._t = t_abs
            self._loading = False
            self.history = 0

            class _TL:
                kf_sel = None

            self.timeline = _TL()
            self.sld_alpha = Slider()
            self.sld_alpha.setRange(0, 100)
            self.spin_alpha = SpinBox()
            self.spin_alpha.setRange(0, 100)
            self.alpha_kf_hint = QLabel()
            self.alpha_group = QLabel("不透明度")

            class _Btn:
                def setIcon(self, *a):
                    pass

                def setToolTip(self, *a):
                    pass

            self.btn_alpha_kf = _Btn()

        # --- 被复用的工作台方法依赖这三个 ---
        def _sel_clip_obj(self):
            return self._clip

        def _alpha_playhead_in_clip(self):
            c = self._clip
            st, du = float(c["start"]), float(c["dur"])
            tl = self._t - st
            return tl if 0.0 <= tl <= du else None

        def push_history(self):
            self.history += 1

        def _after_edit(self):
            pass

    import video_workbench as VW
    W = VW.VideoWorkbench

    def bind(probe, name):
        return getattr(W, name).__get__(probe, type(probe))

    # 造 clip：0~10s，关键帧 0s=20%、5s=100%、10s=40%
    proj = VM.new_project(1920, 1080, 30)
    tr = proj["tracks"][0]
    c = VM.new_clip({"kind": "image", "path": "x.png"}, 0.0, 10.0,
                    clip_id="k1")
    c["alpha_keyframes"] = [{"t": 0, "v": 0.2}, {"t": 5000, "v": 1.0},
                            {"t": 10000, "v": 0.4}]
    tr["clips"] = [c]
    proj["tracks"] = [tr]

    # 播放头先放在 2.0s —— 那里 alpha_at ≈ 0.2 + 0.8*(2/5) = 0.52
    pr = Probe(proj, c, 2.0)
    pr._refresh_alpha_ui = bind(pr, "_refresh_alpha_ui")
    pr._alpha_kf_sel = bind(pr, "_alpha_kf_sel")
    pr._apply_clip_alpha = bind(pr, "_apply_clip_alpha")

    print("=" * 72)
    print("① 未选中关键帧：滑块 = 播放头处采样值（2.0s ≈ 52%）")
    print("=" * 72)
    pr._refresh_alpha_ui()
    got0 = pr.sld_alpha.value()
    expect0 = int(round(VM.alpha_at(c, 2.0) * 100))
    print("   滑块 = %d%%   播放头采样 = %d%%   组标题 = %r"
          % (got0, expect0, pr.alpha_group.text()))
    chk("滑块等于播放头采样值", abs(got0 - expect0) <= 1, "%d vs %d"
        % (got0, expect0))
    chk("组标题是普通的「不透明度」", pr.alpha_group.text() == "不透明度",
        "%r" % pr.alpha_group.text())

    print()
    print("=" * 72)
    print("② 选中 5s 那一帧（值 100%）：滑块应变成 100，而不是 52")
    print("=" * 72)
    pr.timeline.kf_sel = {"clip_id": "k1", "t": 5000.0}
    pr._t = 5.0                      # 时间轴点圆点会同时挪播放头
    pr._refresh_alpha_ui()
    print("   滑块 = %d%%   组标题 = %r"
          % (pr.sld_alpha.value(), pr.alpha_group.text()))
    print("   提示 = %r" % pr.alpha_kf_hint.text())
    chk("滑块 = 该帧的值 100%", pr.sld_alpha.value() == 100,
        "%d" % pr.sld_alpha.value())
    chk("组标题标明在编辑关键帧",
        "编辑关键帧" in pr.alpha_group.text(), "%r" % pr.alpha_group.text())
    txt = pr.alpha_kf_hint.text()
    chk("提示指明「正在编辑关键帧」", "正在编辑关键帧" in txt, "%r" % txt)
    chk("提示带帧时刻 5.00s", "5.00" in txt, "%r" % txt)
    chk("提示带序号 第 2/3 帧", "第 2/3 帧" in txt, "%r" % txt)

    print()
    print("=" * 72)
    print("③ 拖滑块改被选中的那一帧（改 5s -> 30%）")
    print("=" * 72)
    before = list(VM.alpha_keyframes(c))
    print("   改前 = %s" % before)
    pr._apply_clip_alpha(0.30)
    after = list(VM.alpha_keyframes(c))
    print("   改后 = %s" % after)
    ok = (len(after) == 3
          and abs(after[0][1] - 0.2) < 1e-6
          and abs(after[1][1] - 0.3) < 1e-6
          and abs(after[2][1] - 0.4) < 1e-6)
    chk("只有 5s 那帧变成 30%，0s/10s 不动", ok, "%s" % (after,))

    print()
    print("=" * 72)
    print("④ 取消选中后恢复普通显示")
    print("=" * 72)
    pr.timeline.kf_sel = None
    pr._t = 2.0
    pr._refresh_alpha_ui()
    print("   滑块 = %d%%   组标题 = %r"
          % (pr.sld_alpha.value(), pr.alpha_group.text()))
    chk("组标题恢复「不透明度」", pr.alpha_group.text() == "不透明度",
        "%r" % pr.alpha_group.text())
    chk("提示不再说「正在编辑」",
        "正在编辑关键帧" not in pr.alpha_kf_hint.text(),
        "%r" % pr.alpha_kf_hint.text())
    chk("提示列出所有关键帧", "关键帧 3 个" in pr.alpha_kf_hint.text(),
        "%r" % pr.alpha_kf_hint.text())

    print()
    print("=" * 72)
    print("⑤ 换选到别的 clip 时 _alpha_kf_sel 应返回 None")
    print("=" * 72)
    pr.timeline.kf_sel = {"clip_id": "OTHER", "t": 5000.0}
    got = pr._alpha_kf_sel(c)
    print("   kf_sel 指向 OTHER，查询当前 clip -> %r" % (got,))
    chk("别个 clip 的关键帧选中不影响本 clip", got is None, "%r" % (got,))

    print()
    print("=" * 72)
    print("结果：%s" % ("全部通过 ✅" if not FAIL else "%d 项失败 -> %s"
                      % (len(FAIL), FAIL)))
    print("=" * 72)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
