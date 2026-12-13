# -*- coding: utf-8 -*-
"""alpha.* 联动命令实测。

验证三件事：
  ① 三个命令都能跑通，且回包结构稳定
  ② 「优先级」语义正确（关键帧 > 淡入淡出 > 静态）
  ③ 互斥校验：混给多个设置项要报错，而不是静默取一个
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAIL = []


def chk(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name
          + (("  " + detail) if detail else ""))
    if not cond:
        FAIL.append(name)


class FakeWB:
    def __init__(self):
        import video_model as VM
        self.proj = VM.new_project(1920, 1080, 30)
        tr = self.proj["tracks"][0]
        c = VM.new_clip({"kind": "image", "path": "x.png"}, 2.0, 10.0,
                        clip_id="c1")
        tr["clips"] = [c]
        self.proj["tracks"] = [tr]
        self._t = 2.0
        self.push_history = lambda: None

    def render_frame(self, t):
        pass


def main():
    import video_model as VM
    import remote_control as RC

    def run(cmd, args, wb=None):
        wb = wb or FakeWB()
        ok, msg, data = RC.run_command(wb, cmd, args)
        _tr, c = VM.find_clip(wb.proj, "c1")
        return ok, msg, data, c, wb

    print("=" * 76)
    print("① alpha.get：初始状态")
    print("=" * 76)
    ok, msg, d, c, wb = run("alpha.get", {"clip_id": "c1"})
    print("   ok=%s msg=%r" % (ok, msg))
    print("   data=%s" % (d,))
    chk("能读取", ok, "%r" % msg)
    chk("初始 0 关键帧", d.get("keyframe_count") == 0, "%s" % d.get("keyframe_count"))
    chk("初始生效层 none", d.get("effective_source") == "none",
        "%s" % d.get("effective_source"))
    chk("初始静态 = 1.0", abs(float(d.get("static") or 0) - 1.0) < 1e-6,
        "%s" % d.get("static"))
    chk("回包带 at_playhead（播放头在片段内）",
        "at_playhead" in d, "%s" % sorted(d.keys()))

    print()
    print("=" * 76)
    print("② alpha.keyframe：加一个关键帧（t 用 clip 内秒数）")
    print("=" * 76)
    ok, msg, d, c, wb = run("alpha.keyframe",
                            {"clip_id": "c1", "t": 1.0, "v": 0.3})
    print("   ok=%s msg=%r" % (ok, msg))
    print("   数据: %s" % c.get("alpha_keyframes"))
    chk("添加成功", ok, "%r" % msg)
    kfs = c.get("alpha_keyframes") or []
    chk("写入 1 帧", len(kfs) == 1, "%d" % len(kfs))
    # t 对外是「clip 内秒」，数据里是毫秒
    chk("t 换算成毫秒（1.0s -> 1000ms）",
        kfs and abs(float(kfs[0]["t"]) - 1000.0) < 1.0,
        "%s" % (kfs[0]["t"] if kfs else None))
    chk("v 写入正确", kfs and abs(float(kfs[0]["v"]) - 0.3) < 1e-6,
        "%s" % (kfs[0]["v"] if kfs else None))

    print()
    print("=" * 76)
    print("③ v 支持百分比（>1.5 视为 0~100）")
    print("=" * 76)
    ok, msg, d, c, wb = run("alpha.keyframe",
                            {"clip_id": "c1", "t": 1.0, "v": 70})
    print("   v=70 -> %s" % (c.get("alpha_keyframes"),))
    chk("v=70 被当作 70%", ok and abs(
        float((c.get("alpha_keyframes") or [{}])[0].get("v")) - 0.7) < 1e-6,
        "%s" % (c.get("alpha_keyframes"),))

    print()
    print("=" * 76)
    print("④ alpha.set keyframes：整组替换")
    print("=" * 76)
    ok, msg, d, c, wb = run("alpha.set", {
        "clip_id": "c1",
        "keyframes": [{"t": 0, "v": 0}, {"t": 5, "v": 100},
                      {"t": 10, "v": 40}]})
    print("   ok=%s msg=%r" % (ok, msg))
    print("   数据: %s" % c.get("alpha_keyframes"))
    chk("设置成功", ok, "%r" % msg)
    kfs = c.get("alpha_keyframes") or []
    chk("3 帧", len(kfs) == 3, "%d" % len(kfs))
    chk("t 都换算成毫秒", kfs and all(
        abs(float(k["t"]) - x * 1000.0) < 1 for k, x in zip(kfs, (0, 5, 10))),
        "%s" % [k["t"] for k in kfs])
    chk("v 都换算成 0~1", kfs and all(
        0.0 <= float(k["v"]) <= 1.0 for k in kfs),
        "%s" % [k["v"] for k in kfs])
    chk("按 t 升序", kfs and all(
        float(kfs[i]["t"]) <= float(kfs[i + 1]["t"])
        for i in range(len(kfs) - 1)))

    # 采样验证动画真的生效
    print()
    print("   采样验证（alpha_at）:")
    bad = []
    for (tl, want) in ((0.0, 0.0), (2.5, 0.5), (5.0, 1.0), (7.5, 0.7),
                       (10.0, 0.4)):
        got = float(VM.alpha_at(c, tl))
        mark = "" if abs(got - want) < 0.02 else "  <<< 不符"
        print("     t=%-5.1f 期望 %.2f 实际 %.4f%s" % (tl, want, got, mark))
        if abs(got - want) >= 0.02:
            bad.append((tl, want, got))
    chk("插值正确（端点保持）", not bad, "%s" % (bad,))

    print()
    print("=" * 76)
    print("⑤ 优先级：关键帧 + 淡入淡出共存时，生效层 = keyframes")
    print("=" * 76)
    # ⚠ run() 每次新建 FakeWB（独立工程），所以必须**在同一 wb 上**
    # 先设关键帧、再设 fade，才能测到「共存」。之前两步各自新建工程，
    # 于是 ⑤ 里根本没有关键帧，却断言生效层是 keyframes —— 测试写错了。
    wb5 = FakeWB()
    okA, msgA, _d, c, wb5 = run("alpha.set", {
        "clip_id": "c1",
        "keyframes": [{"t": 0, "v": 0.1}, {"t": 5, "v": 0.9}]}, wb5)
    okB, msgB, d5, c, wb5 = run("alpha.set",
                                {"clip_id": "c1", "fade_in": 500}, wb5)
    print("   设关键帧: ok=%s  再设 fade: ok=%s" % (okA, okB))
    print("   现状: keyframes=%d  fade_in=%s  effective_source=%s"
          % (len(c.get("alpha_keyframes") or []),
             c.get("fade_in_ms"), d5.get("effective_source")))
    chk("关键帧仍在（没被 fade 覆盖）",
        len(c.get("alpha_keyframes") or []) == 2,
        "%d" % len(c.get("alpha_keyframes") or []))
    chk("fade 也写进去了（两者数据可共存）",
        (c.get("fade_in_ms") or 0) > 0, "%s" % c.get("fade_in_ms"))
    chk("生效层报 keyframes（关键帧优先于 fade）",
        d5.get("effective_source") == "keyframes",
        "%s" % d5.get("effective_source"))
    # 用真实采样再确认一次：t=0.1s 时关键帧插值得 0.116，
    # 而 fade(500ms) 应得 0.2 —— 实测走的是关键帧
    a01 = float(VM.alpha_at(c, 0.1))
    print("   alpha_at(0.1s) = %.4f（关键帧 0.116 / fade 0.2）" % a01)
    chk("实际采样走关键帧而非 fade（< 0.15）", a01 < 0.15, "%.4f" % a01)

    print()
    print("=" * 76)
    print("⑥ alpha.set v：设静态值会清掉另两层（否则不生效）")
    print("=" * 76)
    ok, msg, d, c, wb = run("alpha.set", {"clip_id": "c1", "v": 55})
    print("   ok=%s msg=%r" % (ok, msg))
    print("   alpha=%s keyframes=%s fade_in=%s"
          % (c.get("alpha"), c.get("alpha_keyframes"), c.get("fade_in_ms")))
    chk("静态值已写", abs(float(c.get("alpha") or 0) - 0.55) < 1e-6,
        "%s" % c.get("alpha"))
    chk("关键帧被清掉", not c.get("alpha_keyframes"),
        "%s" % c.get("alpha_keyframes"))
    chk("淡入被清掉", not c.get("fade_in_ms"), "%s" % c.get("fade_in_ms"))
    chk("生效层 = static", d.get("effective_source") == "static",
        "%s" % d.get("effective_source"))

    print()
    print("=" * 76)
    print("⑦ alpha.set clear：全部清空")
    print("=" * 76)
    ok, msg, d, c, wb = run("alpha.set", {"clip_id": "c1", "clear": True})
    print("   ok=%s msg=%r  剩余键: %s"
          % (ok, msg, [k for k in c if "alpha" in k or "fade" in k]))
    chk("清除成功", ok, "%r" % msg)
    chk("没有 alpha/fade 残留键",
        not any(k in c for k in ("alpha", "alpha_keyframes",
                                 "fade_in_ms", "fade_out_ms")),
        "%s" % [k for k in c if "alpha" in k or "fade" in k])
    chk("生效层回到 none", d.get("effective_source") == "none",
        "%s" % d.get("effective_source"))

    print()
    print("=" * 76)
    print("⑧ 互斥校验：一次给多个设置项要报错")
    print("=" * 76)
    ok, msg, d, c, wb = run("alpha.set", {"clip_id": "c1", "v": 50,
                                          "fade_in": 300})
    print("   v + fade_in -> ok=%s msg=%r" % (ok, msg))
    chk("混给被拒绝", not ok, "msg=%r" % msg)
    chk("拒绝时不留脏数据",
        not c.get("alpha") and not c.get("fade_in_ms"),
        "alpha=%s fade=%s" % (c.get("alpha"), c.get("fade_in_ms")))

    print()
    print("=" * 76)
    print("⑨ 边界：t 越界 / 少于 2 帧 / 缺 clip_id / 空设置")
    print("=" * 76)
    cases = [
        ("alpha.keyframe", {"clip_id": "c1", "t": 99.0, "v": 0.5}, "t 越界"),
        ("alpha.set", {"clip_id": "c1",
                       "keyframes": [{"t": 0, "v": 0.5}]}, "只有 1 帧"),
        ("alpha.get", {}, "缺 clip_id"),
        ("alpha.get", {"clip_id": "不存在"}, "clip 不存在"),
        ("alpha.set", {"clip_id": "c1"}, "没有任何设置项"),
        ("alpha.set", {"clip_id": "c1",
                       "keyframes": [{"t": 0, "v": 0}, {"t": 99, "v": 1}]},
         "keyframes t 越界"),
    ]
    for (cmd, args, why) in cases:
        ok, msg, d, c, wb = run(cmd, args)
        chk("%s -> 被拒绝" % why, not ok, "ok=%s msg=%r" % (ok, msg))

    print()
    print("=" * 76)
    print("⑩ alpha.keyframe remove")
    print("=" * 76)
    ok, msg, d, c, wb = run("alpha.set", {
        "clip_id": "c1",
        "keyframes": [{"t": 0, "v": 0.1}, {"t": 5, "v": 0.9}]})
    n1 = len(c.get("alpha_keyframes") or [])
    ok2, msg2, d2, c, wb = run("alpha.keyframe",
                               {"clip_id": "c1", "t": 5.0, "remove": True},
                               wb)
    n2 = len(c.get("alpha_keyframes") or [])
    print("   删除前 %d 帧 -> 删除后 %d 帧   msg=%r" % (n1, n2, msg2))
    chk("删除成功且帧数 -1", ok2 and n2 == n1 - 1, "%d -> %d" % (n1, n2))

    print()
    print("=" * 76)
    print("结果：%s" % ("全部通过 ✅" if not FAIL else "%d 项失败 -> %s"
                      % (len(FAIL), FAIL)))
    print("=" * 76)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
