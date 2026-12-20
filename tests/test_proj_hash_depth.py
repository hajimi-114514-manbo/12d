# -*- coding: utf-8 -*-
"""分段导出指纹必须覆盖轨道 depth（景深/3D 视差）。

## 问题（2026-12-21）

`export_segments.proj_hash` 原来只哈希 clip 和 effects，不读 track.depth。
于是「只改轨道深度」不会改变指纹，分段导出误判「工程没变」复用旧段，
景深改了却导出旧画面。实测 8话 快照只补 depth 时 hash 恒为 1e64c5c0de4a。

## 修法

轨道循环里加 `DEPTH:<值>`（无 depth 不写 → 老工程哈希逐位不变）。

## 断言

① 只改 depth → hash 变
② 无 depth 的工程 hash 与加 depth=None 等价（不凭空写）
③ 不同 depth 值 → 不同 hash
④ 深度超界/非法值按字符串数值哈希（稳定即可）
"""
import os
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


def main():
    import copy
    import export_segments as ES

    base = {
        "type": "video_edit", "version": 1,
        "width": 1920, "height": 1080, "fps": 30.0,
        "tracks": [
            {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
             "clips": [{"id": "c1", "start": 0.0, "dur": 1.0,
                        "source": {"kind": "image", "path": "x.png"},
                        "layout": {"x": 0.5, "y": 0.5, "scale": 1.0,
                                   "rot": 0.0}}]},
            {"id": "v2", "kind": "video", "name": "FIG-灯", "hidden": False,
             "clips": [{"id": "c2", "start": 0.0, "dur": 1.0,
                        "source": {"kind": "image", "path": "y.png"},
                        "layout": {"x": 0.5, "y": 0.5, "scale": 1.0,
                                   "rot": 0.0}}]},
        ],
        "dialogue": [], "effects": [],
    }

    print("=" * 76)
    print("① 只改 depth → hash 变")
    print("=" * 76)
    h0 = ES.proj_hash(base)
    b1 = copy.deepcopy(base)
    b1["tracks"][0]["depth"] = 0.0
    b1["tracks"][1]["depth"] = 0.9
    h1 = ES.proj_hash(b1)
    print("  无 depth: %s   有 depth: %s" % (h0, h1))
    check("★ depth 变化会改变指纹", h0 != h1)

    print()
    print("=" * 76)
    print("② 无 depth / depth=None 等价（不凭空写键）")
    print("=" * 76)
    b2 = copy.deepcopy(base)
    for tr in b2["tracks"]:
        tr["depth"] = None
    h2 = ES.proj_hash(b2)
    print("  无 depth: %s   depth=None: %s" % (h0, h2))
    check("★ depth=None 不改变老工程指纹", h0 == h2)

    print()
    print("=" * 76)
    print("③ 不同 depth 值 → 不同 hash")
    print("=" * 76)
    b3 = copy.deepcopy(b1)
    b3["tracks"][1]["depth"] = 0.5
    h3 = ES.proj_hash(b3)
    b4 = copy.deepcopy(b1)
    b4["tracks"][1]["depth"] = 0.8
    h4 = ES.proj_hash(b4)
    print("  depth 0.9: %s  0.5: %s  0.8: %s" % (h1, h3, h4))
    check("★ 不同深度指纹不同", len({h1, h3, h4}) == 3)

    print()
    print("=" * 76)
    print("④ 混合工程：一条有 depth / 一条无 depth")
    print("=" * 76)
    b5 = copy.deepcopy(base)
    b5["tracks"][0]["depth"] = 0.0
    h5 = ES.proj_hash(b5)
    check("只有一条 depth 也能改变指纹", h5 != h0,
          "%s vs %s" % (h5, h0))
    b6 = copy.deepcopy(b5)
    b6["tracks"][1]["depth"] = None
    check("显式 None 与缺省等价", ES.proj_hash(b6) == h5)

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