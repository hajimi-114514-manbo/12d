# -*- coding: utf-8 -*-
"""验证 filter.set 的 effect 自证。

重点测两种场景：
  ① 参数被 sanitize 丢掉（今天最典型的静默失效）-> effect 必须报出来
  ② 参数合法且真的改变画面 -> effect 必须显示 changed
  ③ 参数合法但画面没变（等价参数）-> effect 要能说明
"""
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

    host = QWidget()
    host.resize(1200, 800)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()
    if not wb.load_dir(r"D:\work\puppet\muppet_studio\projects\8话"):
        print("加载失败")
        return 1
    app.processEvents()

    def run(cmd, args):
        return RC.run_command(wb, cmd, args)

    import video_model as V
    proj = wb.proj
    # 找一个图片片段（能稳定渲染的）
    target = None
    for tr in V._tracks_of(proj, None):
        for c in (tr.get("clips") or []):
            s = c.get("source") or {}
            if s.get("kind") in ("image", "puppet"):
                target = c
                break
        if target:
            break
    if target is None:
        print("找不到可测片段")
        return 1
    cid = target["id"]
    wb._t = float(target.get("start") or 0.0) + 1.0
    print("测试片段 %s，播放头 %.2f" % (cid, wb._t))

    print()
    print("=" * 74)
    print("① 非法键（noise 在 v3.11.1 前会被丢）—— effect 必须报 dropped")
    print("=" * 74)
    # noise 现在白名单有了，所以用一个真不存在的键
    ok, msg, d = run("filter.set", {"clip_id": cid,
                                    "params": {"brightness": 0.5,
                                               "__nonsense__": 1}})
    check("命令成功", ok, msg)
    eff = (d or {}).get("effect") or {}
    print("  msg: %s" % msg)
    print("  dropped: %r" % (d or {}).get("dropped"))
    print("  effect: %s" % json.dumps(eff, ensure_ascii=False)[:400])
    check("有 effect 字段", bool(eff))
    check("effect 报了 sanitize 丢键",
          bool((eff.get("sanitize") or {}).get("dropped")),
          "%r" % ((eff.get("sanitize") or {}).get("dropped"),))

    print()
    print("=" * 74)
    print("② 合法参数 + 明显改变 -> effect.changed = True")
    print("=" * 74)
    ok, msg, d = run("filter.set", {"clip_id": cid,
                                    "params": {"brightness": 0.3}})
    check("命令成功", ok, msg)
    eff = (d or {}).get("effect") or {}
    print("  effect: %s" % json.dumps(eff, ensure_ascii=False)[:500])
    check("数据层报告变化", bool((eff.get("data") or {}).get("changed")))
    check("整体 changed=True", eff.get("changed") is True)
    print("  notes:")
    for n in (eff.get("notes") or []):
        print("    · %s" % n)

    print()
    print("=" * 74)
    print("③ pixel 层：画面真的变了吗")
    print("=" * 74)
    ok, msg, d = run("filter.set", {"clip_id": cid,
                                    "params": {"brightness": 1.8},
                                    "verify": "pixel"})
    check("命令成功", ok, msg)
    eff = (d or {}).get("effect") or {}
    px = eff.get("pixel") or {}
    print("  pixel: %r" % (px,))
    print("  effect.level: %r" % eff.get("level"))
    check("pixel 层跑了", bool(px))
    if px.get("ok"):
        check("brightness 1.8 让画面变化", px.get("changed") is True,
              "mean=%.2f pct=%.1f%%" % (px.get("mean_diff", 0),
                                        px.get("changed_pct", 0)))

    print()
    print("=" * 74)
    print("④ 真·等价改动（同一值再写一次）—— 不该误报画面变化")
    print("=" * 74)
    # 注意：不能拿「brightness 1.0」当「无滤镜」—— 1.0 是亮度倍率
    # （原样），而前一步刚设成 1.8，从 1.8 改回 1.0 画面当然会变。
    # 真正的等价改动 = **把当前值再写一次**。
    run("filter.set", {"clip_id": cid, "params": {"brightness": 1.2}})
    ok, msg, d = run("filter.set", {"clip_id": cid,
                                    "params": {"brightness": 1.2},
                                    "verify": "pixel"})
    eff = (d or {}).get("effect") or {}
    px = eff.get("pixel") or {}
    print("  重复写入同一值 -> pixel: %r" % (px,))
    if px.get("ok"):
        check("重复写同值画面不变", px.get("changed") is False,
              "mean=%.3f" % px.get("mean_diff", 0))

    # 清理
    run("filter.set", {"clip_id": cid, "clear": True})

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
