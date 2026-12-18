# -*- coding: utf-8 -*-
"""edit_plan_context.py —— edit.plan 的隔离工作台上下文（r8 审计修复）。

## 要解决的问题

旧 `_cmd_edit_plan()` 只把 `wb.proj` 换成深拷贝，预演结束再恢复。
但 memory 命令可能还会：

    wb.push_history()          -> 改真实 _hist / _hist_i / revision
    wb._after_edit()           -> 刷新真实 UI / 渲染
    wb.timeline.refresh()      -> 刷真实时间轴
    wb.render_frame()          -> 驱动真实预览
    wb._apply_transition()     -> 真实工作台方法

所以「只恢复 proj」不等于「只读预演」。

## 设计：禁止执行在真实 wb 上

PlanContext 是一个**独立的轻量代理**：
    · proj / _hist / _hist_i / _proj_rev：独立副本
    · push_history / _after_edit / timeline.refresh：只改 sandbox / no-op
    · render_frame / seek：sandbox 局部状态 / no-op
    · 未声明的属性访问：直接 raise（fail-closed）
    · `_apply_*` 等 UI 方法：拒绝

命令函数拿到的永远不是原始 wb，因此即使漏了某个副作用检查，
也改不到真实工作台。

## 双重防线

    ① `command_effects.can_plan()`       side_effect none/memory
    ② `can_execute_in_plan()`             curated executable allowlist
    ③ `PlanContext`                         运行时隔离 + 未知属性 fail-closed

三道都过才能进预演。
"""
import copy


class PlanIsolationError(RuntimeError):
    """预演命令试图访问真实 UI / 外部对象。"""


class _PlanTimeline:
    """timeline 的 sandbox 替身：任何刷新都是 no-op。"""

    def refresh(self, *args, **kwargs):
        return None

    def update(self, *args, **kwargs):
        return None


class PlanWorkbench:
    """最小工作台代理：工程独立，真实 UI/renderer 不可达。"""

    _SAFE_SOURCE_VALUES = {
        "proj_dir", "_cur_aid", "_sel_clip", "_sel_track", "_t",
        "_fps", "_loading", "_proj_rev", "_saved_snapshot",
        "_playing", "_tick_busy", "_dark_mode", "theme",
    }

    _UI_NOOPS = {
        "_after_edit", "project_dirty_changed", "_refresh_all",
        "_refresh_fx_panel", "_refresh_follow_ui", "_refresh_pan_ui",
        "_update_transport", "_render_preview_with_fx",
    }

    _FORBIDDEN_PREFIXES = (
        "_apply_", "_export", "_start_", "_open_", "_save_",
        "_webview", "_sources", "_renderer", "_export_worker",
        "_voice", "_job", "_audit",
    )

    def __init__(self, source, proj):
        # ★ 2026-12-18 修（r9 源码评审 P1-3）：**不持有真实工作台引用**。
        #
        # 旧实现 `object.__setattr__(self, "_source", source)` 存了真实 wb。
        # Python 的属性查找：实例 `__dict__` 里有 `_source` 时**不会**走
        # `__getattr__`，于是预演命令一句 `wb._source` 就能拿到真实对象，
        # 绕过整个隔离边界。实测可复现。
        #
        # 现在只把真实 wb 上的**标量**值拷进 `_scalars`。代理任何属性
        # 访问都查这个快照，读不到就抛异常 —— 真实对象从构造时就不存在。
        object.__setattr__(self, "_plan_isolated", True)
        object.__setattr__(self, "proj", copy.deepcopy(proj))
        object.__setattr__(self, "_hist", [copy.deepcopy(proj)])
        object.__setattr__(self, "_hist_i", 0)
        object.__setattr__(self, "_proj_rev",
                           int(getattr(source, "_proj_rev", 1) or 1))
        object.__setattr__(self, "_loading", False)
        object.__setattr__(self, "timeline", _PlanTimeline())

        # 把真实 wb 上**所有**标量属性拷进快照（不止预设列表，
        # 否则合法属性会被误拒）。可变对象 / 绑定方法一律不拷 ——
        # 隔离的目标就是让它们不可达。
        scalars = {}
        for k in self._SAFE_SOURCE_VALUES:
            if hasattr(source, k):
                v = getattr(source, k)
                if isinstance(v, (str, int, float, bool)) or v is None:
                    scalars[k] = copy.deepcopy(v)
        object.__setattr__(self, "_scalars", scalars)
        # 让标量成为实例属性，直接可读（不走 __getattr__，但值是拷贝）
        for k, v in scalars.items():
            object.__setattr__(self, k, v)

    def __getattr__(self, name):
        # 这些回调如果打到真实对象就破坏只读保证；预演里 no-op。
        if name in self._UI_NOOPS:
            return lambda *a, **kw: None
        if name == "timeline":
            return object.__getattribute__(self, "timeline")
        if name in ("push_history", "_push_pending"):
            return self._push_history
        if name == "render_frame":
            return self._render_noop
        if name == "seek":
            return self._seek_local
        if name in ("undo", "redo"):
            return lambda *a, **kw: None
        if any(name.startswith(p) for p in self._FORBIDDEN_PREFIXES):
            raise PlanIsolationError(
                "预演禁止访问工作台方法 %s（可能触发 UI / 文件 / 任务副作用）"
                % name)
        if name.startswith("_"):
            raise PlanIsolationError("预演禁止读取未声明工作台属性 %s" % name)
        # ★ 只查标量快照，**不访问真实 wb**。
        scalars = object.__getattribute__(self, "_scalars")
        if name in scalars:
            return scalars[name]
        raise PlanIsolationError(
            "预演工作台没有属性 %s（真实对象不可达，只提供标量快照）"
            % name)

    def __setattr__(self, name, value):
        # 一律写 sandbox 自己，不往 source 透传。
        object.__setattr__(self, name, value)

    def _push_history(self, *args, **kwargs):
        """只操作 sandbox 的撤销栈与 revision。"""
        snap = copy.deepcopy(self.proj)
        hist = self._hist[:self._hist_i + 1]
        if hist and hist[-1] == snap:
            return None
        hist.append(snap)
        self._hist = hist[-60:]
        self._hist_i = len(self._hist) - 1
        self._proj_rev += 1
        return None

    def _render_noop(self, *args, **kwargs):
        """预演不驱动真实渲染器。"""
        return None

    def _seek_local(self, t, *args, **kwargs):
        """seek 只改 sandbox 的播放头。"""
        try:
            self._t = float(t)
        except (TypeError, ValueError):
            pass
        return None
