# -*- coding: utf-8 -*-
"""v4.0.2 发版门禁：本轮新增/修复的合成语义回归。

覆盖（均为 2026-12-25 ~ 12-31 工作区改动，此前无测试）：
  ① `_sanitize_clip` 透传 `follow_prev: false`（S2 立希不渲染真根因）
  ② `_sanitize_effects` 白名单保留 setLayer / setBlur，丢弃未知指令
  ③ `setLayer` / `setBlur` 解析 + 绘制顺序 + compose 端到端像素变化
  ④ `project.dof_blur` 总开关：关掉后 setFocus 离焦 / setBlur / 自动景深全短路，
     与无聚焦基线逐像素一致；on=true 移除字段回到老工程形态
  ⑤ 自动图层/自动景深开关 `_auto_cam_mode` 解析（auto:1 开 / auto:0 关）
  ⑥ `_cover_needs_mirror` 判定（旋转 / 缩小 / 移出画布才续边）
  ⑦ `preview.frame_errors` 命令能读出取帧失败累计表
  ⑧ 区间导出 `mix_audio(time_range=...)` 配音整体前移（不再写错位置）
"""
import os
import sys
import tempfile
import wave

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)

import video_model as V
import video_export as VE
import focus as F
import remote_control as RC

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name
          + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def _img(path, arr):
    cv2.imwrite(path, arr)
    return path


def _stripes(h, w):
    """竖条纹图（模糊前后像素差明显）。"""
    a = np.zeros((h, w, 3), np.uint8)
    xs = np.arange(w)
    col = np.where((xs // 4) % 2 == 0, 230, 30).astype(np.uint8)
    a[:] = col[None, :, None]
    return a


def _solid(h, w, rgb):
    a = np.zeros((h, w, 3), np.uint8)
    a[:] = tuple(rgb[::-1])      # cv2.imwrite 按 BGR 落盘；入参按 RGB 写
    return a


def _base_proj(bg_path, fig_tracks):
    return {
        "type": "video_edit", "version": 1,
        "width": 640, "height": 360, "fps": 30.0,
        "dialogue": [], "effects": [],
        "tracks": [
            {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
             "locked": False, "depth": 0.0,
             "clips": [{"id": "bg1", "start": 0.0, "dur": 5.0,
                        "src_in": 0.0,
                        "source": {"kind": "image", "path": bg_path,
                                   "w": 640, "h": 360},
                        "layout": dict(V.default_layout(), cover=True)}]},
        ] + fig_tracks,
    }


def _fig_track(tid, name, clip_id, img, x, y, scale, depth=None):
    tr = {"id": tid, "kind": "video", "name": name, "hidden": False,
          "locked": False,
          "clips": [{"id": clip_id, "start": 0.0, "dur": 5.0,
                     "src_in": 0.0,
                     "source": {"kind": "image", "path": img,
                                "w": 640, "h": 360},
                     "layout": dict(V.default_layout(figure=True),
                                    x=x, y=y, scale=scale)}]}
    if depth is not None:
        tr["depth"] = depth
    return tr


def main():
    tmp = tempfile.mkdtemp(prefix="v402_")
    bg = _img(os.path.join(tmp, "bg.png"), _solid(360, 640, (60, 120, 180)))
    red = _img(os.path.join(tmp, "red.png"), _solid(360, 640, (200, 30, 30)))
    green = _img(os.path.join(tmp, "green.png"), _solid(360, 640, (30, 200, 30)))
    stripes = _img(os.path.join(tmp, "stripes.png"), _stripes(360, 640))

    # ================================================================
    print("=" * 74)
    print("① _sanitize_clip 透传 follow_prev")
    print("=" * 74)
    proj = _base_proj(bg, [
        {"id": "v2", "kind": "video", "name": "FIG-灯", "hidden": False,
         "locked": False, "clips": [
             {"id": "f1", "start": 0.0, "dur": 2.0, "src_in": 0.0,
              "source": {"kind": "image", "path": red, "w": 640, "h": 360},
              "layout": dict(V.default_layout(), x=0.3, y=0.5, scale=0.5)},
             {"id": "f2", "start": 2.0, "dur": 2.0, "src_in": 0.0,
              "source": {"kind": "image", "path": red, "w": 640, "h": 360},
              "layout": dict(V.default_layout(), x=0.7, y=0.5, scale=0.5),
              "follow_prev": False},
         ]},
    ])
    clean = V.sanitize_project(proj)
    c1 = clean["tracks"][1]["clips"][0]
    c2 = clean["tracks"][1]["clips"][1]
    check("follow_prev=False 经 sanitize 保留",
          c2.get("follow_prev") is False, repr(c2.get("follow_prev")))
    check("未写 follow_prev 的 clip 不凭空写键",
          "follow_prev" not in c1, repr(c1.get("follow_prev")))

    # ================================================================
    print()
    print("=" * 74)
    print("② _sanitize_effects 白名单：setLayer / setBlur 保留")
    print("=" * 74)
    eff = [
        {"t": 0.0, "cmd": 'setLayer:{"z":1} -target=fig-left'},
        {"t": 1.0, "cmd": 'setBlur:{"blur":9.0} -target=fig-right'},
        {"t": 2.0, "cmd": 'setTransform:{"brightness":1.1} -target=fig-left'},
        {"t": 3.0, "cmd": 'setFoo:{"x":1} -target=stage'},
    ]
    kept = V._sanitize_effects(eff)
    heads = [str(x.get("cmd") or "").split(":", 1)[0] for x in kept]
    check("setLayer 保留", "setLayer" in heads, repr(heads))
    check("setBlur 保留", "setBlur" in heads, repr(heads))
    check("未知指令 setFoo 被丢弃", "setFoo" not in heads, repr(heads))

    # ================================================================
    print()
    print("=" * 74)
    print("③ setLayer / setBlur：解析、绘制顺序、compose 像素")
    print("=" * 74)
    proj = _base_proj(bg, [
        _fig_track("v2", "FIG-left", "fl", red, 0.45, 0.5, 0.5),
        _fig_track("v3", "FIG-right", "fr", green, 0.55, 0.5, 0.5),
    ])
    proj["effects"] = [
        {"t": 0.0, "cmd": 'setLayer:{"z":2} -target=fig-left'},
        {"t": 0.0, "cmd": 'setLayer:{"z":1} -target=fig-right'},
        {"t": 0.0, "cmd": 'setBlur:{"blur":9.0} -target=fig-right'},
    ]
    zmap = VE._layer_z_at(proj, 1.0, None)
    check("_layer_z_at 解析正确",
          zmap.get("fig-left") == 2.0 and zmap.get("fig-right") == 1.0,
          repr(zmap))
    bmap = VE._fig_blur_at(proj, 1.0, None)
    check("_fig_blur_at 解析正确", bmap.get("fig-right") == 9.0, repr(bmap))
    tracks = V._tracks_of(proj, None)
    order = [tr.get("name") for tr in
             VE._tracks_draw_order(proj, 1.0, None, tracks)]
    check("setLayer 让 fig-left 排在 fig-right 之后（后画=在上）",
          order.index("FIG-left") > order.index("FIG-right"), repr(order))

    sm = VE.SourceManager()
    with_layer = VE.compose_frame(proj, 1.0, sm.get, aid=None, subtitle=False)
    proj["effects"] = []
    without = VE.compose_frame(proj, 1.0, sm.get, aid=None, subtitle=False)
    # 两图重叠中心（x=0.5*640=320, y=0.5*360=180）：
    # 默认列表序 FIG-right 在上 -> 绿；setLayer 后 FIG-left 在上 -> 红
    px_wo = without[180, 320].tolist() if without is not None else None
    px_w = with_layer[180, 320].tolist() if with_layer is not None else None
    check("默认顺序中心像素是绿色（FIG-right 在上）",
          px_wo is not None and px_wo[1] > 150 and px_wo[0] < 80, repr(px_wo))
    check("setLayer 后中心像素是红色（FIG-left 在上）",
          px_w is not None and px_w[0] > 150 and px_w[1] < 80, repr(px_w))

    # setBlur：给条纹立绘加 9px 附加虚化，像素必须变化
    proj = _base_proj(bg, [
        _fig_track("v2", "FIG-left", "fl", stripes, 0.5, 0.5, 0.6),
    ])
    sm2 = VE.SourceManager()
    base = VE.compose_frame(proj, 1.0, sm2.get, aid=None, subtitle=False)
    proj["effects"] = [{"t": 0.0, "cmd": 'setBlur:{"blur":9.0} -target=fig-left'}]
    blur = VE.compose_frame(proj, 1.0, sm2.get, aid=None, subtitle=False)
    d = np.abs(base.astype(np.int16) - blur.astype(np.int16))
    check("setBlur 真的改变了画面（>1% 像素变化>8）",
          100.0 * float((d.max(axis=2) > 8).mean()) > 1.0,
          "%.1f%%" % (100.0 * float((d.max(axis=2) > 8).mean())))

    # ================================================================
    print()
    print("=" * 74)
    print("④ project.dof_blur 总开关：关掉后三类模糊全部短路")
    print("=" * 74)
    proj = _base_proj(bg, [
        _fig_track("v2", "FIG-left", "fl", stripes, 0.5, 0.5, 0.6, depth=0.9),
    ])
    sm3 = VE.SourceManager()
    plain = VE.compose_frame(proj, 1.0, sm3.get, aid=None, subtitle=False)
    proj["effects"] = [{"t": 0.0, "cmd": F.build_cmd(0.0, 1.2)}]  # 焦点在 BG
    focus_on = VE.compose_frame(proj, 1.0, sm3.get, aid=None, subtitle=False)
    df = np.abs(plain.astype(np.int16) - focus_on.astype(np.int16))
    check("聚焦离焦真的改变了画面",
          100.0 * float((df.max(axis=2) > 8).mean()) > 1.0,
          "%.1f%%" % (100.0 * float((df.max(axis=2) > 8).mean())))
    proj["dof_blur"] = False
    focus_off = VE.compose_frame(proj, 1.0, sm3.get, aid=None, subtitle=False)
    check("dof_blur=False：setFocus 离焦被短路（与无聚焦基线逐像素一致）",
          np.array_equal(focus_off, plain))
    proj["effects"] = [
        {"t": 0.0, "cmd": F.build_cmd(0.0, 1.2)},
        {"t": 0.0, "cmd": 'setBlur:{"blur":9.0} -target=fig-left'},
    ]
    both_off = VE.compose_frame(proj, 1.0, sm3.get, aid=None, subtitle=False)
    check("dof_blur=False：setBlur 附加虚化也被短路",
          np.array_equal(both_off, plain))
    proj["dof_blur"] = True
    both_on = VE.compose_frame(proj, 1.0, sm3.get, aid=None, subtitle=False)
    check("dof_blur=True：两类模糊都生效",
          not np.array_equal(both_on, plain))

    class _W:
        def __init__(self, p):
            self.proj = p
            self.dirty = 0

        def mark_dirty(self):
            self.dirty += 1

    w = _W({})
    ok, msg, d = RC._cmd_project_dof_blur(w, {})
    check("命令：不给 on 只查询（缺省 True）",
          ok and d.get("dof_blur") is True, msg)
    ok, msg, d = RC._cmd_project_dof_blur(w, {"on": False})
    check("命令：on=false 写 proj['dof_blur']=False",
          ok and w.proj.get("dof_blur") is False and d.get("dof_blur") is False,
          msg)
    ok, msg, d = RC._cmd_project_dof_blur(w, {"on": True})
    check("命令：on=true 移除字段（回老工程形态）",
          ok and "dof_blur" not in w.proj and d.get("dof_blur") is True, msg)
    check("命令已注册", "project.dof_blur" in RC._HANDLERS
          and "preview.frame_errors" in RC._HANDLERS)

    # ================================================================
    print()
    print("=" * 74)
    print("⑤ 自动图层/自动景深开关 _auto_cam_mode")
    print("=" * 74)
    p = {"effects": [{"t": 0.0, "cmd": 'setLayer:{"auto":1} -target=stage'}]}
    check("setLayer auto:1 -> True", VE._auto_cam_mode(p, 1.0) is True)
    check("t 之前还没生效 -> False", VE._auto_cam_mode(p, -1.0) is False)
    p["effects"].append({"t": 2.0, "cmd": 'setLayer:{"auto":0} -target=stage'})
    check("auto:0 关闭（粘滞）", VE._auto_cam_mode(p, 3.0) is False)
    check("关闭前仍为 True", VE._auto_cam_mode(p, 1.0) is True)
    p2 = {"effects": [{"t": 0.0, "cmd": F.build_cmd(0.5, 1.0)}]}
    check("普通 setFocus 不改变 auto 状态", VE._auto_cam_mode(p2, 1.0) is False)
    p3 = {"effects": [{"t": 0.0, "cmd": 'setFocus:{"focus":0.5,"aperture":1.0,"auto":1} -target=stage'}]}
    check("setFocus auto:1 -> True", VE._auto_cam_mode(p3, 1.0) is True)

    # ================================================================
    print()
    print("=" * 74)
    print("⑥ _cover_needs_mirror")
    print("=" * 74)
    lay = dict(V.default_layout(), cover=True)
    check("铺满画布、无旋转 -> 不需要镜像",
          VE._cover_needs_mirror(lay, 640, 360, 640, 360) is False)
    check("有旋转 -> 需要", VE._cover_needs_mirror(
        dict(lay, rot=8.0), 640, 360, 640, 360) is True)
    check("缩小（<铺满基准）-> 需要", VE._cover_needs_mirror(
        dict(lay, scale=0.8), 640, 360, 640, 360) is True)
    check("位移出画布 -> 需要", VE._cover_needs_mirror(
        dict(lay, x=2.5), 640, 360, 640, 360) is True)
    check("非 cover 层永远不需要", VE._cover_needs_mirror(
        dict(lay, cover=False, rot=8.0), 640, 360, 640, 360) is False)

    # ================================================================
    print()
    print("=" * 74)
    print("⑦ preview.frame_errors 命令")
    print("=" * 74)
    proj_bad = _base_proj(os.path.join(tmp, "不存在.png"), [
        _fig_track("v2", "FIG-left", "fl", red, 0.5, 0.5, 0.5),
    ])
    sm4 = VE.SourceManager()
    VE.compose_frame(proj_bad, 1.0, sm4.get, aid=None, subtitle=False)
    ok, msg, d = RC._cmd_preview_frame_errors(None, {})
    rows = (d or {}).get("rows") or []
    check("命令成功返回 rows", ok and isinstance(rows, list), msg)
    hit = [r for r in rows if "不存在.png" in str(r.get("path") or "")]
    check("缺图取帧失败被记录", len(hit) >= 1, repr(rows[:2]))
    if hit:
        r = hit[0]
        check("行含 clip/kind/path/err/where/n 字段",
              all(k in r for k in ("clip", "kind", "path", "err", "where", "n")),
              repr(sorted(r.keys())))
        check("where 标明 compose 路径",
              str(r.get("where") or "").startswith("compose"), repr(r.get("where")))
    ok, msg, d2 = RC._cmd_preview_frame_errors(None, {"limit": 1})
    check("limit 生效", len((d2 or {}).get("rows") or []) <= 1, msg)

    # ================================================================
    print()
    print("=" * 74)
    print("⑧ 区间导出：mix_audio(time_range) 配音整体前移")
    print("=" * 74)
    sr = 44100
    wav = os.path.join(tmp, "voice.wav")
    tt = np.arange(int(sr * 2.0))
    tone = (8000 * np.sin(2 * np.pi * 440.0 * tt / sr)).astype(np.int16)
    with wave.open(wav, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(tone.tobytes())
    proj_v = _base_proj(bg, [])
    proj_v["tracks"][0]["clips"][0]["dur"] = 6.0
    proj_v["dialogue"] = [{
        "id": "d1", "t": 1.0, "who": "甲", "text": "你好",
        "voice": {"path": wav, "dur": 2.0},
    }]
    seg = VE.mix_audio(proj_v, sr=sr, time_range=(2.0, 3.0))
    check("区间混音成功", seg is not None and len(seg) > 0)
    if seg is not None and len(seg):
        head = np.abs(seg[:int(sr * 0.5)].astype(np.int32)).max()
        check("区间起点就有声音（配音已前移，不再偏晚）",
              head > 1000, "head_max=%d" % int(head))
        # mix_audio 的 total 末尾固定多留 0.5s 尾巴（int(dur*sr)+sr//2）
        check("区间长度约 1 秒（+0.5s 尾巴）",
              1.0 <= len(seg) / float(sr) <= 1.55,
              "%.3fs" % (len(seg) / float(sr)))
        check("无混音失败记录", not VE.voice_mix_errors(),
              repr(VE.voice_mix_errors()))
    # 区间之前已开始的配音：已播部分丢掉、从段首接着放（不整段消失）
    seg2 = VE.mix_audio(proj_v, sr=sr, time_range=(1.5, 2.0))
    check("跨区间起点的配音仍能出声音",
          seg2 is not None and np.abs(seg2.astype(np.int32)).max() > 1000)

    print()
    print("=" * 74)
    if FAILS:
        print("失败 %d 项: %r" % (len(FAILS), FAILS))
        return 1
    print("v4.0.2 门禁：全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
