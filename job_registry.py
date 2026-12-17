# -*- coding: utf-8 -*-
"""job_registry.py —— 长任务统一登记与查询（P2：job.list / job.logs）。

## 存在的问题

现在查长任务状态只能靠 `export.progress`，而它只覆盖**一种**任务：

```
export.run      写 video_export 的进度快照   -> export.progress 能查
export.parallel 写同一个快照（stage=parallel）-> 也能查，但和上面混在一起
voice.batch     完全没有进度查询             -> 只能等它返回
preview.range   同步执行，阻塞到跑完          -> 没有"任务"概念
```

Agent 想知道「我现在有几个任务在跑、各到哪了、有没有失败的」，
没有任何入口。

## 设计

### 登记表

```python
JOBS = {
    "job_id": {
        "id":       "job-xxxx",
        "kind":     "export" | "export_parallel" | "voice_batch" | ...,
        "label":    人话描述,
        "started":  时间戳,
        "finished": 0 表示还在跑,
        "ok":       None / True / False,
        "msg":      结局说明,
        "progress": {"done": 0, "total": 0, "pct": 0.0, "stage": ""},
        "log":      [(ts, level, text), ...]   有上限
    }
}
```

### 为什么自己维护一份，不直接读 video_export 的进度快照

因为那个快照**只存一个任务**（后启的覆盖先启的）。实测过：
同时跑 export.parallel + voice.batch 时，前者把后者的状态冲掉。

登记表按 job_id 分开存，互不覆盖。

### 与既有进度快照的关系

不改变既有快照的行为（`export.progress` 命令继续工作）。
登记表是**额外**的一层，把各任务的进度汇到一处。
两边由各自的调用点同时更新。

### 日志上限

每个任务保留最近 `LOG_MAX` 条。长任务（109 句语音批量）会刷几千条，
全留会吃内存。

## 线程安全

所有写操作加锁。查询返回**深拷贝**，避免调用方拿到正在变的 dict。
"""
import copy
import os
import sys
import threading
import time
import uuid

#: 每个任务保留的日志条数上限
LOG_MAX = 400
#: 已完成任务保留条数（防止无限增长）
KEEP_DONE = 40

_LOCK = threading.RLock()
JOBS = {}

KIND_LABELS = {
    "export": "视频导出",
    "export_parallel": "并行导出",
    "voice_batch": "语音批量合成",
    "voice_synth": "语音合成",
    "webgal_export": "WebGAL 导出",
    "runtime_import": "运行时导入",
    "preview_range": "区间预览",
    "repair": "工程修复",
}


def _now():
    return time.time()


def new_id(kind="job"):
    return "%s-%s" % (str(kind or "job")[:12], uuid.uuid4().hex[:8])


def start(kind, label="", total=0, job_id=None, meta=None):
    """登记一个刚开始的任务 -> job_id。"""
    jid = job_id or new_id(kind)
    with _LOCK:
        JOBS[jid] = {
            "id": jid,
            "kind": str(kind or ""),
            "kind_label": KIND_LABELS.get(str(kind or ""), str(kind or "")),
            "label": str(label or ""),
            "started": _now(),
            "finished": 0.0,
            "ok": None,
            "msg": "",
            "progress": {"done": 0, "total": max(0, int(total or 0)),
                         "pct": 0.0, "stage": ""},
            # P3-10：running / done / failed
            "status": "running",
            "log": [],
            "meta": dict(meta or {}),
        }
        _prune()
        return jid


def update(job_id, done=None, total=None, stage=None, label=None):
    """更新进度。不存在的 job_id 静默忽略（任务可能已被清理）。"""
    if not job_id:
        return
    with _LOCK:
        j = JOBS.get(str(job_id))
        if not j or j["finished"]:
            return
        p = j["progress"]
        if done is not None:
            try:
                p["done"] = max(0, int(done))
            except (TypeError, ValueError):
                pass
        if total is not None:
            try:
                p["total"] = max(0, int(total))
            except (TypeError, ValueError):
                pass
        if stage is not None:
            p["stage"] = str(stage)
        if label is not None:
            j["label"] = str(label)
        t = p["total"]
        p["pct"] = round(100.0 * p["done"] / t, 2) if t > 0 else 0.0


def log(job_id, text, level="info"):
    """给任务追加一条日志。"""
    if not job_id:
        return
    with _LOCK:
        j = JOBS.get(str(job_id))
        if not j:
            return
        j["log"].append([round(_now(), 3), str(level or "info"),
                         str(text or "")[:800]])
        if len(j["log"]) > LOG_MAX:
            del j["log"][:len(j["log"]) - LOG_MAX]


def finish(job_id, ok=True, msg=""):
    """标记任务结束。"""
    if not job_id:
        return
    with _LOCK:
        j = JOBS.get(str(job_id))
        if not j or j["finished"]:
            return
        j["finished"] = _now()
        j["ok"] = bool(ok)
        j["msg"] = str(msg or "")
        # ★ P3-10：明确写终态。
        #
        # 原来只写 finished/ok，`progress.stage` 可能还停在 "composing"。
        # Agent 靠 status 判断终态时永远判不到（实测导出完成后连续
        # 轮询 8 分钟 stage 一直是 composing）。
        j["status"] = "done" if ok else "failed"
        # 收尾时把进度补到 100%（成功的话）
        if ok:
            p = j["progress"]
            if p["total"] > 0:
                p["done"] = p["total"]
                p["pct"] = 100.0
            if not p["stage"]:
                p["stage"] = "done"
        else:
            if not j["progress"]["stage"]:
                j["progress"]["stage"] = "failed"


def _prune():
    """清掉过多的已完成任务（调用方已持锁）。"""
    done = [(jid, j) for jid, j in JOBS.items() if j["finished"]]
    if len(done) <= KEEP_DONE:
        return
    done.sort(key=lambda kv: kv[1]["finished"])
    for jid, _j in done[:len(done) - KEEP_DONE]:
        JOBS.pop(jid, None)


def get(job_id):
    """查一个任务（深拷贝）。"""
    with _LOCK:
        j = JOBS.get(str(job_id or ""))
        jj = copy.deepcopy(j) if j else None
    if jj is not None:
        _merge_live(jj)
    return jj


def list_jobs(kind=None, active_only=False, limit=50):
    """列任务（深拷贝），按开始时间倒序。

    参数：
        kind        只看某类（"export" / "voice_batch" ...）
        active_only 只看还在跑的
        limit       最多几个
    """
    # ★ r8 审计：**深拷贝必须在锁内**。
    #
    # 原实现只在锁内取 `list(JOBS.values())`，随后释放锁再逐个 deepcopy。
    # 期间后台线程可能 update()/log()/finish() 改这些对象 ——
    # 可能出现不一致快照，极端情况下深拷贝撞上并发修改。
    #
    # 现在：过滤 + 深拷贝都在锁内做完，锁外只对**独立副本**做
    # 排序和实时进度合并。
    cap = max(1, int(limit or 50))
    with _LOCK:
        picked = []
        for j in JOBS.values():
            if kind and j.get("kind") != kind:
                continue
            if active_only and j.get("finished"):
                continue
            picked.append(j)
        picked.sort(key=lambda j: j.get("started") or 0, reverse=True)
        out = [copy.deepcopy(j) for j in picked[:cap]]
    for jj in out:
        _merge_live(jj)
    return out


def _merge_live(job):
    """对**单进程导出**任务，从 video_export 的进度快照拉一次实时进度。

    ## 为什么只对 export 类型做

    `export.parallel` 自己就在逐帧 `update()`（进度是准的）。
    `export.run`（单进程）是异步起 QThread，进度在
    `video_export.export_progress()` 那个快照里，登记表拿不到。

    ## 为什么不用轮询线程

    轮询线程要管理生命周期（何时停、崩溃谁清理），会漏。
    而那个快照本来就是**随时可读**的 —— 查询时拉一次最省，
    也不会泄漏线程。代价是「不查就没有新数据」，但查的时候一定是新的。

    只更新 progress 字段，不动 started/finished（那是登记表的职责）。
    """
    if not isinstance(job, dict):
        return
    if job.get("kind") not in ("export",):
        return
    if job.get("finished"):
        return
    try:
        import video_export as VE
        snap = VE.export_progress() or {}
    except Exception:
        return
    if not isinstance(snap, dict) or not snap:
        return
    # 快照属于别的导出（路径不同）-> 别乱套
    #
    # ★ 实测踩到的 bug：约定「p0 为空就不比对」是错的 ——
    # 手动 `start("export", ...)` 建的任务没有 meta.path，于是
    # 任何一条 export 任务都会拉到**同一个** video_export 快照，
    # 三条任务的进度全变成同一个数（实测 10 -> 240）。
    #
    # 现在改成：**必须两边都有 path 且文件名一致** 才合并。
    # 没有 path 的任务（如纯程序化的 Job()）不合并 —— 宁可显示 0，
    # 也不要张冠李戴。
    # ★ r8 审计：**必须比较规范化后的完整路径**，不能只比 basename。
    #
    # 只比文件名时，`D:/episodeA/output/final.mp4` 和
    # `D:/episodeB/output/final.mp4` 会被判成同一个任务 ——
    # 两个导出并行时进度会互相串。
    p0 = str((job.get("meta") or {}).get("path") or "")
    p1 = str(snap.get("path") or "")
    if not p0 or not p1:
        return

    def _norm(x):
        try:
            return os.path.normcase(os.path.normpath(os.path.abspath(x)))
        except Exception:
            return os.path.normcase(os.path.normpath(str(x)))

    if _norm(p0) != _norm(p1):
        return
    pr = job.setdefault("progress", {})
    for k in ("done", "total", "pct", "stage"):
        v = snap.get("frames_done") if k == "done" else (
            snap.get("frames_total") if k == "total" else snap.get(k))
        if v is not None:
            pr[k] = v
    # ★ 重算百分比：快照里的 pct 是它自己按另一种口径算的
    # （实测 done=660/total=1200 却 pct=0.0，因为那边用的是
    #  "本次写入帧数 / 全片帧数" 的另一组字段）。
    # 统一按 done/total 重算，两边口径才对得上。
    try:
        _d = float(pr.get("done") or 0)
        _t = float(pr.get("total") or 0)
        pr["pct"] = round(100.0 * _d / _t, 2) if _t > 0 else 0.0
    except (TypeError, ValueError):
        pass
    # 快照自己说结束了 -> 同步收尾
    if snap.get("completed"):
        job["finished"] = job.get("finished") or _now()
        job["ok"] = snap.get("ok")
        job["msg"] = str(snap.get("msg") or "")
        # P3-10：从快照同步终态时也要写 status，否则 status 停在 running
        job["status"] = "done" if snap.get("ok") else "failed"
        if job.get("ok") and (pr.get("total") or 0) > 0:
            pr["done"] = pr["total"]
            pr["pct"] = 100.0


def summary():
    """一句话概览：几个在跑、几个失败。"""
    with _LOCK:
        items = list(JOBS.values())
    act = [j for j in items if not j.get("finished")]
    bad = [j for j in items if j.get("finished") and j.get("ok") is False]
    done = [j for j in items if j.get("finished") and j.get("ok")]
    if not items:
        return "没有任务记录"
    bits = []
    if act:
        bits.append("%d 个进行中" % len(act))
    if done:
        bits.append("%d 个已完成" % len(done))
    if bad:
        bits.append("%d 个失败" % len(bad))
    return "，".join(bits)


def clear_finished():
    """清掉所有已完成任务（调试/长会话用）。"""
    with _LOCK:
        for jid in [k for k, v in JOBS.items() if v["finished"]]:
            JOBS.pop(jid, None)


# ══════════════════════════════════════════════════════════════════
#  便捷：对一个既有任务做上下文管理
# ══════════════════════════════════════════════════════════════════

class Job(object):
    """with 用法：

        with Job("export", "7话 720p") as j:
            j.update(done=100, total=900)
            j.log("开始写帧")
        # 异常 -> 自动 finish(ok=False)；正常 -> finish(ok=True)
    """

    def __init__(self, kind, label="", total=0, job_id=None, meta=None):
        self.id = start(kind, label, total, job_id, meta)
        self._err = None

    def update(self, done=None, total=None, stage=None, label=None):
        update(self.id, done, total, stage, label)

    def log(self, text, level="info"):
        log(self.id, text, level)

    def finish(self, ok=True, msg=""):
        finish(self.id, ok, msg)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            finish(self.id, False, "%s: %s" % (exc_type.__name__, exc))
        else:
            finish(self.id, True, "")
        return False
