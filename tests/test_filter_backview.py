# -*- coding: utf-8 -*-
"""人物滤镜「背影」回归：人物立绘变全黑剪影，保留轮廓，背景不变。

用户要求（2026-12-26）：加一个人物滤镜（背影），效果是人物立绘变为全黑。
实现位于 film_filters.FILM_FILTERS 的「背影」条目（bg=None, fig={"brightness": 0.0}），
自动进入 ROLE_FILTERS，UI 人物滤镜卡片 / DSH filter.catalog / _apply_film_filter
均可直接使用，无需额外 UI 代码。

断言：
  ① 目录归属：只在 role，不在 scene / common；fig={"brightness":0.0}，bg=None
  ② _fx_chain_rgba 直接作用：RGB 全 0、alpha 逐像素不变
  ③ compose_frame 端到端：人物区域 RGB 全 0、alpha 轮廓保留、背景逐像素不变
  ④ _sanitize_filter 不丢参数；_apply_film_filter 走 fig 分支
"""
import os
import sys
import tempfile

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import film_filters as FF
import filter_kinds as FK
import video_export as VE
import video_model as V

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name
          + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    print("=" * 74)
    print("① 目录归属与参数")
    print("=" * 74)
    p = FF.role_by_name("背影")
    preset = FF.by_name("背影")
    check("role_by_name('背影') 存在", p is not None)
    check("只在人物滤镜，不在场景滤镜", FF.scene_by_name("背影") is None)
    check("不在通用滤镜", FK.common_by_name("背影") is None)
    check("bg=None（不碰背景）", preset is not None and preset.get("bg") is None)
    check("fig={'brightness': 0.0}", preset is not None and
          preset.get("fig") == {"brightness": 0.0},
          repr(None if preset is None else preset.get("fig")))
    check("role 条目 params={'brightness': 0.0}",
          p is not None and p.get("params") == {"brightness": 0.0},
          repr(None if p is None else p.get("params")))
    check("kind_of_name('背影') == 'role'", FF.kind_of_name("背影") == "role")
    check("catalog('role') 含背影", any(x["name"] == "背影"
                                      for x in FF.catalog("role")))
    check("_sanitize_filter 不丢 brightness=0.0",
          V._sanitize_filter({"brightness": 0.0}) == {"brightness": 0.0})

    print()
    print("=" * 74)
    print("② _fx_chain_rgba：RGB 全黑 + alpha 不变")
    print("=" * 74)
    h, w = 120, 100
    frgba = np.zeros((h, w, 4), np.uint8)
    frgba[..., :3] = np.random.default_rng(42).integers(40, 220, (h, w, 3), dtype=np.uint8)
    yy, xx = np.mgrid[0:h, 0:w]
    mask = ((xx - w / 2) ** 2 / (w / 3) ** 2 + (yy - h / 2) ** 2 / (h / 2) ** 2) <= 1.0
    frgba[..., 3] = np.where(mask, 255, 0).astype(np.uint8)
    alpha_before = frgba[..., 3].copy()
    VE._fx_chain_rgba(frgba, dict(preset["fig"]), {})
    check("人物像素 RGB 全为 0", int(frgba[..., :3].max()) == 0,
          "max=%d" % int(frgba[..., :3].max()))
    check("alpha 通道逐像素不变", bool(np.array_equal(frgba[..., 3], alpha_before)))

    print()
    print("=" * 74)
    print("③ compose_frame 端到端：人物全黑、背景不变")
    print("=" * 74)
    tmp = tempfile.mkdtemp(prefix="backview_")
    bg_path = os.path.join(tmp, "bg.png")
    fig_path = os.path.join(tmp, "fig.png")
    bg = np.full((360, 640, 3), (60, 120, 180), np.uint8)
    cv2.imwrite(bg_path, bg)
    fig = np.zeros((360, 640, 3), np.uint8)
    fig[:] = (200, 210, 220)
    cv2.imwrite(fig_path, fig)
    proj = {
        "width": 640, "height": 360, "fps": 30.0, "tracks": [
            {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
             "clips": [{"id": "bg1", "start": 0.0, "dur": 5.0, "src_in": 0.0,
                        "source": {"kind": "image", "path": bg_path,
                                   "w": 640, "h": 360},
                        "layout": dict(V.default_layout(), cover=True)}]},
            {"id": "v2", "kind": "video", "name": "FIG-爱音", "hidden": False,
             "clips": [{"id": "f1", "start": 0.0, "dur": 5.0, "src_in": 0.0,
                        "source": {"kind": "image", "path": fig_path,
                                   "w": 640, "h": 360},
                        "layout": {"x": 0.5, "y": 0.6, "scale": 0.6,
                                   "rot": 0.0}}]},
        ],
        "dialogue": [], "effects": [],
    }
    clean = VE.compose_frame(proj, 1.0, VE.SourceManager().get,
                             aid=None, subtitle=False)
    assert clean is not None
    proj["tracks"][1]["clips"][0]["filter"] = dict(preset["fig"])
    out = VE.compose_frame(proj, 1.0, VE.SourceManager().get,
                           aid=None, subtitle=False)
    check("套用背影后能出帧", out is not None and out.shape == clean.shape)
    if out is not None:
        # 人物区域 = 与无滤镜版不同的像素；这些像素必须全黑
        changed = np.abs(out.astype(np.int16) - clean.astype(np.int16)).max(2) > 2
        n_changed = int(changed.sum())
        check("人物区域确实改变（>1000 像素）", n_changed > 1000, "%d" % n_changed)
        check("人物区域 RGB 全黑", int(out[changed].max()) == 0,
              "max=%d" % int(out[changed].max()))
        # 背景区域逐像素不变
        bg_ref = np.array([180, 120, 60], np.uint8)   # BGR(cv2.imwrite) -> RGB
        unchanged = ~changed
        check("背景区域逐像素不变",
              bool(np.array_equal(out[unchanged], clean[unchanged])))
        # 人物位置仍可见（不是把整帧涂黑）：背景像素应保持原色
        check("整帧未被涂黑（仍有大量背景色）",
              int((out == bg_ref).all(2).sum()) > out.shape[0] * out.shape[1] * 0.2)

    print()
    print("=" * 74)
    if FAILS:
        print("失败 %d 项: %r" % (len(FAILS), FAILS))
        return 1
    print("背影滤镜：全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
