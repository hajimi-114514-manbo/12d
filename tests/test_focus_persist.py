# -*- coding: utf-8 -*-
"""景深配置持久化回归（setFocus 效果 + 轨道 depth 不能被 sanitize 丢掉）。

## 背景（2026-12-20 用户反馈）

用户问「灯上台演讲时有没有做景深的高斯模糊」。查工程发现：
  · 12-19 18:11 备份还有 track depth（BG 0.0 / FIG 0.9 / FIG 0.9）
  · 12-20 19:36 备份里 depth 没了（只剩 9 条 setFocus）
  · 当前工程 setFocus 也没了（28 条 effects 全是 setTempAnimation）

根因是 `video_model` 的两个 sanitize：
  ① `_sanitize_effects` 白名单只认 setTransform / setTempAnimation ——
     `setFocus` 指令一经过 sanitize（load_dir / open_project / 重启）就被丢
  ② `_sanitize_tracks` 构造轨道时只抄 id/kind/name/hidden/locked/clips ——
     `depth` 被丢；而 `focus.blur_for` 要求 depth 非 None，丢了就不出景深

## 断言

① `_sanitize_effects` 保留 setFocus（且仍拒绝未知指令）
② `_sanitize_tracks` 保留 depth（0..1 钳制，非法值丢键）
③ `sanitize_project` 往返后 setFocus 与 depth 都在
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
    import video_model as VM

    print("=" * 76)
    print("① _sanitize_effects 保留 setFocus")
    print("=" * 76)
    raw = [
        {"t": 44.0, "cmd": 'setFocus:{"focus":0.9,"aperture":1.0} -target=stage'},
        {"t": 50.9, "cmd": 'setFocus:{"focus":0.9,"aperture":1.4,"duration":1800} -target=stage'},
        {"t": 2.0, "cmd": 'setTempAnimation:[{"duration":0.0}] -target=bg-main'},
        {"t": 3.0, "cmd": 'setTransform:{"brightness":0.9} -target=bg-main'},
        {"t": 4.0, "cmd": 'setBogus:{"x":1} -target=stage'},   # 未知指令必须仍被拒
        {"t": 5.0, "cmd": 'setFocus:not json'},                # 脏值必须被拒
    ]
    out = VM._sanitize_effects(raw)
    heads = [str(e.get("cmd") or "").split(":")[0] for e in out]
    print("  heads:", heads)
    check("★ setFocus 保留（2 条）", heads.count("setFocus") == 2,
          "%d" % heads.count("setFocus"))
    check("setTempAnimation 保留", "setTempAnimation" in heads)
    check("setTransform 保留", "setTransform" in heads)
    check("未知指令被拒", "setBogus" not in heads)
    check("脏 setFocus 被拒（body 不是 JSON）", len(heads) == 4,
          "%d 条" % len(heads))

    print()
    print("=" * 76)
    print("② _sanitize_tracks 保留 depth")
    print("=" * 76)
    tr = {
        "id": "v1", "kind": "video", "name": "BG", "depth": 0.0,
        "clips": [{"id": "c1", "start": 0.0, "dur": 1.0,
                   "source": {"kind": "image", "path": "x.png",
                              "w": 10, "h": 10}}],
    }
    tr2 = dict(tr, id="v2", name="FIG-灯", depth=0.9)
    out = VM._sanitize_tracks([tr, tr2], None)
    print("  depths:", [(t.get("name"), t.get("depth")) for t in out])
    check("★ depth 0.0 保留（不能被当成缺省）", out[0].get("depth") == 0.0,
          "%r" % (out[0].get("depth"),))
    check("★ depth 0.9 保留", out[1].get("depth") == 0.9,
          "%r" % (out[1].get("depth"),))
    # 非法 depth 丢键不丢轨
    bad = dict(tr, depth="oops")
    outb = VM._sanitize_tracks([bad], None)
    check("脏 depth 丢键不丢轨", "depth" not in outb[0], "%r" % (outb[0].get("depth"),))
    # 超界钳制
    outclamp = VM._sanitize_tracks([dict(tr, depth=3.5)], None)
    check("depth 超界钳到 1.0", outclamp[0].get("depth") == 1.0,
          "%r" % (outclamp[0].get("depth"),))
    tr_nodepth = {k: v for k, v in tr.items() if k != "depth"}
    outnone = VM._sanitize_tracks([tr_nodepth], None)  # 无 depth 不凭空写
    check("无 depth 时不写键", "depth" not in outnone[0])

    print()
    print("=" * 76)
    print("③ sanitize_project 往返后 setFocus 与 depth 都在")
    print("=" * 76)
    proj = {
        "type": "video_edit", "version": 1, "width": 1920, "height": 1080,
        "fps": 30.0,
        "tracks": [tr, tr2],
        "dialogue": [],
        "effects": raw[:2],
    }
    p2 = VM.sanitize_project(proj)
    f = [e for e in (p2.get("effects") or [])
         if "setFocus" in str(e.get("cmd") or "")]
    check("sanitize_project 后 setFocus 还在", len(f) == 2, "%d 条" % len(f))
    check("sanitize_project 后 depth 还在",
          p2["tracks"][0].get("depth") == 0.0
          and p2["tracks"][1].get("depth") == 0.9,
          "%r" % ([t.get("depth") for t in p2["tracks"]],))
    # 再 sanitize 一次（二次往返）也不丢
    p3 = VM.sanitize_project(p2)
    f3 = [e for e in (p3.get("effects") or [])
          if "setFocus" in str(e.get("cmd") or "")]
    check("二次往返 setFocus 仍在", len(f3) == 2, "%d 条" % len(f3))
    check("二次往返 depth 仍在",
          p3["tracks"][0].get("depth") == 0.0
          and p3["tracks"][1].get("depth") == 0.9)

    print()
    if FAILS:
        print("失败 %d 项:" % len(FAILS))
        for x in FAILS:
            print("  - " + x)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())