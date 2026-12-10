# -*- coding: utf-8 -*-
"""分段导出与断点续传（v3.8.3）。

## 为什么做这个

剧本创作会话的实测需求：它导出 17:55 的片子要 100 分钟，如果导到 90%
出错，只能从头再来。今天上午它已因改需求中断过 3 次导出（v6/v7 都废了）。
它原话：「对你来说这是改架构，对我来说是能不能在 2 小时内交付一版的区别。」

所以这条降的是**失败成本**，不是省时间。

## 本机 ffmpeg 的硬约束（实测，决定了方案形态）

    · 无任何视频编码器（libx264/mpeg4/h264/mp4v 全部失败）
    · 无任何视频解码器（-decoders 里视频段是空的）
    · 无 concat demuxer、无 concat 协议
    · 只有 -c:v copy 可用、-c:a aac 可用；muxer 只有 f32le/ipod/mov/wav

因此：
  ❌ 不能用 `ffmpeg -f concat` 拼接（没 demuxer）
  ❌ 不能让 ffmpeg 解码重编码合并（没解码器/编码器）

## 所以采用这条（已实测可行）

    1. 只对**画面**分段：part001.mp4 / part002.mp4 ...（各段只有视频流）
    2. 音频**始终整条混一次**（不参与分段）
       —— 这样配音永远不会在句子中间被切断，且断点续传时音频不用重算
       这条是剧本创作会话提的，比我原来「音频也分段」的方案好
    3. 合并：cv2 逐段读帧 -> 写一个新 mp4 -> ffmpeg -c:v copy 加音轨
       实测 320x180 90 帧：1036 fps，段序正确，成品有视频+音频流

## manifest 的作用

每段写完在 manifest.json 里记一笔（原子写）。断点续传时：
  · 段文件存在 + 帧数对 + 标记完成 -> 跳过
  · 否则重跑该段
这样中途失败只重跑坏段。

## 设计取舍

· **帧数校验而非哈希**：段文件可能有几百 MB，算哈希太慢；帧数能抓到
  「写一半就断了」这种最常见的情况，代价几乎为零。
· **manifest 原子写**：先写 .tmp 再 os.replace，断电不会留半个 JSON。
· **不记录绝对路径**：manifest 里只存相对于工程目录的段文件名，
  这样整个工程目录可以搬走。
"""
import json
import os

MANIFEST_NAME = "export_manifest.json"

# 每段帧数下限：太短的段让 manifest 与合并开销占比过高
MIN_SEG_FRAMES = 15
# 段数上限：防止用户设「1 秒一段」把硬盘写爆、合并时开几十个文件
MAX_SEGMENTS = 50


def proj_hash(proj, aid=None):
    """工程内容指纹，用于**防止拿旧段拼新片**。

    为什么必须有（剧本创作会话提醒，我一开始漏了）：
      分段导出是「先导 part001... 再合并」。如果用户中途改了工程
      （挪背景、改台词、换模型），然后调 export.resume，
      已完成的段是**旧工程的画面**，新补的段是**新工程的画面**，
      拼起来就是音画错乱、场景跳变，而且**不会报任何错**。

    ## v3.8.5 修复：同一工程重新 load 后指纹会变（2026-12-02 深夜实测）

    实测现场：
        manifest 记录   02c3cf54e466   （导出时用内存版 proj 算的）
        重启后算       0dfb674f4962   （从 json 文件 load 后算的）

    根因：原来第 78 行取的是 `proj.get("duration")`。
    但工程 json 里**没有 duration 字段**（存的是 tracks/clips，
    时长是导出时用 project_duration() 现算的），所以：
        · 内存版：可能被程序填过 -> 有值
        · 文件版：重新 load -> None -> 按 0.0 算
    两者算出不同指纹。

    后果比不分段更糟：
        崩溃 -> 重启 -> export.resume -> 指纹不符
        -> check_project 返回 False -> **清空所有段 + 删 manifest**
        -> 从头重来。而不分段崩了只留残片（不占地方也不会主动删）。

    修法（三条一起做）：
      ① **duration 不再信任 proj 里的字段**，一律用
         video_model.project_duration() 现算 —— 它是从 clips 推导的，
         内存版和文件版结果必然一致。
      ② fps/width/height 用规范化数值（float/int），避免
         "30" 与 30.0 这类序列化差异。
      ③ 全程只用「从 clips 能推导出来的东西」，
         不读任何可能被程序填充的派生字段。

    哈希什么：轨道+clip 的起止与素材路径、动作、表情、布局，
    台词，特效指令。**不取** UI 状态类字段（选中项/缩放/视口），
    **不取** duration 这类派生字段。

    返回 12 位十六进制（够用且好读）。
    """
    import hashlib
    try:
        items = []
        # ① 时长现算（不读 proj["duration"]，那个可能是 None 或被填过）。
        #    这是本次修复的核心 —— 内存版与文件版都能得出同一个值。
        try:
            import video_model as _V
            _dur = float(_V.project_duration(proj, aid) or 0.0)
        except Exception:
            _dur = 0.0
            for _tr in (proj.get("tracks") or []):
                for _c in (_tr.get("clips") or []):
                    _dur = max(_dur,
                               float(_c.get("start") or 0.0)
                               + float(_c.get("dur") or 0.0))
        items.append("dur=%.3f" % _dur)
        # ② 数值规范化：避免 "30" vs 30.0、1920 vs "1920" 的序列化差异
        try:
            _fps = float(proj.get("fps") or 0.0)
        except (TypeError, ValueError):
            _fps = 0.0
        items.append("fps=%.4f" % _fps)
        try:
            _w = int(proj.get("width") or 0)
            _h = int(proj.get("height") or 0)
        except (TypeError, ValueError):
            _w = _h = 0
        items.append("wh=%dx%d" % (_w, _h))
        # 轨道与 clip：只取影响画面的
        for tr in (proj.get("tracks") or []):
            if tr.get("hidden"):
                continue
            trn = str(tr.get("name") or "")
            # 多幕工程只算当前幕（与导出范围一致）
            if aid is not None and tr.get("aid") not in (None, aid):
                continue
            for c in (tr.get("clips") or []):
                cs = c.get("source") or {}
                items.append("|".join([
                    trn,
                    "%.3f" % float(c.get("start") or 0.0),
                    "%.3f" % float(c.get("dur") or 0.0),
                    "%.3f" % float(c.get("src_in") or 0.0),
                    "%.3f" % float(c.get("speed") or 1.0),
                    str(c.get("kind") or ""),
                    str(cs.get("kind") or ""),
                    str(cs.get("path") or ""),
                    str(c.get("motion") or ""),
                    str(c.get("expression") or ""),
                    str(c.get("x") or ""),
                    str(c.get("y") or ""),
                ]))
        # 台词影响混音
        for ln in (proj.get("dialogue") or []):
            items.append("D:%.3f:%s:%.3f"
                         % (float(ln.get("t") or 0.0),
                            str(ln.get("text") or "")[:60],
                            float(ln.get("dur") or 0.0)))
        # 特效指令影响画面
        for e in (proj.get("effects") or []):
            items.append("E:%.3f:%s:%s"
                         % (float(e.get("start") or 0.0),
                            str(e.get("name") or ""),
                            str(e.get("cmd") or "")[:120]))
        blob = "\n".join(items).encode("utf-8", "replace")
        return hashlib.sha1(blob).hexdigest()[:12]
    except Exception:
        # 算不出来就返回空 —— 空值不参与比对（不阻断，但也不假装安全）
        return ""


def part_name(index):
    """段文件名（1 基）。补零到 4 位，保证按文件名排序等于按时间排序。"""
    return "part%04d.mp4" % int(index)


def range_sig(time_range, fps, full_total):
    """导出区间指纹（v3.10.2，修复 P1-1）。

    参数：
        time_range  (start_sec, end_sec)；None = 全片
        fps         帧率
        full_total  全片总帧数（用于算出绝对起始帧号）

    返回 "起帧:+帧数"（如 "1200:+1650"）或 ""（全片 / 参数非法）。

    ## 为什么必须有

    实测 bug（2026-12-10）：同一成品目录、同一工程，
    先导 200~201s 再导 100~101s —— 两个区间 total_frames 都是 30、
    proj_hash 相同 -> check_project 判定可续传 -> **直接复用旧段**。
    产物画面是错的，且第二轮只花 1.2s（没渲染）。

    两个不同区间的帧数完全可能相同（55 秒区间都是 1650 帧），
    所以 proj_hash + total_frames 不足以区分。

    ## 为什么用帧号不用秒

    帧号是整数，不受浮点误差影响（0.1+0.2 那类），
    且与 manifest.parts 里的 start 语义一致，便于人工核对。

    ## 全片为什么返回 ""

    全片是默认语义，返回 "" 让老 manifest 也能匹配上
    （它们本来就没有这个字段）。只有「明确指定了区间」才写指纹。
    """
    if time_range is None:
        return ""
    try:
        a = float(time_range[0])
        b = float(time_range[1])
        f = float(fps or 0.0)
        if f <= 0 or b <= a or a < 0:
            return ""
        f0 = max(0, int(round(a * f)))
        f1 = int(round(b * f))
        if full_total and full_total > 0:
            f1 = min(int(full_total), f1)
        n = max(1, f1 - f0)
        return "%d:+%d" % (f0, n)
    except (TypeError, ValueError, IndexError):
        return ""


def manifest_path(work_dir):
    return os.path.join(str(work_dir), MANIFEST_NAME)


# ---------------- 分段目录的隔离边界（v3.10.2 记录） ----------------
#
# `_segments` 目录名是**固定的**（`<输出目录>/_segments`），不含输出文件名。
# 影响：同一目录下两个不同输出文件会**共用**这个分段目录。
#
# 实测行为（2026-12-10 验收 T9）：
#   同目录 x.mp4（200~202s）、y.mp4（100~102s）
#   -> y 的 range_sig 与 x 不同 -> check_project 判否 -> 旧段作废重导
#   -> 结论正确（两片不串）
#
# 但两个输出文件如果用**完全相同的区间**，会共用同一份分段 ——
# 这不是 bug（内容确实相同，复用是收益），但有两个副作用：
#   ① manifest 的 out_path 只记最后一次，看不出是谁的段
#   ② 并发导出两片会互相覆盖（同一目录下不建议并发）
#
# 若要彻底隔离，可把目录名改成包含输出文件名哈希，代价是
# 「同区间不同输出」不能再复用分段（多占磁盘 + 多一次渲染）。
# 当前保留固定名：用户实际用法多是「一次导一片」，复用收益更大。


def _atomic_write_json(path, obj):
    """原子写 JSON：先 .tmp 再 os.replace（断电不留半截文件）。"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.flush()
        with __import__("contextlib").suppress(Exception):
            os.fsync(f.fileno())
    os.replace(tmp, path)


def count_frames(path):
    """读视频帧数；读不到返回 -1（调用方按「不可信」处理）。"""
    try:
        import cv2
        cap = cv2.VideoCapture(path)
        try:
            n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        finally:
            cap.release()
        return n if n > 0 else -1
    except Exception:
        return -1


def plan_segments(total_frames, segment_frames):
    """把总帧数切成若干段，返回 [(index, start, count)]（1 基 index）。

    segment_frames <= 0 或 >= total_frames -> 单段（等于不分段）。
    """
    total = max(0, int(total_frames))
    seg = int(segment_frames or 0)
    if total <= 0:
        return []
    if seg < MIN_SEG_FRAMES or seg >= total:
        return [(1, 0, total)]
    out = []
    start = 0
    idx = 1
    while start < total:
        cnt = min(seg, total - start)
        # 尾段太短就并进前一段（避免出现 2 帧的碎片段）
        if 0 < cnt < MIN_SEG_FRAMES and out:
            pi, ps, pc = out[-1]
            out[-1] = (pi, ps, pc + cnt)
            break
        out.append((idx, start, cnt))
        start += cnt
        idx += 1
    return out


class SegmentManifest(object):
    """分段导出的进度记录（原子写、可断点续传）。"""

    def __init__(self, work_dir, total_frames=0, fps=0.0, segment_frames=0,
                 out_path="", proj_sig="", range_sig=""):
        self.dir = str(work_dir)
        self.path = manifest_path(self.dir)
        self.data = {
            "version": 1,
            "out_path": str(out_path or ""),
            "total_frames": int(total_frames or 0),
            "fps": float(fps or 0.0),
            "segment_frames": int(segment_frames or 0),
            # v3.8.3：工程指纹。resume 时比对，不一致就拒绝续传 ——
            # 否则拿旧段拼新片，音画错乱且不报错。
            "proj_hash": str(proj_sig or ""),
            # v3.10.2：**导出区间指纹**（修复 P1-1）。
            #
            # 实测 bug（2026-12-10 复现）：
            #   同一成品目录、同一工程，先导 200~201s，再导 100~101s
            #   -> 两个区间的 total_frames 都是 30、proj_hash 都是同一个
            #   -> check_project 判定「可以续传」
            #   -> **导 B 时直接复用了 A 的分段，成品画面是错的**
            #   -> 而且 B 只花 1.2s（A 要 3.7s），因为压根没渲染
            #
            # 两个不同区间的帧数完全可能相同（55 秒区间都是 1650 帧），
            # 所以只靠 proj_hash + total_frames 无法区分。
            #
            # 存什么：区间起点帧号 + 帧数，形如 "1200:+1650"（无区间则 ""）。
            # 为什么不用浮点秒：帧号是整数，不受 0.1+0.2 这类浮点误差影响，
            # 且与 parts 的 start 语义一致。
            "range_sig": str(range_sig or ""),
            "parts": {},          # "1" -> {file, start, frames, done}
            "audio": "",          # 音频 wav 文件名（整条，不分段）
            "merged": False,
        }

    # ---- 读写 ----
    def load(self):
        """读已有 manifest；不存在/损坏都当作全新（返回 False）。"""
        if not os.path.isfile(self.path):
            return False
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                return False
            if int(d.get("version") or 0) != 1:
                return False
            if not isinstance(d.get("parts"), dict):
                return False
            self.data.update(d)
            return True
        except Exception:
            return False

    def save(self):
        os.makedirs(self.dir, exist_ok=True)
        _atomic_write_json(self.path, self.data)

    # ---- 规划 ----
    def plan(self):
        """按 total_frames / segment_frames 生成段清单（已存在的段保留状态）。"""
        segs = plan_segments(self.data.get("total_frames"),
                             self.data.get("segment_frames"))
        parts = {}
        old = self.data.get("parts") or {}
        for idx, start, cnt in segs:
            key = str(idx)
            prev = old.get(key) or {}
            parts[key] = {
                "file": part_name(idx),
                "start": int(start),
                "frames": int(cnt),
                # done 只保留旧记录里的，具体有效性由 verify() 复核
                "done": bool(prev.get("done")),
            }
        self.data["parts"] = parts
        self.save()
        return segs

    # ---- 校验与断点 ----
    def verify(self, strict_frames=True):
        """复核每段的实际文件，更新 done 标记。返回 (可用段数, 总段数)。

        判定为「已完成」需同时满足：
          1. manifest 里标了 done
          2. 文件存在且非空
          3. 帧数与记录一致（strict_frames=False 时只要求 >0）
        这样即使上次崩溃时 manifest 已写但文件没写完，也能识别出来重跑。
        """
        parts = self.data.get("parts") or {}
        ok = 0
        for key, p in parts.items():
            f = os.path.join(self.dir, p.get("file") or "")
            good = bool(p.get("done")) and os.path.isfile(f) \
                and os.path.getsize(f) > 0
            if good and strict_frames:
                n = count_frames(f)
                good = (n > 0 and abs(n - int(p.get("frames") or 0)) <= 2)
            if not good:
                p["done"] = False
            else:
                ok += 1
        self.save()
        return ok, len(parts)

    def pending(self):
        """还没完成的段 [(index, start, count)]，按 index 升序。"""
        parts = self.data.get("parts") or {}
        out = []
        for key, p in parts.items():
            if p.get("done"):
                continue
            try:
                out.append((int(key), int(p.get("start") or 0),
                            int(p.get("frames") or 0)))
            except (TypeError, ValueError):
                continue
        out.sort(key=lambda x: x[0])
        return out

    def mark_done(self, index, frames=None):
        """标记某段完成并落盘（写完立刻存，崩溃也只丢最后一段）。"""
        key = str(int(index))
        p = (self.data.get("parts") or {}).get(key)
        if not p:
            return False
        p["done"] = True
        if frames is not None:
            p["frames"] = int(frames)
        self.save()
        return True

    def all_done(self):
        parts = self.data.get("parts") or {}
        return bool(parts) and all(p.get("done") for p in parts.values())

    # ---- 工程一致性（v3.8.3）----
    def check_project(self, cur_sig, cur_range=""):
        """比对当前工程指纹与 manifest 里记录的。

        返回 (ok, reason)：
          ok=True  可以续传（或没有可比对的信息，不阻断）
          ok=False 工程已变化 / 导出区间已变，**必须重导**，不能拿旧段拼新片

        ## v3.10.2：加区间比对（修复 P1-1）

        原来只比 proj_hash。但「同一工程的另一个时间段」proj_hash 相同、
        total_frames 也可能相同（55 秒区间都是 1650 帧），
        于是会**直接复用另一段时间的分段** —— 实测复现：
        导 200~201s 后再导 100~101s，B 的中间帧与 A 完全相同，
        且 B 只花 1.2s（没渲染）。

        现在多比一个 range_sig（形如 "1200:+1650"）。
        两者都为空时仍按老行为放行（兼容 v3.10.1 及更早的 manifest）——
        但那种情况下 total_frames 不同就会走 plan() 重建，风险已大幅降低。
        """
        old = str(self.data.get("proj_hash") or "")
        cur = str(cur_sig or "")
        if old and cur and old != cur:
            return False, ("工程已改动（指纹 %s -> %s），"
                           "旧分段与新画面不一致，不能续传，需要重新导出"
                           % (old, cur))
        # ---- 区间比对 ----
        old_r = str(self.data.get("range_sig") or "")
        cur_r = str(cur_range or "")
        if old_r and cur_r and old_r != cur_r:
            return False, ("导出区间已改变（%s -> %s），"
                           "旧分段是另一个时间段的画面，不能续传，需要重新导出"
                           % (old_r, cur_r))
        # 任一方没有信息 -> 不阻断（老 manifest 兼容），但要能看见
        return True, ""

    def part_path(self, index):
        return os.path.join(self.dir, part_name(index))

    def set_audio(self, name):
        self.data["audio"] = str(name or "")
        self.save()

    def set_merged(self, ok):
        self.data["merged"] = bool(ok)
        self.save()


# ---------------- 合并 ----------------
def merge_parts(work_dir, out_path, fps, size,
                manifest=None, audio_path=None, on_progress=None):
    """把各段视频合并成一个 mp4，并把整条音频合进去。

    参数：
      work_dir    段文件所在目录
      out_path    成品路径
      fps         帧率（VideoWriter 需要）
      size        (W, H)
      manifest    SegmentManifest（用来按序取段；None 则按文件名排序）
      audio_path  整条音频 wav；None/不存在 -> 输出无声视频
      on_progress 回调 (written, total)

    返回 (ok, msg, info)。**失败不抛异常**，调用方据 msg 提示用户。

    实现要点（为什么这么做）：
      · 用 cv2 逐段读帧再写一个新文件 —— 本机 ffmpeg 没有视频编解码器，
        不能用 concat/copy 拼接
      · 写完后用 ffmpeg -c:v copy + aac 加音轨 —— 这是本机唯一可用的 mux 路径
      · 段顺序按 manifest 的 index，不按文件名 glob（避免残留旧段混进来）
    """
    import cv2
    import video_export as VE

    W, H = int(size[0]), int(size[1])
    # 1) 确定段顺序
    files = []
    if manifest is not None:
        parts = manifest.data.get("parts") or {}
        for key in sorted(parts, key=lambda k: int(k)):
            p = parts[key]
            fp = os.path.join(work_dir, p.get("file") or "")
            if os.path.isfile(fp) and os.path.getsize(fp) > 0:
                files.append(fp)
    if not files:
        for n in sorted(os.listdir(work_dir)):
            if n.startswith("part") and n.endswith(".mp4"):
                files.append(os.path.join(work_dir, n))
    if not files:
        return False, "没有找到任何分段文件（%s）" % work_dir, {}

    # 2) 合并视频
    #
    # v3.9.8 **关键改动：优先用 ffmpeg concat demuxer + -c copy（纯流复制）**
    #
    # 旧实现是「cv2 逐段读帧 -> 写一个新文件」，注释理由是
    # 「本机 ffmpeg 没有视频编解码器，不能用 concat/copy 拼接」。
    #
    # **那个理由已经不成立了。** 实测本机 tools/ffmpeg/ffmpeg.exe
    # （ffmpeg 15.9.0）实际能力：
    #     · concat demuxer      ✅（-demuxers 里有 "D  concat"）
    #     · h264 解码器          ✅（h264 / h264_qsv / h264_cuvid）
    #     · 视频编码器 185 个     ✅（h264_nvenc / h264_amf / mpeg4 / hevc_nvenc…）
    #     · mp4 / mov muxer      ✅
    # 旧注释说的「-encoders 只有 aac/pcm_*」大概是更早的另一个 ffmpeg 构建。
    #
    # 为什么要换：逐帧重编码带来**二次编码损失**。实测同一段素材
    # 「整片 1 段 vs 子进程 2 段」的最终 PSNR 只有 28.4 dB，
    # 而编码前的 RGB 哈希证明渲染层是一致的（差异纯属编码链路）。
    #
    # concat copy 实测（两份 157.8 KB / 60 帧的段 -> 314.1 KB / 120 帧）：
    #     · 大小比值 0.995（纯复制，无膨胀）
    #     · Stream mapping: copy / copy
    #     · speed=560x（比逐帧重编码快几百倍）
    #     · 帧数、尺寸、fps 全部正确
    #
    # 失败就回退旧路径（段编码参数不一致时 concat 可能失败，
    # 比如某段是 mp4v、某段是 avc1）。回退保证不倒退。
    tmp_video = os.path.join(work_dir, "_merged_video.mp4")
    if os.path.isfile(tmp_video):
        with __import__("contextlib").suppress(OSError):
            os.remove(tmp_video)

    written = 0
    used_concat = False
    _concat_note = ""
    # v3.9.8：fps_mismatch 只在「回退重编码」分支里才有意义，
    # 但它要进返回值 —— 必须在这里先初始化，否则 concat 成功时
    # 结尾构造 info 会 UnboundLocalError。
    fps_mismatch = []
    ff = VE.ffmpeg_path()
    if ff and len(files) >= 1:
        try:
            import subprocess
            _lst = os.path.join(work_dir, "_concat_list.txt")
            # concat demuxer 的 file 指令：路径里的单引号要转义
            with open(_lst, "w", encoding="utf-8") as _lf:
                for fp in files:
                    _p = os.path.abspath(fp).replace("'", r"'\''")
                    _lf.write("file '%s'\n" % _p)
            r = subprocess.run(
                [ff, "-y", "-f", "concat", "-safe", "0", "-i", _lst,
                 "-c", "copy", "-f", "mp4", tmp_video],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, creationflags=0x08000000,
                timeout=1800)
            if r.returncode == 0 and os.path.isfile(tmp_video) \
                    and os.path.getsize(tmp_video) > 0:
                # 帧数校验：concat 出的帧数应等于各段之和
                total_expected = 0
                if manifest is not None:
                    with __import__("contextlib").suppress(Exception):
                        total_expected = sum(
                            int((manifest.data["parts"].get(str(i), {})
                                 or {}).get("frames") or 0)
                            for i in range(1, len(files) + 1))
                cap = cv2.VideoCapture(tmp_video)
                n_got = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                cap.release()
                if total_expected and abs(n_got - total_expected) > 2:
                    # 帧数对不上：可能是段编码参数不一致，回退
                    _concat_note = (
                        "｜⚠ concat 帧数 %d 与期望 %d 不符，回退重编码"
                        % (n_got, total_expected))
                    with __import__("contextlib").suppress(OSError):
                        os.remove(tmp_video)
                else:
                    written = n_got
                    used_concat = True
            else:
                _tail = ""
                with __import__("contextlib").suppress(Exception):
                    _tail = (r.stderr or b"").decode(
                        "utf-8", "replace").strip().splitlines()[-1][:120]
                _concat_note = "｜⚠ concat 失败（%s），回退重编码" % _tail
        except Exception as _ce:
            _concat_note = "｜⚠ concat 异常（%r），回退重编码" % (_ce,)

    if not used_concat:
        # ---- 回退：cv2 逐段读帧重编码（旧路径，保留兜底） ----
        vw = cv2.VideoWriter(tmp_video, cv2.VideoWriter_fourcc(*"mp4v"),
                             float(fps or 30.0), (W, H))
        if not vw.isOpened():
            return False, "无法创建合并用的编码器（cv2 mp4v）", {}

        total_expected = 0
        if manifest is not None:
            total_expected = sum(int((manifest.data["parts"].get(str(i), {})
                                      or {}).get("frames") or 0)
                                 for i in range(1, len(files) + 1))
        # （fps_mismatch 已在上面初始化，这里不再重复）
        try:
            for fi, fp in enumerate(files):
                cap = cv2.VideoCapture(fp)
                if not cap.isOpened():
                    cap.release()
                    vw.release()
                    return False, "打开分段失败：%s" % os.path.basename(fp), {}
                # v3.8.3：**每段 fps 必须一致**，否则合并后整片变速。
                try:
                    _pfps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
                    if _pfps > 1.0 and abs(_pfps - float(fps or 30.0)) > 0.5:
                        fps_mismatch.append(
                            "%s: %.2ffps（应为 %.2f）"
                            % (os.path.basename(fp), _pfps,
                               float(fps or 30.0)))
                except Exception:
                    pass
                while True:
                    ok, frame = cap.read()
                    if not ok:
                        break
                    if frame.shape[0] != H or frame.shape[1] != W:
                        frame = cv2.resize(frame, (W, H),
                                           interpolation=cv2.INTER_AREA)
                    vw.write(frame)
                    written += 1
                    if on_progress and written % 60 == 0:
                        with __import__("contextlib").suppress(Exception):
                            on_progress(written, total_expected or written)
                cap.release()
        finally:
            vw.release()
        # fps 告警只在这一路径有意义（concat 是流复制，fps 不会变）
        if fps_mismatch:
            _concat_note += "｜⚠ %d 段 fps 与目标 %.2f 不符（可能变速）：%s" % (
                len(fps_mismatch), float(fps or 30.0),
                "；".join(fps_mismatch[:3]))

    if written <= 0:
        return False, "合并后一帧都没有（分段可能全坏）", {}

    # 3) 加音轨
    msg = "已合并 %d 帧（%d 段%s）" % (
        written, len(files), "，流复制" if used_concat else "") + _concat_note
    final_out = out_path
    if audio_path and os.path.isfile(audio_path):
        ff = VE.ffmpeg_path()
        if ff:
            odir = os.path.dirname(os.path.abspath(out_path)) or "."
            muxed = os.path.join(odir, "_merged_with_audio.mp4")
            with __import__("contextlib").suppress(OSError):
                if os.path.isfile(muxed):
                    os.remove(muxed)
            import subprocess
            try:
                r = subprocess.run(
                    [ff, "-y", "-i", tmp_video, "-i", audio_path,
                     "-c:v", "copy", "-c:a", "aac", "-shortest"]
                    + VE.ffmpeg_mux_args(muxed) + [muxed],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE, creationflags=0x08000000,
                    timeout=900)
                if r.returncode == 0 and os.path.isfile(muxed) \
                        and os.path.getsize(muxed) > 0:
                    final_out = muxed
                    msg += "，已含音轨"
                else:
                    _tail = ""
                    with __import__("contextlib").suppress(Exception):
                        _tail = (r.stderr or b"").decode(
                            "utf-8", "replace").strip().splitlines()[-1][:150]
                    msg += "，音轨合流失败%s（输出无声）" % (
                        "（%s）" % _tail if _tail else "")
            except Exception as e:
                msg += "，音轨合流异常（%r）" % (e,)
        else:
            msg += "，未找到 ffmpeg（输出无声）"
    else:
        msg += "（无音频）"

    # 4) 落盘到目标位置
    try:
        if final_out != out_path:
            try:
                os.replace(final_out, out_path)
            except OSError:
                import shutil as _sh
                _sh.copyfile(final_out, out_path)
                with __import__("contextlib").suppress(OSError):
                    os.remove(final_out)
        else:
            try:
                os.replace(tmp_video, out_path)
            except OSError:
                import shutil as _sh
                _sh.copyfile(tmp_video, out_path)
    except Exception as e:
        return False, "合并产物写盘失败：%r" % (e,), {}

    # 5) 清理中间文件
    for p in (tmp_video,):
        with __import__("contextlib").suppress(OSError):
            if p != final_out and os.path.isfile(p):
                os.remove(p)

    return True, msg, {"frames": written, "parts": len(files),
                       "path": out_path,
                       "fps_mismatch": fps_mismatch}
