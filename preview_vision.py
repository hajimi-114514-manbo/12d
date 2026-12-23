# -*- coding: utf-8 -*-
"""preview_vision.py —— P1 视觉能力（给多模态 Agent 看画面）。

## 存在的理由

`preview.contact_sheet` 已经能产出整片缩略图 + 量化数据。但有个缺口：

    Agent 能理解缩略图的**量化信息**，不等于它**看见了**缩略图。

而且更重要的：Agent 改完一个东西，**没有任何办法确认画面对了**。

    Agent: filter.set brightness=0.7
    effect: reached=applied  "已写入工程（尚未观测画面）"

它知道写进去了，不知道画面变成什么样。

## 三个命令

| 命令 | 作用 | 关键设计 |
|---|---|---|
| `preview.frame` | 返回一帧 + 「这图能给多模态看」的明确标注 | 控制尺寸、可选裁剪、带刻度 |
| `preview.compare` | 两帧对比（结构化） | **答案不依赖多模态**：bbox 变化 / 是否出界 / 是否遮挡 |
| `preview.range` | 一段镜头的连续关键帧 | 自动判断「这段有没有视觉事件」 |

## preview.compare 为什么最有价值

Agent 改完人物位置后要能回答：

    我把人物放大了 20%，实际画面是不是确实放大了？有没有出界？有没有遮挡背景？

这三个问题的答案是**结构化的**：
- 放大了吗 -> 人物区域的 bbox 面积变化
- 出界了吗 -> bbox 是否触及画布边缘
- 遮挡了吗 -> 前景不透明像素占比变化

不需要多模态就能答。同时也能配图给人看 —— 两边都占。

## 「memorable」的一个细节

`preview.frame` 的返回里带 `viewable: true` 和 `hint: "这张图可以直接给
支持视觉的模型看"`。这不是装饰：调用方（DSH / GPT 客户端）需要知道
「这个路径是图，不是数据」，否则会只读元数据。
"""
import contextlib
import io
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

# 默认输出目录（与 contact_sheet 同款：放系统临时目录）
def _out_dir():
    d = os.path.join(os.environ.get("TEMP") or "/tmp", "_muppet_preview")
    with contextlib.suppress(Exception):
        os.makedirs(d, exist_ok=True)
    return d


def _uniq_name(prefix, ext=".png"):
    """唯一文件名。

    教训（来自 `snapshot`）：只按秒级时间戳命名会撞
    （同一秒内连着调两次 -> 后一次覆盖前一次，用户以为"没生成"）。
    所以加毫秒 + 随机字节 + 重试。
    """
    import random
    d = _out_dir()
    for _ in range(20):
        name = "%s_%s_%03d_%04x%s" % (
            prefix, time.strftime("%H%M%S"), int(time.time() * 1000) % 1000,
            random.randint(0, 0xFFFF), ext)
        p = os.path.join(d, name)
        if not os.path.exists(p):
            return p
    return os.path.join(d, "%s_%d%s" % (prefix, int(time.time() * 1000), ext))


def _save_png(arr, path):
    """保存 PNG。用 cv2（项目已依赖）。"""
    import cv2
    import numpy as np
    a = np.asarray(arr)
    if a.ndim == 2:
        a = np.stack([a] * 3, -1)
    a = a[:, :, :3]
    # cv2 用 BGR
    ok = cv2.imwrite(path, cv2.cvtColor(a.astype(np.uint8),
                                        cv2.COLOR_RGB2BGR))
    return bool(ok) and os.path.isfile(path)


def _render(wb, proj, t, w=None, h=None, subtitle=True, animate=None,
            session=None):
    """渲染一帧。返回 (arr, err)。

    ## P0-2（灰剪影）修复：为什么多了 animate / session 两个参数

    原来这里只有一句 `VE.compose_frame(p, t, wb._sources.get, ...)`。
    `wb._sources` 是工作台启动时建的 SourceManager —— 它里面的
    `PuppetSource` 在**构造那一刻**就把自己定死成「剪影占位卡」了，
    因为那时既没有立绘预渲染、也没有渲染泵（详见 video_source.py 的
    `_cubism2_atlas` 与 video_export.l2d_begin 的注释）。

    结果就是：preview.* 的每一张图里背景正常、人物是纯灰剪影
    （实测 8话 t=20s：人物区域 color_var 1004 / 三通道相等像素 4.4%，
    而同刻导出路径是 3861 / 1.1%，采样 RGB 从灰(175,155,150) 变成有彩
    (128,78,178)）。剪影**不报错**，所以最容易被当成"渲染成功"。

    修法与导出完全对齐：先 `video_export.l2d_begin` 备好预渲染 + 泵，
    再用**新开的** SourceManager 取源。`session` 就是那个已经备好的会话
    （`video_export.l2d_session` 的产物）—— 由调用方持有，这样
    `preview.range` 的 N 帧、`preview.compare` 的两帧只付一次启动成本。

    animate=None（默认）= 跟随 session 的判定（没有 session 时按 False 走
    老的静态路径，保持既有调用点零行为变化）。
    """
    import copy
    import numpy as np
    import video_export as VE
    W = int(w or proj.get("width") or 1920)
    H = int(h or proj.get("height") or 1080)
    p = copy.copy(proj)
    p["width"], p["height"] = W, H
    if session is not None:
        src_get = session["sm"].get
    else:
        src_get = wb._sources.get
    try:
        arr = VE.compose_frame(
            p, float(t), src_get,
            canvas=np.zeros((H, W, 3), np.uint8),
            aid=getattr(wb, "_cur_aid", None),
            subtitle=bool(subtitle))
    except Exception as e:
        return None, "渲染异常: %r" % (e,)
    if arr is None:
        return None, "渲染返回 None（该时刻可能没有内容）"
    a = np.asarray(arr)
    if a.ndim == 2:
        a = np.stack([a] * 3, -1)
    return a[:, :, :3].astype(np.uint8), ""


# ══════════════════════════════════════════════════════════════════
#  渲染会话：让 preview 走和导出**同一条**立绘路径（P0-2 修复）
# ══════════════════════════════════════════════════════════════════

def open_session(wb, proj, w, h, animate=True):
    """为一次预览开一个渲染会话。

    返回 `video_export.l2d_session` 的上下文管理器（dict 见其 docstring）；
    用它时必须 `with`，否则泵会一直挂着、SourceManager 也不释放。

    ## 为什么要单独开一个会话，不能直接用 wb._sources
    `PuppetSource` 的可变性全在**构造时**定盘（`_cubism2_atlas` 一旦走了
    剪影分支就写死 `_atlas` + `is_static=True`），而 `SourceManager` 按
    路径永久缓存实例。所以只要工作台启动时没有泵，`wb._sources` 里躺着
    的就是剪影对象 —— 后来再把泵开起来也没用（永远是查表拿到那张灰图）。

    ## animate=False 也要新开一个
    因为 `wb._sources` 里可能残留**上一次 animated 预览**留下的真立绘
    实例（它 `_l2d_animate=True`，每帧会去问泵）。那是静态路径不该有的
    开销，而且泵已被停 → 每帧要撞一次 request 超时才回落定格图。
    新开一个 SourceManager + `l2d_begin(animate=False)`（它会把全局
    enabled 收回去）才能拿到"确定是定格"的源。
    """
    import video_export as VE
    return VE.l2d_session(proj, fps=(proj or {}).get("fps"),
                          workers=1, animate=bool(animate),
                          render_size=(int(w), int(h)))


def render_mode_of(session):
    """会话 -> "animated" / "static"，以及给 Agent 看的人话说明。"""
    if session is None:
        return "static", "静态（无会话：未开预渲染/泵）"
    cert = session.get("cert") or {}
    if session.get("animate"):
        return "animated", "逐帧动画（L2D 泵 + 预渲染就绪）"
    why = cert.get("reason") or ""
    if not cert.get("want"):
        why = why or "工程里没有立绘 clip"
    elif cert.get("prefetch"):
        why = why or "泵未启动，回落到定格预渲染图"
    return "static", ("静态（%s）" % (why or "未启用动画"))


# ══════════════════════════════════════════════════════════════════
#  画面分析：结构化指标（compare 的核心）
# ══════════════════════════════════════════════════════════════════

def analyze_frame(arr, bg_is_dark=None):
    """分析一帧 -> 结构化指标。

    返回：
        size            (w, h)
        mean            平均亮度
        black_pct       近黑像素占比
        edge_touch      四条边是否有内容（判断「出界」）
        fg_bbox         前景包围盒 (x0,y0,x1,y1) 或 None
        fg_area_pct     前景占画面比例（%）
        fg_center       前景重心（归一化 0~1）
        entropy         灰度熵（判断「有没有细节」）
    """
    import numpy as np
    a = np.asarray(arr)
    if a.size == 0:
        return {"error": "空帧"}
    H, W = a.shape[0], a.shape[1]
    f = a.astype(np.float32)
    lum = f.mean(axis=2)

    out = {
        "size": [int(W), int(H)],
        "mean": round(float(lum.mean()), 2),
        "black_pct": round(float((lum < 8.0).mean() * 100), 2),
    }

    # ---- 前景检测 ----
    #
    # 思路：背景通常占据大面积且色调一致，前景（立绘）与之差异明显。
    # 不用「亮度阈值」是因为亮背景（白天教室）会把立绘也归进背景。
    #
    # 做法：取四边各 5% 区域的中位色作为「背景色估计」，
    # 与它差异大的像素算前景。这对「背景单色/渐变」有效，
    # 对「四边都是复杂背景」会失效 —— 所以同时给出 edges_busy 标记。
    band_y = max(1, int(H * 0.05))
    band_x = max(1, int(W * 0.05))
    edges = np.concatenate([
        f[:band_y].reshape(-1, 3),
        f[-band_y:].reshape(-1, 3),
        f[:, :band_x].reshape(-1, 3),
        f[:, -band_x:].reshape(-1, 3),
    ], axis=0)
    bg = np.median(edges, axis=0)
    dist = np.abs(f - bg).max(axis=2)
    fg = dist > 24.0
    # 边缘区域里前景占比高 -> 背景估计不可靠
    edge_fg_rate = float(np.mean([
        fg[:band_y].mean(), fg[-band_y:].mean(),
        fg[:, :band_x].mean(), fg[:, -band_x:].mean(),
    ]))
    out["edges_busy"] = round(edge_fg_rate, 4)

    n_fg = int(fg.sum())
    out["fg_area_pct"] = round(100.0 * n_fg / max(1, W * H), 2)
    if n_fg > 0:
        ys, xs = np.where(fg)
        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())
        out["fg_bbox"] = [x0, y0, x1, y1]
        out["fg_bbox_norm"] = [round(x0 / W, 4), round(y0 / H, 4),
                               round(x1 / W, 4), round(y1 / H, 4)]
        out["fg_center"] = [round(float(xs.mean()) / W, 4),
                            round(float(ys.mean()) / H, 4)]
        out["fg_size"] = [x1 - x0 + 1, y1 - y0 + 1]
        # 出界判定：bbox 触及画布边缘 1px 内
        #
        # ★ P1-5 修：这个判定在「背景本身很复杂」时会失效 ——
        # 实测满幅繁花背景（**没有人物**）：
        #     fg_area_pct  = 5.87
        #     fg_bbox_norm = [0.0, 0.0, 0.998, 0.997]   <- 撑满全屏
        #     touches_edge = 四边全 True
        # 因为前景掩膜是「与背景色差异 > 24」，繁花背景自身的颜色差异
        # 也被算成前景。Agent 若按 touches_edge 一票否决，会把所有
        # 镜头判成不合格。
        #
        # 所以给一个 `fg_bbox_reliable`（前景定位是否可信），并把
        # touches_edge 的语义收紧：只在可信时才有判断力；不可信时
        # 仍然返回（保持向后兼容）但带 reliable=False。
        _te = {
            "left": x0 <= 1, "right": x1 >= W - 2,
            "top": y0 <= 1, "bottom": y1 >= H - 2,
        }
        _cover = (float(x1 - x0 + 1) * float(y1 - y0 + 1)) / max(1.0, float(W * H))
        _n_edge_true = sum(1 for v in _te.values() if v)
        # 判据（三条任一成立就认为前景定位不可信）：
        #   · bbox 覆盖超过 55% 画面
        #   · 四边中有 3 边以上触边（真人立绘不会同时贴 3 边）
        #   · 边缘区域前景占比 > 35%（背景估计本身就不准）
        _reliable = not (_cover > 0.55 or _n_edge_true >= 3
                         or edge_fg_rate > 0.35)
        _te["reliable"] = bool(_reliable)
        out["touches_edge"] = _te
        out["fg_bbox_reliable"] = bool(_reliable)
        out["fg_bbox_cover_pct"] = round(100.0 * _cover, 2)
    else:
        out["fg_bbox"] = None
        out["fg_size"] = None
        out["touches_edge"] = None
        out["fg_bbox_reliable"] = None
        out["fg_bbox_cover_pct"] = None

    # ---- 灰度熵（细节量）----
    gray = np.clip(lum, 0, 255).astype(np.uint8)
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    p = hist / max(1.0, hist.sum())
    p = p[p > 0]
    out["entropy"] = round(float(-(p * np.log2(p)).sum()), 3)

    return out


def analyze_motion_edges(a_arr, b_arr, thr=18.0, min_pct=0.05):
    """**帧间差分**版的前景定位：找「两帧之间真正变化」的区域。

    ## 为什么需要它（P1-5）

    `analyze_frame` 的单帧前景掩膜是「与背景色差异 > 24」。背景复杂时
    整个背景都会被算成前景，bbox 撑满全屏、四边全触边 —— 这时
    `touches_edge` 没有判断力。

    而审片时真正想知道的是**「这一镜里有没有东西被切出画外」**。
    用两帧差异定位，背景（两帧都有、且大致不变）会被差分掉，
    留下的是「人物走动/表情变化/新出现的元素」。

    ## 参数

        a_arr / b_arr  两帧图像（同尺寸）
        thr            差分阈值（0-255，默认 18）
        min_pct        变化像素占画面的最小比例，低于此认为「基本没动」

    ## 返回

        moving_bbox_norm  变化区域的归一化包围盒
        moving_pct        变化面积占比（%）
        touches_edge      变化区域是否触边（**这个才适合做「出界」判断**）
        moved             是否真的动了
        note              人话说明

    ## 局限（写清楚，避免又被当成万能的）

    如果**两帧里背景都在动**（比如运镜、背景本身有动画），差分就分不出
    「人物」和「背景」。这种情况本函数会给出较大的 moving_pct，
    调用方应结合 `moved` 和 `moving_pct` 自己判断，不要只看触边。
    """
    import numpy as np
    if a_arr is None or b_arr is None:
        return {"error": "需要两张图"}
    A = np.asarray(a_arr, dtype=np.float32)
    B = np.asarray(b_arr, dtype=np.float32)
    if A.shape[:2] != B.shape[:2]:
        return {"error": "两帧尺寸不同: %r vs %r"
                         % (A.shape[:2], B.shape[:2])}
    H, W = A.shape[:2]
    d = np.abs(B - A).max(axis=2)
    mask = d > float(thr)
    n = int(mask.sum())
    pct = round(100.0 * n / max(1, W * H), 3)
    moved = bool(pct >= float(min_pct) * 100.0)
    out = {
        "moving_pct": pct,
        "moved": moved,
        "canvas": [int(W), int(H)],
        "threshold": float(thr),
    }
    if n > 0:
        ys, xs = np.where(mask)
        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())
        out["moving_bbox_norm"] = [round(x0 / W, 4), round(y0 / H, 4),
                                   round(x1 / W, 4), round(y1 / H, 4)]
        out["touches_edge"] = {
            "left": x0 <= 1, "right": x1 >= W - 2,
            "top": y0 <= 1, "bottom": y1 >= H - 2,
        }
        _cover = (float(x1 - x0 + 1) * float(y1 - y0 + 1)) / max(1.0, float(W * H))
        # 变化区域覆盖 > 60% -> 多半整帧都在动（运镜/背景动画），
        # 这时「触边」不代表人物出界
        out["touches_edge"]["reliable"] = bool(_cover <= 0.60)
        out["moving_cover_pct"] = round(100.0 * _cover, 2)
        if _cover > 0.60:
            out["note"] = ("变化区域覆盖 %.0f%% 画面，可能是运镜/整帧动画；"
                           "此时触边判定不可靠" % (100.0 * _cover))
        elif not moved:
            out["note"] = "两帧差别很小（%.2f%% 像素变化），视为静止" % pct
        else:
            out["note"] = "变化区域在画面内，未触边" if not any(
                out["touches_edge"].get(k) for k in ("left", "right", "top", "bottom")
            ) else "变化区域触到画布边缘"
    else:
        out["moving_bbox_norm"] = None
        out["touches_edge"] = None
        out["moving_cover_pct"] = None
        out["note"] = "两帧完全一致（无变化像素）"
    return out


def compare_frames(a_arr, b_arr, a_label="before", b_label="after"):
    """两帧对比 -> 结构化差异。

    ## 为什么不是只算 mean diff

    `effect_verify.verify_pixel` 已经能算「画面变没变」。但 Agent 想知道的是
    **怎么变的**：

        放大了吗？      -> bbox 面积变化
        出界了吗？      -> touches_edge
        挪位置了吗？    -> bbox 中心的位移
        变亮/变暗？     -> mean 变化
        遮挡了吗？      -> fg_area_pct 变化

    这些都不需要多模态就能答。
    """
    import numpy as np
    A = analyze_frame(a_arr)
    B = analyze_frame(b_arr)
    if "error" in A or "error" in B:
        return {"ok": False, "error": A.get("error") or B.get("error")}

    a = np.asarray(a_arr, np.float32)
    b = np.asarray(b_arr, np.float32)
    # 尺寸不同则先归一到最小公共尺寸（对比才有意义）
    resized = False
    if a.shape != b.shape:
        h = min(a.shape[0], b.shape[0])
        w = min(a.shape[1], b.shape[1])
        a = a[:h, :w]
        b = b[:h, :w]
        resized = True
    d = np.abs(a - b)
    dm = d.mean(axis=2)
    mean_diff = float(dm.mean())
    changed_pct = float((dm > 12.0).mean() * 100.0)

    out = {
        "ok": True,
        "resized": resized,
        "mean_diff": round(mean_diff, 4),
        "changed_pct": round(changed_pct, 3),
        "changed": bool(mean_diff > 0.6 and changed_pct > 0.4),
        a_label: A,
        b_label: B,
        "delta": {},
        "verdict": [],
    }

    dl = out["delta"]
    da = dl
    # 亮度
    dmn = B["mean"] - A["mean"]
    da["mean"] = round(dmn, 3)
    # 前景面积（视觉上的"变大变小"）
    if A.get("fg_size") and B.get("fg_size"):
        sa = A["fg_size"][0] * A["fg_size"][1]
        sb = B["fg_size"][0] * B["fg_size"][1]
        # ★ P1-4 修：这三个是「**变化倍数**」，不是「占画面比例」。
        #
        # 原名 fg_w_ratio 会被读成「前景宽度占比 1.001 = 100.1%」，
        # 实际是「比之前宽了 0.1%」。用户写技能文档时就照名字理解错了。
        #
        # 现在用 *_change_ratio 明确语义，旧名保留做兼容（值相同），
        # 并在 delta_note 里用自然语言写清。
        _r_area = round(float(sb) / max(1.0, float(sa)), 4)
        _r_w = round(B["fg_size"][0] / max(1.0, float(A["fg_size"][0])), 4)
        _r_h = round(B["fg_size"][1] / max(1.0, float(A["fg_size"][1])), 4)
        da["fg_area_change_ratio"] = _r_area
        da["fg_w_change_ratio"] = _r_w
        da["fg_h_change_ratio"] = _r_h
        # 兼容旧字段名（同一个值），标 deprecate 但先不删
        da["fg_area_ratio"] = _r_area
        da["fg_w_ratio"] = _r_w
        da["fg_h_ratio"] = _r_h
        da["_note"] = ("*_change_ratio 是**相对 before 的变化倍数**："
                       "1.0 = 没变，1.1 = 比之前大 10%，0.9 = 小 10%。"
                       "**不是**占画面百分比。")
        # bbox 中心位移（归一化）
        ca = A.get("fg_center") or [0, 0]
        cb = B.get("fg_center") or [0, 0]
        da["center_shift"] = [round(cb[0] - ca[0], 4),
                              round(cb[1] - ca[1], 4)]
    # ★ P1-5：帧间差分版的前景定位。
    #
    # 单帧前景掩膜在复杂背景下不可信（实测满幅繁花背景
    # 时四边全触边）。用两帧差分能把「两帧都有的背景」差掉，
    # 留下「真正变化」的区域 —— 这才是审片时想要的「出界」。
    with contextlib.suppress(Exception):
        da["motion"] = analyze_motion_edges(a_arr, b_arr)

    da["black_pct"] = round(B["black_pct"] - A["black_pct"], 2)
    da["entropy"] = round(B["entropy"] - A["entropy"], 3)

    # ---- 结论：把数字翻成人话 + 机器可判的标记 ----
    v = out["verdict"]
    if da.get("fg_area_change_ratio") is not None:
        r = da["fg_area_change_ratio"]
        if r > 1.10:
            v.append({"kind": "scaled_up", "ratio": r,
                      "text": "前景放大约 %.0f%%" % ((r - 1) * 100)})
        elif r < 0.90:
            v.append({"kind": "scaled_down", "ratio": r,
                      "text": "前景缩小约 %.0f%%" % ((1 - r) * 100)})
    if da.get("center_shift"):
        sx, sy = da["center_shift"]
        if abs(sx) > 0.02 or abs(sy) > 0.02:
            v.append({"kind": "moved", "shift": [sx, sy],
                      "text": "前景中心位移 (%.1f%%, %.1f%%)"
                              % (sx * 100, sy * 100)})
    if abs(dmn) > 3.0:
        v.append({"kind": "brightness",
                  "delta": round(dmn, 2),
                  "text": ("画面变亮 %.1f" % dmn) if dmn > 0
                          else ("画面变暗 %.1f" % -dmn)})
    # 出界：after 触边但 before 没触 -> 新出界
    te_a = A.get("touches_edge") or {}
    te_b = B.get("touches_edge") or {}
    new_out = [k for k in ("left", "right", "top", "bottom")
               if te_b.get(k) and not te_a.get(k)]
    if new_out:
        v.append({"kind": "out_of_frame", "edges": new_out,
                  "text": "★ 前景新触及画面边缘: %s（可能出界）"
                          % "/".join(new_out)})
    if not out["changed"]:
        v.append({"kind": "no_change", "text": "两帧几乎相同"})

    out["verdict_kinds"] = [x["kind"] for x in v]
    return out


def summarize_compare(cmp):
    """把 compare 结果压成一句话。"""
    if not isinstance(cmp, dict) or not cmp.get("ok"):
        return "对比失败：%s" % (cmp or {}).get("error", "未知")
    kinds = cmp.get("verdict_kinds") or []
    if "no_change" in kinds:
        return "两帧几乎相同（mean_diff %.2f）" % cmp.get("mean_diff", 0)
    bits = [x["text"] for x in (cmp.get("verdict") or [])
            if x.get("kind") != "no_change"]
    if not bits:
        return "有细微差异但未达判定阈值（mean_diff %.2f / %.1f%%）" % (
            cmp.get("mean_diff", 0), cmp.get("changed_pct", 0))
    return "；".join(bits)
