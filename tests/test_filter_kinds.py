# -*- coding: utf-8 -*-
"""验证三类滤镜 + 高斯模糊。

验收重点：
  ① 三类各自条数、互不污染
  ② **19 条通用滤镜全部真的生效**（不能有「设了不生效」）
  ③ 高斯模糊程度单调递进（0.8 -> 1.8 -> 2.9 -> 4.9 -> 8.6）
  ④ filter.set 的 blur 便捷参数
  ⑤ 向后兼容（both 仍是 role+scene）
"""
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
    import video_model as V
    import remote_control as RC
    import film_filters as FF
    import filter_kinds as FK
    import video_export as VE
    import numpy as np
    import cv2

    print("=" * 74)
    print("① 三类条数与元信息")
    print("=" * 74)
    meta = FF.kind_meta()
    print("  %-8s %-6s %s" % ("kind", "标签", "条数"))
    for m in meta:
        print("  %-8s %-6s %2d  groups=%r"
              % (m["kind"], m["label"], m["count"], m["groups"]))
    check("三类齐全", len(meta) == 3, "%d" % len(meta))
    # v3.12：同步 docx 1.21 原值后，「黄昏（重）·室外/室内」与「黄昏重·室外/室内」
    # 的 fig 参数完全一致，按参数签名去重成别名（also 仍可查），故 20 -> 18。
    check("人物 18 条", len(FF.catalog("role")) == 18,
          "%d" % len(FF.catalog("role")))
    check("场景 13 条", len(FF.catalog("scene")) == 13,
          "%d" % len(FF.catalog("scene")))
    check("通用 19 条", len(FF.catalog("common")) == 19,
          "%d" % len(FF.catalog("common")))

    print()
    print("=" * 74)
    print("② 向后兼容：both 仍是 role+scene（不含 common）")
    print("=" * 74)
    both = FF.catalog("both")
    print("  both=%d  role+scene=%d  all=%d"
          % (len(both), len(FF.catalog("role")) + len(FF.catalog("scene")),
             len(FF.catalog("all"))))
    check("both == role+scene", len(both) == 31, "%d" % len(both))
    check("all == 三类和", len(FF.catalog("all")) == 50,
          "%d" % len(FF.catalog("all")))
    check("both 不含 common",
          not any(x["kind"] == "common" for x in both))

    print()
    print("=" * 74)
    print("③ ★ 19 条通用滤镜**全部真的生效**")
    print("=" * 74)
    a = np.zeros((120, 160, 3), np.uint8)
    a[:, :] = (120, 100, 90)
    a[40:80, 50:110] = (220, 210, 200)
    ctx = {"t": 0.0, "seed": 12345}
    bad, diffs = [], {}
    for f in FK.COMMON_FILTERS:
        p = V._sanitize_filter(f["params"])
        lost = set(f["params"]) - set(p)
        b = a.astype(np.float32).copy()
        try:
            VE._fx_chain(b, dict(p), ctx)
            d = float(np.abs(b - a.astype(np.float32)).mean())
        except Exception as e:
            d = -1
            print("    异常 %s: %r" % (f["name"], e))
        diffs[f["name"]] = d
        flag = ""
        if lost:
            flag += " 丢键%r" % (lost,)
        if d <= 0.01:
            flag += " **无变化**"
        print("    %-18s diff=%7.3f%s" % (f["name"], d, flag))
        if lost or d <= 0.01:
            bad.append(f["name"])
    check("19 条全部生效", not bad, "%r" % (bad,))

    print()
    print("=" * 74)
    print("④ 高斯模糊程度单调递进")
    print("=" * 74)
    seq = [("轻微虚化", 2), ("轻度虚化", 4), ("中度虚化", 8),
           ("重度虚化", 16), ("极致虚化", 32)]
    vals = [(nm, diffs.get(nm, -1)) for nm, _r in seq]
    for nm, dv in vals:
        print("    %-10s diff=%.3f" % (nm, dv))
    check("5 档全部 > 0", all(dv > 0.1 for _n, dv in vals))
    check("程度严格递增",
          all(vals[i][1] < vals[i + 1][1] for i in range(len(vals) - 1)),
          "%r" % ([round(dv, 2) for _n, dv in vals],))
    # 与半径成正比（宽松）
    check("极致 >> 轻微", vals[4][1] > vals[0][1] * 5,
          "%.2f vs %.2f" % (vals[4][1], vals[0][1]))

    print()
    print("=" * 74)
    print("⑤ blur_label / clamp_blur")
    print("=" * 74)
    for r, want in ((0, "无模糊"), (2, "轻微"), (8, "中度"), (32, "极致")):
        got = FK.blur_label(r)
        check("blur_label(%d) = %s" % (r, want), got == want, got)
    check("blur_label(12) 是自定义", "自定义" in FK.blur_label(12),
          FK.blur_label(12))
    check("clamp_blur 上限 64", FK.clamp_blur(999) == 64,
          "%r" % FK.clamp_blur(999))
    check("clamp_blur 下限 0", FK.clamp_blur(-5) == 0,
          "%r" % FK.clamp_blur(-5))

    print()
    print("=" * 74)
    print("⑥ filter.set 的 blur 便捷参数")
    print("=" * 74)
    host = QWidget()
    host.resize(1000, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    tmp = os.path.join(os.environ.get("TEMP", "."), "_fk3")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "b.png")
    ai = np.zeros((180, 320, 3), np.uint8)
    ai[:, :] = (140, 140, 140)
    cv2.imwrite(img, ai)
    proj = V.new_project(640, 360, 30.0)
    proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": [{
             "id": "bg1", "start": 0.0, "dur": 5.0, "src_in": 0.0,
             "source": {"kind": "image", "path": img, "w": 320, "h": 180},
             "layout": dict(V.default_layout(), cover=True)}]},
        {"id": "a1", "kind": "audio", "name": "音频轨 1",
         "hidden": False, "locked": False, "clips": []},
    ]
    wb.proj = proj
    wb._cur_aid = None
    wb._sel_clip = "bg1"
    app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    ok, msg, d = run("filter.set", {"clip_id": "bg1", "blur": 8})
    check("blur 便捷参数可用", ok, msg)
    print("  msg: %s" % msg)
    clip = wb.proj["tracks"][0]["clips"][0]
    print("  写入的 filter: %r" % (clip.get("filter"),))
    check("blur=8 写进去了",
          (clip.get("filter") or {}).get("blur") == 8,
          "%r" % (clip.get("filter"),))
    # blur=0 应去掉
    ok, msg, d = run("filter.set", {"clip_id": "bg1", "blur": 0})
    check("blur=0 清除", ok, msg)
    check("blur 键已移除",
          "blur" not in (clip.get("filter") or {}),
          "%r" % (clip.get("filter"),))

    print()
    print("=" * 74)
    print("⑦ filter.catalog 命令")
    print("=" * 74)
    ok, msg, d = run("filter.catalog", {})
    check("命令成功", ok, msg)
    print("  msg: %s" % msg)
    check("返回 kinds", len((d or {}).get("kinds") or []) == 3)
    check("返回 items", len((d or {}).get("items") or []) == 50,
          "%d" % len((d or {}).get("items") or []))
    check("返回 common_groups",
          len((d or {}).get("common_groups") or []) == 5,
          "%d" % len((d or {}).get("common_groups") or []))
    check("返回 blur_steps",
          len((d or {}).get("blur_steps") or []) >= 5)
    # 按 kind 筛
    ok, msg, d2 = run("filter.catalog", {"kind": "common"})
    check("kind=common 只有 19 条",
          len((d2 or {}).get("items") or []) == 19,
          "%d" % len((d2 or {}).get("items") or []))
    # 按 group 筛
    ok, msg, d3 = run("filter.catalog", {"kind": "common", "group": "模糊"})
    print("  group=模糊 -> %d 条" % len((d3 or {}).get("items") or []))
    check("模糊组 6 条", len((d3 or {}).get("items") or []) == 6,
          "%d" % len((d3 or {}).get("items") or []))
    # 搜索
    ok, msg, d4 = run("filter.catalog", {"q": "模糊"})
    print("  q=模糊 -> %d 条" % len((d4 or {}).get("items") or []))
    check("搜索能找到模糊相关", len((d4 or {}).get("items") or []) >= 4,
          "%d" % len((d4 or {}).get("items") or []))
    # 非法 kind
    ok, msg, _ = run("filter.catalog", {"kind": "__bad__"})
    check("非法 kind 报错", ok is False, str(msg)[:50])

    print()
    print("=" * 74)
    print("⑧ kind_of_name / 三类不重叠")
    print("=" * 74)
    check("火光/爆炸 属于 role+scene",
          FF.kinds_of_name("火光/爆炸") == ["role", "scene"],
          "%r" % (FF.kinds_of_name("火光/爆炸"),))
    check("中度虚化 只在 common",
          FF.kinds_of_name("中度虚化") == ["common"],
          "%r" % (FF.kinds_of_name("中度虚化"),))
    check("不存在 -> 空", FF.kinds_of_name("__nope__") == [])
    # 通用与另两类不重叠
    role_names = {x["name"] for x in FF.catalog("role")}
    scene_names = {x["name"] for x in FF.catalog("scene")}
    common_names = {x["name"] for x in FF.catalog("common")}
    overlap = (common_names & role_names) | (common_names & scene_names)
    print("  通用与另两类重名: %r" % (overlap,))
    check("通用类不与另两类重名", not overlap, "%r" % (overlap,))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
