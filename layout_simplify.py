# -*- coding: utf-8 -*-
"""layout_simplify.py —— 布局关键帧稀疏化（P2-8）。

## 用户报的问题

> 布局键帧是 500ms 密轨，改一段就得重算整段。
> `c4_n2_x1` 33 帧、`c2` 85 帧，全是固定 500ms 一格。只改其中六个点会让
> 曲线变成锯齿状（未改的帧还留着旧的爬升值），所以只能整段重算 ——
> 这是「Agent 替工具做本该工具做的事」。

## 为什么能压

`_layout_sample` 的插值是标准的逐段线性：

```python
a = _val_at(idx, ch); b = _val_at(nxt, ch)
out[ch] = a * (1-p) + b * p        # 段内线性
```

所以**只要被删掉的帧原本就落在两侧端点的连线上，删掉它不改变任何
时刻的采样值**。500ms 一格匀速爬升的曲线，本质只有两个自由度。

## 与缓动的关系（关键约束）

`ease` 挂在**起点帧**上，描述「从这一帧到下一帧」的曲线。
所以：

    · 若某段有 ease，**该段两端都不能删**（删了曲线就变了）
    · 若整段都是 linear，中间帧可以随便删

这是 simplifier 必须尊重的硬边界。删错 = 动画形状变了，而且**静默**。

## 判据（宁可少删，不可删错）

对每个通道独立判断「这一帧是否落在两侧端点的连线上」：

    |v_actual - v_linear| <= tol

三个通道（x / y / scale）**全部**满足才删。tol 默认 1e-4
（相对量纲：x/y 是 0-1 归一化、scale 是倍率，1e-4 远小于一像素）。

## 不做的事

**不碰时间轴**：删帧后剩余帧的 `duration` 要重算（把被删帧的时长
累加到前一帧），否则整段会变短。这是这个模块最容易写错的地方 ——
缩略图上「画面突然提前」就是这里错的。

**不动首末帧**：首帧是入口状态，末帧是出口状态，都有语义。

## 为什么是"独立模块 + 命令"而不是改校验器

校验器（`project.validate`）的职责是**报告**，不是**改**。
自动改用户数据必须显式调用（`layout.simplify`），且默认 `dry_run`。
"""
import copy

#: 数值容差。三通道量纲不同：x/y 是 0~1 归一化、scale 是倍率。
#: 1e-4 相当于 1080p 下 0.1 像素，足够严。
DEFAULT_TOL = 1e-4

#: 参与稀疏化的通道
CHANNELS = ("x", "y", "scale")


def _num(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def times_of(kfs):
    """累积 duration -> 每帧的绝对时刻（ms）。

    ★ 必须与 `video_model._layout_kf_times` **逐字节一致**，否则
    simplifier 判断的"共线"和播放时实际插值的曲线是两个东西 ——
    删帧看起来"等价"，播放时全歪。

    官方语义（`_layout_kf_times`）：

        times = [0.0]
        for i in range(1, len(kfs)):
            times.append(times[-1] + max(0, kfs[i]["duration"]))

    注意：**第 0 帧的 duration 被忽略**，从第 1 帧开始累加。

    我第一版写成"从第 0 帧开始逐帧累加"，于是
    `[dur=0, dur=500, dur=500]` 得到 `[0, 0, 500]`，
    而官方是 `[0, 500, 1000]` —— 整体错位一格。
    后果：所有 clip 的等价验证都失败（实测 max_diff 到 0.77），
    而且因为错位是"系统性"的，看数字很难一眼发现。
    """
    n = len(kfs or [])
    if n == 0:
        return []
    out = [0.0]
    for i in range(1, n):
        d = _num((kfs[i] or {}).get("duration"), 0.0)
        out.append(out[-1] + max(0.0, d))
    return out


def total_ms(kfs):
    """参与采样判定的时长上界（ms）。

    ★ 必须用 `times[-1]`，**不是** `times[-1] + 末帧duration`。

    看 `_layout_sample` 的实现：

        times = _layout_kf_times(kfs)
        total = times[-1]                    <- 就是它
        ms = max(0.0, min(t * 1000.0, total))

    即采样只在 `[0, times[-1]]` 范围内取值，末帧的 duration
    只用来算 `times[-1]`（通过它自己的位置），之后被 min 截掉。

    我第一版写成 `times[-1] + last.duration`，于是"总时长"比实际
    采样范围大，导致 verify 认为"总时长变了"而误报失败 ——
    而实际曲线是完全一致的（实测 t=0/0.5/1.0/2.0 逐个相符）。

    这条错误的典型表现：`max_diff={}`、`compared=0`、
    `error='总时长变了: 2500 -> 4000'`，看起来像"删帧把片子拉长了"，
    实际只是我算错了比较基准。
    """
    if not kfs:
        return 0.0
    t = times_of(kfs)
    return t[-1] if t else 0.0


def _val(kf, ch, default):
    if ch == "scale":
        v = (kf or {}).get("scale")
        if isinstance(v, dict):
            return _num(v.get("x"), default)
        if isinstance(v, (int, float)):
            return _num(v, default)
        return default
    return _num((kf or {}).get(ch), default)


def _set_val(kf, ch, val):
    if ch == "scale":
        kf["scale"] = {"x": val, "y": val}
    else:
        kf[ch] = val


def _channel_differs(a, b, ch, tol):
    """a 与 b 在该通道上是否有差异（超过 tol）。"""
    return abs(_val(a, ch, 0.0) - _val(b, ch, 0.0)) > tol


def simplify_keyframes(kfs, tol=DEFAULT_TOL, keep_first_last=True,
                       protect_eased=True):
    """把落在直线上的中间帧删掉。

    返回 (new_kfs, info)：
        new_kfs  新关键帧列表（**新对象**，不改入参）
        info     {removed, kept, removed_idx, protected_idx, note}

    ## 先处理「同一时刻的重复帧」

    既有工程里首帧 `duration = 0` 很常见，于是 times 开头会出现
    `[0, 0, 500, ...]` —— 前两帧在**同一时刻**。它们在时间轴上
    没有第二个自由度，只是"同一时刻的两个值"，采样时取后一个。

    这类帧必须**先合并**（保留后者，把它的 duration 累加给前一个的
    前驱），否则后面的共线判断会因为 `p = 0/0` 或 `p = 0` 而失真，
    表现是"删了但压不到底"（第一版就是这个症状：5 帧只压到 3 帧，
    而且 removed_idx 出现重复的 2）。

    ## 再逐段共线探测

    对每个「可删候选」帧 i（1 <= i <= n-2），判断它是否落在
    kfs[i-1] 与 kfs[i+1] 的连线上：

        t_i   = times[i]
        p     = (t_i - t_{i-1}) / (t_{i+1} - t_{i-1})
        v_exp = v_{i-1} * (1-p) + v_{i+1} * p
        |v_i - v_exp| <= tol  对所有通道成立 -> 可删

    ## 为什么用「逐个删 + 重判」而不是一次扫完

    删掉一帧后，相邻帧的「两侧端点」变了，必须重新判断。
    一次扫完会漏掉「三个连续帧共线、但中间那个删了之后两边不共线」
    这类情况 —— 那种情况会真的改变曲线。

    所以用 while 循环反复扫，直到一轮下来一帧都没删掉。
    """
    src = kfs or []
    n = len(src)
    if n < 2:
        return copy.deepcopy(src), {
            "removed": 0, "kept": n, "removed_idx": [],
            "protected_idx": [], "merged": 0,
            "note": "帧数不足 2，无需稀疏化"}

    work = [copy.deepcopy(k) for k in src]
    removed_idx = []
    protected_idx = []
    merged = 0

    # ---- 第一步：统计同时刻重复帧（**不改数据**）----
    #
    # ★ 这里前后写错过两次，都记下来。
    #
    # ## 错误 1：合并（保留后者，删掉前者）
    #
    # `[x=0(dur=0), x=0.25(dur=500), ...]` 前两帧 times 都是 0。
    # 我以为是"同一时刻的两个值"，删掉 x=0 保留 x=0.25。
    # 后果：曲线起点从 0 变成 0.25，**整段动画变形**，
    # 而且 3 帧非线性序列被误删成 2 帧，38 个 clip 采样失败。
    #
    # ## 错误 2：把 dur=0 的时长让给前驱
    #
    # 想"修复"时序，结果把第 2 帧的 times 变成 0，
    # 它的值 0.25 落在 t=0 上，起点彻底歪掉（实测 max_diff = 0.5）。
    #
    # ## 为什么两种都错
    #
    # 首帧 `duration = 0` 在 `_layout_sample` 里的语义是**合法的**：
    # 它表示"这一帧从 t=0 开始，但立刻切到下一帧"。times 出现重复值
    # 就是"瞬时跳变"——正是曲线有折角的正常表达。
    #
    # 删掉/重排它都会改变语义。**所以这里只统计，一个字节都不动。**
    merged = 0
    _tm = times_of(work)
    for _i in range(1, len(_tm)):
        if abs(_tm[_i] - _tm[_i - 1]) < 1e-9:
            merged += 1

    if len(work) < 3:
        info = {
            "removed": 0, "kept": len(work), "before": n,
            "after": len(work), "removed_idx": [], "protected_idx": [],
            "merged": merged,
            "note": ("合并 %d 个同时刻重复帧后只剩 %d 帧，无需进一步稀疏化"
                     % (merged, len(work)) if merged
                     else "帧数不足 3，无需稀疏化"),
        }
        return work, info

    def _can_drop(i):
        """第 i 帧能否删（只看数值共线，不看时长）。"""
        if i <= 0 or i >= len(work) - 1:
            return False
        if keep_first_last and (i == 0 or i == len(work) - 1):
            return False
        t = times_of(work)
        t0, t1, t2 = t[i - 1], t[i], t[i + 1]
        span = t2 - t0
        if span <= 1e-9:
            p = 0.0
        else:
            p = (t1 - t0) / span
        for ch in CHANNELS:
            va = _val(work[i - 1], ch, 0.0)
            vb = _val(work[i + 1], ch, 0.0)
            v = _val(work[i], ch, 0.0)
            expect = va * (1.0 - p) + vb * p
            if abs(v - expect) > tol:
                return False
        return True

    def _is_protected(i):
        """第 i 帧是否因缓动必须保留。

        `ease` 挂在起点帧上，描述「本帧 -> 下一帧」的曲线。
        所以：若第 i-1 帧有 ease（它主导 i-1..i 这段），
              或第 i 帧自己有 ease（它主导 i..i+1 这段），
              则第 i 帧不能删。
        """
        if not protect_eased:
            return False
        prev_ease = (work[i - 1].get("ease") if i - 1 >= 0 else None)
        own_ease = work[i].get("ease")
        return bool(prev_ease) or bool(own_ease)

    changed = True
    guard = 0
    while changed and guard < n * 2 + 4:
        changed = False
        guard += 1
        i = 1
        while i < len(work) - 1:
            if _is_protected(i):
                if i not in protected_idx:
                    protected_idx.append(i)
                i += 1
                continue
            if _can_drop(i):
                # 时长必须守恒，但 `_layout_kf_times` 的语义很特殊：
                #
                #     times[0]   = 0                       <- 恒为 0
                #     times[i]   = times[i-1] + kfs[i].duration
                #
                # 所以 **kfs[0].duration 完全不参与计算**，
                # 而 kfs[i].duration 决定「i-1 -> i」这一段的长度。
                #
                # 换言之：删掉帧 i 时，它"占有"的那段时长（
                # kfs[i].duration，即 i-1→i 的长度）必须转移给
                # **删除后紧接着它的那一帧**（原 i+1），
                # 因为那一帧的 duration 仍然决定 i-1 → i+1 的长度。
                #
                # 第一版把时长加给"前驱"，但前驱若还在（i-1）则它的
                # duration 已经用过了，再加就重复计数（实测总时长
                # 2500 -> 4000）。第二版加给首帧更糟——首帧 duration
                # 被忽略，等于丢失。
                dur = _num(work[i].get("duration"), 0.0)
                if i + 1 < len(work):
                    # 转移到后继：它接管「i-1 -> i+1」这段
                    work[i + 1]["duration"] = _num(
                        work[i + 1].get("duration"), 0.0) + dur
                else:
                    # 删的是倒数第二帧（i+1 是最后一帧）
                    # 末帧的 duration 决定最后一段长度，同样接管
                    work[i - 1]["duration"] = _num(
                        work[i - 1].get("duration"), 0.0) + dur
                removed_idx.append(i)
                del work[i]
                changed = True
                # 不 i += 1：删掉后同位置是新的帧，要重判
            else:
                i += 1

    info = {
        "removed": len(removed_idx),
        "kept": len(work),
        "before": n,
        "after": len(work),
        "removed_idx": removed_idx,
        "protected_idx": sorted(set(protected_idx)),
        "merged": merged,
    }
    bits = []
    if merged:
        bits.append("合并 %d 个同时刻重复帧" % merged)
    if removed_idx:
        bits.append("删掉 %d 帧" % len(removed_idx))
    if bits:
        info["note"] = "%s（%d -> %d），采样值不变" % (
            "，".join(bits), n, len(work))
    else:
        info["note"] = "所有中间帧都在折线上（或有缓动保护），无需稀疏化"
    return work, info


def _flat_scale(v):
    """把 scale 摊平成 (x, y)。None 表示缺失。"""
    if v is None:
        return (None, None)
    if isinstance(v, dict):
        x = v.get("x")
        y = v.get("y", x)
        try:
            x = float(x) if x is not None else None
        except (TypeError, ValueError):
            x = None
        try:
            y = float(y) if y is not None else None
        except (TypeError, ValueError):
            y = None
        return (x, y)
    try:
        f = float(v)
        return (f, f)
    except (TypeError, ValueError):
        return (None, None)


def verify_equivalent(old_kfs, new_kfs, tol=1e-3, samples=64):
    """验证稀疏化后**任意时刻的采样值不变**。

    ## 为什么要独立验证，而不是相信 simplify 的判据

    simplify 只检查「帧位上」共线。但采样是**任意时刻**的插值，
    如果 times 算错（duration 累加漏了），帧位上对、中间时刻会偏。

    所以这里用实际采样函数双向比对：在整段时长上均匀取 `samples` 个点，
    逐通道比较。这是「删对了」的**唯一可信证据**。

    ⚠ 两个踩过的坑，写下来免得重犯：

    **坑①** `video_model._layout_sample` 的第一参数是 **clip**，
    不是 kfs 列表。直接传 kfs 会一路返回 `None`，于是「两边都是 None
    -> 跳过」-> report 里 `max_diff={}` -> 看起来"全部等价"，实际
    **一个值都没比过**。必须包成 clip 再采样。

    **坑②** `_layout_sample(clip, t)` 的 `t` 是 **秒**（clip 内相对秒），
    而 keyframes 的 `duration` 是**毫秒**（内部 `ms = t * 1000`）。
    我第一版把毫秒当 t 传进去，于是 t=200 就变成 200000ms 远超总时长，
    采样全部落在最后一帧 —— 结果"看起来完全等价"，实际是**两个都是
    末帧的值**。这就是为什么一开始测出「删了不影响可以删」这种
    荒谬结论。

    返回 (ok, report)。
    """
    import video_model as V

    def _sample(kfs, ms):
        # 包成最小 clip；t 传**秒**（内部会 *1000 转毫秒）
        clip = {"id": "__verify__", "start": 0.0, "dur": 999999.0,
                "layout": {"keyframes": kfs}}
        try:
            lay = V._layout_sample(clip, ms / 1000.0)
        except Exception:
            return None
        return lay if isinstance(lay, dict) else None

    total_old = total_ms(old_kfs)
    total_new = total_ms(new_kfs)

    rep = {"total_old": round(total_old, 3), "total_new": round(total_new, 3),
           "samples": samples, "max_diff": {}, "compared": 0, "ok": True}
    if abs(total_old - total_new) > 1e-3:
        rep["ok"] = False
        rep["error"] = ("总时长变了：%.3f -> %.3f ms"
                        % (total_old, total_new))
        return False, rep

    worst = {}
    compared = 0
    for i in range(samples + 1):
        ms = total_old * i / float(samples)
        a = _sample(old_kfs, ms)
        b = _sample(new_kfs, ms)
        if a is None or b is None:
            rep["ok"] = False
            rep.setdefault("error", "采样返回 None（t=%r）" % ms)
            return False, rep
        for ch in CHANNELS:
            va = a.get(ch)
            vb = b.get(ch)
            # ★ scale 可能是 dict（{"x":..,"y":..}）也可能是单值。
            # 第一版直接 float(va) 会 TypeError（实测崩在 ②）。
            # 统一摊平成 (x, y) 两个数比较。
            if ch == "scale":
                ax, ay = _flat_scale(va)
                bx, by = _flat_scale(vb)
                for tag, u, w in (("scale.x", ax, bx), ("scale.y", ay, by)):
                    if u is None and w is None:
                        continue
                    compared += 1
                    if u is None or w is None:
                        worst[tag] = max(worst.get(tag, 0.0), 1.0)
                        continue
                    worst[tag] = max(worst.get(tag, 0.0), abs(u - w))
                continue
            if va is None and vb is None:
                continue
            compared += 1
            if va is None or vb is None:
                worst[ch] = max(worst.get(ch, 0.0), 1.0)
                continue
            worst[ch] = max(worst.get(ch, 0.0), abs(float(va) - float(vb)))
    rep["compared"] = compared
    rep["max_diff"] = {k: round(v, 8) for k, v in worst.items()}
    if compared == 0:
        # ★ 一个值都没比 -> 不能说"等价"
        rep["ok"] = False
        rep["error"] = ("一个通道都没比到（kfs 可能缺 x/y/scale 字段，"
                        "或 _layout_sample 返回空）")
        return False, rep
    for ch, d in worst.items():
        if d > tol:
            rep["ok"] = False
            rep.setdefault("over_tol", []).append(ch)
    return rep["ok"], rep
