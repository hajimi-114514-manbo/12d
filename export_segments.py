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
import time

MANIFEST_NAME = "export_manifest.json"

# 每段帧数下限：太短的段让 manifest 与合并开销占比过高
MIN_SEG_FRAMES = 15
# 段数上限：防止用户设「1 秒一段」把硬盘写爆、合并时开几十个文件
MAX_SEGMENTS = 50

#: 短于此长度的片子**不分段**（用户 2026-12-16：「一分钟以内的视频就不用分段了」）
#:
#: ## 为什么
#:
#: 分段导出的收益是「崩溃后可续传」+「多进程并行加速」，代价是：
#:   · 每段独立 H.264，段头是 I 帧 -> 边界 PSNR 掉到 28.4 dB（GOP 固有）
#:   · 要落 manifest、要合并、要清临时目录
#:   · 子进程冷启动 1~3 秒（段太短时启动开销占比高）
#:
#: 对 60 秒以内的片子，撞上崩溃的概率远低于上述代价 ——
#: 直接单文件直出更干净，也没有分段边界画质损失。
#:
#: ## 怎么用
#:
#: `should_segment(total_sec, want_segment)` 统一判定，两个导出入口
#: （`export.run` / `export.parallel`）都调它。放这里而不是各写一遍，
#: 是因为「分段与否」必须是**一个口径** —— 两个入口给出不同结论时，
#: 用户会看到「同样的片子，换个命令就分成 2 段」。
NO_SEGMENT_BELOW_SEC = 60.0


def should_segment(total_sec, segment_sec=None):
    """这片子该不该分段。

    参数：
        total_sec    实际要导出的时长（秒；配 time_range 时是区间长度）
        segment_sec  调用方想要的段长；None/<=0 表示「本来就不分」

    返回 (do_segment, reason)：
        (False, "...") 不分段，reason 说明原因（给调用方拼进 msg）
        (True,  "")    照常分段
    """
    try:
        t = float(total_sec or 0.0)
    except (TypeError, ValueError):
        t = 0.0
    try:
        seg = float(segment_sec or 0.0)
    except (TypeError, ValueError):
        seg = 0.0
    if seg <= 0:
        return False, "未指定分段长度"
    if t <= 0:
        return False, "没有可导出的时长"
    if t <= NO_SEGMENT_BELOW_SEC:
        return False, ("总长 %.1fs 未超过 %.0fs，单片直出（分段会有边界"
                       "画质损失且省不下多少时间）"
                       % (t, NO_SEGMENT_BELOW_SEC))
    return True, ""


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
            # ★ 2026-12-21：**轨道深度必须进指纹**（3D 视差 / 景深依赖它）。
            #
            # 原来哈希只遍历 clip，不读 track.depth —— 于是「只改轨道深度」
            # （focus 的 BG=0.0 / FIG=0.9）不会改变 proj_hash，分段导出会
            # 误判「工程没变」而复用旧段，景深改了却导出旧画面。
            # 实测：8话 快照只补 depth 时 hash 恒为 1e64c5c0de4a。
            #
            # 无 depth 的轨道不写任何东西 —— 老工程哈希逐位不变。
            _dep = tr.get("depth")
            if _dep is not None and not isinstance(_dep, bool):
                try:
                    items.append("DEPTH:%.4f" % float(_dep))
                    if tr.get("depth_scale") is True:
                        items.append("DEPTH_SCALE")
                except (TypeError, ValueError):
                    pass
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


# ---------------- 并发导出互斥（v3.10.3） ----------------
#
# ## 为什么需要
#
# `_segments` 目录名固定为 `<输出目录>/_segments`，manifest 与段文件都在这。
# 两个导出任务（同目录 + 同区间，或同目录不同区间）同时跑时会：
#   · 争抢同一个 part0001.mp4（后写的覆盖先写的）
#   · 交替写 manifest（保存的状态是两者的混合，续传时全乱）
# 原来没有任何防护（Lock/flock/msvcrt/O_EXCL/pid 全无）。
#
# ## 怎么做
#
# 独占创建一个 `.lock` 文件（O_CREAT|O_EXCL 是原子的），里面写 pid+时间。
#   · 创建成功 -> 拿到租约，可以导出
#   · 已存在 -> 读里面的 pid；进程还活着就拒绝；已死就抢过来（清掉重建）
#
# 为什么不用 msvcrt.locking：那是**文件区域锁**，进程崩溃后由 OS 释放，
# 但我们还需要判断「是不是自己人」以及在持有期间持续心跳。pid + 存活检测
# 更直白，也便于用户在任务管理器里对照。
#
# 局限（写清楚，别假装是完整的分布式锁）：
#   · pid 复用可能误判（概率极低）
#   · 跨机器共享目录不适用
#   · 只在 Windows/Linux 本机单进程族内有效

LOCK_NAME = ".export_lock"


def lock_path(work_dir):
    return os.path.join(str(work_dir), LOCK_NAME)


def _pid_alive(pid):
    """pid 是否还活着（只在本机有效）。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        if os.name == "nt":
            # Windows：OpenProcess 成功即活着（不发信号）
            import ctypes
            _PROCESS_QUERY_LIMITED = 0x1000
            h = ctypes.windll.kernel32.OpenProcess(
                _PROCESS_QUERY_LIMITED, False, pid)
            if not h:
                return False
            try:
                code = ctypes.c_ulong(0)
                ok = ctypes.windll.kernel32.GetExitCodeProcess(
                    h, ctypes.byref(code))
                # STILL_ACTIVE = 259
                return bool(ok) and code.value == 259
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        else:
            os.kill(pid, 0)
            return True
    except (OSError, AttributeError, ValueError):
        return False
    except Exception:
        return False


def acquire_lock(work_dir, note=""):
    """尝试拿到导出租约。返回 (ok, msg)。

    成功时在 work_dir 下留一个 `.export_lock`，调用方**必须**在结束时
    调 release_lock()（哪怕异常也要，用 try/finally）。
    """
    try:
        os.makedirs(str(work_dir), exist_ok=True)
    except OSError as e:
        return False, "无法创建分段目录：%r" % (e,)
    lp = lock_path(work_dir)

    def _write():
        payload = {
            "pid": os.getpid(),
            "since": time.time(),
            "note": str(note or ""),
            "host": os.environ.get("COMPUTERNAME") or "",
        }
        with open(lp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)

    # 先试着独占创建
    try:
        fd = os.open(lp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.close(fd)
        _write()
        return True, ""
    except FileExistsError:
        pass
    except OSError as e:
        return False, "创建锁文件失败：%r" % (e,)

    # 已存在 -> 看持有者是否还活着
    try:
        with open(lp, encoding="utf-8") as f:
            info = json.load(f)
        holder = int(info.get("pid") or 0)
    except Exception:
        holder = 0

    if holder and _pid_alive(holder):
        return False, ("另一个导出任务正在使用这个分段目录（PID %d）。"
                       "请等它结束，或换一个输出目录。" % holder)

    # 持有者已死（残留锁）-> 抢过来。
    #
    # ## v3.10.4（GPT 审查指出 P1-B）：**这里原来是 TOCTOU 竞态**
    #
    # 旧代码：
    #     os.remove(lp)                     # A 和 B 都执行到这里
    #     fd = os.open(lp, O_CREAT|O_EXCL) # A 先建成功 -> B 的 remove 把它删了
    #                                      # -> B 也建成功 -> 两个都以为持有
    #
    # `O_EXCL` 只保证「创建」原子，**不保证「删了再建」整体原子**。
    #
    # 修法：不直接 remove，而是把旧锁**原子重命名**到一个唯一名字再删。
    # `os.replace` 在 NTFS 上是原子的：A/B 同时 replace 时只有一个成功
    # （另一个报 FileNotFoundError，因为它要替换的源已经被挪走了）。
    # 抢到重命名的那个才是新持有者 —— 它紧接着独占创建新锁。
    _steal = lp + ".stale.%d" % os.getpid()
    try:
        os.replace(lp, _steal)         # 原子：只有一个进程能成功
    except FileNotFoundError:
        # 别人抢先挪走了 —— 说明它正在抢。给它一点时间，然后重读。
        for _ in range(20):
            time.sleep(0.01)
            try:
                with open(lp, encoding="utf-8") as f:
                    info2 = json.load(f)
                h2 = int(info2.get("pid") or 0)
            except Exception:
                h2 = 0
            if h2 and h2 != os.getpid() and _pid_alive(h2):
                return False, ("另一个导出任务正在抢同一个分段目录"
                               "（PID %d）。请稍后重试。" % h2)
            if not os.path.exists(lp):
                break                  # 锁被挪走了，可以直接建
        # 落到下面继续尝试独占创建
    except OSError as e:
        return False, "清理残留锁失败：%r" % (e,)
    else:
        with __import__("contextlib").suppress(OSError):
            os.remove(_steal)          # 尽快删掉挪走的旧锁

    try:
        fd = os.open(lp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.close(fd)
        _write()
        return True, ""
    except FileExistsError:
        return False, "抢锁失败：另一个进程刚拿到了锁"
    except OSError as e:
        return False, "抢锁时出错：%r" % (e,)


def release_lock(work_dir):
    """释放租约（不是自己持有的就不动）。"""
    lp = lock_path(work_dir)
    try:
        with open(lp, encoding="utf-8") as f:
            info = json.load(f)
        if int(info.get("pid") or 0) != os.getpid():
            return False
    except Exception:
        pass
    try:
        os.remove(lp)
        return True
    except OSError:
        return False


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


def render_sig(scale=None, animate=None, codec=None, fps=None, backend=None):
    """渲染配置指纹（v3.10.4，修复 P1-C；v3.11.1 加 backend）。

    ## 为什么必须有

    原来 manifest 只有 proj_hash（工程内容）+ range_sig（区间）+ fps。
    **没有分辨率 / 动画开关 / 编码档**，于是：

        先导 1080p，再导 720p 到同一目录
        -> check_project 只看前两者，放行
        -> **复用 1080p 的分段**

    后果：成品分辨率不对（或 compose 时尺寸不匹配报错）。

    ## ★ v3.11.1：加上 backend（L2D 渲染后端）

    实测踩到：把默认后端从 twe 改成 node 后重跑同一区间，
    `check_project` 判定「配置一致」-> **复用 twe 渲染的旧段**，
    于是看起来「612 fps 飞快」，其实一帧都没渲染。

    更糟的是 node 与 twe 的出图**并不相同**（实测同段 6 帧比对
    mean=21.8、37.8% 像素有差异），复用等于混入另一种后端的画面。

    所以后端必须进指纹。格式追加 `|b<name>`：
        "s0.6667|a1|f30.0000|bnode"

    ## 格式

    `"s1.0000|a1|cmp4v|f30.0000|bnode"` —— 各字段值缺省时**不出现**，
    参数全给不出来时返回 `""`（不参与比对，退回老行为）。
    backend 传 None/空 时也不出现，保证老 manifest 仍能命中。

    为什么用竖线分隔而不是 json：manifest 是人可能手看/手改的，
    一行可读的字符串比嵌套 json 更好核对。
    """
    parts = []
    try:
        if scale is not None:
            parts.append("s%.4f" % float(scale))
        if animate is not None:
            parts.append("a%d" % (1 if animate else 0))
        if codec:
            parts.append("c%s" % str(codec).lower())
        if fps is not None:
            parts.append("f%.4f" % float(fps))
        # v3.11.1：后端进指纹（见 docstring）。空值不加，兼容老 manifest。
        if backend:
            parts.append("b%s" % str(backend).strip().lower())
    except (TypeError, ValueError):
        return ""
    return "|".join(parts)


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


def fit_segment_frames(total_frames, segment_frames, parallel):
    """把段长夹到「至少能切出 parallel 段」（v3.10.3）。

    ## 为什么必须有

    `plan_segments` 只看 segment_frames，**完全不知道有几个进程**。
    而调用方（`run_parallel`）也不会拿 parallel 去修正它 ——
    于是用户设「每段 60 秒」导 55 秒区间时，只切出 **1 段**，
    4 个进程里 3 个起来就退出，一点并行都没有。

    2026-12-10 实测踩到：三轮基准全部按「段长 60 秒 / 55 秒区间」跑，
    结果是 1 段，据此得出的「多进程 0.67x 是负收益」结论**完全无效**。

    ## 怎么夹

    目标是 `ceil(total / parallel)`，但要保证：
      · 不小于 MIN_SEG_FRAMES（否则会被 plan_segments 判成单段）
      · 不小于用户给的 segment_frames 的一半（不无限切碎）
      · 切完段数 >= parallel（否则继续缩）

    只有当**用户给的段长会导致段数 < parallel** 时才缩，其余原样返回 ——
    正常配置不受影响。

    参数：
        total_frames     区间总帧数
        segment_frames   用户/调用方给的段长（帧）
        parallel         并行进程数

    返回：修正后的段长（帧）
    """
    total = max(0, int(total_frames or 0))
    seg = int(segment_frames or 0)
    par = max(1, int(parallel or 1))
    if total <= 0 or par <= 1 or seg <= 0:
        return seg
    if seg >= total:
        # 段长比整个区间还长：至少切成 par 段
        return max(MIN_SEG_FRAMES, (total + par - 1) // par)
    n = len(plan_segments(total, seg))
    if n >= par:
        return seg                      # 已经够并行，不动
    # 缩到能切出 par 段；不低于用户段长的一半（避免无限切碎）
    floor = max(MIN_SEG_FRAMES, seg // 2)
    target = max(floor, (total + par - 1) // par)
    for cand in range(target, max(MIN_SEG_FRAMES, seg // 2) - 1, -1):
        if len(plan_segments(total, cand)) >= par:
            return cand
    return target



class SegmentManifest(object):
    """分段导出的进度记录（原子写、可断点续传）。"""

    def __init__(self, work_dir, total_frames=0, fps=0.0, segment_frames=0,
                 out_path="", proj_sig="", range_sig="", render_sig=""):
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
            # v3.10.4（GPT 审查指出 P1-C）：**渲染配置指纹**。
            #
            # 原来只有 proj_hash（工程内容）+ range_sig（区间）+ fps。
            # 没有 scale / animate / codec，于是：
            #   先导 1080p，再导 720p 到同一目录
            #   -> check_project 只看前两者，放行
            #   -> **复用 1080p 的分段**，成品分辨率不对（或画面尺寸错）
            #
            # 存什么：分辨率(scale) + 动画开关 + 编码档 + 帧率，
            # 形如 "s1.0000|a1|cmp4v|f30.0000"（无信息则 ""）。
            "render_sig": str(render_sig or ""),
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
    def check_project(self, cur_sig, cur_range="", cur_render=""):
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

        ## v3.10.3：**旧 manifest 不再放行**（修 v3.10.2 的漏洞）

        v3.10.2 写的是 `if old_r and cur_r and old_r != cur_r` —— 老 manifest
        没有 range_sig（空串是假值）就短路放行，于是升级用户**仍会复用
        另一时段的分段**。2026-12-10 审查指出，属实。

        现在改成：
          · 本次有区间（cur_r 非空）而 manifest 没有（old_r 空）
            -> **判否**（老 manifest 无法证明它属于这个区间，宁可不复用）
          · 本次是全片（cur_r 空）-> 只比 proj_hash（老行为）
          · 两者都有 -> 必须相同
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
        if cur_r:
            if not old_r:
                # 老 manifest（v3.10.1 及更早）没有区间身份，无法证明匹配
                return False, ("旧分段是 v3.10.2 之前产生的，没有记录导出区间，"
                               "无法确认是否属于本次区间；为安全起见重导")
            if old_r != cur_r:
                return False, ("导出区间已改变（%s -> %s），"
                               "旧分段是另一个时间段的画面，不能续传，需要重新导出"
                               % (old_r, cur_r))
        else:
            # 本次是全片：老 manifest 若记录了区间，说明它是某个区间导出的
            # 残留，不能当全片用。
            #
            # ★ v3.11.1：**区分「区间段不能用」和「数据无效」**
            #
            # 用户实测（2026-12-14）：
            #   「manifest 里 range_sig = "0:+18121"（我用 time_range 导的），
            #     export.resume 直接返回『旧分段属于区间 0:+18121，不是全片；
            #     全片导出不能复用它』
            #     但 proj_hash 与 current_hash 相同（bcbe892465c1），
            #     数据其实完全有效。区间导出的段不该被判定为不可续传。」
            #
            # 他的话对了一半：**这些段确实不能当全片用**（区间起点/长度不同），
            # 但原提示让人误以为「数据坏了，得重导」，于是白白丢掉 136 MB。
            #
            # 现在的处理：
            #   · range_sig 以 "0:+N" 开头（区间就从 0 开始）且 N 与本次
            #     全片帧数一致  -> 等价于全片，直接放行
            #   · 否则仍拒绝（段位置确实对不上），但提示改成
            #     「旧段属于区间 X，只能用于同一区间的续传；本次要导全片，
            #       请用 export.run 指定相同区间，或让它重新导全片」
            #     —— 明确「数据没坏、只是用途不同」，并给出可行路径。
            if old_r:
                # 形如 "1200:+1650"（起始帧:+段帧数）
                _import_range = old_r
                _is_zero_start = False
                _n_frames = None
                try:
                    if ":" in old_r:
                        _a, _b = old_r.split(":", 1)
                        _is_zero_start = int(_a) == 0
                        _n_frames = int(str(_b).lstrip("+"))
                except (TypeError, ValueError):
                    _is_zero_start = False
                    _n_frames = None
                if _is_zero_start and _n_frames is not None and \
                        _n_frames == int(self.data.get("total_frames") or -1):
                    # 0 起点且帧数一致 = 事实上就是全片，放行
                    pass
                else:
                    return False, (
                        "旧分段属于区间 %s（有效数据，未损坏），但它只能用于"
                        "**同一区间**的续传；本次要导全片，段的位置对不上。"
                        "两个选择：① 用 export.run 指定相同的 from_sec/to_sec "
                        "续在这个目录；② 换一个成品路径导全片（旧段不会被删，"
                        "会自动归档到 _segments/_archive_*）" % _import_range)
        # ---- v3.10.4（P1-C）：渲染配置比对 ----
        old_rs = str(self.data.get("render_sig") or "")
        cur_rs = str(cur_render or "")
        if cur_rs and old_rs and old_rs != cur_rs:
            return False, ("渲染配置已改变（%s -> %s），"
                           "旧分段是另一套分辨率/动画/编码的产物，"
                           "不能续传，需要重新导出" % (old_rs, cur_rs))
        if cur_rs and not old_rs:
            return False, ("旧分段是 v3.10.4 之前产生的，没有记录渲染配置，"
                           "无法确认是否匹配；为安全起见重导")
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
