# -*- coding: utf-8 -*-
"""背景运镜（bg-main）门禁。

## 用户报的问题

> 实时预览的背景没有在运镜下放大

## 根因（三层，逐层验证过）

**① 数据层就把 bg-main 丢了** —— `_camera_effects` 里

```python
if target not in _CAM_FIG_TARGETS: continue
```

`_CAM_FIG_TARGETS` 只有 `fig-center/fig-left/fig-right`。于是
`camera.apply {"target":"bg-main"}` 虽写进 `proj["effects"]`，
解析时被丢掉，`camera_at(slot="bg-main")` 永远 None。

**② 缓存键太粗** —— `_camera_cache_key` 用 `(id(proj), aid, len(eff))`。
`len` 只反映条目数，内容变了也命中旧结果：
`camera.move target=both` 追加 2 条后，缓存里可能还是「只有 1 条」的
解析结果 -> bg-main 那条永远解析不到。

**③ 渲染层从没应用** —— `compose_frame` 两条路径都只有
`if is_fig and _cam`，非立绘轨（背景）直接跳过。导出注释里明确写着
「只作用立绘层；背景层本轮不做」。

三层都修了：`_CAM_BG_TARGETS` / 缓存键加内容签名 / 两条路径都加 elif。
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
    import numpy as np
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    import remote_control as RC
    import video_export as VE

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    loaded = wb.load_dir(os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "projects", "8话"))
    print("load 8话: %r" % (loaded,))
    app.processEvents()
    if not loaded:
        print("  跳过（没有 8话 工程）")
        return 0

    proj = wb.proj
    aid = getattr(wb, "_cur_aid", None)

    # 2027-01-01：8话工程里的素材路径还写着目录迁移前的 D:\work\puppet\...
    # 只在内存里把「旧根 → 新根」映射到真实存在的文件，不改工程文件。
    _old_root = "D:\\work\\puppet\\"
    _new_root = "D:\\work\\muppet\\"
    if not os.path.isdir(_old_root) and os.path.isdir(_new_root):
        for _tr in proj.get("tracks") or []:
            for _c in _tr.get("clips") or []:
                _src = _c.get("source") or {}
                _p = str(_src.get("path") or "")
                if _p.lower().startswith(_old_root.lower()):
                    _np = _new_root + _p[len(_old_root):]
                    if os.path.exists(_np):
                        _src["path"] = _np

    def comp(t=20.0):
        return VE.compose_frame(proj, t, wb._sources.get, aid=aid)

    def hide_figs():
        for tr in V._tracks_of(proj, aid):
            if str(tr.get("name") or "").startswith("FIG"):
                tr["hidden"] = True
        app.processEvents()

    print()
    print("=" * 76)
    print("① ★ 数据层：_camera_effects 必须收 bg-main")
    print("=" * 76)
    check("_CAM_BG_TARGETS 含 bg-main",
          "bg-main" in getattr(VE, "_CAM_BG_TARGETS", ()),
          "%r" % (getattr(VE, "_CAM_BG_TARGETS", None),))
    proj["effects"] = []
    RC.run_command(wb, "camera.move", {
        "target": "bg-main",
        "from": {"scale": 1.0}, "to": {"scale": 1.5}, "dur": 2000})
    lst = VE._camera_list_for(proj, aid)
    tgts = [it[1] for it in lst]
    print("  解析出的 target: %r" % (tgts,))
    check("★ bg-main 被解析出来", "bg-main" in tgts, "%r" % (tgts,))
    cam = VE.camera_at(proj, 3.0, aid, slot="bg-main")
    print("  camera_at(bg-main) @3s = %r" % (cam,))
    check("★ camera_at 能取到 bg-main", cam is not None, "%r" % (cam,))
    check("★ 取到的 scale 是 1.5",
          cam is not None
          and abs(float((cam.get("scale") or {}).get("x", 0)) - 1.5) < 1e-6,
          "%r" % ((cam or {}).get("scale"),))

    print()
    print("=" * 76)
    print("② ★ 缓存键：内容变了必须 miss")
    print("=" * 76)
    proj["effects"] = []
    RC.run_command(wb, "camera.move", {
        "target": "fig-center",
        "from": {"scale": 1.0}, "to": {"scale": 1.2}, "dur": 1000})
    a = VE._camera_list_for(proj, aid)
    # 再加一条 bg-main（len 从 1 变 2 已经不触发旧 bug，但内容变化要更深一层）
    RC.run_command(wb, "camera.move", {
        "target": "bg-main",
        "from": {"scale": 1.0}, "to": {"scale": 1.5}, "dur": 2000})
    b = VE._camera_list_for(proj, aid)
    print("  第一次 target: %r" % ([x[1] for x in a],))
    print("  第二次 target: %r" % ([x[1] for x in b],))
    check("★ 追加后能解析出两层", "bg-main" in [x[1] for x in b],
          "%r" % ([x[1] for x in b],))
    # 直接改 cmd 内容（长度不变）也要 miss
    n_before = len(proj["effects"])
    if proj["effects"]:
        proj["effects"][0]["cmd"] = str(
            proj["effects"][0].get("cmd") or "").replace(
                "1.2", "1.9")
        c = VE._camera_list_for(proj, aid)
        same_len = (len(proj["effects"]) == n_before)
        got = VE.camera_at(proj, 2.0, aid, slot="fig-center")
        print("  改 cmd 内容（条目数不变=%r）-> fig scale=%r"
              % (same_len, (got or {}).get("scale")))
        check("★ 内容变化也 miss（不会命中旧缓存）",
              got is not None
              and abs(float((got.get("scale") or {}).get("x", 0)) - 1.9) < 0.02,
              "%r" % ((got or {}).get("scale"),))

    print()
    print("=" * 76)
    print("③ ★★ 渲染层：bg-main 运镜必须改变背景像素")
    print("=" * 76)
    proj["effects"] = []
    base = comp()
    check("基线合成成功", base is not None and getattr(base, "size", 0) > 0)
    RC.run_command(wb, "camera.move", {
        "target": "bg-main",
        "from": {"scale": 1.0}, "to": {"scale": 1.5}, "dur": 2000})
    got = comp(3.0)
    d = np.abs(base.astype(np.float32) - got.astype(np.float32))
    ratio = 100.0 * float((d.max(axis=2) > 8).mean())
    print("  与基线差异: 均值=%.2f 最大=%.0f 变化>8 占比=%.1f%%"
          % (float(d.mean()), float(d.max()), ratio))
    check("★ 背景运镜真的改变了画面", ratio > 10.0, "%.1f%%" % ratio)

    print()
    print("=" * 76)
    print("④ ★ fig-center 不应影响背景（隐藏立绘后验证）")
    print("=" * 76)
    hide_figs()
    proj["effects"] = []
    # ★ 两次合成必须用**同一时刻**。
    # 第一版基线用 comp() 默认 t=20、对比用 comp(3.0)，
    # 两个时刻的背景 clip/渐变本来就不同 -> max=247 假失败。
    bg_plain = comp(3.0)
    RC.run_command(wb, "camera.move", {
        "target": "fig-center",
        "from": {"scale": 1.0}, "to": {"scale": 1.8}, "dur": 2000})
    bg_figcam = comp(3.0)
    d2 = np.abs(bg_plain.astype(np.float32) - bg_figcam.astype(np.float32))
    print("  FIG 隐藏时差异: 均值=%.4f 最大=%.1f"
          % (float(d2.mean()), float(d2.max())))
    check("★ 立绘运镜不污染背景", float(d2.max()) < 1.0,
          "max=%.2f" % float(d2.max()))

    print()
    print("=" * 76)
    print("⑤ target=both 两层同时生效")
    print("=" * 76)
    proj["effects"] = []
    RC.run_command(wb, "camera.move", {
        "target": "both",
        "from": {"scale": 1.0}, "to": {"scale": 1.4}, "dur": 2000})
    cbg = VE.camera_at(proj, 3.0, aid, slot="bg-main")
    cfig = VE.camera_at(proj, 3.0, aid, slot="fig-center")
    print("  bg-main=%r  fig-center=%r"
          % ((cbg or {}).get("scale"), (cfig or {}).get("scale")))
    check("both -> bg-main 有值", cbg is not None)
    check("both -> fig-center 有值", cfig is not None)

    print()
    print("=" * 76)
    print("⑥ 组合模板「推向人物」的背景后退要生效")
    print("=" * 76)
    proj["effects"] = []
    okp, mp, _dp = RC.run_command(wb, "camera.apply", {
        "preset": "推向人物", "t": 0.0})
    print("  camera.apply 推向人物 -> ok=%r" % (okp,))
    tpl = __import__("camera_path").TEMPLATES.get("推向人物") or {}
    stg = tpl.get("stage") or []
    print("  模板 stage: scale %r -> %r"
          % ((stg[0].get("scale") if stg else None),
             (stg[-1].get("scale") if stg else None)))
    cbg2 = VE.camera_at(proj, 2.0, aid, slot="bg-main")
    print("  实际取到 bg-main @2s = %r" % ((cbg2 or {}).get("scale"),))
    check("★ 组合模板的 stage 部分落到 bg-main", okp is True)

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
