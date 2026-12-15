# -*- coding: utf-8 -*-
"""验证语种感知：中文台词应该配中文参考音频（v3.11.22）。

修的 bug：`pick_ref` 按 (lang,name) 排序，`"ja"<"zh"`，永远返回日文参考。
中文台词用日文参考合成会带日式口音 —— 不崩溃、只是效果不对。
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
    import voice_refs as VR
    import voice_synth as VS

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_lang")
    os.makedirs(tmp, exist_ok=True)
    wb.proj = V.new_project(640, 360, 30.0)
    wb.proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": []},
        {"id": "a1", "kind": "audio", "name": "音频轨 1",
         "hidden": False, "locked": False, "clips": []},
    ]
    # 中文台词（用户的 8话 就是这样）
    wb.proj["dialogue"] = [
        {"t": 0.0, "dur": 2.0, "who": "爱音",
         "text": "那就停一下。停完了再念。我在这儿。"},
        {"t": 2.5, "dur": 2.0, "who": "灯", "text": "嗯，我知道了。"},
    ]
    wb.proj_dir = tmp
    wb._cur_aid = None
    app.processEvents()

    def run(cmd, args=None):
        return RC.run_command(wb, cmd, args or {})

    print("=" * 74)
    print("① 底层：pick_ref 的 lang 参数")
    print("=" * 74)
    p_def = VR.pick_ref("千早爱音")
    p_zh = VR.pick_ref("千早爱音", lang="zh")
    p_ja = VR.pick_ref("千早爱音", lang="ja")
    print("  默认    -> lang=%r" % VR.lang_of_path(p_def))
    print("  lang=zh -> lang=%r  %s"
          % (VR.lang_of_path(p_zh), os.path.basename(p_zh)[:30]))
    print("  lang=ja -> lang=%r" % VR.lang_of_path(p_ja))
    check("默认仍是 ja（向后兼容）",
          (VR.lang_of_path(p_def) or "").lower() == "ja")
    check("lang=zh 选到中文",
          (VR.lang_of_path(p_zh) or "").lower() == "zh")
    check("zh 与默认不同", p_zh != p_def)

    print()
    print("=" * 74)
    print("② 台词语种检测")
    print("=" * 74)
    for t, want in (("那就停一下。停完了再念。我在这儿。", "zh"),
                    ("テスト一", "ja"),
                    ("Hello world", ""),
                    ("", "")):
        got = VR.detect_text_lang(t)
        check("detect(%r) = %r" % (t[:16], want), got == want, "got %r" % got)

    print()
    print("=" * 74)
    print("③ ★ voice.map：中文台词应配中文参考")
    print("=" * 74)
    ok, msg, d = run("voice.map", {"dry_run": True})
    check("命令成功", ok, msg)
    print("  msg: %s" % msg)
    for m in (d.get("mapped") or []):
        print("    %-6s lang=%-4r want=%-4r %s"
              % (m["who"], m.get("lang"), m.get("want_lang"),
                 m.get("note", "")[:36]))
    mapped = d.get("mapped") or []
    check("有匹配结果", len(mapped) >= 1, "%d" % len(mapped))
    if mapped:
        check("★ 中文台词选到中文参考（不再是 ja）",
              all((m.get("lang") or "").lower() == "zh" for m in mapped),
              "%r" % ([m.get("lang") for m in mapped],))
        check("want_lang 标为 zh",
              all(m.get("want_lang") == "zh" for m in mapped),
              "%r" % ([m.get("want_lang") for m in mapped],))

    print()
    print("=" * 74)
    print("④ 显式 lang 覆盖")
    print("=" * 74)
    ok, msg, d2 = run("voice.map", {"dry_run": True, "lang": "ja"})
    check("lang=ja 成功", ok, msg)
    for m in (d2.get("mapped") or []):
        print("    %-6s lang=%-4r want=%-4r"
              % (m["who"], m.get("lang"), m.get("want_lang")))
    check("显式 ja 生效",
          all((m.get("lang") or "").lower() == "ja"
              for m in (d2.get("mapped") or [])),
          "%r" % ([m.get("lang") for m in (d2.get("mapped") or [])],))
    ok, msg, _ = run("voice.map", {"dry_run": True, "lang": "fr"})
    check("非法 lang 报错", ok is False, str(msg)[:50])

    print()
    print("=" * 74)
    print("⑤ 无该语种时回退并说明")
    print("=" * 74)
    # 羽泽鸫 只有 ja
    wb.proj["dialogue"] = [
        {"t": 0.0, "dur": 2.0, "who": "羽泽鸫", "text": "中文台词测试。"}]
    app.processEvents()
    ok, msg, d3 = run("voice.map", {"dry_run": True})
    print("  msg: %s" % msg)
    for m in (d3.get("mapped") or []):
        print("    %-8s lang=%-4r note=%s"
              % (m["who"], m.get("lang"), str(m.get("note"))[:60]))
    check("回退时不静默（note 说明）",
          all("回退" in str(m.get("note")) for m in (d3.get("mapped") or []))
          if d3.get("mapped") else True,
          "%r" % ([m.get("note") for m in (d3.get("mapped") or [])],))

    print()
    print("=" * 74)
    print("⑥ voice.synth / batch 内部也按台词判（签名已通）")
    print("=" * 74)
    import inspect
    sig = str(inspect.signature(VS.synth_line))
    check("synth_line 有 ref_lang", "ref_lang" in sig)
    sig2 = str(inspect.signature(VS._pick_ref_for))
    check("_pick_ref_for 有 ref_lang", "ref_lang" in sig2)
    # 直接验：中文 -> zh，日文 -> ja
    import voice_refs as VR2
    p1, _n1 = VS._pick_ref_for(role="千早爱音",
                               ref_lang=VR2.detect_text_lang("中文台词"))
    p2, _n2 = VS._pick_ref_for(role="千早爱音",
                               ref_lang=VR2.detect_text_lang("テスト"))
    print("  中文台词 -> lang=%r" % VR2.lang_of_path(p1))
    print("  日文台词 -> lang=%r" % VR2.lang_of_path(p2))
    check("中文台词得中文参考",
          (VR2.lang_of_path(p1) or "").lower() == "zh")
    check("日文台词得日文参考",
          (VR2.lang_of_path(p2) or "").lower() == "ja")

    print()
    print("=" * 74)
    print("⑦ 性能没退化")
    print("=" * 74)
    import time
    t0 = time.time()
    VR.pick_ref("千早爱音", lang="zh")
    el = time.time() - t0
    print("  pick_ref(lang=zh) %.4fs" % el)
    check("仍然 < 0.5s", el < 0.5, "%.3fs" % el)

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
