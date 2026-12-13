# -*- coding: utf-8 -*-
"""L2D 逐帧动画主线程渲染泵（方案 A）。

**为什么必须是"主线程泵 + 导出线程等"**：QWebEngine 的 JS 往返与渲染只能
跑在 GUI 主线程的事件循环里（在导出 QThread 里直接渲染实测死锁：
`QObject::startTimer: current thread's event dispatcher has already been
destroyed`）。v3.5.11 的方案 B 因此改成"导出前主线程预渲染每个状态一张
定格图"，代价是同一 clip 内画面不动（没有呼吸/眨眼）。

本模块把 B 升级成 A：导出线程按帧向泵**取图**，泵在主线程事件循环里
被 QTimer 驱动，逐步推进宿主页的手动时钟（stage_preview.html 的
`clockAPI.seek`）并抓一帧回来。用户拍板"动画优先"，接受导出变慢。

三条设计要点（都有实测依据）：

1. **相位网格固定，第 k 帧永远由"从 0 起走 k 步"得到**
   宿主页的 seek 只向前推进；回拖（乱序线程撞到更小的 k）才重启动作
   从 0 重走。这样一帧的像素只取决于 k，与线程到达顺序无关 => 同一次
   导出内可复现，跨次导出也复现（前提是页面步进本身确定，见
   l2d_animation_test 的确定性断言）。

2. **每 tick 有时间预算（默认 12ms）**，用完就把事件循环还给 GUI。
   一次服务多个请求比"一 tick 一请求"吞吐高得多，但独占主线程会让
   进度条/窗口失去响应，所以按预算切片。

3. **任何异常/超时都返回 None**，调用方（PuppetSource）回退到预渲染
   定格图或占位卡。导出**永不**因为渲染器卡死——宁可掉回定格。
"""
import os
import queue
import sys
import threading
import time

import numpy as np
import contextlib

_V_DIR = os.path.dirname(os.path.abspath(__file__))


# ======================= 性能埋点（v3.9.0 P0，纯统计）=======================
#
# 只统计，不改任何时序/像素逻辑。默认关闭（MUPPET_EXPORT_PROFILE 未设时零开销）。
#
# 为什么要在这里埋：GPT 指出长片 2.6~4.3 fps 与短片 10~16 fps 差 6~9 倍，
# 但现有源码里已经有多处防增长机制（帧窗口 nw*2、编码队列 nw*4、缓存字节预算），
# 不能靠猜。必须先量出「请求入队到被服务」的等待是否随导出时间增长。
#
# 统计两项：
#   pump.wait    入队 -> _serve 开始
#   pump.qdepth  入队瞬间的队列深度（看是否越积越多）
class _PumpProf(object):
    __slots__ = ("on", "_lock", "_pending")

    def __init__(self):
        self.on = False          # 由 _probe() 在首次使用时探测
        self._lock = threading.Lock()
        self._pending = {}       # id(job) -> (t_enqueue, qsize)

    def _probe(self):
        try:
            import export_profiler as _EP
            self.on = bool(_EP.enabled())
        except Exception:
            self.on = False

    def enqueue(self, jid, t0, qsize):
        """记录入队时刻与队列深度。"""
        try:
            with self._lock:
                self._pending[jid] = t0
                # 字典上限保护：异常情况下未配对的条目不会无限增长
                if len(self._pending) > 4096:
                    for k in list(self._pending)[:2048]:
                        self._pending.pop(k, None)
        except Exception:
            pass
        try:
            import export_profiler as _EP
            _EP.observe("pump.qdepth", qsize)
        except Exception:
            pass

    def served(self, jid):
        """_serve 开始时调用：算 pump.wait。"""
        try:
            with self._lock:
                t0 = self._pending.pop(jid, None)
            if t0 is None:
                return
            import export_profiler as _EP
            _EP.record("pump.wait", (time.perf_counter() - t0) * 1000.0)
        except Exception:
            pass


_PROF = _PumpProf()
_PROF._probe()

if _V_DIR not in sys.path:
    sys.path.insert(0, _V_DIR)

# 每 tick 最多占用主线程多少毫秒（超出留到下个 tick）
#
# v3.7.5 实测：孤立泵测试显示 12 -> 24ms 能让吞吐 +39%（46.5 -> 64.7 帧/秒），
# 但**真实导出里没有收益**（20s 切片交替 A/B 4 轮：中位 11.61s vs 11.79s，
# 在噪声内）。原因：孤立测试没有导出线程抢 GIL，真实导出会。
# 结论：保持原值 12ms —— 它的本意是「别让 GUI 长时间失去响应」，
# 而实测加大预算换不来速度，只会让导出期间界面更卡。
TICK_BUDGET_MS = 12.0
# 单次请求的等待上限（秒）：超时 -> None -> 调用方回落定格
REQUEST_TIMEOUT = 45.0
# 饥饿检查节拍：等这么久都没看到一次 timer tick，就判定主线程被调用方
# 占住（泵永远不会服务），本轮导出后续帧直接回落定格，见 request 注释
STARVE_CHECK_S = 3.0
# 每道（lane）保留的已渲染帧数：并行导出线程的时间窗 ≈2×workers 帧，
# 缓存住这一段就能纯命中，不必回退重启重走。
RING_KEEP = 12


def _qt_app():
    try:
        from PySide6.QtWidgets import QApplication
        return QApplication.instance()
    except Exception:
        return None


class _Job(object):
    """一次取图请求（导出线程 -> 主线程）。

    v3.8.7 修复（**并发渲染错帧**，2026-12-03 实测）：
      原来只存 (lane, k)，`_serve` 用 lane 上的**当前** motion/expression/lip
      去渲染。但导出侧一次提交 workers×2 个未来帧（4 线程 -> 8 帧），这些
      请求会**排队**；排队期间 lane 的字段已被后续 clip 改写 ——
      于是「旧 clip 的 k」被「新 clip 的动作」渲染，产出一帧错动作画面。

      实测证据（197.0~203.5s，覆盖 200.14s 的 c24_s0 -> c24_s1_h0 切换）：
        · 页面 __poseArm 被调用 workers=1 时 4 次、workers=4 时 **12 次**
          （同一次动作切换被重复下发，每次都会重拍姿态快照）
        · 结果：一次 12 帧的平滑插值被拆成多段互相打断的插值，
          峰值参数差从 19.78 涨到 30.00（+52%）
        · 成品表现：切换那帧的帧差 3.558（中位 0.339，10.5 倍），
          workers=1 只有 0.741（2.0 倍）—— 即「动作切换顿跳」

      修法：请求入队时把状态**快照**进 job，`_serve` 只认快照，
      不再读 lane 的可变字段。这样无论排队多久、谁来改 lane，渲染结果都
      严格对应请求发起时刻的意图。
    """
    __slots__ = ("lane", "k", "dt", "done", "img", "err",
                 "motion", "expression", "lip", "lip_gain", "lip_tag",
                 "wants_switch")

    def __init__(self, lane, k, motion=None, expression=None, lip=None,
                 lip_gain=1.0, lip_tag=""):
        self.lane = lane
        self.k = k
        self.dt = 1000.0 / 30.0
        self.done = threading.Event()
        self.img = None
        self.err = ""
        # 请求时刻的状态快照（见类注释：不能用 lane 的可变字段）
        self.motion = motion
        self.expression = expression
        self.lip = lip
        self.lip_gain = float(lip_gain or 1.0)
        self.lip_tag = str(lip_tag or "")
        # 该 job 是否负责「发起 FORCE 动作切换」。
        # 由 request() 按「本 k 是否落在该动作的起始步」一次性判定 ——
        # 绝不能让多个排队 job 各自去读共享的 lane.motion_changed 布尔量，
        # 否则同一次切换会被下发 N 次（N = 并发窗口大小）。
        self.wants_switch = False


class Lane(object):
    """一路立绘（模型 + motion + expression 的组合）。

    head = 页面里该 slot 当前已推进到第几步；ring = k -> 图（近若干帧）。
    """

    def __init__(self, key, path, ref, motion, expression, mid,
                 lip=None, lip_gain=1.0, lip_tag=""):
        self.key = key                    # (normpath(model).lower(), motion, expression)
        self.path = path                  # **原始**路径（注册要用大小写原样，别用键里的小写）
        self.ref = ref
        self.motion = motion
        self.expression = expression
        self.mid = mid                    # 宿主页 slot id
        self.head = 0                     # 页面侧已推进到的步号
        self.grid = None                  # 生效的 dt_ms（网格变了必须从头走）
        self.roi = None                   # 固定裁剪框 (x,y,w,h) 画布坐标；
                                          # 首帧算出后整段沿用（省 5ms/帧 +
                                          # 消除 bbox 逐帧抖动）
        # v3.6.4 口型：**按帧变化的序列**，不能进 key（进了会让同一条 lane
        # 每帧都算"换了状态"、每帧重载模型）。所以单独挂在这里，渲染时按
        # k 取第 k 个值传下去。
        self.lip = lip                    # list[float] | None
        self.lip_gain = float(lip_gain or 1.0)
        self.lip_sent = None              # 已下发过的 lip 表指纹（省重复下传）
        # v3.7.3：表标签 = 该表所属 clip 的标识。同一条 lane 会被**同一立绘
        # 的多个 clip** 复用，而相邻台词的表可能等长同值（纯静音段就是全 0），
        # 只比序列判断不出"换台词了"。tag 变即视为换表，由渲染层强制重发。
        self.lip_tag = str(lip_tag or "")
        self.lip_ver = 0                  # 表版本：每换一次 +1（ring 据此作废）
        self.ring = {}                    # k -> ndarray
        self.order = []                   # ring 的插入序（做 FIFO 淘汰）
        self.last_err = ""
        self.renders = 0
        self.restarts = 0
        # **动作连续性**：request 检测到 motion 变化时置 True，
        # render_animated 读到后用 FORCE 切换（不重置相位、不重新加载模型）。
        self.motion_changed = False


class L2DAnimPump(object):
    """导出逐帧取图的主线程泵（进程级单例，见 `pump()`）。

    **所有权约定（关键）**：`start/stop/configure` 只能在 **GUI 主线程**
    调（QTimer 必须活在有事件循环的主线程；VideoExportWorker.run() 跑在
    QThread 里，那里既没有事件循环、也不能建 timer——v3.5.11 的
    `QObject::startTimer: 事件分发器已销毁` 死锁就是这么来的）。
    导出线程只调 `request()`，它只做入队 + 等 Event，不碰 Qt 对象。
    """

    def __init__(self):
        self._q = queue.Queue()
        self._lock = threading.RLock()
        self._lanes = {}
        self._timer = None
        self._busy = False
        self._renderer = None
        self._avail = None                # None=未探测, True/False
        self._unavailable_reason = ""
        self._active = False              # 有导出在跑才启 timer
        self._beats = 0                   # timer 心跳计数（饥饿检测用）
        self._starved = False             # 本轮泵饿死 -> 后续直接回落定格
        # v3.8.6：硬故障标记。泵饿死/渲染后端不可用时置位，
        # 导出层据此判断「这批帧是不是定格废片」（不再是靠猜 stats）。
        self._fatal = False
        self._fatal_reason = ""
        self.enabled = False              # 本轮导出是否走逐帧动画
        self.fps = 30.0                   # 相位网格 = 导出帧率
        self.ring_keep = RING_KEEP        # 每道缓存帧数（configure 按线程数放大）
        self.stats = {"requests": 0, "served": 0, "ring_hit": 0,
                      "restarted": 0, "failed": 0, "timeouts": 0,
                      "skipped": 0, "frames": 0}

    # ---------------- 配置（主线程） ----------------
    def configure(self, enabled, fps=30.0, workers=1):
        """本轮导出的模式、网格与线程数。enabled=False 时 request 直接返回
        None（调用方回落定格图），连入队都不做。

        ring 容量按线程数放大：并行导出是 FIFO 取任务、乱序完成，同一道
        的请求 k 大致递增但会小幅来回跳（窗口 ≈2×workers 帧）。ring 盖不住
        就要回拖重载（~0.7s/次，且画面只能靠重载保持可复现），所以宁可
        多留几帧。"""
        self.enabled = bool(enabled)
        try:
            f = float(fps)
        except (TypeError, ValueError):
            f = 30.0
        self.fps = min(120.0, max(1.0, f))
        try:
            nw = max(1, int(workers))
        except (TypeError, ValueError):
            nw = 1
        self.ring_keep = max(RING_KEEP, 4 * nw)
        return self.enabled

    def set_render_size(self, w, h):
        """通知泵「本轮导出的实际输出尺寸」（v3.11.2）。

        为什么需要：L2D 渲染尺寸原来固定 1920x1080，
        而导出常是 960x540（preview_scale=0.5）—— 多算 4 倍像素再缩小。
        实测 renderFrame 10.88 -> 4.30 ms（2.5x）。

        只记下来，下次取渲染器时生效（不立刻重建，避免在错误时机动资源）。
        导出 run() 里算出 W/H 后调本方法。
        """
        try:
            w = int(w)
            h = int(h)
        except (TypeError, ValueError):
            return False
        if w <= 0 or h <= 0:
            return False
        old = getattr(self, 'render_size', None)
        self.render_size = (w, h)
        # ★ 关键：清掉 pump 缓存的旧渲染器，否则它继续用老尺寸
        #   （实测：set_render_size 后 pm._renderer 仍是 1920x1080 的实例，
        #     shared_renderer 虽然会重建，但 pump 手里还是旧的引用）
        if old != (w, h) and self._renderer is not None:
            cur = getattr(self._renderer, 'size', None)
            if cur is None or tuple(cur) != (w, h):
                with __import__('contextlib').suppress(Exception):
                    self._renderer.close()
                self._renderer = None
        return True

    def _renderer_size(self):
        """取渲染尺寸：优先 set_render_size 设的，否则用 DEFAULT。"""
        sz = getattr(self, "render_size", None)
        if sz:
            return sz
        try:
            import l2d_renderer as _LR
            return getattr(_LR, "DEFAULT_SIZE", None)
        except Exception:
            return None

    # ---------------- 可用性 ----------------
    def available(self):
        """泵能不能用：要有 QApplication + runtime 就绪。不建窗口。"""
        if self._avail is not None:
            return self._avail
        ok = False
        why = ""
        if _qt_app() is None:
            why = "无 QApplication（非 GUI 进程）"
        else:
            try:
                import l2d_renderer as LR
                rd = LR.shared_renderer(self._renderer_size())
                if rd is None:
                    why = "渲染器创建失败"
                elif not rd.ready():
                    why = "runtime/live2d SDK 未就绪"
                else:
                    self._renderer = rd
                    ok = True
            except Exception as e:
                why = repr(e)
        self._avail = ok
        self._unavailable_reason = why
        return ok

    def reason(self):
        self.available()
        return self._unavailable_reason

    # ---------------- 生命周期 ----------------
    def start(self):
        """导出开始时调用（主线程）。装/启 QTimer。"""
        if not self.available():
            return False
        try:
            from PySide6.QtCore import QTimer
        except Exception:
            return False
        with self._lock:
            self._active = True
            self._starved = False      # 每轮导出重新判定，别带上轮的结论
            self._fatal = False        # v3.8.6：同上，硬故障标记也不能带过来
            self._fatal_reason = ""
            self._beats = 0
            self.stats = {"requests": 0, "served": 0, "ring_hit": 0,
                          "restarted": 0, "failed": 0, "timeouts": 0,
                          "skipped": 0, "starved": 0, "frames": 0}
            if self._renderer is not None and hasattr(self._renderer, "_reloads"):
                self._renderer._reloads = 0
            if self._timer is None:
                t = QTimer()
                t.setInterval(1)              # 1ms：预算内连续服务，超预算让位
                t.timeout.connect(self._tick)
                self._timer = t
            self._timer.start()
            try:
                self._renderer.set_manual(True)
                # 重载计数按"本轮导出"统计：它是累计值，不清零的话第二轮
                # 导出会带着上一轮的次数，测试里"零重载"的断言就失真了
                if hasattr(self._renderer, "_reloads"):
                    self._renderer._reloads = 0
            except Exception as e:
                self._unavailable_reason = "set_manual: %r" % (e,)
        return True

    def stop(self):
        """导出结束时调用（主线程）：停 timer，把页面交回墙上时钟。"""
        with self._lock:
            self._active = False
            if self._timer is not None:
                with contextlib.suppress(Exception): self._timer.stop()
            rd = self._renderer
        # 退出手动模式（预览/下次导出都从干净状态开始）
        if rd is not None:
            with contextlib.suppress(Exception): rd.set_manual(False)
        self._drop_all("导出结束")

    def abort(self):
        """取消导出：唤醒所有等待中的线程（不等 timer 慢慢清队列）。

        导出线程是 `job.done.wait(timeout)` 阻塞的，不叫醒它们就要空等
        45 秒才能退出——取消按钮会像卡死一样。"""
        while True:
            try:
                job = self._q.get_nowait()
            except queue.Empty:
                break
            job.err = "已取消"
            if not job.done.is_set():
                job.done.set()
        with self._lock:
            for ln in self._lanes.values():
                ln.ring.clear()
                ln.order.clear()
                ln.head = 0
                ln.grid = None

    # ---------------- 请求方（导出线程） ----------------
    @staticmethod
    def state_key(model_path, motion, expression):
        """与 l2d_prefetch 同口径的状态键（归一化小写路径，防重复渲染）。

        **动作连续性修复**：key 只按 model_path，不再包含 motion/expression。
        原来 motion 变了就换 lane、从 k=0 重走，导致导出时动作切换永远从头
        播放（预览已修，导出漏了）。现在同一模型只保留一条 lane，motion
        变化在 lane 内通过 FORCE 切换（见 request / render_animated）。
        """
        p = os.path.normpath(str(model_path or "")).lower()
        return (p,)

    def _bump(self, name, n=1):
        """计数器（多线程自增，走同一把锁；纯诊断用，丢了几个不影响正确性）。"""
        with self._lock:
            self.stats[name] = self.stats.get(name, 0) + n

    def k_for(self, t_local):
        """素材内时间 -> 相位步号（网格 = 1/self.fps 秒）。"""
        try:
            return max(0, int(round(float(t_local) * self.fps)))
        except (TypeError, ValueError):
            return 0

    # ══════════════════════════════════════════════════════
    #  Node 后端直调快速通道（v3.11.2）
    # ══════════════════════════════════════════════════════
    #
    # 背景：pump 是「单队列 + Qt 主线程单消费者」，渲染硬串行。
    # 实测 workers=4 时 90% 时间卡在这里。
    #
    # 但 Node 后端没有 Qt 依赖 —— 它的 render_animated 是纯阻塞 IO，
    # 调用方线程直接调即可。同模型有 RLock 保护，不同模型本来就是
    # 独立进程（ModelPool）。
    #
    # 所以：Node 后端可以完全绕开队列，让 N 个 worker 线程各自直调。

    def _bypass_ok(self):
        """当前是否允许走直调快速通道。

        三个条件全满足才开：
          ① 后端是 node（TWE 有 Qt 主线程硬约束，绝不能绕）
          ② MUPPET_L2D_BYPASS 未显式关闭（默认开）
          ③ 渲染器实例可用

        每次调用都重算（不做缓存）：后端可能在运行中切换，
        而这三个判断合计只有几次属性访问 + 一次 environ.get。
        """
        import os as _os
        try:
            v = str(_os.environ.get("MUPPET_L2D_BYPASS", "1")
                    or "1").strip().lower()
            if v in ("0", "off", "false", "no"):
                return False
            # 后端判定：查 l2d_renderer 的分派结果
            import l2d_renderer as _LR
            if str(getattr(_LR, "L2D_BACKEND", "") or "") not in (
                    "node", "auto"):
                return False
            # auto 模式下还要确认真有 Node 渲染器（不是回退到 TWE）
            if str(getattr(_LR, "L2D_BACKEND", "")) == "auto":
                if not getattr(_LR, "_node_available", lambda: False)():
                    return False
            rd = self._renderer
            if rd is None:
                try:
                    rd = _LR.shared_renderer(self._renderer_size())
                except Exception:
                    rd = None
            if rd is None:
                return False
            # NodeL2DRenderer 才有 _shm_on 之类；TWE 没有
            return hasattr(rd, "_shm_on") or type(rd).__name__.startswith(
                "ModelPool") or type(rd).__name__ == "NodeL2DRenderer"
        except Exception:
            return False

    def _request_direct(self, model_path, motion, expression, t_local,
                        timeout=None, lip=None, lip_gain=1.0,
                        lip_tag=""):
        """直调渲染器取一帧（调用方线程执行，不入队、不碰 Qt）。

        语义与队列路径**完全对齐**：
          · k / dt_ms 用同一套换算
          · state dict 用同一组键
          · 失败返回 None（绝不抛，与 request 契约一致）
          · stats 的 requests / served / failed 照样累加
        """
        import time as _t
        try:
            timeout = (REQUEST_TIMEOUT if timeout is None
                       else float(timeout))
            k = self.k_for(t_local)
            dt_ms = 1000.0 / max(1.0, float(self.fps))
            rd = self._renderer
            if rd is None:
                import l2d_renderer as _LR
                rd = _LR.shared_renderer(self._renderer_size())
            if rd is None:
                self._bump("skipped")
                return None

            # 组 state（与 _serve 里的 _Job 同口径）
            state = {
                "ref": "",
                "motion": str(motion or ""),
                "expression": str(expression or ""),
                "lip": lip,
                "lip_gain": float(lip_gain or 1.0),
                "lip_tag": str(lip_tag or ""),
                "motion_switch": False,
            }
            ref = None
            try:
                ref = rd.register(str(model_path or ""))
            except Exception as e:
                self._bump("failed")
                self._last_err = "register 失败: %r" % (e,)
                return None
            if not ref:
                self._bump("failed")
                self._last_err = "register 返回 None: %s" % (model_path,)
                return None
            state["ref"] = ref

            self._bump("requests")
            t0 = _t.perf_counter()
            img = None
            try:
                img, _roi = rd.render_animated(
                    state, model_id=None, k=k, dt_ms=dt_ms,
                    max_steps=64, roi=None, timeout=timeout)
            except TypeError:
                # 兼容老签名（同 ModelPool 的处理）
                try:
                    img, _roi = rd.render_animated(
                        state, k=k, dt_ms=dt_ms, max_steps=64,
                        roi=None, timeout=timeout)
                except Exception as e:
                    self._bump("failed")
                    self._last_err = "render_animated 失败: %r" % (e,)
                    return None
            except Exception as e:
                self._bump("failed")
                self._last_err = "render_animated 失败: %r" % (e,)
                return None

            ms = (_t.perf_counter() - t0) * 1000.0
            with self._lock:
                self.stats["direct"] = self.stats.get("direct", 0) + 1
                self._direct_ms = (getattr(self, "_direct_ms", 0.0) + ms) / (
                    2.0 if getattr(self, "_direct_n", 0) else 1.0)
                self._direct_n = getattr(self, "_direct_n", 0) + 1

            if img is None:
                self._bump("failed")
                return None
            try:
                if not rd._frame_usable(img):
                    self._bump("failed")
                    return None
            except Exception:
                pass
            self._bump("served")
            return img
        except Exception as e:
            with __import__("contextlib").suppress(Exception):
                self._last_err = "direct 异常: %r" % (e,)
                self._bump("failed")
            return None

    def request(self, model_path, motion, expression, t_local, timeout=None,
                lip=None, lip_gain=1.0, lip_tag=""):
        """取该立绘在素材内时间 t_local 处的动画帧。

        返回 (H,W,4) RGBA uint8；不可用/关闭/超时 -> **None**（调用方回落
        定格图或占位卡）。这里绝不抛：导出线程里一个异常就整片失败，
        而「这一帧没动画」只是画质降级。

        v3.6.4：lip 是**按帧变化的开口度序列**（list[float]，帧序与
        t_local 同一网格），不进 lane key —— 它逐帧变，进 key 会让同一条
        lane 每帧都算换了状态、每帧重载模型。挂到 lane 上按 k 取即可。
        """
        if not self.enabled or not self._active or self._starved or not self.available():
            # `_active` 这条守卫很关键：泵没被主线程 start() 时（headless
            # 脚本/测试直接 VideoExportWorker.run()，或 GUI 还没回到事件
            # 循环），入队的 job 永远不会有人服务 —— 少了这个判断，每帧都
            # 要白等满 REQUEST_TIMEOUT 才回落定格，导出直接僵死。
            self._bump("skipped")
            return None
        # ★★ v3.11.2：**Node 后端直调快速通道**（绕开单消费者瓶颈）
        #
        # 为什么能绕（实测 2026-12-12）:
        #   · NodeL2DRenderer 不依赖 Qt（PySide/QTimer/QEventLoop 全 0 引用），
        #     它只是 subprocess + pipe/mmap 的封装
        #   · 同模型调用由 NodeL2DRenderer._lock（RLock）串行化
        #   · ModelPool 每模型一个独立 Node 进程 -> 不同模型真并行
        #
        # 实测收益（523x785）:
        #   两模型并行  9.23 -> 5.24 ms/帧   1.76x
        #   三模型并行  9.23 -> 4.64 ms/帧   1.99x
        #   同模型两线程并发 30/30 成功，0 错误
        #
        # TWE 后端**不走这条路**（QWebEngine 必须主线程，硬约束）。
        if self._bypass_ok():
            return self._request_direct(
                model_path, motion, expression, t_local,
                timeout=timeout, lip=lip, lip_gain=lip_gain,
                lip_tag=lip_tag)
        timeout = REQUEST_TIMEOUT if timeout is None else float(timeout)
        k = self.k_for(t_local)
        dt_ms = 1000.0 / max(1.0, float(self.fps))
        key = self.state_key(model_path, motion, expression)
        # **本次请求是否需要发起 FORCE 动作切换**（v3.8.7 并发修复的判定点）。
        #
        # 原来的做法：request 里把共享的 ln.motion_changed 置 True，_serve 读它
        # 并发完后清掉。并发导出时 workers×2 个请求同时在飞，**每个排队请求
        # 都会看到 True**，于是同一次动作切换被下发 N 次，每次都让页面重拍
        # 姿态快照（_poseArm），把一段 12 帧的平滑插值打成多段互相打断的
        # 插值 —— 成品上就是切换处单帧顿跳（实测 workers=1 跳变 0.741，
        # workers=4 跳到 3.558，5 倍差）。
        #
        # 新的判定：只有「k 落在本动作的起始步」的那个请求负责切换。
        # 起始步 = 本 clip 的第一帧（t_local≈0）或 lane 刚建立/刚换动作后的
        # 第一个请求。由于 request 是在**同一把锁内**推进 ln.head 语义的，
        # 锁内判定即可保证只有一个请求拿到切换权。
        with self._lock:
            ln = self._lanes.get(key)
            if ln is None:
                # slot id 用进程内自增序号：不用 hash(key)——那既随
                # PYTHONHASHSEED 变、又可能 20 bit 碰撞（两个不同立绘共用
                # 一个页面 slot 就会互相抢相位）。
                self._next_mid = getattr(self, "_next_mid", 0) + 1
                ln = self._lanes[key] = Lane(
                    key, str(model_path or ""), None,
                    str(motion or ""), str(expression or ""),
                    "anim%d" % self._next_mid)
            else:
                # **动作连续性**：同一模型只保留一条 lane。motion/expression
                # 变化时更新 lane 字段，**不创建新 lane**（原来会换 lane、
                # 从 k=0 重走，导致导出时动作切换永远从头播放）。
                # render_animated 里会检测变化并用 FORCE 切换。
                if str(motion or "") != ln.motion:
                    ln.motion = str(motion or "")
                    ln.motion_changed = True
                if str(expression or "") != ln.expression:
                    ln.expression = str(expression or "")
            # 切换权只在**锁内、且只给一个请求**（见上方长注释）。
            # ln.motion_changed 在这里就地取走并清掉，后面的排队请求拿不到。
            wants_switch = bool(ln.motion_changed)
            if wants_switch:
                ln.motion_changed = False
            # 口型表随请求带进来（同一 lane 不同台词的 lip 不同，要更新）
            tag = str(lip_tag or "")
            new_tbl = False
            if lip is not None:
                # ===== v3.7.3 换表检测 =====
                # 判据用「tag 变 / 长度变 / 首末值变」，任一成立即视为换台词：
                # 同一条 lane 上 c21->c39->c41 的表长分别是 912/420/1680，
                # tag 也各不相同，双保险。**换表必须让 ring 作废**，否则命中
                # 的旧帧是旧表渲出来的（嘴型对不上，还会掩盖真正的下发失败）。
                if (tag != ln.lip_tag) or (ln.lip is None) \
                        or (len(lip) != len(ln.lip)) \
                        or (lip and ln.lip and (lip[0] != ln.lip[0]
                                                or lip[-1] != ln.lip[-1])):
                    new_tbl = True
                    ln.lip_ver += 1
                    self._bump("lip_tbl")
                ln.lip = lip
                ln.lip_gain = float(lip_gain or 1.0)
                ln.lip_tag = tag
                if new_tbl:
                    ln.ring.clear()
                    ln.order = []
            elif tag != ln.lip_tag or ln.lip is not None:
                # ===== v3.7.3 换到「无台词」clip =====
                # lip=None 也要参与换表判定：c21->c22（无对白）时若不处理，
                # ln.lip 会一直挂着 c21 的表、ln.lip_tag 也不更新，页面继续
                # 按新 clip 内偏移去抽旧表 —— 越界后嘴定死，且 ring 还会
                # 一直命中旧帧（grid 未变、new_tbl=False）。
                # 这里把表显式置空并让 ring 作废，renderer 侧据 tag 变化重发
                # 一条空表（stage_preview.setLip 收到空 vals = 解除绑定）。
                new_tbl = True
                ln.lip_ver += 1
                self._bump("lip_none")
                ln.lip = None
                ln.lip_gain = 1.0
                ln.lip_tag = tag
                ln.ring.clear()
                ln.order = []
            # ring 命中：同 k 同网格就是同一张（下游只读，可安全共享）
            #
            # v3.8.7：**必须把动作签名也纳入 key 判定**。原来只看
            # (grid, new_tbl)，漏了「动作变了但网格和口型表都没变」的情形：
            # 同一模型 c24_s0(smile02) -> c24_s1_h0(nf_right01)，dt 不变、
            # lip 表也可能同长 —— 于是新 clip 的第一帧直接命中旧 ring 里
            # 同 k 的图，**动作切换被静默吞掉**（画面停在旧动作上）。
            # 现在：动作或表情变了就不许命中缓存。
            if ln.grid == dt_ms and not new_tbl \
                    and str(motion or "") == ln.motion \
                    and str(expression or "") == ln.expression:
                img = ln.ring.get(k)
                if img is not None:
                    self._bump("ring_hit")
                    return img
            # v3.9.0（GPT 源码审查指出 · 独立的并发正确性问题）：
            # **_Job 必须在这把锁内构造**。
            #
            # 原来 450 行在 `with self._lock:` 块**之外**构造 _Job，逐个读
            # ln.motion / ln.expression / ln.lip / ln.lip_gain / ln.lip_tag。
            # 而 with 块一结束锁就释放了 —— 从解锁到读完这几个字段之间的
            # 任意时刻，另一条工作线程可能正持锁改写 ln（换 clip 换动作），
            # 于是 _Job 可能拿到**混合状态**：
            #     motion 来自旧 clip（先读）、expression 来自新 clip（后读）
            # 渲染出来就是一帧「动作 A + 表情 B」的错配画面。
            #
            # 这与 _Job 类注释承诺的「请求时刻状态快照」矛盾（注释说快照，
            # 实现却是解锁后再读）。现在把这几个字段的读取移进同一把锁，
            # 与产生它们的写入（上面 384~431 行）保持原子。
            #
            # **不改动的东西**（GPT 明确要求）：
            #   · 请求的帧序（入队顺序仍是调用方到达顺序）
            #   · 队列调度（仍是 FIFO，无优先级、无超时改写）
            #   · 取消行为（job.done / _starved 语义不变）
            # 只把「读 lane 可变字段」这一步挪进已有的锁，锁的持有范围因此
            # 变长了几微秒（5 个属性读取），不影响并发度。
            job = _Job(ln, k,
                       motion=ln.motion, expression=ln.expression,
                       lip=ln.lip, lip_gain=ln.lip_gain,
                       lip_tag=ln.lip_tag)
            job.dt = dt_ms
            # 切换权随 job 走：只有这一个请求会让页面发起 FORCE playMotion。
            # wants_switch 是上面锁内就取走的局部量，这里只是赋给 job。
            job.wants_switch = wants_switch
        # 入队放在锁外：queue.put 自身线程安全，没必要占着 lane 锁做 IO。
        self._bump("requests")
        # v3.9.0 P0 埋点：记录入队时刻与队列深度。
        # pump.wait 统计的是「入队到 _serve 开始」的等待，所以这里只打时间戳，
        # _serve 里再算差值。_job 上没法加属性（__slots__），用模块级字典。
        if _PROF.on:
            import time as _t
            _PROF.enqueue(id(job), _t.perf_counter(), self._q.qsize())
        self._q.put(job)
        # **饥饿检测**（真死锁场景）：导出 worker 若在 GUI 主线程里被同步
        # 调用（bench 脚本/单测常这么写 `w.run()`），占住主线程的就是发起
        # 请求的这一串合成线程所在的调用栈，泵的 QTimer 永远不会 tick ——
        # 每个请求干等 45s 会把整次导出拖死。这里等 3s 看 `_beats` 有没有
        # 前进过：没前进就判定泵饿死，置 _starved，本轮导出后续帧直接回落
        # 定格（不再排队）。
        deadline = time.monotonic() + timeout
        beat0 = self._beats
        # ---------------- v3.8.5 修复「子进程导出永远 starvation」----------------
        #
        # 剧本创作会话实测发现的严重 bug：
        #   并行导出的子进程里，主线程在同步 for 循环里跑 compose_frame，
        #   request() 到这里用 job.done.wait(3.0) 阻塞 —— 而 job.done 是
        #   threading.Event，**阻塞的是整个主线程**，QTimer 根本没机会触发。
        #   于是第一次就等满 3 秒 -> _beats 没前进 -> 判 starved ->
        #   后续所有 request 直接 return None（见上方守卫）。
        #
        #   后果极隐蔽：子进程照样输出完整帧数/时长，色数也正常
        #   （定格图本身就是真立绘），但**动作/口型全没有**，
        #   而且速度假快（跳过了每帧 38ms 的渲染）。
        #
        # 修法：等待期间交替让 Qt 事件循环转一下，QTimer 才有机会触发、
        #   _tick 才能递增 _beats。判定语义保持不变：
        #   每 STARVE_CHECK_S 秒看一次心跳，没前进才判饿死。
        def _spin_qt(chunk=0.02):
            """让 Qt 事件循环转 chunk 秒。返回 False 表示没有可用的 Qt。"""
            try:
                from PySide6.QtWidgets import QApplication
                from PySide6.QtCore import QEventLoop, QTimer as _QT
                if QApplication.instance() is None:
                    return False
            except Exception:
                return False
            loop = QEventLoop()
            _QT.singleShot(max(1, int(chunk * 1000)), loop.quit)
            loop.exec()
            return True

        _qt = _spin_qt(0.01)          # 探一次：有没有可用的 Qt 事件循环
        _next_check = time.monotonic() + STARVE_CHECK_S
        # v3.11.0（CPU 优化 ⑥）：**轮询粒度 20 ms -> 2/10 ms 自适应**。
        #
        # 实测（6话 332~362 秒片段，workers=4）：
        #     pump.request   54.57 ms/次
        #       ├─ 真实渲染  10.71 ms  (19.6%)
        #       └─ 轮询等待  43.86 ms  (80.4%)   ← 需要 2.64 轮 × 20.65 ms
        #
        # QEventLoop 单次创建开销实测只有 0.34~0.55 ms：
        #     预算 20 ms  -> 平均 20.586 ms/轮（多 0.586）
        #     预算  2 ms  -> 平均  2.344 ms/轮（多 0.344）
        # 所以缩小粒度是纯赚。
        #
        # **不能用 job.done.wait() 替代**：那会让 Qt 主线程不回到事件循环，
        # 而 _tick() 正在主线程上跑（见上面 570~582 行的注释）。所以只能
        # 缩小轮询粒度。
        #
        # 自适应策略：
        #   · 前 50 ms 用 2 ms（渲染通常 10.7 ms，快速拿到结果）
        #   · 之后用 10 ms（很少见的慢帧，减少空转 CPU）
        _spin_t0 = time.monotonic()
        while not job.done.is_set():
            if _qt:
                _el = time.monotonic() - _spin_t0
                _spin_qt(0.002 if _el < 0.05 else 0.01)
            else:
                job.done.wait(0.05)
            if job.done.is_set():
                break
            now = time.monotonic()
            if now < _next_check:
                continue
            _next_check = now + STARVE_CHECK_S
            if self._beats != beat0:
                # 泵活着，只是这一帧渲染慢 —— 继续等，重置总超时
                beat0 = self._beats
                deadline = now + timeout
                continue
            if now > deadline:
                break
            self._bump("starved")
            self._starved = True
            self._unavailable_reason = "主线程未回到事件循环（泵饿死）"
            # v3.8.6：**泵饿死是硬故障，必须留痕**（剧本创作会话实测）。
            #
            # 原来这里只是静默置位，之后每帧 request() 在微秒级返回 None，
            # 调用方回落静态 atlas -> 整片定格，而导出**照常"成功"**。
            # 剧本创作那边有一次就这么拿到 473 秒的定格废片，验收才发现。
            #
            # 现在做三件事：
            #   ① 记 _fatal，让导出层能查到（不是靠猜 stats）
            #   ② 打一行 stderr，即使没人查也能在日志里看到
            #   ③ 记发生时刻的帧号，便于判断「从第几帧开始废」
            self._fatal = True
            self._fatal_reason = self._unavailable_reason
            with contextlib.suppress(Exception):
                import sys as _sys
                _sys.stderr.write(
                    "[l2d_pump] 泵饿死：主线程 3 秒内未回到事件循环，"
                    "本帧起后续全部回落定格。已服务 %s 帧。\n"
                    % (self.stats.get("served", 0),))
                _sys.stderr.flush()
            return None
        if not job.done.is_set():
            self._bump("timeouts")
            job.err = "timeout"
            return None
        return job.img

    # ---------------- 服务方（主线程） ----------------
    def _tick(self):
        """QTimer 回调：在预算内尽可能多服务几帧。"""
        if not self._active:
            return
        # 心跳：证明"主线程确实回到过事件循环"。饥饿检测靠它区分
        # 「泵活着但这一帧渲染慢」与「主线程被调用方占死、永远不会服务」。
        # （漏了心跳 = _beats 恒 0，任何一次 wait 超时都会被误判饿死，
        #  整轮导出静默降级成定格，比卡死更难发现。）
        self._beats += 1
        if self._busy:
            return                      # 嵌套事件循环重入保护（见下方注释）
        self._busy = True
        t0 = time.perf_counter()
        try:
            while True:
                try:
                    job = self._q.get_nowait()
                except queue.Empty:
                    return
                if job.done.is_set():           # 已取消/已超时的请求直接丢
                    continue
                try:
                    self._serve(job)
                except Exception as e:
                    job.img = None
                    job.err = repr(e)[:200]
                    self._bump("failed")
                finally:
                    job.done.set()
                if (time.perf_counter() - t0) * 1000.0 >= TICK_BUDGET_MS:
                    return                      # 预算用完，把事件循环还给 GUI
        finally:
            self._busy = False

    def _serve(self, job):
        """主线程真正干活：确保 slot 已按该状态加载 -> seek -> 抓图。

        v3.8.7：**状态一律取自 job 快照**，不再读 ln.motion / ln.expression /
        ln.lip —— 那三个字段是「当前时间线位置」的可变状态，而 job 是
        「已经排进队列的某一帧」。两者在并发导出下会错位（见 _Job 注释）。
        """
        # v3.9.0 P0 埋点：算「入队 -> 开始服务」的等待（pump.wait），
        # 并统计 _serve 自身耗时（pump.serve）。都只在开启时才算。
        _t_serve0 = None
        if _PROF.on:
            _PROF.served(id(job))
            _t_serve0 = time.perf_counter()
        try:
            self._serve_inner(job)
        finally:
            if _t_serve0 is not None:
                try:
                    import export_profiler as _EP
                    _EP.record("pump.serve",
                               (time.perf_counter() - _t_serve0) * 1000.0)
                except Exception:
                    pass

    def _serve_inner(self, job):
        """_serve 的实际实现（原逻辑原样搬入，便于外层统一计时）。"""
        ln = job.lane
        k = int(job.k)
        dt = float(job.dt)
        rd = self._renderer
        # 快照优先；缺失（老调用方）才回退到 lane 当前值
        motion = job.motion if job.motion is not None else ln.motion
        expression = job.expression if job.expression is not None else ln.expression
        lip = job.lip
        lip_gain = job.lip_gain
        lip_tag = job.lip_tag
        # **motion_switch 取 job 快照里的切换权**，不再读共享的
        # ln.motion_changed（4 线程并发时每个排队请求都会看到 True ->
        # 同一次切换被下发 N 次 -> 每次都重拍姿态快照 -> 切换处顿跳）。
        want_switch = bool(getattr(job, "wants_switch", False))
        ref = ln.ref
        if ref is None:
            ref = rd.register(ln.path)          # 原始大小写路径，不是键里的小写
            ln.ref = ref
            if ref is None:
                ln.last_err = "register 失败: %s" % ln.path
                self._bump("failed")
                return
        if ln.grid != dt:
            ln.grid = dt
            ln.head = 0                         # 网格变了：页面从头走
        # v3.9.0 P0 埋点：render_animated 是 _serve 里最大的一块，
        # 单独统计它才能把「pump.serve 总耗时」拆成「渲染 vs 其他」。
        _t_render0 = time.perf_counter() if _PROF.on else None
        img, new_roi = rd.render_animated({"ref": ref, "motion": motion,
                                           "expression": expression,
                                           "lip": lip,
                                           "lip_gain": lip_gain,
                                           # v3.7.3：把「这张表属于哪个 clip」
                                           # 一起带下去，渲染层按 tag 变化
                                           # 强制重发 setLip（同 ref 连续
                                           # 多 clip 全靠这个字段换表）
                                           "lip_tag": lip_tag,
                                           "motion_switch": want_switch},
                                          model_id=ln.mid, k=k, dt_ms=dt,
                                          roi=ln.roi)
        if _t_render0 is not None:
            try:
                import export_profiler as _EP
                # 单位与 GPT 要求的 render.total 对齐
                _EP.record("render.total",
                           (time.perf_counter() - _t_render0) * 1000.0)
            except Exception:
                pass
        # 切换权在 request() 锁内已取走，这里不需要再改共享标志
        # （原来这里有 `ln.motion_changed = False`，是「谁最后跑谁清」的竞态源）。
        if new_roi:
            ln.roi = tuple(int(v) for v in new_roi)
        ln.renders += 1
        # v3.8.9：用渲染器同一个判据（不透明像素**占比**），不再只看非空。
        # 只看非空会让「几乎全透明」的残废帧算成 served，成品缺立绘而
        # pump 统计全 0（剧本创作实测：885/1290 帧缺立绘、.done 却全 0）。
        try:
            usable = rd._frame_usable(img)
        except Exception:
            usable = bool(img is not None and getattr(img, "size", 0))
        if not usable:
            ln.last_err = (rd.stats().get("err", "") or "渲染返回空/近全透明")[:200]
            self._bump("failed")
            return
        self._bump("served")
        self._bump("frames")
        with self._lock:
            if k not in ln.ring:
                ln.order.append(k)
            ln.ring[k] = img
            while len(ln.order) > self.ring_keep:
                ln.ring.pop(ln.order.pop(0), None)
        ln.head = k
        job.img = img

    # ---------------- 内部 ----------------
    def _drop_all(self, why):
        while True:
            try:
                job = self._q.get_nowait()
            except queue.Empty:
                break
            if not job.done.is_set():
                job.err = why
                job.done.set()

    def lanes_info(self):
        with self._lock:
            return {ln.key: {"mid": ln.mid, "head": ln.head, "ring": len(ln.ring),
                             "renders": ln.renders, "err": ln.last_err[:120]}
                    for ln in self._lanes.values()}

    def clear_lanes(self):
        with self._lock:
            self._lanes.clear()

    def reset_for_segment(self, why=""):
        """段起点硬复位：让本段第一帧与「整片从头渲染到该帧」逐位相同。

        v3.9.2（分段拼接一致性修复）——这是本版最重要的修复。

        == 问题 ==

        页面 seek(k) 的语义是「从当前 s.k 走到 k+1」，**不是**「定位到第 k 步」。
        s.k 是页面内本进程的累计步号，于是三条路径的物理历史不同：

            连续渲染（整片）  s.k 已很大 -> seek(k) 判定回拖 -> _restartMotion
            分段跳步（子进程）s.k=0      -> 直接走到 k+1
            resetPhase       s.k=0，但 elapsedTime / vclock.t 没归零

        实测（test_planA_reload.py，roi 固定以排除框抖动）：

            A 首次加载 + seek(43)                    e8409ae5  (791,494)
            B 走到343 + clearModel+重载 + seek(43)    e8409ae5  (791,494)  <- 与 A 逐位相同
            C 走到343 + 直接回拖 seek(43)             23dbb802  (884,746)  <- 形状都不同

        **clearModel + 重载 + 走 k 步 == 首次加载（最大差 0）。**

        == 本函数做什么 ==

        ① 清 Python 侧 lane 表（_lanes）—— 让下一帧重新 register / 建立 lane
        ② 让渲染器作废「已加载」状态（hard_reset_for_segment）——
           下一帧会重新 loadModel，物理状态（发丝/布料弹簧/眨眼调度）全新
        ③ 逐 slot 发 clearModel 命令，把页面上的模型也移除

        页面侧的 elapsedTime / vclock.t 会由重新 loadModel 自然归零
        （_resetClock 在加载路径里跑），所以不需要单独发命令。

        == 代价 ==

        每个 slot 一次 loadModel，实测 ~0.7s。4 段 × 2 立绘 ≈ 5.6s 一次性开销。
        换来的是分段与整片逐位一致 —— 预渲染的前提。

        返回 {"slots": 清掉的 slot 数, "why": why}。
        """
        info = {"slots": 0, "why": str(why or ""), "renderer_mids": 0}
        # 先收集要清的 mid（清表之前，否则拿不到）
        with self._lock:
            mids = [ln.mid for ln in self._lanes.values() if ln.mid]
            info["slots"] = len(mids)
            # ① 清 lane 表
            self._lanes.clear()
        # ③ 逐 slot 清页面模型（失败不算错：下一帧 loadModel 会覆盖）
        rd = self._renderer
        if rd is not None:
            # v3.9.5 补漏：**子进程刚启动时 _lanes 是空的**（还没 register），
            # 所以上面的 mids 为空 -> 一条 clearModel 都不会发。
            # 实测子进程段起点返回 {"slots": 0} —— 等于空操作。
            #
            # 但页面侧仍可能有残留模型（同一进程内多次导出、或
            # renderer 复用同一页面时）。所以补一步：从 renderer 的
            # _sig_by_mid 里取 mid（那是「已加载过」的权威记录）。
            _extra = []
            with contextlib.suppress(Exception):
                with rd._lock:
                    _extra = [m for m in (rd._sig_by_mid or {}).keys()
                              if m and m not in mids]
            info["renderer_mids"] = len(_extra)
            for mid in (mids + _extra):
                with contextlib.suppress(Exception):
                    rd._cmd({"cmd": "clearModel", "args": {"modelId": mid}})
            # ② 作废渲染器的已加载状态表
            with contextlib.suppress(Exception):
                import l2d_renderer as _L2R
                _L2R.hard_reset_for_segment(None)
        # 顺带清 ring/roi：新段第一帧要重新定框
        return info


def _lane_path(key):
    """键里的路径是归一化小写形（只为去重）；真注册一律走 Lane.path 原样。

    留着这个函数只为调试/测试里从键反查路径，别拿它去 register。"""
    return key[0]


_PUMP = None
_PUMP_LOCK = threading.RLock()


def pump():
    """进程级泵单例。"""
    global _PUMP
    with _PUMP_LOCK:
        if _PUMP is None:
            _PUMP = L2DAnimPump()
        return _PUMP


def shutdown():
    global _PUMP
    with _PUMP_LOCK:
        if _PUMP is not None:
            with contextlib.suppress(Exception): _PUMP.stop()
            _PUMP = None
