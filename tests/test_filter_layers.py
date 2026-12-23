# -*- coding: utf-8 -*-
"""回归测试：场景/角色滤镜拆分 + 拖拽到单个 clip + 实时预览。

覆盖三条曾经的缺口（都是「机制有、消费方没接上」）：
  · clip 级滤镜导出不生效（v3.11.1 修）
  · 滤镜没有场景/角色分层（v3.11.1 加）
  · 预览不显示滤镜（v3.11.1 加，靠缩小渲染尺寸换性能）
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, r"D:\scripts\temp\l2d_proto\python")
os.environ.pop("QT_QPA_PLATFORM", None)

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    import numpy as np
    import cv2
    import film_filters as FF
    import video_model as V

    print("== ① 场景 / 角色目录 ==")
    check("场景目录非空", len(FF.SCENE_FILTERS) > 0,
          "%d 条" % len(FF.SCENE_FILTERS))
    check("角色目录非空", len(FF.ROLE_FILTERS) > 0,
          "%d 条" % len(FF.ROLE_FILTERS))
    # 场景目录的每条 params 必须来自某条成套预设的 bg
    all_bg = [tuple(sorted(f["bg"].items()))
              for f in FF.FILM_FILTERS if isinstance(f.get("bg"), dict)]
    check("场景参数全部来自 bg",
          all(tuple(sorted(f["params"].items())) in all_bg
              for f in FF.SCENE_FILTERS))
    all_fig = [tuple(sorted(f["fig"].items()))
               for f in FF.FILM_FILTERS if isinstance(f.get("fig"), dict)]
    check("角色参数全部来自 fig",
          all(tuple(sorted(f["params"].items())) in all_fig
              for f in FF.ROLE_FILTERS))

    print()
    print("== ② 参数键全部合法 ==")
    bad = set()
    for f in FF.SCENE_FILTERS + FF.ROLE_FILTERS:
        for k in f["params"]:
            if k not in V._FILTER_KEYS and k not in V._FILTER_BOOL_KEYS:
                bad.add(k)
    check("无未知键", not bad, "%r" % (bad,))
    dropped = [f["name"] for f in FF.SCENE_FILTERS + FF.ROLE_FILTERS
               if len(V._sanitize_filter(f["params"]) or {}) != len(f["params"])]
    check("校验不丢键", not dropped, "%r" % (dropped,))

    print()
    print("== ③ 无重名 ==")
    names = [f["name"] for f in FF.FILM_FILTERS]
    check("成套目录无重名", len(names) == len(set(names)),
          "%d/%d" % (len(set(names)), len(names)))

    print()
    print("== ④ 拖拽类型校验 ==")
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW

    host = QWidget()
    host.resize(1200, 800)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = tempfile.mkdtemp(prefix="fxreg_")
    bg_img = os.path.join(tmp, "bg.png")
    fig_img = os.path.join(tmp, "fig.png")
    for pth, col in ((bg_img, (100, 150, 200, 255)),
                     (fig_img, (60, 140, 220, 255))):
        a = np.zeros((240, 320, 4), np.uint8)
        a[:, :] = col
        cv2.imwrite(pth, a)

    proj = V.new_project(1920, 1080, 30.0)
    proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": [{
             "id": "bg1", "start": 0.0, "dur": 10.0, "src_in": 0.0,
             "source": {"kind": "image", "path": bg_img, "w": 320, "h": 240},
             "layout": dict(V.default_layout(), scale=1.0, cover=True)}]},
        {"id": "v2", "kind": "video", "name": "FIG-灯", "hidden": False,
         "locked": False, "clips": [{
             "id": "fig1", "start": 0.0, "dur": 10.0, "src_in": 0.0,
             "source": {"kind": "puppet", "path": fig_img,
                        "w": 320, "h": 240},
             "layout": dict(V.default_layout(), scale=0.6)}]},
        {"id": "a1", "kind": "audio", "name": "音频轨 1", "hidden": False,
         "locked": False, "clips": []},
    ]
    wb.proj = proj
    app.processEvents()
    tl = wb.timeline
    with __import__("contextlib").suppress(Exception):
        tl.refresh()
    app.processEvents()

    sf = FF.SCENE_FILTERS[0]
    rf = FF.ROLE_FILTERS[0]
    bg_clip = proj["tracks"][0]["clips"][0]
    fig_clip = proj["tracks"][1]["clips"][0]

    sp = {"kind": "filter_scene", "name": sf["name"],
          "params": dict(sf["params"])}
    rp = {"kind": "filter_role", "name": rf["name"],
          "params": dict(rf["params"])}

    check("场景->背景 接受", tl._apply_fx_to_clip(bg_clip, dict(sp)) is True)
    check("背景 filter 正确", (bg_clip.get("filter") or {}) == sf["params"])
    check("场景->角色 拒绝", tl._apply_fx_to_clip(fig_clip, dict(sp)) is False)
    check("角色 filter 未被写", not fig_clip.get("filter"))
    check("角色->角色 接受", tl._apply_fx_to_clip(fig_clip, dict(rp)) is True)
    check("角色 filter 正确", (fig_clip.get("filter") or {}) == rf["params"])
    _prev = dict(bg_clip.get("filter") or {})
    check("角色->背景 拒绝", tl._apply_fx_to_clip(bg_clip, dict(rp)) is False)
    check("背景 filter 未被覆盖", (bg_clip.get("filter") or {}) == _prev)
    check("空参数拒绝", tl._apply_fx_to_clip(
        bg_clip, {"kind": "filter_scene", "name": "x", "params": {}}) is False)

    print()
    print("== ⑤ 实时预览 ==")
    check("有滤镜时判定需要", wb._preview_needs_fx(1.0) is True)
    arr = wb._render_preview_with_fx(1.0)
    check("能出帧", arr is not None)
    if arr is not None:
        h, w = arr.shape[:2]
        # v4.0.2：普通预览/预渲染分段改为 480p（高度 ≤ 480，16:9 -> 852x480）
        check("预览已缩尺寸（480p：高≤480）", h <= 480 and w <= 860,
              "%dx%d" % (w, h))
        check("非全黑", float(np.asarray(arr).mean()) > 1)

    # 清掉滤镜后应判定为「不需要」（不破坏无滤镜工程的性能）
    for tr in proj["tracks"]:
        for c in (tr.get("clips") or []):
            c.pop("filter", None)
    proj.pop("effects", None)
    check("无滤镜时判定不需要", wb._preview_needs_fx(1.0) is False)

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
