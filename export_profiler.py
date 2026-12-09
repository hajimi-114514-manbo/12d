# -*- coding: utf-8 -*-
"""导出性能埋点（P0，纯统计，不改任何算法）。

== 设计目标（GPT 建议）==

现在缺的不是更多猜测，而是「时间到底消耗在哪一层」的数据。
本模块只做一件事：**在关键路径上打时间戳，内存聚合，导出结束输出报告。**

== 硬性要求 ==

1. **不改变画面输出** —— 只是读时钟、累加数字，不碰任何像素/时序逻辑
2. **开销可忽略** —— 默认关闭；开启后也只做 `perf_counter()` + 一次字典累加
3. **不逐帧写文件** —— 全部留在内存 list，`flush()` 时才聚合输出一行
4. **每 300 帧 flush 一次** —— 长片也只产生有限记录

== 统计的维度 ==

每个指标记录：count / avg / p50 / p95 / max（毫秒）

    pump.wait        请求入队到 _serve 开始的等待
    pump.serve       _serve 总耗时（一次 L2D 渲染）
    pump.qdepth      入队时的队列深度
    render.total     render_animated 总耗时
    render.js        其中 JS 往返（seek 命令）
    render.grab      其中抓图（toDataURL + 解码）
    compose.bg       背景层
    compose.fig      立绘层
    compose.fx       滤镜（含在内层线程）
    compose.sub      字幕
    frame.wait       window.popleft().result() 的等待（队头阻塞）
    enc.wait         _wait_one() 等待编码完成

== 开关 ==

    set MUPPET_EXPORT_PROFILE=1
    set MUPPET_EXPORT_PROFILE=D:\\scripts\\temp\\profile.jsonl

未设环境变量时，所有 record_* 立即 return（一次 env 查表 + 一次 bool）。
"""
import os

_ENABLED = None          # None = 未探测；True/False = 已缓存
_BUCKETS = {}            # name -> list[float]（毫秒）
_COUNTERS = {}           # name -> int（用于 qdepth 这类非耗时）
_FRAME_IDX = 0
_FLUSH_EVERY = 300
_OUT_PATH = ""
_OUT_LINES = 0
_FINALIZED = False


def enabled():
    """是否开启埋点（结果缓存，避免热路径反复查 env）。"""
    global _ENABLED
    if _ENABLED is None:
        v = str(os.environ.get("MUPPET_EXPORT_PROFILE", "")).strip()
        _ENABLED = bool(v)
    return _ENABLED


def out_path():
    global _OUT_PATH
    if _OUT_PATH:
        return _OUT_PATH
    v = str(os.environ.get("MUPPET_EXPORT_PROFILE", "")).strip()
    if v and v.lower() not in ("1", "true", "yes", "on"):
        _OUT_PATH = v
    else:
        _OUT_PATH = os.path.join(os.environ.get("TEMP") or ".",
                                 "muppet_export_profile.jsonl")
    return _OUT_PATH


def record(name, ms):
    """记录一次耗时（毫秒）。开销：一次 perf_counter 已由调用方做，
    这里只做一次 list.append。"""
    if not enabled():
        return
    try:
        b = _BUCKETS.get(name)
        if b is None:
            b = _BUCKETS[name] = []
        b.append(float(ms))
    except Exception:
        pass


def count(name, n=1):
    """记录一个计数（如队列深度、请求数）。"""
    if not enabled():
        return
    try:
        _COUNTERS[name] = _COUNTERS.get(name, 0) + int(n)
    except Exception:
        pass


def observe(name, value):
    """记录一个瞬时值（如队列深度），与耗时分开统计。"""
    if not enabled():
        return
    try:
        b = _BUCKETS.get(name)
        if b is None:
            b = _BUCKETS[name] = []
        b.append(float(value))
    except Exception:
        pass


def tick_frame():
    """每帧调一次（或每完成一帧）。到 300 帧自动 flush。"""
    global _FRAME_IDX
    if not enabled():
        return
    _FRAME_IDX += 1
    if _FRAME_IDX % _FLUSH_EVERY == 0:
        flush(tag="frames=%d" % _FRAME_IDX)


def _pct(sorted_vals, q):
    if not sorted_vals:
        return 0.0
    i = min(len(sorted_vals) - 1, int(len(sorted_vals) * q))
    return sorted_vals[i]


def _rss_mb():
    """当前进程 RSS（MB）；取不到返回 -1。"""
    try:
        # 1) psutil（可能没装）
        try:
            import psutil
            return round(psutil.Process().memory_info().rss / 1048576.0, 1)
        except Exception:
            pass
        # 2) Windows: ctypes GetProcessMemoryInfo
        import ctypes
        import ctypes.wintypes as wt

        class _PMC(ctypes.Structure):
            _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        k32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        h = k32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return round(pmc.WorkingSetSize / 1048576.0, 1)
    except Exception:
        pass
    return -1.0


def uss_mb():
    """当前进程 USS（MB）；取不到返回 -1。

    v3.9.5（GPT 审查 `木偶-60秒复验推翻旧结论.md` 第四点要求）：

        「如果 USS 也持续增长，且没有稳定平台，就应该作为内存泄漏或
          缓存失控问题处理。如果 RSS 增长但 USS 稳定，则更可能是
          共享内存或分配器保留。」

    这就是 RSS 与 USS 的区别：
        RSS  包含与其他进程共享的页（Chromium 多进程共享 DLL/资源）
        USS  只算本进程独占的页 -> 真正反映「本进程自己占了多少」

    取法：Windows 上 psutil 的 memory_full_info().uss 最准；
    没 psutil 时用 GetProcessMemoryInfo 的 PrivateUsage（近似 USS）。
    """
    try:
        try:
            import psutil
            mi = psutil.Process().memory_full_info()
            _u = getattr(mi, "uss", None)
            if _u:
                return round(_u / 1048576.0, 1)
        except Exception:
            pass
        import ctypes
        import ctypes.wintypes as wt

        class _PMC(ctypes.Structure):
            _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t),
                        ("PrivateUsage", ctypes.c_size_t)]
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        k32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        h = k32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return round(pmc.PrivateUsage / 1048576.0, 1)
    except Exception:
        pass
    return -1.0


def snapshot():
    """当前累计的统计（不落盘，测试/调试用）。"""
    out = {}
    for name, vals in _BUCKETS.items():
        if not vals:
            continue
        s = sorted(vals)
        out[name] = {
            "n": len(s),
            "avg": round(sum(s) / len(s), 3),
            "p50": round(_pct(s, 0.50), 3),
            "p95": round(_pct(s, 0.95), 3),
            "max": round(s[-1], 3),
        }
    if _COUNTERS:
        out["_counters"] = dict(_COUNTERS)
    return out


def _format_line(tag, snap, rss, uss=-1.0):
    """一行 JSON（jsonl 便于后期用 python/pandas 分析）。

    v3.9.5：加 uss_mb。GPT 要求同时看 RSS 与 USS ——
    RSS 涨而 USS 稳 = 共享页/分配器保留；两者都涨 = 真正的本进程增长。
    """
    import json
    rec = {"tag": tag, "rss_mb": rss, "uss_mb": uss, "stats": snap}
    return json.dumps(rec, ensure_ascii=False)


def flush(tag="", clear=True):
    """把内存统计聚合成一行写盘，然后清空（保持内存恒定）。

    返回写入的行数字符串（不写盘时返回空串）。
    """
    global _OUT_LINES
    if not enabled():
        return ""
    if not _BUCKETS and not _COUNTERS:
        return ""
    try:
        snap = snapshot()
        rss = _rss_mb()
        uss = uss_mb()
        line = _format_line(tag or ("frames=%d" % _FRAME_IDX), snap, rss, uss)
    except Exception:
        return ""
    try:
        p = out_path()
        d = os.path.dirname(p)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(p, "a", encoding="utf8") as f:
            f.write(line + "\n")
        _OUT_LINES += 1
    except Exception:
        # 写不进去也别影响导出
        return ""
    if clear:
        _BUCKETS.clear()
        _COUNTERS.clear()
    return line


def finalize():
    """导出结束时调（幂等）。flush 剩余 + 打一行汇总到 stdout。"""
    global _FINALIZED
    if _FINALIZED or not enabled():
        return
    _FINALIZED = True
    line = flush(tag="final frames=%d" % _FRAME_IDX, clear=True)
    if line:
        try:
            import json
            rec = json.loads(line)
            st = rec.get("stats") or {}
            print("[profile] 导出性能画像已写入 %s（共 %d 行）"
                  % (out_path(), _OUT_LINES))
            print("[profile] RSS %.1f MB  USS %.1f MB"
                  % (rec.get("rss_mb", -1), rec.get("uss_mb", -1)))
            # v3.9.3：指标名按 GPT 审查后的新口径重排。
            # A 段（取帧，含 L2D pump 等待）：render.src_fig / render.src_bg
            # B 段（贴图+滤镜，任务体内实测）：compose.fig_exec / compose.bg_exec
            # C 段（最终合成）：compose.sub + frame.wait 之外的合成
            # 另附 grab 细项（seek/grab 是 A 段内部拆分）
            for k in ("pump.wait", "pump.serve", "render.total",
                      "render.seek", "render.grab",
                      "render.src_fig", "render.src_bg",
                      "compose.fig_exec", "compose.bg_exec",
                      "compose.wait_both", "compose.sub",
                      "frame.wait", "enc.wait"):
                v = st.get(k)
                if v:
                    print("[profile]   %-16s n=%-5d avg=%7.2f p50=%7.2f "
                          "p95=%7.2f max=%8.2f ms"
                          % (k, v["n"], v["avg"], v["p50"],
                             v["p95"], v["max"]))
            # ROI / PNG 尺寸类（GPT 第 3 点要求：判断 grab 变慢是面积还是编码）
            for k in ("render.roi_pixels", "render.png_bytes",
                      "render.out_pixels", "render.seek_calls"):
                v = st.get(k)
                if v:
                    print("[profile]   %-16s n=%-5d avg=%10.0f p95=%10.0f "
                          "max=%10.0f  (像素/字节)"
                          % (k, v["n"], v["avg"], v["p95"], v["max"]))
            # v3.9.2：计数类指标（不是耗时，不能走上面那条格式）。
            # vsrc.* 来自 VideoSource.stats（GPT 点名要的 seek/seq_reads/
            # cache_hits），render.seek_calls 是每帧 seek 往返次数。
            cnt = st.get("_counters") or {}
            if cnt:
                print("[profile] 计数指标:")
                for k in sorted(cnt):
                    print("[profile]   %-20s %d" % (k, cnt[k]))
            # qdepth 这类 observe 出来的值也打一行（看队列是否越积越多）
            qd = st.get("pump.qdepth")
            if qd:
                print("[profile]   %-14s n=%-5d avg=%7.2f p95=%7.2f max=%8.2f"
                      % ("pump.qdepth", qd["n"], qd["avg"],
                         qd["p95"], qd["max"]))
        except Exception:
            pass


def reset():
    """清空所有统计（测试用；也用于开始一次新导出）。"""
    global _FRAME_IDX, _OUT_LINES, _FINALIZED, _ENABLED
    _BUCKETS.clear()
    _COUNTERS.clear()
    _FRAME_IDX = 0
    _OUT_LINES = 0
    _FINALIZED = False
    # 不重置 _ENABLED：env 可能在测试里改，但 reset 不该缓存它
    _ENABLED = None


# ---------------- 便捷上下文管理器 ----------------
class span(object):
    """with span("name"): ... —— 自动计时并 record。

    用法：
        from export_profiler import span
        with span("pump.serve"):
            do_work()

    关闭埋点时开销 = 一次 enabled() 查缓存 + 一次分支，可忽略。
    """

    __slots__ = ("_name", "_t0")

    def __init__(self, name):
        self._name = name
        self._t0 = 0.0

    def __enter__(self):
        if enabled():
            import time
            self._t0 = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._t0:
            import time
            record(self._name, (time.perf_counter() - self._t0) * 1000.0)
        return False
