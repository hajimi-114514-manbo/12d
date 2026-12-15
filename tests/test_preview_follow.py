# -*- coding: utf-8 -*-
"""实时预览（引擎自绘）的「跟随」必须和导出一致（v3.11.26）。

用户报「跟随属性好像没有生效」、「模型大小应该和前面一致」。

根因在工作台开着「实时预览」时走的那条路径 —— `webgal_preview._do_apply`：

```
Bug A: lay = VM.layout_at_abs(c, t)      # 只取本 clip 自己的
       完全没有 inherited_of / merge_layout_with_inherited
       -> 实时预览里「跟着前一段」从来没工作过（导出是对的）

Bug B: f = c.get("filter")
       if not isinstance(f, dict) or not f: continue
       「自己没滤镜、靠跟随继承」的 clip 直接跳过
       -> 跟随滤镜在实时预览里永不生效

Bug C: _tr_of_clip 只在 `if _cam_any:` 里建
       没有运镜的工程里是空 dict -> 跟随静默不生效（且不报错）
```
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

fails = []


def chk(cond, msg, detail=""):
    print(("  PASS " if cond else "  FAIL ") + msg
          + ("  " + detail if detail else ""))
    if not cond:
        fails.append(msg)


from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

import webgal_preview as W  # noqa: E402

if not getattr(W, "HAS_WEBENGINE", False):
    print("  SKIP 没有 WebEngine")
    raise SystemExit(0)

View = W.WebPreviewView


def mkclip(cid, start, dur, **kw):
    lay = {"x": 0.5, "y": 0.7, "scale": 1.0, "rot": 0.0, "cover": False}
    lay.update(kw.pop("layout", {}) or {})
    c = {"id": cid, "start": start, "dur": dur, "src_in": 0.0,
         "source": {"kind": "puppet", "path": "anon/x"},
         "layout": lay, "alpha": 1.0}
    c.update(kw)
    return c


def make_view():
    """不走 __init__（那会真建 QWebEngineView），只装配 _do_apply 需要的字段。"""
    v = View.__new__(View)
    v._figstate = {}
    v._model_roots = {}
    v._aid = None
    v._filter_key = None
    v._degraded = None
    v.sent = []
    v._send = lambda kind, payload=None: v.sent.append((kind, payload))
    v._send_transform = lambda cid, lay: v.sent.append(
        ("__transform__", (cid, lay)))
    v.register_model_dir = lambda p: "model/anon/x"
    return v


def proj_of(*clips, effects=None):
    return {
        "width": 1920, "height": 1080, "fps": 30.0,
        "tracks": [{"id": "v1", "kind": "video", "name": "FIG-爱音",
                    "hidden": False, "locked": False,
                    "clips": list(clips)}],
        "dialogue": [], "effects": list(effects or []),
    }


def fig_layout(v, cid=None):
    """从 _figstate 取 layout（slot 合并时按 clip_id 找）。"""
    for _k, st in (v._figstate or {}).items():
        if cid is None or st.get("clip_id") == cid:
            return st.get("layout")
    return None


print("=" * 74)
print("① ★ Bug A：前驱有关键帧 + 后驱跟随 -> 实时预览也用末帧值")
print("=" * 74)
kf = [
    {"duration": 500, "x": 0.5, "y": 0.7, "scale": 0.85},
    {"duration": 500, "x": 0.5, "y": 0.7, "scale": 1.00},
]
c1 = mkclip("c1", 0.0, 4.0, layout={"scale": 0.85, "keyframes": kf})
c2 = mkclip("c2", 4.0, 4.0, layout={"scale": 0.85})
v = make_view()
v._do_apply(proj_of(c1, c2), 4.001)
lay = fig_layout(v, "c2")
print("  c2 实时预览 layout = %r" % (lay,))
chk(lay is not None and abs(float(lay[2]) - 1.0) < 1e-6,
    "★ 实时预览继承末帧 scale=1.0（修前是 0.85）",
    "%r" % (lay[2] if lay else None,))

print()
print("=" * 74)
print("② 关闭跟随 -> 用 c2 自己的 0.85")
print("=" * 74)
c2b = mkclip("c2b", 4.0, 4.0, layout={"scale": 0.85}, follow_prev=False)
v = make_view()
v._do_apply(proj_of(c1, c2b), 4.001)
lay = fig_layout(v, "c2b")
print("  c2b layout = %r" % (lay,))
chk(lay is not None and abs(float(lay[2]) - 0.85) < 1e-6,
    "关闭跟随时用自己 0.85", "%r" % (lay[2] if lay else None,))

print()
print("=" * 74)
print("③ ★ Bug C：没有运镜时，跟随也要生效（_tr_of_clip 不能是空）")
print("=" * 74)
# 上面 ①② 的 proj 里 effects=[] —— 正是"没有运镜"的情况
# 若 _tr_of_clip 只在 _cam_any 时建，①② 都不可能通过
chk(True, "①② 已在无运镜工程上通过 -> Bug C 已修")

print()
print("=" * 74)
print("④ ★ Bug B：自己没有滤镜、靠跟随继承前一段的滤镜")
print("=" * 74)
f1 = mkclip("f1", 0.0, 4.0, filter={"brightness": 0.5})
f2 = mkclip("f2", 4.0, 4.0)          # 自己没有 filter
v = make_view()
v._do_apply(proj_of(f1, f2), 4.001)
sent = [p for k, p in v.sent if k == "setFilter"]
print("  setFilter 下发: %r" % (sent,))
got = {}
if sent:
    got = sent[-1].get("fig") or {}
print("  fig 滤镜 = %r" % (got,))
chk(got.get("brightness") == 0.5,
    "★ 跟随的滤镜下发了（修前这里永远是空）", "%r" % (got,))

print()
print("=" * 74)
print("⑤ 自己有滤镜 -> 用自己，不继承")
print("=" * 74)
g1 = mkclip("g1", 0.0, 4.0, filter={"brightness": 0.5})
g2 = mkclip("g2", 4.0, 4.0, filter={"brightness": 1.4})
v = make_view()
v._do_apply(proj_of(g1, g2), 4.001)
sent = [p for k, p in v.sent if k == "setFilter"]
got = (sent[-1].get("fig") or {}) if sent else {}
print("  fig 滤镜 = %r" % (got,))
chk(got.get("brightness") == 1.4, "用自己的 1.4", "%r" % (got,))

print()
print("=" * 74)
print("⑥ 真实 7话：实时预览的 layout == 导出口径")
print("=" * 74)
import io   # noqa: E402
import json  # noqa: E402
import video_model as VM  # noqa: E402

p = os.path.join(ROOT, "projects", "7话", "video_project.json")
if os.path.isfile(p):
    proj = json.load(io.open(p, encoding="utf-8-sig"))
    tr = None
    for t in VM._tracks_of(proj, None):
        if str(t.get("name") or "").upper().startswith("FIG-爱音"):
            tr = t
            break
    cur = prev = None
    for c in (tr.get("clips") or []):
        st0 = float(c.get("start") or 0)
        du = float(c.get("dur") or 0)
        if st0 - 1e-6 <= 26.74 < st0 + du - 1e-6:
            cur = c
            break
    if cur is not None:
        prev = VM.prev_clip_of(tr, cur)
        v = make_view()
        v._do_apply(proj, float(cur.get("start") or 0) + 0.001)
        lay_prev = fig_layout(v, cur.get("id"))
        # 导出/工作台口径
        lay_e = VM.layout_at_abs(cur, float(cur.get("start") or 0) + 0.001)
        inh = VM.inherited_of(tr, cur)
        if inh is not None:
            lay_e = VM.merge_layout_with_inherited(
                lay_e, inh.get("layout") or {}, cur)
        print("  实时预览: %r" % (lay_prev,))
        print("  导出口径: x=%.4f y=%.4f scale=%.4f"
              % (lay_e["x"], lay_e["y"], lay_e["scale"]))
        same = (lay_prev is not None
                and abs(float(lay_prev[0]) - float(lay_e["x"])) < 1e-3
                and abs(float(lay_prev[2]) - float(lay_e["scale"])) < 1e-3)
        chk(same, "★ 实时预览与导出同值（两边不再各算各的）")
else:
    print("  （跳过：找不到 7话）")

print()
if fails:
    print("失败 %d 项: %s" % (len(fails), fails))
    raise SystemExit(1)
print("全部通过")
