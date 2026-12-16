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

ROOT = r"D:\work\puppet\muppet_studio"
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


def _render(wb, proj, t, w=None, h=None, subtitle=True):
    """渲染一帧。返回 (arr, err)。"""
    import copy
    import numpy as np
    import video_export as VE
    W = int(w or proj.get("width") or 1920)
    H = int(h or proj.get("height") or 1080)
    p = copy.copy(proj)
    p["width"], p["height"] = W, H
    try:
        arr = VE.compose_frame(
            p, float(t), wb._sources.get,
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
        out["touches_edge"] = {
            "left": x0 <= 1, "right": x1 >= W - 2,
            "top": y0 <= 1, "bottom": y1 >= H - 2,
        }
    else:
        out["fg_bbox"] = None
        out["fg_size"] = None
        out["touches_edge"] = None

    # ---- 灰度熵（细节量）----
    gray = np.clip(lum, 0, 255).astype(np.uint8)
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    p = hist / max(1.0, hist.sum())
    p = p[p > 0]
    out["entropy"] = round(float(-(p * np.log2(p)).sum()), 3)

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
        da["fg_area_ratio"] = round(float(sb) / max(1.0, float(sa)), 4)
        da["fg_w_ratio"] = round(B["fg_size"][0] / max(1.0, float(
            A["fg_size"][0])), 4)
        da["fg_h_ratio"] = round(B["fg_size"][1] / max(1.0, float(
            A["fg_size"][1])), 4)
        # bbox 中心位移（归一化）
        ca = A.get("fg_center") or [0, 0]
        cb = B.get("fg_center") or [0, 0]
        da["center_shift"] = [round(cb[0] - ca[0], 4),
                              round(cb[1] - ca[1], 4)]
    da["black_pct"] = round(B["black_pct"] - A["black_pct"], 2)
    da["entropy"] = round(B["entropy"] - A["entropy"], 3)

    # ---- 结论：把数字翻成人话 + 机器可判的标记 ----
    v = out["verdict"]
    if da.get("fg_area_ratio") is not None:
        r = da["fg_area_ratio"]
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
