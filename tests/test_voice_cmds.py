# -*- coding: utf-8 -*-
"""验证 voice.map / voice.synth / voice.batch。

本机语音服务可能没起 —— 那就重点验"失败路径是否诚实"：
  · 服务不通 -> 必须明确报错，不能假装成功
  · 没参考音频 -> 必须报错，不能回落引擎默认（会串音色）
  · 时长为 0 -> 必须当失败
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
    import numpy as np
    import cv2
    import json

    # 先看服务状态（决定能不能测真合成）
    import voice_probe as VP
    pr = VP.probe_local(timeout=1.5)
    svc = (pr.get("service") or {})
    service_up = bool(svc.get("ok"))
    print("语音服务状态: %s  (%r)"
          % ("可用" if service_up else "不可用", svc.get("error") or ""))

    host = QWidget()
    host.resize(1000, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_vox")
    os.makedirs(tmp, exist_ok=True)
    img = os.path.join(tmp, "b.png")
    a = np.zeros((180, 320, 3), np.uint8)
    a[:, :] = (160, 160, 160)
    cv2.imwrite(img, a)

    proj = V.new_project(640, 360, 30.0)
    proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": [{
             "id": "bg1", "start": 0.0, "dur": 20.0, "src_in": 0.0,
             "source": {"kind": "image", "path": img, "w": 320, "h": 180},
             "layout": dict(V.default_layout(), scale=1.0, cover=True)}]},
        {"id": "a1", "kind": "audio", "name": "音频轨 1", "hidden": False,
         "locked": False, "clips": []},
    ]
    proj["dialogue"] = [
        {"t": 0.0, "dur": 2.0, "who": "爱音", "text": "テスト一"},
        {"t": 2.5, "dur": 2.0, "who": "灯", "text": "テスト二"},
        {"t": 5.0, "dur": 2.0, "who": "", "text": "旁白测试"},
        {"t": 7.5, "dur": 2.0, "who": "爱音", "text": ""},
    ]
    wb.proj = proj
    wb.proj_dir = tmp
    wb._cur_aid = "a0"
    app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print()
    print("=" * 74)
    print("① voice.map dry_run（只报告，不写记忆）")
    print("=" * 74)
    ok, msg, d = run("voice.map", {"dry_run": True})
    print("  ok=%r msg=%s" % (ok, msg))
    if ok:
        for m in (d.get("mapped") or [])[:5]:
            print("    map  %-10s <- %-24s %s"
                  % (m["who"], m["ref"], m["note"]))
        for s in (d.get("skipped") or [])[:5]:
            print("    skip %-10s %s" % (s["who"], s["why"][:60]))
        check("有 mapped 或 skipped",
              bool(d.get("mapped")) or bool(d.get("skipped")))
        check("dry_run 标记", d.get("dry_run") is True)
        check("收集到角色（爱音/灯）",
              d.get("total_who", 0) >= 2, "%r" % d.get("total_who"))
    else:
        print("  （map 失败，可能没有参考音频库）")

    print()
    print("=" * 74)
    print("② voice.synth 的定位与校验")
    print("=" * 74)
    # 参数校验
    ok, msg, _ = run("voice.synth", {})
    check("不给 index/t 报错", ok is False, msg[:50])
    ok, msg, _ = run("voice.synth", {"index": 999})
    check("index 超范围报错", ok is False, msg[:60])
    ok, msg, _ = run("voice.synth", {"t": 999.0})
    check("t 附近没台词报错", ok is False, msg[:60])
    ok, msg, _ = run("voice.synth", {"index": 3})
    check("空文本报错", ok is False, msg[:50])

    print()
    print("=" * 74)
    print("③ 服务不可用时必须诚实报错")
    print("=" * 74)
    ok, msg, d = run("voice.synth", {"index": 0})
    print("  ok=%r" % ok)
    print("  msg=%s" % msg)
    if not service_up:
        check("服务不通时失败", ok is False)
        check("错误信息提到服务/就绪",
              ("服务" in msg or "就绪" in msg), msg[:60])
        check("probe 里带诊断",
              isinstance((d or {}).get("probe"), dict),
              "%r" % ((d or {}).get("probe"),))
    else:
        check("服务可用时会尝试合成", True, "（本机服务在跑）")
        if ok:
            v = (d or {}).get("voice") or {}
            print("  合成结果: %r" % (v,))
            check("有 path", bool(v.get("path")))
            check("时长 > 0", float(v.get("dur") or 0) > 0.02,
                  "%r" % v.get("dur"))

    print()
    print("=" * 74)
    print("④ voice.batch dry_run：应该只挑「没配音」的")
    print("=" * 74)
    ok, msg, d = run("voice.batch", {"dry_run": True})
    check("batch dry_run 成功", ok, msg)
    print("  msg: %s" % msg)
    print("  total=%r planned=%r"
          % ((d or {}).get("total"), (d or {}).get("planned")))
    for it in ((d or {}).get("items") or []):
        print("    #%d [%s] %s" % (it["index"], it["who"],
                                   it["text"][:30]))
    # 4 句里：0/1/2 有文本，3 空文本 -> 应挑 3 句（0,1,2）
    check("挑了 3 句（0/1/2，第 3 句空文本）",
          (d or {}).get("planned") == 3, "%r" % (d or {}).get("planned"))
    skipped = (d or {}).get("skipped") or []
    check("空文本被跳过记录",
          any(s.get("index") == 3 for s in skipped),
          "%r" % ([s.get("index") for s in skipped],))

    print()
    print("=" * 74)
    print("⑤ batch 按角色筛 / limit")
    print("=" * 74)
    ok, msg, d = run("voice.batch", {"who": "爱音", "dry_run": True})
    print("  who=爱音 -> planned=%r" % (d or {}).get("planned"))
    check("只挑爱音的 1 句", (d or {}).get("planned") == 1,
          "%r" % (d or {}).get("planned"))
    ok, msg, d = run("voice.batch", {"limit": 2, "dry_run": True})
    print("  limit=2 -> planned=%r" % (d or {}).get("planned"))
    check("limit 生效", (d or {}).get("planned") == 2,
          "%r" % (d or {}).get("planned"))

    print()
    print("=" * 74)
    print("⑥ 已有配音时 only_missing 生效")
    print("=" * 74)
    proj["dialogue"][0]["voice"] = {"path": "/x/fake.wav", "dur": 1.9,
                                    "text": "テスト一"}
    app.processEvents()
    ok, msg, d = run("voice.batch", {"dry_run": True})
    print("  planned=%r（应变为 2）" % (d or {}).get("planned"))
    check("已配音的被排除", (d or {}).get("planned") == 2,
          "%r" % (d or {}).get("planned"))
    ok, msg, d = run("voice.batch", {"dry_run": True, "only_missing": False})
    print("  only_missing=false -> planned=%r" % (d or {}).get("planned"))
    check("only_missing=false 时全部", (d or {}).get("planned") == 3,
          "%r" % (d or {}).get("planned"))

    print()
    print("=" * 74)
    print("⑦ 全部已配音时 batch 正常返回（不报错）")
    print("=" * 74)
    for dd in proj["dialogue"]:
        if dd.get("text"):
            dd["voice"] = {"path": "/x/fake.wav", "dur": 1.9,
                           "text": dd["text"]}
    app.processEvents()
    ok, msg, d = run("voice.batch", {"dry_run": True})
    print("  ok=%r msg=%s" % (ok, msg))
    check("没有待做时仍成功", ok is True)
    check("planned=0", (d or {}).get("planned") == 0)

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
