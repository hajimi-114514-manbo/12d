# -*- coding: utf-8 -*-
"""工程 id 唯一性回归（发版前必跑）。

为什么要有这一条：`video_model` 的 `find_clip` / `move_clip` / `trim_clip` /
`_clash` 都按 **clip id** 定位。一旦工程里出现两个同 id 的 clip：
  · 拖 A 却移动了 B
  · 重叠检查漏判（v3.11.13 修磁吸钳制时就是踩在这个坑上）
  · 导出/remote 用 clip id 全局定位，撞 id 会串幕

所以「clip id 全工程唯一」是硬约束（`next_clip_id` 的 docstring 明写跨幕
也不许重名）。本测试做两件事：

  ① **扫描真实工程**：`projects/*/video_project.json` 里不得有重复
     track id（幕内）、重复 clip id（全工程）、重复台词 id。
     工程目录不存在时跳过（不在开发机上也不该失败）。
  ② **验证 sanitize 的修复行为**（v3.11.15）：重复 / 空 / 与轨道同名的
     clip id 在 `sanitize_project` 读入时必须被**重排成唯一 id**，
     而不是原样保留或清成空串。

用法：
    python tests/test_project_ids.py
"""
import io
import json
import os
import sys
from collections import Counter

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import video_model as VM

fails = []


def chk(cond, msg):
    print(("  PASS " if cond else "  FAIL ") + msg)
    if not cond:
        fails.append(msg)


# ---------------------------------------------------------------- 工具
def _acts_of(proj):
    """-> [(scope_name, tracks, dialogue)]，兼容 v1 单幕 / v2 多幕。"""
    acts = proj.get("acts")
    if isinstance(acts, list) and acts:
        return [("幕 %s" % a.get("aid"),
                 a.get("tracks") or [], a.get("dialogue") or [])
                for a in acts]
    return [("顶层", proj.get("tracks") or [], proj.get("dialogue") or [])]


def audit(proj):
    """-> (问题列表, 轨数, clip 数, 台词数)"""
    issues = []
    n_tr = n_cl = n_dl = 0
    clip_ids = []
    for scope, tracks, dialogue in _acts_of(proj):
        tids = []
        for tr in tracks:
            n_tr += 1
            tids.append(tr.get("id"))
            local = []
            for c in (tr.get("clips") or []):
                n_cl += 1
                cid = c.get("id")
                local.append(cid)
                clip_ids.append((scope, tr.get("id"), cid))
            for cid, k in Counter(local).items():
                if k > 1:
                    issues.append("同轨重复 clip id：%s/%s = %r x%d"
                                  % (scope, tr.get("id"), cid, k))
            # 空 id 也是问题（无法按 id 定位）
            if any(not str(x or "") for x in local):
                issues.append("存在空 clip id：%s/%s" % (scope, tr.get("id")))
        for tid, k in Counter(tids).items():
            if k > 1:
                issues.append("幕内重复轨道 id：%s = %r x%d" % (scope, tid, k))
        for i, d in enumerate(dialogue):
            n_dl += 1
            if not isinstance(d, dict):
                issues.append("dialogue[%d] 不是 dict" % i)
        dids = [d.get("id") for d in dialogue
                if isinstance(d, dict) and d.get("id")]
        for did, k in Counter(dids).items():
            if k > 1:
                issues.append("重复台词 id：%s = %r x%d" % (scope, did, k))
    # clip id 必须全工程唯一
    for cid, k in Counter([c[2] for c in clip_ids]).items():
        if k > 1:
            where = [(s, t) for (s, t, c) in clip_ids if c == cid]
            issues.append("全工程重复 clip id：%r x%d @ %s"
                          % (cid, k, where))
    return issues, n_tr, n_cl, n_dl


# ---------------------------------------------------------------- ① 真实工程
print("=" * 70)
print("① 扫描真实工程（projects/*/video_project.json）")
print("=" * 70)

PROJDIR = os.path.join(ROOT, "projects")
scanned = 0
if not os.path.isdir(PROJDIR):
    print("  SKIP：没有 projects/ 目录")
else:
    names = sorted(n for n in os.listdir(PROJDIR)
                   if os.path.isfile(os.path.join(PROJDIR, n,
                                                  "video_project.json")))
    if not names:
        print("  SKIP：projects/ 下没有工程")
    for n in names:
        p = os.path.join(PROJDIR, n, "video_project.json")
        try:
            proj = json.load(io.open(p, encoding="utf-8-sig"))
        except Exception as e:
            chk(False, "%s 读取失败：%r" % (n, e))
            continue
        scanned += 1
        issues, n_tr, n_cl, n_dl = audit(proj)
        chk(not issues,
            "%-14s 轨 %2d / clip %4d / 台词 %3d%s"
            % (n, n_tr, n_cl, n_dl,
               "" if not issues else "   -> " + "; ".join(issues[:3])))
    print("  （共扫 %d 个工程）" % scanned)

# ---------------------------------------------------------------- ② sanitize 修复行为
print()
print("=" * 70)
print("② sanitize_project 对脏 id 的重排（v3.11.15）")
print("=" * 70)

SRC = {"kind": "image", "path": "x.png", "w": 100, "h": 100,
       "fps": 0.0, "src_dur": 0.0}
LAYOUT = {"x": 0.5, "y": 0.5, "scale": 1.0, "rot": 0.0}


def _clip(cid, start):
    return {"id": cid, "source": dict(SRC), "start": start, "src_in": 0.0,
            "dur": 2.0, "speed": 1.0, "layout": dict(LAYOUT)}


def _v1(clips):
    return {"type": VM.PROJECT_TYPE, "version": 1,
            "width": 1920, "height": 1080, "fps": 30.0,
            "tracks": [{"id": "v1", "kind": "video", "name": "视频轨 1",
                        "hidden": False, "locked": False, "clips": clips}],
            "dialogue": []}


def _ids_after(obj):
    r = VM.sanitize_project(obj)
    if r is None:
        return None
    return [c["id"] for tr in r.get("tracks") or []
            for c in (tr.get("clips") or [])]


# ②-1 唯一 id：必须原样保留（零副作用）
r = _ids_after(_v1([_clip("k1", 0), _clip("k2", 4), _clip("k3", 8)]))
chk(r == ["k1", "k2", "k3"], "唯一 id 原样保留：%s" % (r,))

# ②-2 重名：必须重排成唯一（原来原样保留两个 "c1"）
r = _ids_after(_v1([_clip("c1", 0), _clip("c1", 4)]))
chk(r is not None and len(r) == len(set(r)) and all(r),
    "重名 clip 被重排为唯一：%s" % (r,))

# ②-3 空 id：必须补号（原来是空串）
r = _ids_after(_v1([_clip("", 0), _clip("", 4)]))
chk(r is not None and all(r) and len(r) == len(set(r)),
    "空 clip id 被补号：%s" % (r,))

# ②-4 clip id 与轨道 id 同名：**不能**被当成重复（两个命名空间）
r = _ids_after(_v1([_clip("v1", 0)]))
chk(r == ["v1"], "clip id 与轨道 id 同名不被误判：%s" % (r,))

# ②-5 v2 跨幕：同名 clip 必须跨幕重排（clip id 全工程唯一）
obj = {"type": VM.PROJECT_TYPE, "version": VM.PROJECT_VERSION,
       "width": 1920, "height": 1080, "fps": 30.0,
       "acts": [
           {"aid": "a1", "name": "幕一",
            "tracks": [{"id": "v1", "kind": "video", "name": "v1",
                        "clips": [_clip("same1", 0)]}],
            "dialogue": [], "choices": [], "jumps": [], "next": None},
           {"aid": "a2", "name": "幕二",
            "tracks": [{"id": "v1", "kind": "video", "name": "v1",
                        "clips": [_clip("same1", 0)]}],
            "dialogue": [], "choices": [], "jumps": [], "next": None},
       ]}
r2 = VM.sanitize_project(obj)
allc = []
if r2 is not None:
    for a in r2.get("acts") or []:
        for tr in a.get("tracks") or []:
            for c in (tr.get("clips") or []):
                allc.append(c["id"])
chk(allc and len(allc) == len(set(allc)),
    "v2 跨幕 clip id 唯一：%s" % (allc,))

# ②-6 幂等：清洗结果再清洗一次必须完全相同
base = _v1([_clip("c1", 0), _clip("c1", 4), _clip("", 8)])
a = VM.sanitize_project(base)
b = VM.sanitize_project(json.loads(json.dumps(a))) if a else None
chk(a is not None and b is not None
    and json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True),
    "sanitize 幂等（同一输入两次结果相同）")

# ---------------------------------------------------------------- 汇总
print()
print("=" * 70)
if fails:
    print("失败 %d 项" % len(fails))
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("工程 id 唯一性检查通过")
