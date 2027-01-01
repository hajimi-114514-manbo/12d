# -*- coding: utf-8 -*-
"""DSH 联动远程控制（A4 / task-27）。

纯 stdlib HTTP 服务：把外部（DSH / 脚本 / 浏览器）发来的命令，安全地派发到
视频工作台的**主线程**执行。**HTTP 线程绝不碰任何 Qt 对象**——这是本模块的
硬边界（task-18 tier 检测线程化教训：跨线程碰 Qt 会崩）。

线程模型（照 task-27 地图第 4 节结论）：
    HTTP 线程解析 JSON -> 把 (cmd, args, reply_queue) 放进模块级队列
    -> _schedule(wb, drain) 排回主线程（QObject.after，本机无 after 时用
    QTimer.singleShot(0,...)，均跨线程安全）-> 主线程 drain 逐条执行并把
    {ok,msg,data} 写进 reply_queue -> HTTP 线程 reply.get(timeout) 返回。
    dispatch 抛异常也回 {ok:false,msg}，不静默吞掉。

安全边界：只绑定 **127.0.0.1**、**无鉴权**——仅本机进程可用，勿用于暴露到
公网（无 token / 无鉴权，任何本机程序都能下发命令）。
"""
import json
import os
import sys
import queue
import re
import threading
import time
import tempfile

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import contextlib
import ui_toast as TOAST

DEFAULT_PORT = 8765
_MAX_BODY = 2 * 1024 * 1024      # 请求体 2MB 上限（防内存 DoS）
_HERE = os.path.dirname(os.path.abspath(__file__))
_REPLY_TIMEOUT = 10.0      # HTTP 线程等待主线程回包的超时（秒），可被测试调小

# ★ v3.11.21：**按命令覆盖超时**
#
# 为什么需要：`_REPLY_TIMEOUT` 是全局 10 秒，但有些命令天生就慢：
#
#   voice.map    要扫参考音频库（本机 8722 个文件 / 2.38 GB）
#                —— 优化前 116 秒，优化后应 <1 秒，但给足兜底
#   voice.synth  单句合成要发 HTTP 给 GPT-SoVITS（几秒到几十秒）
#   voice.batch  批量合成，109 句 × 约 5 秒 = 9 分钟
#
# 原来它们一律 10 秒超时 -> **必然 504**，而且错误信息是
# 「主线程处理超时」，看起来像"服务卡住"，实际是"命令本来就这么慢"。
# 这类"慢命令伪装成故障"最容易误导人。
#
# 覆盖规则：给了就优先用它，没给仍走 `_REPLY_TIMEOUT`。
_TIMEOUT_OVERRIDE = {
    "voice.map": 120.0,
    "voice.synth": 620.0,        # 单句超时上限 600 + 余量
    "voice.batch": 1800.0,       # 30 分钟（109 句约 9 分钟，留余量）
    "pathfind_open": 60.0,
    "project.load": 120.0,
    "webgal.export": 300.0,
}


def _timeout_for(cmd):
    """某条命令该等多久（秒）。"""
    try:
        v = _TIMEOUT_OVERRIDE.get(str(cmd or ""))
        if v is not None:
            return max(1.0, float(v))
    except Exception:
        pass
    return _REPLY_TIMEOUT


_SERVER = None
_THREAD = None
_WB = None
_PORT = DEFAULT_PORT
_PENDING = queue.Queue()       # (cmd, args, reply_queue)
_VM = None                     # video_model 缓存（惰性 import，保持本模块 stdlib-only）


def _port():
    """本进程要监听的端口。

    v3.8.2（用户：「设置一下木偶端口 8765 只能被一个木偶匹配，
    测试时可以开一个测试版用测试端口」）：

    默认固定 8765 —— **一个端口只服务一个木偶**。
    测试/并行实例用 `MUPPET_REMOTE_PORT` 换一个（如 8865），
    这样两边互不干扰：正式版占 8765、测试版占 8865。
    """
    try:
        p = int(os.environ.get("MUPPET_REMOTE_PORT", "") or DEFAULT_PORT)
        return p if 1 <= p <= 65535 else DEFAULT_PORT
    except Exception:
        return DEFAULT_PORT


def _port_occupied(port):
    """端口是否**真的**有进程在监听（只探测，不抢）。

    v3.8.2：用 connect_ex 判断"有没有人在听"。注意两个细节：

      ① 不用 bind 探测 —— bind 会与 TIME_WAIT 打架，明明没人在听却报占用。
      ② connect 成功后还要**确认对方会说 HTTP**。否则刚 `bind` 完就 `close`
         的 socket（如测试里的 `_free_port()`）留下的 TIME_WAIT 态、
         或某些只 bind 不 listen 的情况会被误判成"被占用"，
         导致本程序拒绝启动一个其实可用的端口。

    因此这里做的是「connect 上 + 发一个最小的 HTTP 请求看有没有响应」，
    只有真有个 HTTP 服务在那儿才算占用。
    """
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(0.35)
        if s.connect_ex(("127.0.0.1", int(port))) != 0:
            return False
    except Exception:
        return False
    finally:
        with contextlib.suppress(Exception):
            s.close()

    # 连上了：再确认对方是 HTTP 服务（而不是 TIME_WAIT 残留 / 半开连接）
    try:
        import http.client as _hc
        c = _hc.HTTPConnection("127.0.0.1", int(port), timeout=1.0)
        try:
            c.request("GET", "/ping")
            c.getresponse().read(64)
            return True          # 真返回了 HTTP 响应 = 有服务在听
        finally:
            with contextlib.suppress(Exception):
                c.close()
    except Exception:
        # 连得上但不说 HTTP：可能是别的协议服务，仍然算"被占用"
        # （保守：宁可报占用也不去抢一个可能在用的端口）
        return True


def _existing_muppet(port):
    """占用该端口的那个服务是不是**另一个木偶**。

    返回 dict（是木偶）或 None（不是木偶 / 连不上）。
    判据：`GET /ping` 能返回我们自己的字段（ok + version + 服务名）。
    这样能区分「另一个木偶」和「随便别的程序占了 8765」。
    """
    import json as _json
    import urllib.request as _ur
    try:
        url = "http://127.0.0.1:%d/ping" % int(port)
        with _ur.urlopen(url, timeout=1.2) as r:
            d = _json.loads(r.read().decode("utf8", "replace"))
        if isinstance(d, dict) and d.get("ok"):
            return d
    except Exception:
        pass
    return None


def _parse_time_range(args, dur=None, fps=None):
    """解析 from_sec / to_sec -> (time_range|None, err)。

    v3.10.2：**统一两处（export.run / export.parallel）的区间校验。**

    ## 为什么必须收在这里

    实测发现三个边界问题（2026-12-10）：

      ① **起点 ≥ 片尾** -> total=1，但渲染第 18000 帧（工程只有 15331 帧）
         -> 越界取帧，出黑帧或异常
      ② **to_sec = Infinity** -> `int(round(inf * fps))` 抛
         `OverflowError: cannot convert float infinity to integer`
         -> **整个导出崩掉**
      ③ **from_sec = Infinity** -> 区间被丢弃 -> 静默导全片
         （用户以为只导一段，实际导了 511 秒）

    返回 (time_range, err)：
        两者都 None -> (None, "")        不指定，导全片
        合法        -> ((a, b), "")      已裁到 [0, dur]
        非法        -> (None, "原因")    调用方应 return False

    参数：
        dur  工程总时长（秒）；给了才会裁超界的 to_sec
    """
    import math

    f = args.get("from_sec")
    t = args.get("to_sec")
    if f is None and t is None:
        return None, ""
    if f is None or t is None:
        return None, ("from_sec 与 to_sec 必须同时给（缺一不能确定区间）；"
                      "要导全片请两个都不传")
    try:
        fv, tv = float(f), float(t)
    except (TypeError, ValueError):
        return None, "from_sec / to_sec 必须是数字（秒）"

    # ① 非有限数（NaN / ±Infinity）—— 必须显式拒，否则下面 int() 会崩
    if not (math.isfinite(fv) and math.isfinite(tv)):
        return None, ("from_sec / to_sec 必须是有限数字（不能是 NaN 或 Infinity）")

    if fv < 0:
        return None, "from_sec 不能为负（收到 %g）" % fv
    if tv <= fv:
        return None, "to_sec 必须大于 from_sec（收到 %g <= %g）" % (tv, fv)

    # ② 裁到片尾；③ 起点越过片尾直接拒
    if dur is not None and dur > 0:
        if fv >= dur:
            return None, ("from_sec=%.2fs 已超过工程总时长 %.2fs，"
                          "该区间没有任何画面可导" % (fv, dur))
        if tv > dur:
            tv = float(dur)
            if tv <= fv:
                return None, ("裁剪到时长后区间为空（from=%.2f, dur=%.2f）"
                              % (fv, dur))

    # ④ v3.10.3：**帧级校验**。
    #
    # 秒数合法不代表帧数合法：fps=30 时 0.01 秒 = 0.3 帧，
    # 向下取整后 f1-f0 = 0，而 total 会被 max(1, ...) 夹成 1 ——
    # 渲染一帧不属于该区间的画面（越界或错帧）。
    #
    # 2026-12-10 审查指出，实测确认：
    #   100.00~100.01s -> f1-f0=0 -> total=1  （错）
    #
    # 这里在**有 fps 时**要求至少 1 帧。没给 fps 就跳过（调用方自己会算）。
    if fps is not None and fps > 0:
        try:
            _f0 = max(0, int(round(fv * float(fps))))
            _f1 = int(round(tv * float(fps)))
            if dur is not None and dur > 0:
                _f1 = min(int(round(float(dur) * float(fps))), _f1)
            if _f1 - _f0 < 1:
                return None, ("区间 %.3f~%.3fs 在 %.1ffps 下不足 1 帧"
                              "（%.0f 帧），无法导出；请把区间加宽"
                              % (fv, tv, float(fps), _f1 - _f0))
        except (TypeError, ValueError):
            pass
    return (fv, tv), ""


def _read_version():
    """读版本号（给 remote 的 state.get 用）。"""
    try:
        with open(os.path.join(_HERE, "version.json"), encoding="utf8") as f:
            return str(json.load(f).get("version", "?"))
    except Exception:
        return "?"


def _vm():
    """惰性拿 video_model（纯 Python，无 Qt/cv2）。"""
    global _VM
    if _VM is None:
        import video_model as _m
        _VM = _m
    return _VM


def _mt():
    """惰性拿 motion_table（纯数据，C2 动作/表情表）。"""
    try:
        import motion_table as _m
        return _m
    except Exception:
        return None


def _make_source(kind, path):
    """构造 source dict：优先用 video_source 探测真实尺寸/时长。"""
    V = _vm()
    with contextlib.suppress(Exception):
        import video_source as VS
        src = VS.probe_source(path)
        if isinstance(src, dict) and src.get("path"):
            src["kind"] = kind
            return src
    return V.new_source(kind, path)


def _refresh(wb):
    """命令改动后的轻量刷新（失败不抛，命令仍返回成功）。"""
    with contextlib.suppress(Exception): wb._after_edit()


def _track_by_name(wb, name):
    V = _vm()
    for tr in wb.proj.get("tracks", []):
        if tr.get("name") == name: return tr
    return None


# ---------------- 命令实现（全部在主线程执行） ----------------
def _cmd_project_new(wb, args):
    """project.new{width?,height?,fps?,aspect?} -> 新建空白工程。

    ★ v3.11.11：支持按**画幅名**建工程（参考片是 21:9 宽银幕）。

    args:
      aspect   string  画幅名：16:9 / 21:9 / 9:16 / 4:3 / 1:1 /
                       2.39:1 / 2.35:1 / 1.85:1 / 2:1 / 854:360
                       也认别名（宽银幕 / cinema / 竖屏 / 1080p / square…）
      width    int     画布宽（给了 aspect 时可省）
      height   int     画布高
      fps      number  帧率（默认 30）
      height_hint int  配 aspect 用：指定高度，宽度按比例算
                       例：{"aspect":"21:9","height_hint":720} -> 1680x720

    优先级：aspect+height_hint > aspect > width/height > 默认 1920x1080。
    """
    V = _vm()
    aspect = str(args.get("aspect") or "").strip()
    try:
        w = int(args.get("width") or args.get("w") or 0)
        h = int(args.get("height") or args.get("h") or 0)
        hh = int(args.get("height_hint") or 0)
        fps = float(args.get("fps") or 30)
    except (TypeError, ValueError):
        return False, "width/height/fps 必须是数字", None

    # 画幅解析
    if aspect:
        try:
            import aspect_presets as AP
            w2, h2, desc = AP.resolve(aspect, height=hh or None,
                                      width=w or None)
        except ValueError as e:
            return False, str(e), None
        w, h = w2, h2
        msg_extra = "（%s：%s）" % (aspect, desc)
    else:
        msg_extra = ""
        if not w or not h:
            w, h = 1920, 1080
        # 宽高必须是偶数（h264 要求）
        if w % 2 or h % 2:
            w = w if w % 2 == 0 else w + 1
            h = h if h % 2 == 0 else h + 1

    if w < 16 or h < 16:
        return False, "画布尺寸太小（%dx%d）" % (w, h), None
    if w > 8192 or h > 8192:
        return False, "画布尺寸太大（%dx%d，上限 8192）" % (w, h), None

    with contextlib.suppress(Exception):
        wb._sources.close_all()
    wb.proj = V.new_project(w, h, fps)
    wb.proj["dialogue"] = []
    with contextlib.suppress(Exception):
        wb._apply_project(None)
    with contextlib.suppress(Exception):
        wb.push_history()
    return True, "已新建工程 %dx%d @%gfps%s" % (w, h, fps, msg_extra), {
        "width": w, "height": h, "fps": fps,
        "aspect": aspect or None,
        "ratio": round(w / float(h), 4),
    }


def _cmd_aspect_list(wb, args):
    """aspect.list -> 可用画幅预设清单。

    Agent 想知道「能做哪些画幅」时用。含每个预设的宽高、
    实际比例、说明，以及**当前工程的画幅**（如果匹配得上）。
    """
    import aspect_presets as AP
    proj = getattr(wb, "proj", None) or {}
    cur_w = int(proj.get("width") or 0)
    cur_h = int(proj.get("height") or 0)
    cur = None
    if cur_w and cur_h:
        cur = {
            "width": cur_w, "height": cur_h,
            "ratio": round(cur_w / float(cur_h), 4),
            "closest": AP.closest((cur_w, cur_h)),
        }
    items = AP.describe_all()
    return True, "共 %d 种画幅%s" % (
        len(items), ("，当前 %dx%d" % (cur_w, cur_h)) if cur else ""), {
        "presets": items,
        "current": cur,
        "usage": ("project.new {\"aspect\":\"21:9\"} 或 "
                  "project.new {\"aspect\":\"21:9\",\"height_hint\":720}"),
    }



def _cmd_project_load(wb, args):
    """project.load{dir}：从磁盘加载视频工程（与工作台「打开工程」同口径）。

    走 sanitize_project + normalize_ids，和 video_workbench.load_dir 一致；
    不弹文件框（AI/脚本要的是确定性路径）。用于 DSH 布置完工程后接管。
    """
    V = _vm()
    d = str(args.get("dir") or args.get("path") or "").strip()
    if not d or not os.path.isdir(d):
        return False, "工程目录不存在: %s" % (d or "(空)"), None
    meta = os.path.join(d, "video_project.json")
    if not os.path.isfile(meta):
        return False, "不是视频工程（缺 video_project.json）: %s" % d, None
    try:
        obj = json.load(open(meta, encoding="utf8"))
    except Exception as e:
        return False, "工程 JSON 读取失败: %r" % e, None
    proj = V.sanitize_project(obj)
    if proj is None:
        return False, "工程 JSON 不是合法视频工程", None
    with contextlib.suppress(Exception):
        V.normalize_ids(proj)
    try:
        if getattr(wb, "_playing", False):
            with contextlib.suppress(Exception): wb.seek(0.0)
            with contextlib.suppress(Exception): wb.stop_play()
        with contextlib.suppress(Exception): wb._sources.close_all()
        # v3.8.6：**语音包络缓存也必须失效**（剧本创作会话实测反馈）。
        #
        # 原来这里只清素材缓存（_sources.close_all），语音包络缓存
        # （lip_sync._CACHE）从不清理：
        #   · lip_sync.CACHE 的键含 mtime+size，音频重写后本应未命中
        #   · 但切工程时留着上一个工程的几十条包络，纯属浪费内存
        #   · 更麻烦的是「改完语音但缓存未失效」这类怀疑无法自证 ——
        #     清一次的成本是毫秒级，比留着隐患划算
        #
        # 同时清 clip_timeline 的波形缓存（时间轴画图用的另一套）。
        with contextlib.suppress(Exception):
            import lip_sync as _LS
            _LS.clear_cache()
        with contextlib.suppress(Exception):
            import clip_timeline as _CT
            _c = getattr(_CT, "_VOICE_WAVE_CACHE", None)
            if isinstance(_c, dict):
                _c.clear()
        wb.proj = proj
        wb.proj_dir = d
        with contextlib.suppress(Exception):
            # 2026-12-25（踩坑记录 1.7）：相对 voice.path 的解析基准
            V.set_proj_context(d)
        wb._loading = True
        try:
            wb._apply_project(None)
        finally:
            wb._loading = False
        with contextlib.suppress(Exception): wb.push_history()
        with contextlib.suppress(Exception): wb.seek(0.0)
        with contextlib.suppress(Exception):
            wb.timeline.set_proj_dir(d)
    except Exception as e:
        return False, "载入工程失败: %s: %s" % (type(e).__name__, e), None
    tracks = len(proj.get("tracks", []))
    clips = sum(len(t.get("clips") or []) for t in proj.get("tracks", []))
    dlg = len(proj.get("dialogue") or [])
    binds = len(V.lip_bindings(proj))
    return True, "已加载工程 %s（%d 轨 / %d clip / %d 台词 / %d 口型绑定）" % (
        os.path.basename(d), tracks, clips, dlg, binds), {
        "dir": d, "tracks": tracks, "clips": clips, "dialogue": dlg,
        "voice": len(V.voice_clips(proj)), "lip": binds}


def _cmd_project_list(wb, args):
    """project.list：列出磁盘上的可用视频工程。

    ## 为什么需要

    C++ 版 `muppet_studio_cpp` 要做「欢迎页 + 工程选择」，但它**不解析
    工程文件**（那是内核的职责，见其 README 第 5 章的边界）。原来内核
    只有 `project.load{dir}`（要已知路径），没有「有哪些工程」的查询 ——
    C++ 端无法列出可选项，只能让用户手敲路径。

    ## 返回

    {"projects": [{"dir":..., "name":..., "mtime":..., "size":...}, ...]}

    按最近修改排序（用户通常在改最近那个）。
    """
    root = str(args.get("dir") or "").strip()
    if not root:
        # 默认：**程序所在目录**的 projects/（与 video_workbench.PROJ_BASE 同口径，
        # L55）。注意不是素材库旁的 —— 素材库与工程目录不同级。
        try:
            import video_workbench as _VW
            root = getattr(_VW, "PROJ_BASE", "") or ""
        except Exception:
            root = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "projects")
    if not root or not os.path.isdir(root):
        return True, "没有可列出的工程目录", {"projects": [], "root": root}
    items = []
    try:
        names = sorted(os.listdir(root))
    except OSError as e:
        return False, "列目录失败: %r" % e, None
    for nm in names:
        d = os.path.join(root, nm)
        meta = os.path.join(d, "video_project.json")
        if not os.path.isfile(meta):
            continue
        try:
            st = os.stat(meta)
            items.append({
                "dir": d,
                "name": nm,
                "mtime": round(st.st_mtime, 3),
                "size": int(st.st_size),
            })
        except OSError:
            continue
    items.sort(key=lambda x: -float(x.get("mtime") or 0))
    return True, "共 %d 个工程" % len(items), {"projects": items, "root": root}


def _cmd_scene_set_bg(wb, args):
    V = _vm()
    path = str(args.get("path") or "")
    if not path or not os.path.isfile(path): return False, "背景图不存在: %s" % path, None
    dur = float(args.get("dur") or 10.0)
    tr = _track_by_name(wb, "BG")
    if tr is None:
        ok, msg, tid = V.add_track(wb.proj, "video", "BG")
        if not ok: return False, msg, None
        tr = V.find_track(wb.proj, tid)
    src = _make_source("image", path)
    clip = V.new_clip(src, 0.0, dur)
    clip["layout"] = dict(V.default_layout())   # 满幅默认布局
    ok, cid = V.add_clip(wb.proj, tr["id"], clip)
    if not ok: return False, cid, None
    _refresh(wb)
    return True, "已设置背景 %s" % os.path.basename(path), {"id": cid}


def _fig_track_for(wb, path):
    """K1（task-69）：按角色（who）粒度复用/新建立绘轨。

    FIG-<who> 已存在 -> 复用（同角色换装/重入，杜绝双轨叠影）；否则新建。
    who 解析复用 webgal_import._who_of（单一口径）。复用轨时旧 clip 按
    驻场语义处理：新入场点截断旧 clip，被新区间整体覆盖的旧 clip 移除。"""
    V = _vm()
    try:
        import webgal_import as WI
        who = WI._who_of(path)
    except Exception:
        who = os.path.splitext(os.path.basename(
            str(path).replace("\\", "/").rstrip("/")))[0] or "fig"
    name = "FIG-%s" % who
    tr = _track_by_name(wb, name)
    if tr is None:
        n = 2
        while _track_by_name(wb, name) is not None:
            name = "FIG-%s-%d" % (who, n)
            n += 1
            if n > 99: break
        ok, msg, tid = V.add_track(wb.proj, "video", name)
        if not ok: return None
        tr = V.find_track(wb.proj, tid)
    return tr


def _retire_overlapping(wb, tr, start, dur):
    """同轨换装/重入：旧 clip 结束于新入场点，或被新区间覆盖则移除。"""
    V = _vm()
    ne = start + dur
    for oc in list(tr.get("clips") or []):
        os_ = float(oc.get("start") or 0.0)
        oe = os_ + float(oc.get("dur") or 0.0)
        if oe <= start or os_ >= ne: continue
        if os_ < start: oc["dur"] = round(start - os_, 3)
        else: V.remove_clip(wb.proj, str(oc.get("id") or ""))


# ---- 立绘自动排布（figure.add 不指定坐标时按同屏人数分位）----
# 保留 AI 显式坐标接口：args 里给了 x/y/scale 就完全按给定值，绝不动。
_AUTO_SLOT_X = {
    1: (0.5,),
    2: (0.28, 0.72),
    3: (0.2, 0.5, 0.8),
}


def _auto_slot_x(n, index):
    """同屏 n 人、当前第 index 个入场 -> x 坐标。

    1 人居中；2/3 人用预设（与剧本 left/center/right 观感一致）；
    >=4 人沿 [0.15, 0.85] 等分，避免叠在正中。index 从 0 起。
    """
    if n <= 0: return 0.5
    if n in _AUTO_SLOT_X: arr = _AUTO_SLOT_X[n]
    else: arr = tuple(0.15 + 0.70 * i / float(n - 1) for i in range(n))
    idx = max(0, min(n - 1, int(index)))
    return round(arr[idx], 3)


def _on_screen_count(wb, V, start, exclude_track_id=None):
    """start 时刻在场立绘 clip 数（各 FIG 轨在该时刻生效的 clip）。

    只数 puppet 源、非隐藏视频轨；排除正在加入的轨（同角色换装不算
    新增人数）。用于给 figure.add 决定第几个入场。
    """
    n = 0
    eps = 1e-6
    try:
        tracks = V._tracks_of(wb.proj)
    except Exception:
        return 0
    for tr in tracks:
        if not isinstance(tr, dict) or tr.get("hidden"): continue
        if tr.get("kind") != "video": continue
        if exclude_track_id and tr.get("id") == exclude_track_id: continue
        if not str(tr.get("name") or "").upper().startswith("FIG"): continue
        for c in (tr.get("clips") or []):
            s = float(c.get("start") or 0.0)
            e = s + float(c.get("dur") or 0.0)
            if s - eps <= start < e - eps:
                n += 1
                break
    return n


def _on_screen_fig_clips(wb, V, start):
    """start 时刻在场立绘 clip 列表 [(track_id, clip), ...]（FIG 轨、可见）。

    同屏判定：clip 区间覆盖 start。用于自动分位与重排。"""
    out = []
    eps = 1e-6
    try:
        tracks = V._tracks_of(wb.proj)
    except Exception:
        return out
    for tr in tracks:
        if not isinstance(tr, dict) or tr.get("hidden"): continue
        if tr.get("kind") != "video": continue
        if not str(tr.get("name") or "").upper().startswith("FIG"): continue
        for c in (tr.get("clips") or []):
            s = float(c.get("start") or 0.0)
            e = s + float(c.get("dur") or 0.0)
            if s - eps <= start < e - eps:
                out.append((tr.get("id"), c))
                break
    return out


def _auto_group_count(wb, V, start, exclude_track_id=None):
    """start 时刻同屏**自动分位组**人数（layout.auto_x=True 的在场 clip）。

    显式坐标 / move 过的角色不算——它们不占自动槽。"""
    n = 0
    for tid, c in _on_screen_fig_clips(wb, V, start):
        if exclude_track_id and tid == exclude_track_id: continue
        if bool((c.get("layout") or {}).get("auto_x")): n += 1
    return n


def _reflow_auto_figures(wb, V, start):
    """把 start 时刻同屏的**自动分位**角色重新均匀排布。

    只动 layout["auto_x"]=True 的 clip（figure.add 未指定 x 时打的标）；
    AI 显式给过坐标 / figure.move 手动调过的（auto_x=False）保持原位，
    且不占自动分位的槽——自动组在剩余空间里均分。
    逐个入场时每次都重排，最终一定均匀（2人 0.28/0.72、3人 0.2/0.5/0.8）。"""
    pairs = _on_screen_fig_clips(wb, V, start)
    autos = [(tid, c) for tid, c in pairs
             if bool((c.get("layout") or {}).get("auto_x"))]
    if not autos: return
    # 按入场顺序稳定排序（start 相同按 clip id），保证先来的在左
    autos.sort(key=lambda p: (float(p[1].get("start") or 0.0),
                              str(p[1].get("id") or "")))
    n = len(autos)
    for i, (_tid, c) in enumerate(autos):
        lay = dict(V.layout_at(c))
        lay["x"] = _auto_slot_x(n, i)
        lay["auto_x"] = True
        c["layout"] = lay


def _cmd_figure_add(wb, args):
    V = _vm()
    path = str(args.get("path") or "")
    if not path or not os.path.exists(path): return False, "素材路径不存在: %s" % path, None
    kind = args.get("kind")
    if not kind:
        # 目录含 rig_character.psd（木偶工程）或 model.json（Cubism2 整合包
        # 模型，H1 导出分支消费）-> puppet；否则 image
        kind = "puppet" if (os.path.isdir(path) and (
            os.path.isfile(os.path.join(path, "rig_character.psd"))
            or os.path.isfile(os.path.join(path, "model.json")))) \
            else "image"
    # 自动排布：AI 没指定坐标时按同屏人数分位；**显式给了就完全尊重**
    # （保留让 AI 安排具体位置的接口）。判断依据：args 里是否真的存在
    # 这个键（None 也算没给），而不是看值是不是默认值——这样 AI 想放在
    # 正中也能显式写 x=0.5 明确表达。
    has_x = args.get("x") is not None
    has_y = args.get("y") is not None
    has_scale = args.get("scale") is not None
    dur = float(args.get("dur") or 3600.0)
    try:
        start = float(args.get("start", 0.0))
    except (TypeError, ValueError):
        start = 0.0
    # K1：同屏人数上限撤销——不再拒绝任何入场；同角色复用轨。
    tr = _fig_track_for(wb, path)
    if tr is None: return False, "建立绘轨失败", None
    if not has_x or not has_y:
        # 新 clip 初值按「同屏自动组人数+1」；加入后统一重排到均匀位
        n = _auto_group_count(wb, V, start, exclude_track_id=tr["id"]) + 1
        idx = n - 1
        if not has_x:
            args = dict(args)
            args["x"] = _auto_slot_x(n, idx)
        if not has_y:
            args = dict(args)
            args["y"] = 0.7
    x = float(args.get("x"))
    y = float(args.get("y"))
    # v3.8.3（用户：「建议立绘添加默认 0.85 大小」）：
    # 原来是 0.6 —— 实测现有片子（3话/4话）里立绘全是 0.85，
    # 说明 0.85 才是实际在用的手感值，0.6 明显偏小。
    scale = float(args.get("scale") if has_scale else
                  (V.FIG_LAYOUT_SCALE if kind == "puppet" else 1.0))
    _retire_overlapping(wb, tr, start, dur)
    src = _make_source(kind, path)
    clip = V.new_clip(src, start, dur)
    lay = clip["layout"]
    lay["x"], lay["y"], lay["scale"] = x, y, scale
    # 自动分位标记：AI 未指定 x -> True（参与后续重排）；显式给了 -> False
    lay["auto_x"] = not has_x
    # C2 + G5：motion/expression 接受表内 id 或 Cubism 键名形态（统一走
    # video_model._motion_value_ok 口径，与 sanitize 一致，不再只认表内 id）
    MT = _mt()
    for key in ("motion", "expression"):
        v = args.get(key)
        if not v: continue
        ids = None
        if MT is not None:
            ids = set(MT.motion_ids() if key == "motion"
                      else MT.expression_ids())
        if V._motion_value_ok(str(v), ids): clip[key] = str(v)
    ok, cid = V.add_clip(wb.proj, tr["id"], clip)
    if not ok: return False, cid, None
    # 加入后重排同屏自动组：逐个入场也能最终均匀（用户选定语义）
    if not has_x:
        _reflow_auto_figures(wb, V, start)
        x = float(V.layout_at(clip)["x"])
    _refresh(wb)
    auto = not has_x          # 是否由系统自动分位（AI 未指定 x）
    pos_note = "（自动分位 x=%.2f）" % x if auto else ""
    return True, "已添加立绘 %s(%s) -> %s%s" % (
        os.path.basename(path), kind, cid, pos_note), \
        {"id": cid, "kind": kind, "track": tr["name"],
         "x": round(x, 3), "y": round(y, 3), "scale": round(scale, 3),
         "auto_layout": auto}


_LAYOUT_ANIM_CH = ("x", "y", "scale", "rot")


def _clean_layout_keyframes(raw):
    """校验并归一 layout 关键帧。

    返回 (kfs, err)。err 非空表示非法（调用方据此拒绝，不改工程）。

    规则（与 video_model._layout_sample 的采样口径一致）：
      · 必须是 list 且至少 2 帧（1 帧等于静态，没意义）
      · 每帧是 dict；duration 转 float，负数当 0
      · 只保留 x/y/scale/rot 四个通道的数值键（其余忽略，防脏数据）
      · 至少有一帧带数值通道，否则视为非法
    """
    if not isinstance(raw, list):
        return None, "keyframes 必须是数组"
    out = []
    for i, kf in enumerate(raw):
        if not isinstance(kf, dict):
            return None, "keyframes[%d] 不是对象" % i
        d = {}
        du = kf.get("duration")
        try:
            du = float(du) if du is not None else 0.0
        except (TypeError, ValueError):
            du = 0.0
        d["duration"] = max(0.0, du)
        for ch in _LAYOUT_ANIM_CH:
            v = kf.get(ch)
            if v is None:
                continue
            try:
                d[ch] = float(v)
            except (TypeError, ValueError):
                return None, ("keyframes[%d].%s 不是数字: %r"
                              % (i, ch, v))
        out.append(d)
    if len(out) < 2:
        return None, "keyframes 至少需要 2 帧（1 帧等于纯静态）"
    if not any(ch in kf for kf in out for ch in _LAYOUT_ANIM_CH):
        return None, "keyframes 里没有任何 x/y/scale/rot 数值"
    return out, ""


def _cmd_figure_move(wb, args):
    """移动立绘：静态 position 或 keyframes 动画。

    args:
      clip_id:        必填，目标片段
      start:          时间轴上起点（秒），可选
      x/y/scale/rot:  静态布局值，可选（与 keyframes 可同时给：
                      静态值作为 fallback，keyframes 覆盖动画通道）
      keyframes:      **可选**，layout 动画关键帧数组，形如
                      [{"duration":0,   "x":0.32,"y":0.70,"scale":0.85},
                       {"duration":2000,"x":0.50},
                       {"duration":1500,"y":0.60,"scale":1.10}]
                      语义与 camera_path 一致：kf[0] 的 duration 不参与，
                      kf[i].duration = 从上一帧过渡到这里的毫秒数。
                      段内线性插值，超出总时长保持末帧。
      clear_keyframes: true -> 清掉动画，回到纯静态

    v3.11.1：新增 keyframes 支持（此前只能设静态值，用户报「立绘没有平移」）。
    """
    V = _vm()
    cid = str(args.get("clip_id") or "")
    _tr, c = V.find_clip(wb.proj, cid)
    if c is None: return False, "找不到片段: %s" % cid, None
    # K1（task-69）：同屏上限撤销——start 位移只做时间移动不做人数检查；
    # x/y/scale/rot 直通任意值（无 snap，平移支持）。
    if args.get("start") is not None:
        try:
            new_start = float(args.get("start"))
        except (TypeError, ValueError):
            return False, "start 非法", None
        if new_start < 0: return False, "start 非法", None
        c["start"] = round(new_start, 3)
    lay = V.layout_at(c)
    # 静态通道
    touched_static = False
    for k in _LAYOUT_ANIM_CH:
        if args.get(k) is not None:
            try:
                lay[k] = float(args[k])
                touched_static = True
            except (TypeError, ValueError):
                return False, "%s 非法" % k, None
    # 手动调过位置 -> 退出自动重排组（AI 的安排优先，后续加人不再动它）
    if args.get("x") is not None: lay["auto_x"] = False

    # ---- v3.11.1：layout 关键帧动画 ----
    info = {}
    if args.get("clear_keyframes"):
        if "keyframes" in lay:
            lay.pop("keyframes", None)
        info["keyframes"] = 0
        info["cleared"] = True
    elif args.get("keyframes") is not None:
        kfs, err = _clean_layout_keyframes(args.get("keyframes"))
        if kfs is None:
            return False, "keyframes 非法：%s" % err, None
        lay["keyframes"] = kfs
        # kf[0] 的值回填到静态字段 —— 这样 t=None 的查询（属性面板等）
        # 看到的是动画起点，而不是上一次留下的旧值。
        for ch in _LAYOUT_ANIM_CH:
            if ch in kfs[0]:
                lay[ch] = kfs[0][ch]
        # 总时长（毫秒）与段数，便于 AI 校验
        import camera_path as _CP
        with contextlib.suppress(Exception):
            info["total_ms"] = float(_CP.total_ms(kfs))
        info["keyframes"] = len(kfs)
        info["channels"] = sorted({ch for kf in kfs
                                   for ch in _LAYOUT_ANIM_CH
                                   if ch in kf})

    c["layout"] = lay
    with contextlib.suppress(Exception): wb.push_history()
    with contextlib.suppress(Exception): wb.render_frame(wb._t)
    data = dict(lay)
    if info:
        data["_anim"] = info
    msg = "已移动 %s" % cid
    if info.get("keyframes"):
        msg += "（含 %d 帧布局动画%s）" % (
            info["keyframes"],
            "，共 %.2f 秒" % (info["total_ms"] / 1000.0)
            if info.get("total_ms") else "")
    elif info.get("cleared"):
        msg += "（已清除布局动画）"
    return True, msg, data


def _cmd_figure_remove(wb, args):
    V = _vm()
    cid = str(args.get("clip_id") or "")
    ok, msg = V.remove_clip(wb.proj, cid)
    if not ok: return False, msg or "删除失败", None
    _refresh(wb)
    return True, "已删除 %s" % cid, None


# ---------------- 不透明度（alpha.*，v3.11.18） ----------------
#
# 为什么不放在 clip.* 下：alpha 有三层语义（静态值 / 关键帧动画 /
# 淡入淡出），比 clip.move 那种「改个字段」复杂得多，单独一组更清楚。
#
# 数据形状（video_model._alpha_kf_clean 唯一真源）：
#   clip["alpha_keyframes"] = [{"t": <clip 内毫秒>, "v": 0.0~1.0}, ...]
#   clip["alpha"]           = 静态不透明度（无字段 = 1.0）
#   clip["fade_in_ms"/"fade_out_ms"] = 淡入淡出
#
# **优先级**（video_model.alpha_at）：关键帧(>=2帧) > 淡入淡出 > 静态 > 1.0。
# AI 最容易踩的坑就是「设了静态值但 clip 已有关键帧，于是看不到变化」，
# 所以每个回包都带上 `effective_source`（当前真正生效的是哪一层）。


def _alpha_state(V, c):
    """把 clip 的不透明度状态**完整**描述出来，供回包与 AI 自查。"""
    try:
        kfs = V.alpha_keyframes(c)
    except Exception:
        kfs = []
    try:
        static = float(c.get("alpha") or 1.0)
    except (TypeError, ValueError):
        static = 1.0
    fi = fo = 0.0
    for k, tgt in (("fade_in_ms", "fi"), ("fade_out_ms", "fo")):
        try:
            v = float(c.get(k) or 0)
        except (TypeError, ValueError):
            v = 0.0
        if v < 16:
            v = 0.0
        if tgt == "fi":
            fi = v
        else:
            fo = v
    if len(kfs) >= 2:
        src = "keyframes"
    elif fi > 0 or fo > 0:
        src = "fade"
    elif static < 0.999:
        src = "static"
    else:
        src = "none"
    # ★ 注意 `alpha_at` 的真实实现：`if len(kfs) >= 2: return <插值>` ——
    # 是**提前返回**，不是逐层 fallback。所以关键帧存在时 fade_* 完全不参与
    # 运算（实测：同时给 3 帧关键帧 + fade_in=500ms，t=0.1s 得到 0.02 =
    # 关键帧插值，而不是 fade 的 0.2）。
    # 上面这个 if/elif 顺序必须与之一致，否则回包会骗人。
    #
    # 另外：**静态值 alpha 实际上永远不会和关键帧共存**（alpha_at 里
    # 根本没有读 clip["alpha"]，那是 UI 层的概念）—— 见下面 warnings。
    return {
        "keyframes": [{"t": round(float(t), 3), "v": round(float(v), 4)}
                      for (t, v) in kfs],
        "keyframe_count": len(kfs),
        "static": round(static, 4),
        "fade_in_ms": round(fi, 1),
        "fade_out_ms": round(fo, 1),
        # 真正生效的那一层：改别的层都不会有画面变化
        "effective_source": src,
    }


def _clip_of(wb, args):
    """取目标 clip（统一错误文案）。-> (clip, err)"""
    V = _vm()
    cid = str(args.get("clip_id") or "")
    if not cid:
        return None, "缺少 clip_id"
    _tr, c = V.find_clip(wb.proj, cid)
    if c is None:
        return None, "找不到片段: %s" % cid
    return c, ""


def _cmd_alpha_get(wb, args):
    """alpha.get{clip_id} -> 读取该片段的不透明度全状态。

    v3.11.18：供 AI 在改之前先看现状（含 effective_source），避免
    「设了静态值却没生效」这类误判。
    """
    V = _vm()
    c, err = _clip_of(wb, args)
    if c is None: return False, err, None
    st = _alpha_state(V, c)
    # 额外给出播放头处的采样值，便于对照预览
    with contextlib.suppress(Exception):
        t_abs = float(getattr(wb, "_t", 0.0))
        tl = t_abs - float(c.get("start") or 0.0)
        if 0.0 <= tl <= float(c.get("dur") or 0.0):
            st["at_playhead"] = round(float(V.alpha_at(c, tl)), 4)
            st["playhead_in_clip"] = round(tl, 3)
    return True, "不透明度 %d 个关键帧（生效层: %s）" % (
        st["keyframe_count"], st["effective_source"]), st


def _cmd_alpha_keyframe(wb, args):
    """alpha.keyframe{clip_id, t?, v?, remove?} -> 增/改/删单个关键帧。

    args:
      clip_id: 必填
      t:       可选，**clip 内相对**时刻（秒）。缺省 = 当前播放头
      v:       可选，0.0~1.0 或 0~100（>1.5 视为百分比）。remove 时忽略
      remove:  true -> 删除该处的关键帧

    关键帧的 t 在数据里是**相对 clip 起点**的毫秒；这里对外统一用
    「clip 内秒数」，与 figure.move 的 layout keyframes 口径一致。
    """
    V = _vm()
    c, err = _clip_of(wb, args)
    if c is None: return False, err, None
    try:
        dur = float(c.get("dur") or 0.0)
        st = float(c.get("start") or 0.0)
    except (TypeError, ValueError):
        return False, "片段时长非法", None
    if dur <= 0: return False, "片段时长为 0", None

    # t：缺省取播放头（相对 clip）
    if args.get("t") is not None:
        try:
            tl = float(args.get("t"))
        except (TypeError, ValueError):
            return False, "t 非法", None
    else:
        try:
            tl = float(getattr(wb, "_t", 0.0)) - st
        except (TypeError, ValueError):
            return False, "无法取播放头时刻", None
    if tl < -1e-6 or tl > dur + 1e-6:
        return False, ("t=%.3f 超出片段范围 0~%.3f 秒" % (tl, dur)), None
    tl = max(0.0, min(dur, tl))

    if args.get("remove"):
        ok, msg = V.remove_alpha_keyframe(c, tl)
        if not ok: return False, msg, None
        _refresh(wb)
        return True, msg, _alpha_state(V, c)

    # v：缺省 1.0；>1.5 视为百分数
    raw_v = args.get("v")
    if raw_v is None:
        v01 = 1.0
    else:
        try:
            raw_v = float(raw_v)
        except (TypeError, ValueError):
            return False, "v 非法", None
        v01 = raw_v / 100.0 if raw_v > 1.5 else raw_v
    v01 = 0.0 if v01 < 0.0 else (1.0 if v01 > 1.0 else v01)

    ok, msg = V.set_alpha_keyframe(c, tl, v01)
    if not ok: return False, msg, None
    _refresh(wb)
    return True, msg, _alpha_state(V, c)


def _cmd_alpha_set(wb, args):
    """alpha.set{clip_id, keyframes?|v?|fade_in?|fade_out?|clear?} -> 批量设置。

    args:
      keyframes:  [{t, v}, ...]（t 秒、clip 内相对；v 0~1 或 0~100）
                  整组**替换**现有动画，需 >= 2 帧
      v:          0~1 或 0~100 -> 设静态不透明度（会清掉关键帧与淡入淡出，
                  因为静态值只有在其它两层都为空时才生效）
      fade_in:    毫秒，设淡入（>=16 才有效，写 0 表示清除）
      fade_out:   毫秒，设淡出
      clear:      true -> 清掉全部 alpha 相关字段（回到完全不透明）

    一次只做一件事，混给会报错 —— 避免「既要关键帧又要静态值」这种
    语义冲突（数据层两者可以共存，但用户意图不明确）。
    """
    V = _vm()
    c, err = _clip_of(wb, args)
    if c is None: return False, err, None

    given = [k for k in ("keyframes", "v", "fade_in", "fade_out", "clear")
             if args.get(k) is not None]
    if not given:
        return False, ("至少要给 keyframes / v / fade_in / fade_out / "
                       "clear 之一"), None
    if len(given) > 1:
        return False, ("一次只能设一种（收到: %s）；"
                       "要多层请分多次调用" % ", ".join(given)), None

    what = given[0]

    if what == "clear":
        for k in ("alpha_keyframes", "alpha", "fade_in_ms", "fade_out_ms"):
            c.pop(k, None)
        _refresh(wb)
        return True, "已清除全部不透明度设置（回到 100%）", _alpha_state(V, c)

    if what == "v":
        try:
            raw = float(args.get("v"))
        except (TypeError, ValueError):
            return False, "v 非法", None
        v01 = raw / 100.0 if raw > 1.5 else raw
        v01 = 0.0 if v01 < 0.0 else (1.0 if v01 > 1.0 else v01)
        # 静态值只有在「无关键帧、无淡入淡出」时才生效 -> 顺手清掉另两层
        c.pop("alpha_keyframes", None)
        c.pop("fade_in_ms", None)
        c.pop("fade_out_ms", None)
        if v01 >= 0.999:
            c.pop("alpha", None)
            msg = "不透明度 100%（已清除字段）"
        else:
            c["alpha"] = round(v01, 4)
            msg = "静态不透明度 %.0f%%" % (v01 * 100)
        _refresh(wb)
        return True, msg, _alpha_state(V, c)

    if what in ("fade_in", "fade_out"):
        try:
            ms = float(args.get("fade_in" if what == "fade_in"
                                else "fade_out"))
        except (TypeError, ValueError):
            return False, "%s 非法" % what, None
        key = "fade_in_ms" if what == "fade_in" else "fade_out_ms"
        if ms < 16:
            c.pop(key, None)
            msg = "已清除%s" % ("淡入" if what == "fade_in" else "淡出")
        else:
            try:
                dur_ms = float(c.get("dur") or 0.0) * 1000.0
            except (TypeError, ValueError):
                dur_ms = 0.0
            if dur_ms > 0 and ms > dur_ms:
                return False, ("%s=%.0fms 超过片段时长 %.0fms"
                               % (what, ms, dur_ms)), None
            c[key] = round(ms, 1)
            msg = "%s %.0f ms" % ("淡入" if what == "fade_in" else "淡出", ms)
        # 淡入淡出只在没有关键帧时才生效（alpha_at 优先级）
        _refresh(wb)
        return True, msg, _alpha_state(V, c)

    # what == "keyframes"
    raw = args.get("keyframes")
    if not isinstance(raw, list) or len(raw) < 2:
        return False, "keyframes 必须是 >= 2 帧的数组", None
    try:
        dur = float(c.get("dur") or 0.0)
    except (TypeError, ValueError):
        dur = 0.0
    if dur <= 0: return False, "片段时长为 0", None
    clean, err2 = [], ""
    for i, kf in enumerate(raw):
        if not isinstance(kf, dict):
            return False, "keyframes[%d] 不是对象" % i, None
        try:
            t = float(kf.get("t"))
        except (TypeError, ValueError):
            return False, "keyframes[%d].t 非法" % i, None
        if t < -1e-6 or t > dur + 1e-6:
            return False, ("keyframes[%d].t=%.3f 超出片段范围 0~%.3f"
                           % (i, t, dur)), None
        tv = kf.get("v")
        if tv is None:
            return False, "keyframes[%d].v 缺失" % i, None
        try:
            tv = float(tv)
        except (TypeError, ValueError):
            return False, "keyframes[%d].v 非法" % i, None
        if tv > 1.5:
            tv = tv / 100.0
        tv = 0.0 if tv < 0.0 else (1.0 if tv > 1.0 else tv)
        clean.append({"t": round(max(0.0, min(dur, t)) * 1000.0, 1),
                      "v": round(tv, 4)})
    clean.sort(key=lambda x: x["t"])
    c["alpha_keyframes"] = clean
    # 关键帧生效后，静态值与淡入淡出都不会再有画面效果 ->
    # 留着只会让 AI 误以为「两个都在起作用」，所以一并清掉
    c.pop("alpha", None)
    c.pop("fade_in_ms", None)
    c.pop("fade_out_ms", None)
    _refresh(wb)
    return True, ("已设 %d 帧不透明度动画（%.2f 秒）"
                  % (len(clean), dur)), _alpha_state(V, c)


# ══════════════════════════════════════════════════════════════════
#  音频音量 / 声道（v3.11.2）
# ══════════════════════════════════════════════════════════════════
#
# 数据形状（video_model 唯一真源）：
#   clip["gain"]            = 静态线性增益 0.0~2.0（无字段 = 1.0）
#   clip["gain_keyframes"]  = [{"t": <clip 内毫秒>, "v": 0.0~2.0}, ...]
#   clip["pan"]             = 声道 -1.0(全左) ~ 0(居中) ~ +1.0(全右)
#   clip["pan_keyframes"]   = [{"t": <clip 内毫秒>, "v": -1.0~+1.0}, ...]
#
# **优先级与 alpha 完全一致**：关键帧(>=2帧) > 静态值。
# 所以回包同样带 `effective_source` —— AI 最容易踩的坑就是
# 「设了静态值但已有关键帧，看不到变化」。

def _mixable(c):
    """该 clip 能不能出声（只有 audio/video 源才有音轨）。"""
    k = ((c or {}).get("source") or {}).get("kind")
    return k in ("audio", "video")


def _audio_state(V, c):
    """把 clip 的音量/声道状态**完整**描述出来，供回包与 AI 自查。"""
    try:
        gkfs = V.gain_keyframes(c)
    except Exception:
        gkfs = []
    try:
        pkfs = V.pan_keyframes(c)
    except Exception:
        pkfs = []
    try:
        gstatic = float(c.get("gain")) if c.get("gain") is not None else 1.0
    except (TypeError, ValueError):
        gstatic = 1.0
    try:
        pstatic = float(c.get("pan")) if c.get("pan") is not None else 0.0
    except (TypeError, ValueError):
        pstatic = 0.0
    gsrc = "keyframes" if len(gkfs) >= 2 else (
        "static" if abs(gstatic - 1.0) > 1e-6 else "none")
    psrc = "keyframes" if len(pkfs) >= 2 else (
        "static" if abs(pstatic) > 1e-6 else "none")
    return {
        "mixable": _mixable(c),
        "gain": {
            "keyframes": [{"t": round(float(k["t"]), 1),
                           "v": round(float(k["v"]), 4)} for k in gkfs],
            "keyframe_count": len(gkfs),
            "static": round(gstatic, 4),
            "effective_source": gsrc,
        },
        "pan": {
            "keyframes": [{"t": round(float(k["t"]), 1),
                           "v": round(float(k["v"]), 4)} for k in pkfs],
            "keyframe_count": len(pkfs),
            "static": round(pstatic, 4),
            "effective_source": psrc,
            "hint": ("-1.0 = 全左，0 = 居中，+1.0 = 全右"
                     "（工程里有非居中声道时导出才会走立体声）"),
        },
    }


def _cmd_audio_get(wb, args):
    """audio.get{clip_id} -> 读取该片段的音量/声道全状态。

    v3.11.2。供 AI 在改之前先看现状（含 effective_source），
    避免「设了静态值却没生效」这类误判。
    """
    V = _vm()
    c, err = _clip_of(wb, args)
    if c is None: return False, err, None
    st = _audio_state(V, c)
    if not st["mixable"]:
        return False, ("该片段没有音轨（source.kind=%s），音量/声道无意义"
                       % ((c.get("source") or {}).get("kind"),)), st
    # 播放头处的采样值，便于对照预览
    with contextlib.suppress(Exception):
        t_abs = float(getattr(wb, "_t", 0.0))
        tl = t_abs - float(c.get("start") or 0.0)
        if 0.0 <= tl <= float(c.get("dur") or 0.0):
            st["at_playhead"] = {"gain": round(float(V.gain_at(c, tl)), 4),
                                 "pan": round(float(V.pan_at(c, tl)), 4),
                                 "in_clip": round(tl, 3)}
    return True, ("音量 %d 个关键帧（生效层: %s）／声道 %d 个关键帧（生效层: %s）"
                  % (st["gain"]["keyframe_count"],
                     st["gain"]["effective_source"],
                     st["pan"]["keyframe_count"],
                     st["pan"]["effective_source"])), st


def _parse_kfs(raw, lo, hi, what):
    """校验外部给的 keyframes 数组 -> (list|None, err)。

    对外统一用 **clip 内秒数**（与 alpha.set / figure.move 一致），
    内部转成毫秒存储。
    """
    if not isinstance(raw, list):
        return None, "%s 的 keyframes 必须是数组" % what
    out = []
    for i, kf in enumerate(raw):
        if not isinstance(kf, dict):
            return None, "%s keyframes[%d] 不是对象" % (what, i)
        try:
            t = float(kf.get("t"))
            v = float(kf.get("v"))
        except (TypeError, ValueError):
            return None, ("%s keyframes[%d] 需要数字 t（clip 内秒）和 v"
                          % (what, i))
        if t < 0:
            return None, "%s keyframes[%d] 的 t 不能为负" % (what, i)
        out.append({"t": round(t * 1000.0, 1),
                    "v": round(min(hi, max(lo, v)), 4)})
    if len(out) < 2:
        return None, "%s 的 keyframes 至少要 2 帧（1 帧等于静态值）" % what
    out.sort(key=lambda x: x["t"])
    return out, ""


def _cmd_audio_set(wb, args):
    """audio.set{clip_id, gain?|gain_keyframes?|pan?|pan_keyframes?|clear?}

    一次只设一个字段（与 alpha.set 同风格），避免「既要关键帧又要静态值」
    这种意图不明确的调用。

    args:
      gain:            0.0~2.0 静态音量（给 0 即静音）
      gain_keyframes:  [{"t": clip内秒, "v": 0.0~2.0}, ...] 整组替换，>= 2 帧
      pan:             -1.0 全左 ~ 0 居中 ~ +1.0 全右
      pan_keyframes:   [{"t": clip内秒, "v": -1.0~+1.0}, ...] 整组替换，>= 2 帧
      clear:           "gain" / "pan" / "all" -> 清掉对应字段

    注意：设静态值会**清掉同类关键帧**（因为有关键帧时静态值不生效，
    不清掉会让 AI 困惑「设了怎么没变化」）。反过来设关键帧会清掉静态值。
    """
    V = _vm()
    c, err = _clip_of(wb, args)
    if c is None: return False, err, None
    if not _mixable(c):
        return False, ("该片段没有音轨（source.kind=%s），不能设音量/声道"
                       % ((c.get("source") or {}).get("kind"),)), None

    keys = ("gain", "gain_keyframes", "pan", "pan_keyframes", "clear")
    given = [k for k in keys if args.get(k) is not None]
    if not given:
        return False, ("至少要给 %s 之一" % " / ".join(keys)), None
    if len(given) > 1:
        return False, ("一次只能设一种（收到: %s）；要多层请分多次调用"
                       % ", ".join(given)), None

    what = given[0]

    if what == "clear":
        tgt = str(args.get("clear") or "").strip().lower()
        if tgt in ("all", "", "true"):
            for k in ("gain", "gain_keyframes", "pan", "pan_keyframes"):
                c.pop(k, None)
            _refresh(wb)
            return True, "已清除全部音量/声道设置（100% 居中）", _audio_state(V, c)
        if tgt in ("gain", "volume"):
            for k in ("gain", "gain_keyframes"):
                c.pop(k, None)
            _refresh(wb)
            return True, "已清除音量（回到 100%）", _audio_state(V, c)
        if tgt in ("pan", "channel"):
            for k in ("pan", "pan_keyframes"):
                c.pop(k, None)
            _refresh(wb)
            return True, "已清除声道（回到居中）", _audio_state(V, c)
        return False, "clear 只能是 gain / pan / all（收到: %s）" % tgt, None

    if what == "gain":
        try:
            g = float(args.get("gain"))
        except (TypeError, ValueError):
            return False, "gain 必须是数字", None
        g = V._sanitize_clip_gain(g)
        if g is None:
            return False, "gain 非法（范围 %.1f~%.1f）" % (
                V.CLIP_GAIN_MIN, V.CLIP_GAIN_MAX), None
        c.pop("gain_keyframes", None)     # 静态值与关键帧互斥
        if abs(g - 1.0) < 1e-6:
            c.pop("gain", None)           # 100% = 不写键（老工程口径）
            msg = "音量 100%（已清除）"
        else:
            c["gain"] = g
            msg = "音量 %.0f%%" % (g * 100)
        _refresh(wb)
        return True, msg, _audio_state(V, c)

    if what == "pan":
        try:
            p = float(args.get("pan"))
        except (TypeError, ValueError):
            return False, "pan 必须是数字", None
        p = V._sanitize_pan(p)
        if p is None:
            return False, ("pan 非法（范围 %.1f 全左 ~ +%.1f 全右）"
                           % (V.PAN_MIN, V.PAN_MAX)), None
        c.pop("pan_keyframes", None)
        if abs(p) < 1e-6:
            c.pop("pan", None)
            msg = "声道居中（已清除）"
        else:
            c["pan"] = p
            msg = "声道 %.0f%% %s" % (abs(p) * 100, "右" if p > 0 else "左")
        _refresh(wb)
        return True, msg, _audio_state(V, c)

    if what == "gain_keyframes":
        kfs, e = _parse_kfs(args.get("gain_keyframes"),
                            V.GAIN_KF_MIN, V.GAIN_KF_MAX, "gain_keyframes")
        if kfs is None: return False, e, None
        c["gain_keyframes"] = kfs
        c.pop("gain", None)
        _refresh(wb)
        return True, "已设 %d 帧音量动画" % len(kfs), _audio_state(V, c)

    # pan_keyframes
    kfs, e = _parse_kfs(args.get("pan_keyframes"),
                        V.PAN_MIN, V.PAN_MAX, "pan_keyframes")
    if kfs is None: return False, e, None
    c["pan_keyframes"] = kfs
    c.pop("pan", None)
    _refresh(wb)
    return True, "已设 %d 帧声道动画" % len(kfs), _audio_state(V, c)


# ══════════════════════════════════════════════════════════════════
#  「跟随前一个片段」（v3.11.2）
# ══════════════════════════════════════════════════════════════════
#
# clip["follow_prev"]：**缺键 = 开启**（用户要求「默认开启」），
# 显式 false 才关。开启时本片段继承同轨前一个片段**末帧**的
# layout / alpha / filter（详见 video_model.inherited_of）。

def _follow_state(V, c, tr=None):
    """描述该片段的跟随状态与**实际继承到了什么**。"""
    try:
        enabled = bool(V.follow_enabled(c))
    except Exception:
        enabled = True
    explicit = c.get("follow_prev") if isinstance(c, dict) else None
    out = {
        "follow_prev": enabled,
        "explicit": explicit is not None,   # false = 用的是默认值（开启）
        "field": "follow_prev",
        "note": ("缺键 = 开启（默认）。显式写 false 才关闭。"
                 "只在人物轨（FIG）生效。"),
    }
    # 找所在轨道，才能算前驱（tr 由调用方传入，避免重复遍历）
    if tr is not None:
        with contextlib.suppress(Exception):
            prev = V.prev_clip_of(tr, c)
            out["prev_clip_id"] = (prev or {}).get("id")
            inh = V.inherited_of(tr, c)
            if inh is not None:
                out["inherited"] = {
                    "layout": {k: (round(v, 4) if isinstance(v, (int, float))
                                   else v) for k, v in inh["layout"].items()},
                    "alpha": round(float(inh.get("alpha", 1.0)), 4),
                    "filter_keys": sorted((inh.get("filter") or {}).keys()),
                }
            else:
                out["inherited"] = None
                if not enabled:
                    out["why_none"] = "跟随已关闭"
                elif prev is None:
                    out["why_none"] = "同轨前面没有片段（保持自己的属性）"
    return out


def _track_of_clip(proj, clip, aid=None):
    """找 clip 所在的轨道（找不到返回 None）。"""
    if not isinstance(proj, dict) or not isinstance(clip, dict):
        return None
    with contextlib.suppress(Exception):
        for tr in _vm()._tracks_of(proj, aid):
            for c in (tr.get("clips") or []):
                if c is clip:
                    return tr
    return None


def _cmd_follow_get(wb, args):
    """follow.get{clip_id} -> 读取跟随状态 + 实际继承到的值。

    v3.11.2。回包里的 `inherited` 是**当前真实生效的继承结果**，
    方便 AI 判断「开了跟随到底跟到了什么」。
    """
    V = _vm()
    c, err = _clip_of(wb, args)
    if c is None: return False, err, None
    tr = _track_of_clip(wb.proj, c, getattr(wb, "_cur_aid", None))
    st = _follow_state(V, c, tr)
    st["track"] = (tr or {}).get("name")
    st["is_figure_track"] = bool(
        str((tr or {}).get("name") or "").upper().startswith("FIG"))
    if not st["is_figure_track"]:
        st["note"] = "非人物轨（FIG 开头），跟随对此轨无意义"
    return True, ("跟随 %s%s" % (
        "开启" if st["follow_prev"] else "关闭",
        ("（继承自 %s）" % st["prev_clip_id"]) if st.get("prev_clip_id")
        else "")), st


def _cmd_follow_set(wb, args):
    """follow.set{clip_id, enabled} -> 开/关跟随。

    args:
      enabled: true / false（必填）
      clear:   可选，true 时删掉字段回到默认（= 开启）
    """
    V = _vm()
    c, err = _clip_of(wb, args)
    if c is None: return False, err, None
    tr = _track_of_clip(wb.proj, c, getattr(wb, "_cur_aid", None))
    if not str((tr or {}).get("name") or "").upper().startswith("FIG"):
        return False, ("只有人物轨（轨名 FIG 开头）的片段支持跟随；"
                       "当前轨: %r" % ((tr or {}).get("name"),)), None

    if args.get("clear"):
        c.pop("follow_prev", None)
        _refresh(wb)
        return True, "已恢复默认（跟随开启）", _follow_state(V, c, tr)

    if args.get("enabled") is None:
        return False, "缺少 enabled（true / false）", None
    on = bool(args.get("enabled"))
    # ★ v3.11.8：跟着开/关时，**最终生效的 layout 应该变**（若不变说明
    # 跟随没有实际作用 —— 比如本片段所有通道都有关键帧，跟随被完全覆盖）。
    # 这个探针直接对应今天修的「follow 吞掉 keyframes」那个 bug。
    _lv = str(args.get("verify") or "sample").strip().lower()
    _t_abs = float(getattr(wb, "_t", 0.0) or 0.0)
    _before = {}
    with contextlib.suppress(Exception):
        import effect_verify as _EV
        _before = _EV.catch_before(wb, c, tr, _t_abs, level=_lv) or {}
    c["follow_prev"] = on
    _refresh(wb)
    _eff = None
    with contextlib.suppress(Exception):
        import effect_verify as _EV
        _eff = _EV.build(c, tr, _t_abs,
                         before_data=_before.get("data"),
                         before_eff=_before.get("eff"),
                         before_frame=_before.get("frame"),
                         level=_lv, wb=wb)
    msg = ("跟随已开启：沿用前一片段末帧的位置/大小/透明度/滤镜" if on
           else "跟随已关闭：本片段用自己的属性")
    # 开了跟随但最终 layout 没变 -> 大概率是「本片段所有通道都有
    # 关键帧」（跟随被完全覆盖）。这不是错误，但要让人知道。
    if on and _eff is not None and not (_eff.get("sample") or {}).get("changed"):
        msg += "（注：本片段的通道都有关键帧，跟随实际未改变画面）"
    _st = _follow_state(V, c, tr)
    _st["effect"] = _eff
    return True, msg, _st


def _cmd_motion_play(wb, args):
    V = _vm()
    cid = str(args.get("clip_id") or "")
    _tr, c = V.find_clip(wb.proj, cid)
    if c is None: return False, "找不到片段: %s" % cid, None
    MT = _mt()
    name = args.get("name")
    if name:
        if MT is None: return False, "motion_table 不可用", None
        if str(name) not in MT.motion_ids():
            return True, "动作 %s 不在预置列表（仅提示）" % name, None
        c["motion"] = str(name)          # C2：set + seek 组合
        with contextlib.suppress(Exception): wb.push_history()
    wb.seek(c["start"])
    return True, "已设置并跳转 %s 起点" % cid, {"t": float(c["start"]),
                                               "motion": c.get("motion", "")}


def _cmd_motion_set(wb, args):
    """motion.set{clip_id,name}：校验 catalog，写 clip["motion"]。"""
    V = _vm()
    cid = str(args.get("clip_id") or "")
    _tr, c = V.find_clip(wb.proj, cid)
    if c is None: return False, "找不到片段: %s" % cid, None
    MT = _mt()
    if MT is None: return False, "motion_table 不可用", None
    name = str(args.get("name") or "")
    ids = MT.motion_ids()
    if name not in ids: return False, "动作 %s 不在预置列表" % name, {"options": ids}
    c["motion"] = name
    with contextlib.suppress(Exception):
        wb.push_history()
        wb.render_frame(wb._t)
    return True, "已设置动作 %s" % name, {"motion": name}


def _cmd_expression_set(wb, args):
    """expression.set{clip_id,name}：校验 catalog，写 clip["expression"]。"""
    V = _vm()
    cid = str(args.get("clip_id") or "")
    _tr, c = V.find_clip(wb.proj, cid)
    if c is None: return False, "找不到片段: %s" % cid, None
    MT = _mt()
    if MT is None: return False, "motion_table 不可用", None
    name = str(args.get("name") or "")
    ids = MT.expression_ids()
    if name not in ids: return False, "表情 %s 不在预置列表" % name, {"options": ids}
    c["expression"] = name
    with contextlib.suppress(Exception):
        wb.push_history()
        wb.render_frame(wb._t)
    return True, "已设置表情 %s" % name, {"expression": name}


def _cmd_catalog_get(wb, _args=None):
    """catalog.get{}：原样返回 motion_table.catalog()（DSH 直读）。"""
    MT = _mt()
    if MT is None: return False, "motion_table 不可用", None
    return True, "", MT.catalog()


def _cmd_say(wb, args):
    text = str(args.get("text") or "")
    who = str(args.get("who") or "旁白")
    try:
        t = float(args.get("t", getattr(wb, "_t", 0.0)))
    except Exception:
        t = float(getattr(wb, "_t", 0.0))
    try:
        dur = float(args.get("dur", 3.0))
    except Exception:
        dur = 3.0
    entry = {"t": round(t, 3), "dur": round(dur, 3), "who": who, "text": text}
    # H2a（task-47）：可选台词级动作/表情。校验走 video_model._sanitize_preset
    # （motion_table id 或 Cubism 键名形态；表不可用透传非空串）——脏值静默
    # 不写入，与 sanitize 往返结果一致，防 say 绕过校验落脏字段。
    V = _vm()
    MT = _mt()

    def _ids(fn):
        return set(getattr(MT, fn)()) if MT is not None else set()
    mv = V._sanitize_preset(args.get("motion"), lambda: _ids("motion_ids"))
    ex = V._sanitize_preset(args.get("expression"),
                            lambda: _ids("expression_ids"))
    if mv: entry["motion"] = mv
    if ex: entry["expression"] = ex
    wb.proj.setdefault("dialogue", []).append(entry)
    with contextlib.suppress(Exception): wb.push_history()
    with contextlib.suppress(Exception): wb.render_frame(wb._t)
    return True, "已添加台词" + ("（带动作）" if mv or ex else ""), \
        {"t": round(t, 3), "dur": round(dur, 3), "who": who,
         "motion": mv or "", "expression": ex or ""}


def _cmd_timeline_seek(wb, args):
    try:
        t = float(args.get("t", 0.0))
    except Exception:
        return False, "t 非法", None
    wb.seek(t)
    return True, "已跳转 %.3f" % t, {"t": t}


def _cmd_snapshot(wb, args):
    try:
        import video_export as VE
    except Exception as e:
        return False, "视频导出模块不可用: %s" % e, None
    try:
        arr = VE.compose_frame(wb.proj, wb._t, wb._sources.get,
                               aid=getattr(wb, "_cur_aid", None))
    except Exception as e:
        return False, "合成失败: %s" % e, None
    try:
        from PIL import Image
        # v3.8.3 修「snapshot 返回陈旧内容」（剧本创作会话实测报告）：
        # 原来文件名是 `muppet_snap_%d.png % int(time.time())`，**只精确到秒**。
        # 同一秒内连拍两次 -> 第二次直接覆盖第一次 -> 两次拿到同一个路径
        # 同一个文件 -> md5 必然相同。报告里那两个 md5 都是 31b78093518a
        # 就是这么来的（不是合成缓存串了，是文件名撞了）。
        # 现在用「秒 + 毫秒 + 微秒 + 唯一后缀」，并在极端情况下重试。
        import uuid as _uuid
        _stem = time.strftime("muppet_snap_%Y%m%d_%H%M%S",
                              time.localtime())
        _ms = int((time.time() % 1) * 1000)
        path = os.path.join(tempfile.gettempdir(),
                            "%s_%03d_%s.png"
                            % (_stem, _ms, _uuid.uuid4().hex[:8]))
        # 双保险：绝不返回已存在的路径（覆盖会让调用方读到旧图）
        _n = 0
        while os.path.exists(path) and _n < 8:
            path = os.path.join(tempfile.gettempdir(),
                                "%s_%03d_%s%02d.png"
                                % (_stem, _ms, _uuid.uuid4().hex[:8], _n))
            _n += 1
        Image.fromarray(arr).save(path)
    except Exception as e:
        return False, "保存快照失败: %s" % e, None
    # 回包带上尺寸/指纹，调用方可以据此判断「这张是不是最新的」
    _h = ""
    with contextlib.suppress(Exception):
        import hashlib as _hl
        import numpy as _np
        _h = _hl.md5(_np.ascontiguousarray(arr).tobytes()).hexdigest()[:12]
    return True, "快照已保存", {"path": path,
                                "w": int(arr.shape[1]),
                                "h": int(arr.shape[0]),
                                "fingerprint": _h,
                                "t": float(getattr(wb, "_t", 0.0))}


def _cmd_webgal_export(wb, args):
    out_dir = str(args.get("out_dir") or "")
    if not out_dir: return False, "缺少 out_dir", None
    try:
        import webgal_export as WX
    except ImportError:
        return False, "WebGAL 导出器未就绪(task-26)", None
    exp = getattr(WX, "export_game", None)
    if exp is None: return False, "WebGAL 导出器未就绪(task-26)", None
    try:
        lb = args.get("live_badge", 0)
        try:
            lb = int(lb or 0)
        except (TypeError, ValueError):
            lb = 0
        res = exp(wb.proj, out_dir,
                  proj_dir=getattr(wb, "proj_dir", None),
                  game_name=(str(args.get("name")) if args.get("name") else None),
                  playable=bool(args.get("playable", False)),
                  style=bool(args.get("style", True)),
                  live_badge=lb)
    except AttributeError:
        return False, "WebGAL 导出器未就绪(task-26)", None
    except Exception as e:
        return False, "WebGAL 导出异常: %s" % e, None
    # 兼容二元组(旧)与三元组(ok,msg,stats)——task-26 正式版返回三元组
    try:
        if len(res) >= 3: ok, msg, stats = res[0], res[1], res[2]
        else: ok, msg, stats = res[0], res[1], None
    except (TypeError, ValueError, IndexError):
        return False, "WebGAL 导出器返回值异常: %r" % (res,), None
    data = {"out_dir": out_dir}
    if isinstance(stats, dict): data["stats"] = stats
    # F2-L5（v3.5）：导出前预检 —— 分支摘要 + 素材体检，**不阻断**，
    # 只是把「有什么问题」提前说清楚（用户之前是导出后才发现缺素材）。
    with contextlib.suppress(Exception):
        _pre = _branch_export_precheck(wb)
        if _pre:
            data["precheck"] = _pre
            if _pre.get("summary"): msg = ("%s\n%s" % (msg, _pre["summary"])).strip()
    return bool(ok), str(msg), data


def _branch_export_precheck(wb):
    """导出前预检：多幕分支摘要 + 素材体检缺失。

    返回 {} 表示没问题（单幕无分支且素材齐全）。**绝不抛**——
    预检是提示，不是闸门。
    """
    out = {"acts": 0, "choices": 0, "jumps": 0, "missing": [],
           "summary": ""}
    proj = getattr(wb, "proj", None)
    if not isinstance(proj, dict): return {}
    with contextlib.suppress(Exception):
        import video_model as V
        acts = [a for a in (proj.get("acts") or []) if isinstance(a, dict)]
        if acts:
            out["acts"] = len(acts)
            out["choices"] = sum(len(a.get("choices") or []) for a in acts)
            out["jumps"] = sum(len(a.get("jumps") or []) for a in acts)
            out["next"] = sum(1 for a in acts if a.get("next"))
    with contextlib.suppress(Exception):
        import asset_audit as AA
        rep = AA.audit_project(proj, getattr(wb, "proj_dir", None))
        out["missing"] = rep.get("missing") or []
        out["missing_total"] = len(out["missing"])
    bits = []
    if out["acts"] > 1:
        bits.append("%d 幕 / %d 个选择点 / %d 个条件跳转"
                    % (out["acts"], out["choices"], out["jumps"]))
    if out.get("missing_total"): bits.append("素材缺失 %d 个（导出时会跳过）" % out["missing_total"])
    out["summary"] = "；".join(bits)
    return out


def _cmd_project_validate(wb, args):
    """project.validate -> 工程自动体检（六类，**导出前先跑一遍**）。

    ★ v3.11.9：Agent 想知道「这个工程能不能出片」时的统一入口。

    args:
      cats     string/array  只跑某几类（素材/时间轴/动画/画面/音频/导出）
      samples  int           画面抽样点数（默认 8）
      render   bool          是否做渲染检查（默认 true；false 更快但查不出黑帧）
      out_dir  string        检查输出盘磁盘空间用哪个目录（默认用户主目录）

    返回统一格式：
      {status, errors[], warnings[], infos[], repairable_count,
       checks{类: {errors,warnings,infos,checked}}, duration, summary}

    每条 issue 形状：
      {code, severity, location, message, suggested_fix}

    与既有命令的关系：
      · `project.audit_timeline` 只查「该切背景未切」
      · `assets.check` 只查素材
      · 本命令是**统一出口**，涵盖六类；不会重复它们已报的问题口径
    """
    proj = getattr(wb, "proj", None) or {}
    if not proj:
        return False, "没有打开的工程", None
    try:
        import project_validate as PV
    except Exception as e:
        return False, "project_validate 模块不可用: %r" % (e,), None

    aid = getattr(wb, "_cur_aid", None)
    cats = args.get("cats")
    try:
        samples = int(args.get("samples") or 8)
    except (TypeError, ValueError):
        samples = 8
    samples = max(1, min(60, samples))
    render = args.get("render")
    render = True if render is None else bool(render)
    out_dir = str(args.get("out_dir") or "").strip() or None

    try:
        res = PV.validate(wb, proj, aid, cats=cats, samples=samples,
                          render=render, out_dir=out_dir)
    except Exception as e:
        return False, "体检异常: %r" % (e,), None
    return True, res.get("summary") or "体检完成", res


# ══════════════════════════════════════════════════════════════════
#  effect 自证：统一包装（v3.11.12）
# ══════════════════════════════════════════════════════════════════
#
# ## 为什么不逐个改命令
#
# 要给 alpha.set / alpha.keyframe / audio.set / motion.set 各加 effect，
# 手工改就是 4 个函数 × 2~3 处 return = 十几次 edit，每次都可能漏或错。
# 更糟的是：以后新增命令又要重复一遍，而「漏接」这种缺陷**不报错**，
# 只是某个命令悄悄没有 effect —— 正是本系列要消灭的那类问题。
#
# 所以做成装饰器：在 handler **外面**包一层 before/after 抓取。
# 命令实现一字不改，逻辑只写一遍。
#
# ## 关键约束
#
# ① 绝不让验证失败导致命令失败 —— 命令已经成功改了工程，
#    effect 只是附加信息。所以全包 suppress。
# ② 拿不到 clip 就不加 effect（比如该命令支持批量操作时）。
# ③ 只在 time_key 层能算出「最终生效值」时才做 sample 层。

def _effect_wrap(fn, shadow_key=None, level="sample"):
    """把 handler 包成「带 effect 返回」的版本。

    ## 为什么要在**调用前**抓基线

    第一版只在命令跑完后抓状态，于是 `effect.sample.changed` 永远是 false
    （拿「现在」和「现在」比）。看起来有 effect 字段、实际毫无信息量
    —— 这本身就是一种静默失效，正好是本系列要消灭的东西。

    所以在 `fn(wb, args)` **之前**先 `catch_before()` 抓一份，
    跑完再 `build()` 比对。
    """
    def wrapper(wb, args):
        # ---- ① 调用前抓基线 ----
        _before = {}
        _clip = None
        _track = None
        _t_abs = 0.0
        _lv = level
        try:
            import video_model as _V
            import effect_verify as _EV
            proj = getattr(wb, "proj", None) or {}
            cid = str((args or {}).get("clip_id") or "").strip()
            if cid:
                _track, _clip = _V.find_clip(proj, cid)
            else:
                sid = getattr(wb, "_sel_clip", None)
                if sid:
                    _track, _clip = _V.find_clip(proj, sid)
            if isinstance(_clip, dict):
                if _track is None:
                    _track = _find_track_of(proj, _clip)
                _t_abs = float(getattr(wb, "_t", 0.0) or 0.0)
                _before = _EV.catch_before(wb, _clip, _track, _t_abs,
                                           level=_lv) or {}
        except Exception:
            _before = {}

        # ---- ② 按老逻辑跑 ----
        res = fn(wb, args)

        # 不是标准三元组或失败 -> 原样返回
        if not isinstance(res, tuple) or len(res) != 3:
            return res
        ok, msg, data = res
        if not ok:
            return res

        # ---- ③ 改完，比对 ----
        try:
            if not isinstance(_clip, dict):
                return res
            import effect_verify as _EV
            eff = _EV.build(_clip, _track, _t_abs,
                            before_data=_before.get("data"),
                            before_eff=_before.get("eff"),
                            before_frame=_before.get("frame"),
                            level=_lv, wb=wb, shadow_key=shadow_key)
            # 补「改完的实际生效值」—— Agent 真正想知道的东西
            try:
                eff["now"] = _EV.sample_clip_effective(_clip, _track, _t_abs)
            except Exception:
                pass
            # ★ P0-5：补五阶段语义
            #
            # 原来只有 level + changed。Agent 看到 `ok=True, changed=True`
            # 会以为「效果达到了」—— 但那可能只是**参数写进工程了**。
            #
            # 五阶段把「写进去了(applied)」和「画面真变了(observed)」
            # 以及「变对了(verified)」分开。verified 允许 None：
            # 没给预期时确实只能证明到 observed，硬给 False 会让
            # Agent 误判失败。
            #
            # ⚠ 必须是**合并**不是替换：`build()` 的返回是嵌套结构
            # （data / sample / pixel / sanitize），第一版用
            # clear() + update() 把那些子块全清了，Agent 反而看不到细节。
            try:
                _st = _EV.attach_stages(eff, level=_lv)
                if isinstance(_st, dict) and _st is not eff:
                    for _k, _v in _st.items():
                        eff.setdefault(_k, _v)
            except Exception:
                pass
            if isinstance(data, dict):
                data = dict(data)
                data["effect"] = eff
            else:
                data = {"value": data, "effect": eff}
            return ok, msg, data
        except Exception:
            return res
    wrapper.__name__ = getattr(fn, "__name__", "wrapped")
    wrapper.__doc__ = getattr(fn, "__doc__", None)
    return wrapper


def _find_track_of(proj, clip):
    """在 proj 里找包含该 clip 的轨道。"""
    if not isinstance(proj, dict):
        return None
    for tr in (proj.get("tracks") or []):
        for c in (tr.get("clips") or []):
            if c is clip:
                return tr
    return None


# ══════════════════════════════════════════════════════════════════
#  编辑事务与计划（v3.11.14，阶段 4）
# ══════════════════════════════════════════════════════════════════
#
# 为什么需要：Agent 完成「一个镜头调整」通常要调 5~8 条命令。第 5 条失败时，
# 前 4 条已写进工程 —— 要么手工反做（得记住所有原值），要么留半成品。
#
# 详见 edit_txn.py 的模块说明。

def _cmd_edit_begin(wb, args):
    """edit.begin{label?, expected_revision?} -> 开事务（拍快照）。

    `expected_revision`：你读到的版本号。与当前不符则拒绝 ——
    这是两个 Agent 同时改一个工程时的保护。
    """
    try:
        import edit_txn as ET
    except Exception as e:
        return False, "edit_txn 不可用: %r" % (e,), None
    # ★ r8 审计：owner 必须从调用方一路传下来。
    #
    # 不传时 `_owner_key()` 按「进程 + 线程」派生 —— 而 DSH 写命令都在
    # **同一个主线程队列**里跑，于是多个 Agent 会拿到同一个 owner，
    # 被当成同一个 Agent 的嵌套事务。owner 机制形同虚设。
    #
    # 现在支持 args.owner（Agent 会话 id）；不传才回退默认。
    return ET.begin(wb, label=args.get("label"),
                    expected_revision=args.get("expected_revision"),
                    owner=args.get("owner"))


def _cmd_edit_commit(wb, args):
    """edit.commit{operation_id?, idempotency_key?, note?} -> 提交事务。

    会把事务前的状态推进历史栈 —— 人工 Ctrl+Z 也能一步退回。
    """
    try:
        import edit_txn as ET
    except Exception as e:
        return False, "edit_txn 不可用: %r" % (e,), None
    # r8 审计：commit 也要过 owner（防止 A 提交 B 开的事务）
    # 且 commit 内部会重检 rev0（"事务开始后用户改过"的路径）
    return ET.commit(wb, operation_id=args.get("operation_id"),
                     idempotency_key=args.get("idempotency_key"),
                     note=args.get("note"),
                     expected_revision=args.get("expected_revision"),
                     owner=args.get("owner"))


def _cmd_edit_rollback(wb, args):
    """edit.rollback{operation_id?, to_depth?} -> 回滚事务。

    `to_depth`：回滚到还剩几层（0 = 全退）。默认只退最内层。
    """
    try:
        import edit_txn as ET
    except Exception as e:
        return False, "edit_txn 不可用: %r" % (e,), None
    return ET.rollback(wb, operation_id=args.get("operation_id"),
                       to_depth=args.get("to_depth"),
                       owner=args.get("owner"))


def _cmd_edit_status(wb, args):
    """edit.status -> 事务状态（在不在事务里、几层、版本号）。"""
    try:
        import edit_txn as ET
    except Exception as e:
        return False, "edit_txn 不可用: %r" % (e,), None
    return ET.status(wb)


def _cmd_op_audit(wb, args):
    """查命令执行审计（谁在什么时候改了什么）。

    ## 为什么需要

    `job.list` / `job.logs` 只能看到导出、语音这类**任务**，
    看不到「谁在什么时候改了工程的哪个片段」。Agent 自主改工程后
    出问题，无法回溯是哪个调用、什么参数、改前改后。

    ## 参数

        since_seq      只看这个序号之后的
        cmd            只看某命令（支持前缀，如 "filter."）
        only_failed    bool，只看失败的
        only_changed   bool，只看**真的生效**的（effect.changed=true）
        limit          int，默认 50
        record_reads   bool，是否开始记录纯查询命令（默认 false）
        dump           路径，把记录追加写成 JSONL
        summary        bool，只返回一句话概览

    ## 返回的每条记录

        seq / ts / cmd / args / ok / msg / ms / project / revision /
        side_effect / changed / stage

    其中 `changed` 来自写命令的 effect 自证（真的生效了吗），
    `stage` 是五阶段里达到的最高阶段。

    ## 只记写命令

    纯查询（`none` 类型）默认不记 —— `project.revision` 这种被 Agent
    高频调用的查询会把日志刷爆。要记就传 `record_reads: true`。

    ## 这不是时间机器

    审计只负责**可追溯**，不负责**可回滚**。想精确回滚请用
    `edit.begin` / `edit.commit` / `edit.rollback` 事务。
    """
    import op_audit as OA

    # 先处理配置
    cfg_kw = {}
    for k in ("record_reads",):
        if k in args:
            cfg_kw[k] = bool(args.get(k))
    if cfg_kw:
        cfg = OA.configure(**cfg_kw)
    else:
        cfg = OA.config()

    if args.get("summary"):
        sm = OA.summary()
        return True, sm, {"summary": sm, "config": cfg}

    dp = str(args.get("dump") or "").strip()
    if dp:
        n = OA.dump(dp)
        if not n:
            return False, ("导出失败（没有记录或路径不可写）：%s" % dp), None
        return True, "已把 %d 条审计记录追加到 %s" % (n, dp), {
            "path": dp, "count": n}

    try:
        limit = int(args.get("limit") if args.get("limit") is not None
                    else 50)
    except (TypeError, ValueError):
        limit = 50
    limit = max(1, min(500, limit))

    items = OA.query(
        since_seq=args.get("since_seq"),
        cmd=args.get("cmd"),
        only_failed=bool(args.get("only_failed")),
        only_changed=bool(args.get("only_changed")),
        limit=limit)
    sm = OA.summary()
    return True, ("%s；返回 %d 条" % (sm, len(items))), {
        "records": items,
        "count": len(items),
        "summary": sm,
        "config": cfg,
    }


def _cmd_op_log(wb, args):
    """读**单条**审计记录的详情（含撤销提示）。

        seq  记录序号（op.audit 里拿）
    """
    import op_audit as OA
    try:
        seq = int(args.get("seq"))
    except (TypeError, ValueError):
        return False, "需要 seq（整数，op.audit 返回里拿）", None
    items = OA.query(since_seq=seq - 1, limit=500)
    hit = None
    for r in items:
        if r.get("seq") == seq:
            hit = r
            break
    if hit is None:
        return False, "找不到 seq=%d 的记录（可能已被环形缓冲清掉）" % seq, None
    hint = OA.undo_hint(hit.get("cmd"))
    out = dict(hit)
    out["undo_hint"] = hint
    return True, ("%s @ %s %s"
                  % (hit.get("cmd"),
                     time.strftime("%H:%M:%S",
                                   time.localtime(hit.get("ts") or 0)),
                     "成功" if hit.get("ok") else "失败")), out


def _cmd_op_clear(wb, args):
    """清空审计缓冲（调试用）。"""
    import op_audit as OA
    OA.clear()
    return True, "审计缓冲已清空", None

def _cmd_job_list(wb, args):
    """列出长任务（进行中 + 最近的已完成）。

    ## 为什么需要

    原来查长任务只能靠 `export.progress`，而它只覆盖**一种**任务、
    且**只存一个**（后启的覆盖先启的）。同时跑导出 + 语音批量时，
    前者会把后者的状态冲掉。

    `job_registry` 按 job_id 分开存，互不覆盖。

    ## 参数

        kind        只看某类：export / export_parallel / voice_batch /
                    voice_synth / webgal_export / repair ...
        active_only bool，只看还在跑的
        limit       int，默认 20

    ## 返回

        jobs[]  每个带 id / kind / label / started / finished /
                ok / msg / progress / log_count
        summary 一句话概览
    """
    import job_registry as JR
    kind = str(args.get("kind") or "").strip() or None
    active = bool(args.get("active_only"))
    try:
        limit = int(args.get("limit") if args.get("limit") is not None
                    else 20)
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(200, limit))

    items = JR.list_jobs(kind=kind, active_only=active, limit=limit)
    out = []
    for j in items:
        out.append({
            "id": j.get("id"),
            "kind": j.get("kind"),
            "kind_label": j.get("kind_label"),
            "label": j.get("label"),
            "started": j.get("started"),
            "finished": j.get("finished"),
            "active": not j.get("finished"),
            "ok": j.get("ok"),
            "msg": j.get("msg"),
            "progress": j.get("progress"),
            "log_count": len(j.get("log") or []),
            "meta": j.get("meta") or {},
        })
    sm = JR.summary()
    return True, sm, {"jobs": out, "count": len(out), "summary": sm}


def _cmd_job_logs(wb, args):
    """读某任务的日志。

        job_id  任务 id（job.list 里拿）
        tail    只取最后 N 条（默认 50，最多 400）
        since   只要这个时间戳之后的（秒，Unix）
        level   只要某级别：info / warn / error

    返回 logs[]：[[时间戳, 级别, 文本], ...]
    """
    import job_registry as JR
    jid = str(args.get("job_id") or "").strip()
    if not jid:
        return False, ("需要 job_id（用 job.list 或 job.list active_only=true "
                       "查看现有任务）"), None
    j = JR.get(jid)
    if not j:
        return False, "找不到任务 %r（可能已被清理，用 job.list 看现有）" % jid, None

    logs = j.get("log") or []
    since = args.get("since")
    if since is not None:
        try:
            s0 = float(since)
            logs = [x for x in logs if float(x[0]) >= s0]
        except (TypeError, ValueError, IndexError):
            pass
    lv = str(args.get("level") or "").strip().lower()
    if lv:
        logs = [x for x in logs if len(x) > 1 and str(x[1]) == lv]

    try:
        tail = int(args.get("tail") if args.get("tail") is not None else 50)
    except (TypeError, ValueError):
        tail = 50
    tail = max(1, min(JR.LOG_MAX, tail))
    total = len(logs)
    logs = logs[-tail:]

    return True, ("任务 %s（%s）共 %d 条日志，返回最后 %d 条"
                  % (jid, j.get("kind_label") or j.get("kind"),
                     total, len(logs))), {
        "job_id": jid,
        "kind": j.get("kind"),
        "label": j.get("label"),
        "active": not j.get("finished"),
        "ok": j.get("ok"),
        "msg": j.get("msg"),
        "progress": j.get("progress"),
        "logs": logs,
        "total": total,
        "returned": len(logs),
    }


def _cmd_job_get(wb, args):
    """查单个任务的全部信息（含日志）。等价于 job.list 的单条 + 日志。"""
    import job_registry as JR
    jid = str(args.get("job_id") or "").strip()
    if not jid:
        return False, "需要 job_id", None
    j = JR.get(jid)
    if not j:
        return False, "找不到任务 %r" % jid, None
    j["active"] = not j.get("finished")
    return True, ("任务 %s：%s %s"
                  % (jid, j.get("kind_label") or j.get("kind"),
                     j.get("progress", {}).get("stage") or "")), j

def _cmd_project_revision(wb, args):
    """读工程版本号（Agent 填 expected_revision 用）。

    ## 为什么必须是独立命令

    Agent 要"乐观锁"就必须能读当前版本，否则 `expected_revision`
    无从填 —— 而 edit.begin 里那个参数一直存在却没人能读到值。

    ## 返回里带 hist_index / hist_len

    这不是给 Agent 用的，是**排查用**：撤销/重做会推进 revision，
    但 `_hist_i` 会变。两者一起看能区分"真的改了内容"和"只是撤销"。
    """
    try:
        import edit_txn as ET
    except Exception as e:
        return False, "事务模块不可用：%s" % e, None
    info = ET.revision_info(wb)
    return True, ("当前 project_revision = %d（工程 %r%s）"
                  % (info.get("revision", 0),
                     info.get("project_id") or "未命名",
                     "，有未保存改动" if info.get("dirty") else "")), info

def _cmd_edit_plan(wb, args):
    """edit.plan{steps[]} -> **只读预演**：这些步骤会改什么，不真改工程。

    ★ 这是「Agent 不该一上来就调 20 条命令」的落地方式。

    args:
      steps   array  必填。每项 {cmd, args}（也可以 [{cmd:...}, ...] 简写）
      stop_on_error  bool  默认 true：遇到第一个会失败的步骤就停

    做法：**在工程深拷贝上真跑一遍**，然后对比前后快照。
    这样计划结果与真实执行完全一致（不是靠静态分析猜）。

    返回 data:
      {ok, steps:[{i,cmd,ok,msg}], diff:{added,removed,tracks,…},
       summary, failed_at}
    """
    steps = args.get("steps")
    if not isinstance(steps, (list, tuple)) or not steps:
        return False, "steps 必须是非空数组", None
    proj = getattr(wb, "proj", None)
    if not isinstance(proj, dict):
        return False, "没有打开的工程", None

    try:
        import edit_txn as ET
        import video_model as _V
    except Exception as e:
        return False, "依赖不可用: %r" % (e,), None

    stop_on_error = args.get("stop_on_error")
    stop_on_error = True if stop_on_error is None else bool(stop_on_error)

    # ---- 在**隔离预演上下文**上跑（r8 审计修复）----
    #
    # ## 旧实现的问题
    #
    # 只把 `wb.proj` 换成深拷贝、finally 再恢复。但 memory 命令会调用
    # `wb.push_history()` / `wb._after_edit()` / `wb.timeline.refresh()`
    # / `wb.render_frame()` —— 这些打的是**真实工作台**：
    #
    #     _hist / _hist_i   被预演结果污染（Agent 下次撤销会把预演写回）
    #     _proj_rev         revision 被预演推进
    #     timeline/预览     真实 UI 被刷、真实渲染器被驱动
    #
    # 「只恢复 proj」不等于「只读预演」。
    #
    # ## 现在的做法
    #
    # `PlanWorkbench` 是一个独立代理：proj / hist / revision 全是副本，
    # UI 回调是 no-op，未知属性 **fail-closed 抛异常**。
    # 命令函数拿到的是这个代理，**拿不到真实 wb**。
    #
    # 即使某个命令漏了副作用声明，它也改不到真实工作台。
    try:
        import edit_plan_context as _EPC
    except Exception as _e:
        return False, "预演隔离模块不可用：%r" % (_e,), None

    before = _V.clone_project(proj)
    results = []
    failed_at = -1
    _sandbox = _EPC.PlanWorkbench(wb, proj)
    try:
        for i, st in enumerate(steps):
            if not isinstance(st, dict):
                results.append({"i": i, "cmd": None, "ok": False,
                                "msg": "步骤必须是对象 {cmd, args}"})
                failed_at = i
                if stop_on_error:
                    break
                continue
            cmd = str(st.get("cmd") or "")
            sargs = st.get("args") or {}
            if not isinstance(sargs, dict):
                results.append({"i": i, "cmd": cmd, "ok": False,
                                "msg": "args 必须是对象"})
                failed_at = i
                if stop_on_error:
                    break
                continue
            # ★ P0-2：**白名单**决定能不能进预演（原来只有 3 类黑名单）
            #
            # 原实现只排除 `edit.*` / `project.save` / `project.load`，
            # 其余**默认放行**。但预演是在深拷贝上**真实执行**，只恢复
            # `wb.proj` —— 外部副作用撤不回：
            #
            #     voice.synth           生成 .wav
            #     export.run            启动导出任务
            #     preview.contact_sheet 生成 PNG
            #     project.repair_apply  可能写工程文件
            #
            # 默认放行的致命处跟本轮反复踩的坑同源：每加一条带副作用的
            # 命令都要记得回来补一笔，忘一次就是一个能破坏用户文件的「预演」。
            #
            # 现在由 `command_effects` 声明表判定，未声明 -> unknown -> 拒绝。
            # 新命令**不会自动获得预演资格**。
            try:
                import command_effects as _CE
                _allow, _why = _CE.can_plan(cmd)
                _kind = _CE.kind_of(cmd)
            except Exception as _e:
                _allow, _why, _kind = False, ("副作用声明表不可用: %r"
                                              % (_e,)), "unknown"
            if not _allow:
                results.append({"i": i, "cmd": cmd, "ok": False,
                                "msg": "计划里不能包含 %s：%s" % (cmd, _why),
                                "side_effect": _kind})
                failed_at = i
                if stop_on_error:
                    break
                continue
            fn = _HANDLERS.get(cmd)
            if fn is None:
                results.append({"i": i, "cmd": cmd, "ok": False,
                                "msg": "未知命令 %r" % cmd})
                failed_at = i
                if stop_on_error:
                    break
                continue
            try:
                # ★ 传给命令的是 **sandbox**，不是真实 wb
                ok, msg, _d = fn(_sandbox, sargs)
                ok = bool(ok)
            except _EPC.PlanIsolationError as e:
                ok, msg = False, "预演隔离拒绝：%s" % e
            except Exception as e:
                ok, msg = False, "异常: %s: %s" % (type(e).__name__, e)
            results.append({"i": i, "cmd": cmd, "ok": ok,
                            "msg": str(msg)[:200]})
            if not ok:
                failed_at = i
                if stop_on_error:
                    break
        after = _V.clone_project(_sandbox.proj)
    finally:
        # ★ 真实 wb **一个字段都没被改过** —— 预演全程打在 sandbox 上。
        #
        # 这里不需要"恢复"任何东西：没有东西需要恢复。
        # （旧实现在这里恢复 proj/hist/revision，但已经漏掉了 UI 和渲染副作用；
        #  改成 sandbox 之后，"恢复"这件事本身消失了。）
        pass

    diff = ET.diff_snapshots(before, after)
    summary = ET.summarize_diff(diff)
    ok_all = all(r["ok"] for r in results) and failed_at < 0
    data = {
        "ok": ok_all,
        "steps": results,
        "diff": diff,
        "summary": summary,
        "failed_at": failed_at,
        "planned": len(steps),
        "executed": len(results),
        "note": "已在工程副本上真实执行过，结果即真实效果；原工程未改",
    }
    msg = "预演 %d 步%s：%s" % (
        len(results),
        "全部可行" if ok_all else ("在第 %d 步失败" % (failed_at + 1)),
        summary)
    # ★ P0-2：**外层返回值必须反映预演结果**。
    #
    # 原来这里写死 `return True` —— 意思是"预演这个动作本身成功了"。
    # 但 Agent 看 `ok` 判断「这个计划能不能执行」，于是：
    #
    #     预演 3 步，第 2 步失败  ->  外层 ok=True
    #     Agent: "预演通过，执行吧"  ->  真实执行时第 2 步炸
    #
    # 语义正确的做法：预演**本身**没有异常（能跑完）是 true，
    # 但"计划是否可行"要看 ok_all。折中：外层 ok 跟随 ok_all，
    # 同时用 `planned_ok` 明确表达"预演过程本身没崩"。
    data["planned_ok"] = True
    data["note"] = ("已在工程副本上真实执行过，结果即真实效果；原工程未改。"
                    "ok 表示**计划是否全部可行**，不是预演动作是否执行。")
    return ok_all, msg, data


# ══════════════════════════════════════════════════════════════════
#  语音合成命令（v3.11.15）
# ══════════════════════════════════════════════════════════════════

def _voice_svc_ready(timeout=1.0):
    """语音服务是否就绪 -> (ok, msg)。"""
    try:
        import voice_probe as VP
        pr = VP.probe_local(timeout=timeout)
        svc = (pr.get("service") or {})
        if svc.get("ok"):
            return True, "语音服务可用"
        return False, ("语音服务未就绪（%s）；请先在资产管理→语音服务检测里"
                       "确认服务可用" % (svc.get("error") or "连不上"))
    except Exception as e:
        return False, "语音探测模块不可用: %r" % (e,)


def _voice_dialogue_of(wb):
    """取当前幕的台词列表（**返回引用**，合成后要回写）。"""
    proj = getattr(wb, "proj", None) or {}
    dlg = proj.get("dialogue")
    return dlg if isinstance(dlg, list) else []


def _voice_find_line(wb, args):
    """按 index / t 定位一句台词 -> (obj, idx, err)。"""
    dlg = _voice_dialogue_of(wb)
    if not dlg:
        return None, -1, "工程里没有台词"
    # index 优先
    if args.get("index") is not None:
        try:
            i = int(args.get("index"))
        except (TypeError, ValueError):
            return None, -1, "index 必须是整数"
        if not (0 <= i < len(dlg)):
            return None, -1, ("index 超出范围 0~%d（收到 %d）"
                              % (len(dlg) - 1, i))
        obj = dlg[i]
        if not isinstance(obj, dict):
            return None, -1, "第 %d 句不是有效台词对象" % i
        return obj, i, ""
    # 按 t 找最近的一句
    if args.get("t") is not None:
        try:
            t = float(args.get("t"))
        except (TypeError, ValueError):
            return None, -1, "t 必须是数字"
        best, bi, bd = None, -1, 1e9
        for i, d in enumerate(dlg):
            if not isinstance(d, dict):
                continue
            try:
                dt = float(d.get("t") or 0.0)
            except (TypeError, ValueError):
                continue
            if abs(dt - t) < bd:
                best, bi, bd = d, i, abs(dt - t)
        if best is None or bd > 1.5:
            return None, -1, ("%.2fs 附近没有台词（最近差 %.2fs）"
                              % (t, bd if best is not None else -1))
        return best, bi, ""
    return None, -1, "需要 index 或 t 指定哪一句"


def _cmd_voice_map(wb, args):
    """voice.map -> 给角色分配参考音频（**不合成**，只写记忆）。

    ★ v3.11.15。

    args:
      who       string  指定角色名。缺省 = 扫全部有台词的角色
      ref       string  指定参考音频路径。缺省 = 从库里自动挑
      dry_run   bool    只报告"会给谁分配什么"，不写记忆（默认 false）

    返回 data: {mapped:[{who, ref, prompt_ok, note}], skipped:[{who, why}]}

    为什么要单独一条：合成时**必须**有该角色的参考音频，否则会串音色。
    先把映射理清、人工确认过，再批量合成，比"边合边碰运气"可靠。
    """
    try:
        import voice_refs as VR
    except Exception as e:
        return False, "voice_refs 不可用: %r" % (e,), None

    dlg = _voice_dialogue_of(wb)
    who_filter = str(args.get("who") or "").strip()
    ref = str(args.get("ref") or "").strip()
    dry = bool(args.get("dry_run"))
    # ★ v3.11.22：参考音频语种
    #
    # 不指定时**按该角色台词的语种自动判**（有假名 -> ja，否则 zh）。
    # 为什么必须做：`pick_ref` 的排序是 `(lang, name)`，`"ja" < "zh"`，
    # 所以它**永远返回日文**参考音频。中文台词用日文参考合成会带日式口音。
    #
    # 显式传 lang 则全程按它（不自动判）。
    lang_arg = str(args.get("lang") or "").strip().lower() or None
    if lang_arg and lang_arg not in ("ja", "zh"):
        return False, ("lang 只能是 ja / zh（收到 %r）" % lang_arg), None

    # 收集角色
    whos = []
    for d in dlg:
        if not isinstance(d, dict):
            continue
        w = str(d.get("who") or "").strip()
        if not w:
            continue
        if who_filter and w != who_filter:
            continue
        if w not in whos:
            whos.append(w)
    if not whos:
        return False, ("没有可分配的角色（%s）"
                       % ("台词里 who 字段都为空" if not who_filter
                          else "没有 %r 的台词" % who_filter)), None

    mapped, skipped = [], []
    # 参考音频库里的角色全名（用于短名 -> 全名匹配）
    lib_roles = []
    with contextlib.suppress(Exception):
        lib_roles = list(VR.roles() or [])

    def _resolve_role(w):
        """工程里的角色名 -> 参考库里的全名。

        ★ 必须做这一步：工程里常写短名（`爱音`/`灯`），
        而参考库用全名（`千早爱音`/`高松灯`）。`match_role` 只做
        精确+规范化匹配，**做不到**"短名是全名的后缀"。

        实测（本机 8722 段参考音频、10 个角色）：
            match_role(roles, "爱音") -> None
            pick_ref("爱音")          -> ""
            pick_ref("千早爱音")      -> 有 8722 段可用
        所以不加这层，`voice.map` 会对全部短名角色报"库里没有"，
        而实际上库里满载 —— 这种"数据在但找不到"最难查。
        """
        if not lib_roles:
            return w, ""
        # ① 精确
        if w in lib_roles:
            return w, "精确匹配"
        # ② 官方 API
        with contextlib.suppress(Exception):
            hit = VR.match_role(lib_roles, w)
            if hit:
                return hit, "match_role"
        # ③ 短名是全名的一部分（爱音 -> 千早爱音）
        cands = [r for r in lib_roles if w and w in r]
        if len(cands) == 1:
            return cands[0], "部分匹配"
        if len(cands) > 1:
            # 多个候选：优先最短的（"长崎素世" 优先于 "长崎素世_夹"）
            cands.sort(key=len)
            return cands[0], "部分匹配（%d 个候选，取最短）" % len(cands)
        # ④ 全名的一部分是短名（反向）
        cands = [r for r in lib_roles if r and r in w]
        if cands:
            cands.sort(key=len, reverse=True)
            return cands[0], "反向部分匹配"
        return w, ""

    for w in whos:
        resolved, how = _resolve_role(w)
        # 该角色的台词语种（多句取第一条能判出来的）
        want_lang = lang_arg
        if not want_lang:
            with contextlib.suppress(Exception):
                import voice_refs as _VR
                for d in dlg:
                    if not isinstance(d, dict):
                        continue
                    if str(d.get("who") or "").strip() != w:
                        continue
                    _l = _VR.detect_text_lang(d.get("text"))
                    if _l:
                        want_lang = _l
                        break
        try:
            if ref:
                # 显式指定：校验它能配出 prompt_text
                if not os.path.isfile(ref):
                    skipped.append({"who": w, "why": "参考音频不存在"})
                    continue
                pt = ""
                with contextlib.suppress(Exception):
                    pt = VR.prompt_of(ref) or ""
                if not pt:
                    skipped.append({
                        "who": w,
                        "why": "该参考音频配不出 prompt_text"
                               "（会让引擎降级 naive_infer，吞字风险）"})
                    continue
                if not dry:
                    VR.select_ref(resolved, ref)
                mapped.append({"who": w, "ref": os.path.basename(ref),
                               "prompt_ok": True,
                               "lib_role": resolved,
                               "note": "显式指定"})
            else:
                # 自动挑：pick_ref(role) 返回路径或 ''；用解析后的全名
                picked = ""
                with contextlib.suppress(Exception):
                    picked = VR.pick_ref(resolved, lang=want_lang) or ""
                if not picked:
                    # 退一步：看该角色已选的是什么
                    sel = ""
                    with contextlib.suppress(Exception):
                        sel = (VR.selection_of(resolved) or {}).get("path") or ""
                    if sel and os.path.isfile(sel):
                        picked = sel
                if not picked:
                    skipped.append({
                        "who": w,
                        "why": ("库里没有该角色的可用参考音频"
                                + ("（已按 %r 匹配）" % resolved
                                   if resolved != w else "")),
                        "lib_role": resolved,
                    })
                    continue
                # 校验 prompt（require_prompt 会返回可用 prompt 或空）
                pt = ""
                with contextlib.suppress(Exception):
                    pt = VR.require_prompt(resolved) or ""
                if not pt:
                    with contextlib.suppress(Exception):
                        pt = VR.prompt_of(picked) or ""
                if not pt:
                    skipped.append({
                        "who": w,
                        "why": "挑到的 %s 配不出 prompt_text"
                               % os.path.basename(picked),
                        "lib_role": resolved})
                    continue
                if not dry:
                    VR.select_ref(resolved, picked)
                _used_lang = ""
                with contextlib.suppress(Exception):
                    _used_lang = VR.lang_of_path(picked) or ""
                _note = how or "自动挑选"
                if want_lang and _used_lang and \
                        _used_lang.lower() != want_lang.lower():
                    _note += "（★ 该角色没有 %s 参考音频，已回退 %s）" % (
                        want_lang, _used_lang)
                mapped.append({"who": w, "ref": os.path.basename(picked),
                               "prompt_ok": True,
                               "lib_role": resolved,
                               "lang": _used_lang,
                               "want_lang": want_lang,
                               "note": _note})
        except Exception as e:
            skipped.append({"who": w, "why": "异常: %r" % (e,)})

    msg = "已分配 %d 个角色" % len(mapped)
    if dry:
        msg = "[预演] 将分配 %d 个角色" % len(mapped)
    if skipped:
        msg += "，%d 个跳过" % len(skipped)
    return True, msg, {"mapped": mapped, "skipped": skipped,
                       "dry_run": dry, "total_who": len(whos)}


def _cmd_voice_synth(wb, args):
    """voice.synth{index?|t?, text?, who?} -> 合成**一句**台词的配音。

    ★ v3.11.15：8话 有 109/147 句没配音，这是 Agent 交付成片的最后一道坎。

    args:
      index   int     第几句（0 基）。与 t 二选一
      t       number  按时刻就近定位（±1.5s 内）
      text    string  覆盖台词文本（缺省用台词自身）
      who     string  覆盖角色（缺省用台词自身）
      timeout number  合成超时秒数（默认 180）

    返回 data: {index, who, text, voice:{path,dur,text}, elapsed_sec, probe}

    ## 注意

    · 合成是 HTTP 调用（GPT-SoVITS），几秒到几十秒。这是**同步阻塞**的
      命令 —— 需要长任务请用 `voice.batch`（逐句、可查进度）。
    · 必须先有该角色的参考音频（`voice.map` / `voice.refs.sel` 配）。
      没有就**直接报错**，不回落引擎默认 ref.wav（那是别人的声音，会串音色）。
    · 时长为 0 视为失败 —— 不出声的配音比没配音更坑（以为有了）。
    """
    try:
        import voice_synth as VS
        import voice_probe as VP
    except Exception as e:
        return False, "语音模块不可用: %r" % (e,), None

    proj_dir = getattr(wb, "proj_dir", "") or ""
    if not proj_dir or not os.path.isdir(proj_dir):
        return False, ("工程目录不存在（%r）—— 请先 project.save"
                       % proj_dir), None

    # ★ 先做参数校验，再探活。
    # 反过来的话「参数错了」会被「服务不通」掩盖 —— 用户看到的是
    # "语音服务未就绪"，而真实原因是 index 越界，白折腾一轮。
    # （第一版就是这个顺序，测试②的 4 条错误路径全被服务错误盖住了。）
    obj, idx, err = _voice_find_line(wb, args)
    if obj is None:
        return False, err, None

    text = str(args.get("text") or obj.get("text") or "").strip()
    who = str(args.get("who") or obj.get("who") or "").strip()
    if not text:
        return False, "第 %d 句没有文本内容" % idx, None

    # 探活（参数都对了才值得探）
    ok_svc, msg_svc = _voice_svc_ready(timeout=1.5)
    probe = {"ok": bool(ok_svc), "msg": msg_svc}
    if not ok_svc:
        return False, msg_svc, {"index": idx, "probe": probe}

    try:
        timeout = float(args.get("timeout") or 180.0)
    except (TypeError, ValueError):
        timeout = 180.0
    timeout = max(10.0, min(600.0, timeout))

    act = getattr(wb, "_cur_aid", None) or "a0"
    # ★ v3.11.22：参考音频语种
    # 不指定时按**这句台词**自动判（中文台词用中文参考，避免日式口音）
    _ref_lang = str(args.get("lang") or "").strip().lower() or None
    if _ref_lang is None:
        with contextlib.suppress(Exception):
            import voice_refs as _VR2
            _ref_lang = _VR2.detect_text_lang(text) or None
    t0 = time.time()
    # ★ 修复：把短名（灯/素世）解析成参考库全名（高松灯/长崎素世），
    # 否则 synth_line 拿不到 role，会退回引擎 ref.wav 报"找不到参考音频"。
    _ref_role = who
    with contextlib.suppress(Exception):
        import voice_refs as _VRR
        _lib_roles = list(_VRR.roles() or [])
        if _lib_roles:
            _hit = _VRR.match_role(_lib_roles, who)
            if not _hit:
                _cands = [r for r in _lib_roles if who and who in r]
                if len(_cands) == 1:
                    _hit = _cands[0]
                elif len(_cands) > 1:
                    _hit = sorted(_cands, key=len)[0]
            _ref_role = _hit or who
    try:
        ok, msg, info = VS.synth_line(proj_dir, act, idx, who, text,
                                      ref_lang=_ref_lang, ref_role=_ref_role)
    except Exception as e:
        return False, "合成异常: %s: %s" % (type(e).__name__, e), {
            "index": idx, "probe": probe}
    elapsed = round(time.time() - t0, 2)
    if not ok:
        return False, str(msg)[:300], {"index": idx, "probe": probe,
                                       "elapsed_sec": elapsed}

    # 回写台词
    dur = None
    try:
        if isinstance(info, dict):
            dur = float(info.get("dur") or 0.0) or None
            path = str(info.get("path") or "")
        else:
            path = ""
    except (TypeError, ValueError):
        dur, path = None, ""
    if not path:
        return False, "合成返回成功但没有文件路径（异常）", {
            "index": idx, "probe": probe, "raw": str(info)[:200]}
    if dur is not None and dur <= 0.02:
        return False, ("合成出来的音频时长 %.3fs（几乎无声）；"
                       "已不写入，请检查参考音频/引擎" % dur), {
            "index": idx, "probe": probe, "path": path}

    obj["voice"] = {"path": path, "dur": dur,
                    "text": str(text)}
    with contextlib.suppress(Exception):
        wb.push_history()
    with contextlib.suppress(Exception):
        wb._after_edit()
    with contextlib.suppress(Exception):
        wb.timeline.refresh()

    data = {
        "index": idx,
        "who": who,
        "text": text[:200],
        "ref_lang": _ref_lang,
        "voice": {"path": path, "dur": dur,
                  "file": os.path.basename(path)},
        "elapsed_sec": elapsed,
        "probe": probe,
    }
    return True, ("已合成第 %d 句（%s，%.2fs）"
                  % (idx, who or "无角色", dur or 0.0)), data


def _cmd_voice_batch(wb, args):
    """voice.batch -> 批量合成配音（**逐句、每句独立成败**）。

    ★ v3.11.15：8话 109 句待配。

    args:
      who        string  只做这个角色
      only_missing bool  只做没配音的（默认 **true**）
      limit      int     最多做几句（默认 0 = 不限；建议先给 5 试）
      dry_run    bool    只列"会做哪些"，不真合成（默认 false）
      timeout    number  单句超时（默认 120）
      stop_on_error bool 一句失败就停（默认 false：继续做下一句）

    返回 data: {total, planned, done, failed, skipped, items[], elapsed_sec}

    ## 为什么逐句而不是一次性

    · GPT-SoVITS 是**单实例**，并发会互相踩（结果串音/超时）
    · 一句失败不该拖累其余（109 句里可能有几句参考音频缺失）
    · 每句独立回报，Agent 能知道"哪几句没做成、为什么"
    """
    try:
        import voice_synth as VS
        import voice_probe as VP
    except Exception as e:
        return False, "语音模块不可用: %r" % (e,), None

    proj_dir = getattr(wb, "proj_dir", "") or ""
    if not proj_dir or not os.path.isdir(proj_dir):
        return False, ("工程目录不存在（%r）—— 请先 project.save"
                       % proj_dir), None

    dlg = _voice_dialogue_of(wb)
    if not dlg:
        return False, "工程里没有台词", None

    who_filter = str(args.get("who") or "").strip()
    only_missing = args.get("only_missing")
    only_missing = True if only_missing is None else bool(only_missing)
    try:
        limit = int(args.get("limit") or 0)
    except (TypeError, ValueError):
        limit = 0
    dry = bool(args.get("dry_run"))
    stop_on_error = bool(args.get("stop_on_error"))
    try:
        timeout = float(args.get("timeout") or 120.0)
    except (TypeError, ValueError):
        timeout = 120.0

    # 挑出待做
    plan = []
    skipped = []
    for i, d in enumerate(dlg):
        if not isinstance(d, dict):
            continue
        w = str(d.get("who") or "").strip()
        txt = str(d.get("text") or "").strip()
        if who_filter and w != who_filter:
            continue
        if not txt:
            skipped.append({"index": i, "why": "无文本"})
            continue
        has = isinstance(d.get("voice"), dict) and \
            bool(d["voice"].get("path"))
        if only_missing and has:
            continue
        plan.append(i)
        if limit and len(plan) >= limit:
            break

    if not plan:
        return True, ("没有需要合成的台词（共 %d 句%s）"
                      % (len(dlg),
                         "，都已配音" if only_missing else "")), {
            "total": len(dlg), "planned": 0, "done": 0, "failed": 0,
            "skipped": skipped[:20], "items": [], "dry_run": dry,
        }

    if dry:
        items = []
        for i in plan[:50]:
            d = dlg[i]
            items.append({"index": i,
                          "who": str(d.get("who") or ""),
                          "text": str(d.get("text") or "")[:60]})
        return True, "[预演] 将合成 %d 句" % len(plan), {
            "total": len(dlg), "planned": len(plan), "done": 0,
            "failed": 0, "skipped": skipped[:20], "items": items,
            "dry_run": True,
        }

    # 探活
    ok_svc, msg_svc = _voice_svc_ready(timeout=1.5)
    if not ok_svc:
        return False, msg_svc, {"total": len(dlg), "planned": len(plan)}

    # ★ P2：登记到任务中心
    #
    # 109 句 × 约 5 秒 = 9 分钟。原来这段时间**完全看不到进度**
    # （voice.batch 是同步命令，只能在结束时一次性返回）。
    # 现在逐句 update，job.list 能实时看到「第 37/109 句」。
    import job_registry as _JRb
    _jvb = _JRb.start(
        "voice_batch",
        label="语音批量%s" % ("（仅缺失）" if only_missing else ""),
        total=len(plan),
        meta={"who_filter": str(args.get("who") or ""),
              "only_missing": bool(only_missing)})
    _JRb.log(_jvb, "开始：计划合成 %d 句（共 %d 句台词）"
             % (len(plan), len(dlg)))

    act = getattr(wb, "_cur_aid", None) or "a0"
    _lang_force = str(args.get("lang") or "").strip().lower() or None
    t_all = time.time()
    done, failed, items = 0, 0, []
    for i in plan:
        d = dlg[i]
        w = str(d.get("who") or "").strip()
        txt = str(d.get("text") or "").strip()
        # 每句**各自**判语种（一句话可能是中文、下一句日文）
        _rl = _lang_force
        if _rl is None:
            with contextlib.suppress(Exception):
                import voice_refs as _VR3
                _rl = _VR3.detect_text_lang(txt) or None
        t0 = time.time()
        try:
            # ★ 修复：解析短名->全名，否则 synth 找不到参考音频
            _ref_role = w
            with contextlib.suppress(Exception):
                import voice_refs as _VRB
                _lib_roles = list(_VRB.roles() or [])
                if _lib_roles:
                    _hit = _VRB.match_role(_lib_roles, w)
                    if not _hit:
                        _cands = [r for r in _lib_roles if w and w in r]
                        if len(_cands) == 1:
                            _hit = _cands[0]
                        elif len(_cands) > 1:
                            _hit = sorted(_cands, key=len)[0]
                    _ref_role = _hit or w
            ok, msg, info = VS.synth_line(proj_dir, act, i, w, txt,
                                         ref_lang=_rl, ref_role=_ref_role)
        except Exception as e:
            ok, msg, info = False, "异常: %s: %s" % (type(e).__name__, e), None
        el = round(time.time() - t0, 2)
        if ok and isinstance(info, dict) and info.get("path"):
            dur = None
            with contextlib.suppress(Exception):
                dur = float(info.get("dur") or 0.0) or None
            if dur is None or dur > 0.02:
                d["voice"] = {"path": info["path"], "dur": dur,
                              "text": txt}
                done += 1
                items.append({"index": i, "who": w, "ok": True,
                              "dur": dur, "elapsed_sec": el})
                _JRb.update(_jvb, done=done + failed, total=len(plan),
                            stage="synth")
                _JRb.log(_jvb, "✓ %s %.2fs" % (w or "?", el))
                continue
            ok, msg = False, "时长 %.3fs（几乎无声）" % (dur or 0.0)
        failed += 1
        items.append({"index": i, "who": w, "ok": False,
                      "msg": str(msg)[:160], "elapsed_sec": el})
        _JRb.update(_jvb, done=done + failed, total=len(plan),
                    stage="synth")
        _JRb.log(_jvb, "✗ %s %s" % (w or "?", str(msg)[:70]), "error")
        if stop_on_error:
            break

    with contextlib.suppress(Exception):
        wb.push_history()
    with contextlib.suppress(Exception):
        wb._after_edit()
    with contextlib.suppress(Exception):
        wb.timeline.refresh()

    total_el = round(time.time() - t_all, 1)
    msg = "合成 %d 句成功，%d 句失败（共 %d 句待做，用时 %.1fs）" % (
        done, failed, len(plan), total_el)
    # P2：收尾（有失败也标 ok=False，但任务本身跑完了）
    _JRb.finish(_jvb, failed == 0, msg)
    _JRb.log(_jvb, "结束：成功 %d / 失败 %d / 用时 %.1fs"
             % (done, failed, total_el),
             "info" if failed == 0 else "warn")
    return True, msg, {
        "total": len(dlg),
        "planned": len(plan),
        "job_id": _jvb,
        "done": done,
        "failed": failed,
        "skipped": skipped[:20],
        "items": items[:100],
        "elapsed_sec": total_el,
        "dry_run": False,
    }


# ══════════════════════════════════════════════════════════════════
#  布局关键帧缓动（v3.11.16）
# ══════════════════════════════════════════════════════════════════
#
# 布局关键帧原本是**纯线性插值**，人物平移看起来是"匀速滑动"，机械、
# 没有重量感。真实动画几乎不用线性：起步加速、停前减速、或带一点回弹。
#
# `ease` 挂在**起点帧**上，描述"从这一帧到下一帧"的曲线；缺省 = linear
# = 现有行为逐像素不变（老工程没有这个字段）。
#
# 曲线集合见 easing.py（14 条，含 backOut 惯性过冲 / bounceOut 弹跳 /
# elasticOut 弹性）。过冲类故意返回 >1 的进度，所以插值时不能夹紧。

def _cmd_figure_ease(wb, args):
    """figure.ease{clip_id?, index?, ease?, all?, reset?} -> 设布局关键帧的缓动。

    ★ v3.11.16：给立绘平移动画加"速度曲线"。
    ★ v3.11.17：支持**自定义三次贝塞尔** `bezier(x1,y1,x2,y2)`
      （与 CSS `cubic-bezier()` 完全一致）。

    args:
      clip_id   string  片段（缺省 = 当前选中）
      index     int     第几段（0 基）。段 i 是「第 i 帧 -> 第 i+1 帧」
      ease      string  曲线名。可以是：
                        · 固定曲线：linear / easeIn / easeOut /
                          easeInOut / easeInCubic / easeOutCubic /
                          easeInOutCubic / backOut / backIn / backInOut /
                          bounceOut / elasticOut / stepStart / stepEnd
                        · 别名：in / out / inOut / smooth / back / ...
                        · **自定义**：`bezier(0.4,0,0.2,1)`
      all       string  给所有段设同一条曲线
      reset     bool    true = 清掉指定段的 ease（回到线性）
      preset    string  用内置贝塞尔预设（见 ease.list 的 bezier_presets）：
                        "ease" / "easeIn" / "easeOut" / "easeInOut" /
                        "backOut" / "strongBack" / "snap" / "strongInOut"

    返回 data: {clip_id, segments:[{i,duration_ms,ease,...}], count,
               curves:[...], bezier_presets:[...]}

    ## 为什么加贝塞尔（14 条固定曲线不够）

    真实剪辑常有「先快后慢但结尾不要完全停」这种**中间态**，那是离散枚举
    表达不了的。CSS `cubic-bezier(x1,y1,x2,y2)` 是标准答案：

        bezier(0.4,0,0.2,1)   先慢 -> 极快 -> 慢停
        bezier(0.34,1.56,0.64,1)  带 10% 过冲（y2 > 1）

    x1/x2 会被夹到 [0,1]（CSS 强制：x 必须单调才能反解），
    y1/y2 **不夹** —— 过冲正是靠它们超出 [0,1]。

    ## 为什么缓动挂在「起点帧」

    直觉上「我这一段用 easeOut」指的是从这一帧出发的那段，与 CSS
    `transition-timing-function` 挂在前一个状态同理。
    """
    import video_model as V
    c, err = _clip_of(wb, args)
    if c is None:
        return False, err, None
    lay = c.get("layout")
    if not isinstance(lay, dict):
        return False, "该片段没有 layout", None
    kfs = lay.get("keyframes")
    if not isinstance(kfs, list) or len(kfs) < 2:
        return False, ("该片段没有布局关键帧（至少 2 帧才有段可缓动）；"
                       "先用 figure.move 传 keyframes"), None

    n_seg = len(kfs) - 1          # 段数 = 帧数 - 1
    try:
        import easing as EZ
    except Exception as e:
        return False, "easing 模块不可用: %r" % (e,), None

    # 清理模式
    if args.get("reset"):
        idx = args.get("index")
        if idx is None:
            for k in kfs[:-1]:
                if isinstance(k, dict):
                    k.pop("ease", None)
            msg = "已清除全部段的缓动（回到线性）"
        else:
            try:
                i = int(idx)
            except (TypeError, ValueError):
                return False, "index 必须是整数", None
            if not (0 <= i < n_seg):
                return False, ("index 超出范围 0~%d（段数 %d）"
                               % (n_seg - 1, n_seg)), None
            kfs[i].pop("ease", None)
            msg = "已清除第 %d 段的缓动" % i
        _push_and_refresh(wb)
        return True, msg, _kf_report(c, kfs, EZ)

    # 贝塞尔预设
    preset = str(args.get("preset") or "").strip()
    if preset:
        table = {p["cn"].split()[0]: p["name"]
                 for p in EZ.describe_custom_presets()}
        # 也认 cn 里提到的英文名
        table.update({
            "ease": EZ.custom(0.25, 0.1, 0.25, 1.0),
            "easeIn": EZ.custom(0.42, 0.0, 1.0, 1.0),
            "easeOut": EZ.custom(0.0, 0.0, 0.58, 1.0),
            "easeInOut": EZ.custom(0.42, 0.0, 0.58, 1.0),
            "backOut": EZ.custom(0.34, 1.56, 0.64, 1.0),
            "strongBack": EZ.custom(0.68, -0.55, 0.27, 1.55),
            "snap": EZ.custom(0.16, 1.0, 0.3, 1.0),
            "strongInOut": EZ.custom(0.87, 0.0, 0.13, 1.0),
        })
        hit = table.get(preset)
        if not hit:
            return False, ("未知贝塞尔预设 %r（可用: %s）"
                           % (preset, ", ".join(sorted(table)))), None
        ease = hit
    else:
        ease = args.get("ease")

    if ease is None:
        return False, "需要 ease / preset 之一，或 reset=true", None
    if not EZ.is_valid(ease):
        return False, ("未知缓动 %r。可用固定曲线: %s；"
                       "或自定义 bezier(x1,y1,x2,y2)"
                       % (ease, ", ".join(EZ.EASES.keys()))), None
    name = EZ.norm(ease)

    if args.get("all") is not None or (args.get("index") is None
                                      and args.get("all") is None):
        n = 0
        for k in kfs[:-1]:
            if isinstance(k, dict):
                k["ease"] = name
                n += 1
        msg = "已给 %d 段设 %s" % (n, name)
    else:
        try:
            i = int(args.get("index"))
        except (TypeError, ValueError):
            return False, "index 必须是整数", None
        if not (0 <= i < n_seg):
            return False, ("index 超出范围 0~%d（段数 %d）"
                           % (n_seg - 1, n_seg)), None
        kfs[i]["ease"] = name
        msg = "已给第 %d 段设 %s" % (i, name)

    _push_and_refresh(wb)
    return True, msg, _kf_report(c, kfs, EZ)


def _push_and_refresh(wb):
    """写工程后统一刷新（历史 + UI）。"""
    with contextlib.suppress(Exception):
        wb.push_history()
    with contextlib.suppress(Exception):
        wb.timeline.refresh()
    with contextlib.suppress(Exception):
        wb._after_edit()


def _kf_report(c, kfs, EZ):
    """关键帧段报告。"""
    rows = []
    for i in range(len(kfs) - 1):
        k = kfs[i] if isinstance(kfs[i], dict) else {}
        rows.append({
            "i": i,
            "duration_ms": k.get("duration"),
            "ease": k.get("ease") or "linear",
            "x": k.get("x"), "y": k.get("y"),
            "scale": k.get("scale"), "rot": k.get("rot"),
        })
    return {
        "clip_id": c.get("id"),
        "segments": rows,
        "count": len(rows),
        "curves": [{"name": n, "cn": v[0], "overshoot": n in EZ.OVERSHOOT}
                   for n, v in EZ.EASES.items()],
        "bezier_presets": EZ.describe_custom_presets(),
        "usage": ("ease 可给固定曲线名，或自定义 \"bezier(0.4,0,0.2,1)\"；"
                  "也可用 preset 参数"),
    }


def _cmd_figure_ease_list(wb, args):
    """ease.list -> 可用缓动曲线清单（含贝塞尔预设与峰值提示）。"""
    try:
        import easing as EZ
    except Exception as e:
        return False, "easing 模块不可用: %r" % (e,), None
    items = []
    for n, (cn, desc) in EZ.EASES.items():
        lo, hi = EZ.peak(n)
        items.append({"name": n, "cn": cn, "desc": desc,
                      "overshoot": n in EZ.OVERSHOOT,
                      "peak_min": lo, "peak_max": hi})
    # 贝塞尔预设（也带实测峰值，让调用方知道会不会过冲）
    presets = []
    for p in EZ.describe_custom_presets():
        vals = [EZ.evaluate(p["name"], i / 200.0) for i in range(201)]
        presets.append({
            "name": p["name"], "cn": p["cn"], "desc": p["desc"],
            "peak_min": round(min(vals), 4),
            "peak_max": round(max(vals), 4),
            "overshoot": max(vals) > 1.001 or min(vals) < -0.001,
        })
    return True, "共 %d 条固定曲线 + %d 条贝塞尔预设" % (
        len(items), len(presets)), {
        "curves": items,
        "bezier_presets": presets,
        "usage": ("figure.ease {\"ease\":\"easeInOut\",\"all\":true} / "
                  "figure.ease {\"ease\":\"bezier(0.4,0,0.2,1)\"} / "
                  "figure.ease {\"preset\":\"backOut\"}"),
        "note": ("ease 挂在**起点帧**，描述该段曲线；缺省 linear。"
                 "自定义用 CSS 语法 bezier(x1,y1,x2,y2)，"
                 "x 会被夹到 [0,1]，y 不夹（过冲靠它）。"),
    }


def _cmd_project_repair_plan(wb, args):
    """project.repair_plan -> 算出**哪些问题能自动修**、会怎么修。**不改工程**。

    ★ v3.11.19：`project.validate` 能查出 33 类问题但只会给一句
    `suggested_fix` 文本，Agent 还得自己读工程、自己改、自己再验。
    这条补上「修复方案」这一环。

    args:
      codes    string/array  只看某几类（缺省 = 全部）
      samples  int           画面抽样数（默认 8）
      render   bool          是否做渲染检查（默认 true）

    返回 data:
      {repairable:[{code,location,message,action,count}],   ← 能自动修的
       need_confirm:[{code,location,reason,count}],          ← 需人工判断的
       no_fix:[{code,location,count}],                       ← 环境/无解的
       summary, status_before}

    ## 分档原则：**有没有艺术判断**

    自动修复绝不能改坏工程，所以只有「纯机械、无歧义」的才进 repairable：

    ✅ 能自动修：分辨率取偶 / fps 夹合法值 / 删零时长片段 /
       删损坏或单帧 keyframes / 删不生效的滤镜键 /
       删未知动作表情引用 / 解绑失效口型
       —— 共同特征：**这些东西本来就没生效**，删掉画面不变

    ⚠️ 需确认：时间轴重叠该裁谁、片段超长该缩谁、补什么背景、
       人物出画是否故意 —— 都涉及用户意图

    ❌ 不修：黑帧/削波/静音/环境问题 —— 需要人工判断或修环境
    """
    proj = getattr(wb, "proj", None) or {}
    if not proj:
        return False, "没有打开的工程", None
    try:
        import project_repair as PR
    except Exception as e:
        return False, "project_repair 不可用: %r" % (e,), None
    try:
        samples = int(args.get("samples") or 8)
    except (TypeError, ValueError):
        samples = 8
    samples = max(1, min(60, samples))
    render = args.get("render")
    render = True if render is None else bool(render)
    try:
        res = PR.plan(wb, proj, getattr(wb, "_cur_aid", None),
                      codes=args.get("codes"), samples=samples,
                      render=render)
    except Exception as e:
        return False, "生成修复方案失败: %r" % (e,), None
    return True, res.get("summary") or "已生成修复方案", res


def _cmd_project_repair_apply(wb, args):
    """project.repair_apply -> 执行自动修复（**会改工程**）。

    ★ v3.11.19。只做 `AUTO_FIXABLE` 那一档；需确认的**只回报不动手**。

    args:
      codes    string/array  只修某几类（缺省 = 全部可自动修的）
      samples  int           画面抽样数（默认 8）
      dry_run  bool          true = 只报方案不执行（等价 repair_plan）
      in_transaction bool    true 时自动包一个事务（失败可 rollback）

    返回 data:
      {applied:[{code,ok,detail,count}], need_confirm:[...],
       summary, status_before, status_after, remaining}

    ## 铁律

    · **逐项回报成败** —— 不能"整体成功/失败"。Agent 需要知道哪几条
      修好了、哪几条没改（比如本来就合法）、为什么。
    · 修完自动**复检**一次，给 `status_before` / `status_after`。
    """
    proj = getattr(wb, "proj", None) or {}
    if not proj:
        return False, "没有打开的工程", None
    try:
        import project_repair as PR
    except Exception as e:
        return False, "project_repair 不可用: %r" % (e,), None

    if args.get("dry_run"):
        # 只报方案
        return _cmd_project_repair_plan(wb, args)

    try:
        samples = int(args.get("samples") or 8)
    except (TypeError, ValueError):
        samples = 8
    samples = max(1, min(60, samples))

    # 可选：自动包事务（失败可一键回滚）
    txn = None
    if args.get("in_transaction"):
        with contextlib.suppress(Exception):
            import edit_txn as ET
            ok_b, msg_b, d_b = ET.begin(wb, "自动修复")
            if ok_b:
                txn = (d_b or {}).get("operation_id")
            else:
                return False, "开事务失败：%s" % msg_b, None

    try:
        res = PR.apply(wb, proj, getattr(wb, "_cur_aid", None),
                       codes=args.get("codes"), samples=samples,
                       render=False)
    except Exception as e:
        if txn:
            with contextlib.suppress(Exception):
                import edit_txn as ET
                ET.rollback(wb, operation_id=txn)
        return False, "执行修复失败（已回滚）: %r" % (e,), None

    changed = sum(1 for a in res.get("applied") or [] if a.get("ok"))
    if changed > 0:
        with contextlib.suppress(Exception):
            wb.push_history()
        with contextlib.suppress(Exception):
            wb.timeline.refresh()
        with contextlib.suppress(Exception):
            wb._after_edit()

    # 事务收尾：有改动就提交，无改动就回滚（保持干净）
    if txn:
        with contextlib.suppress(Exception):
            import edit_txn as ET
            if changed > 0:
                ET.commit(wb, operation_id=txn)
            else:
                ET.rollback(wb, operation_id=txn)
        res["operation_id"] = txn

    # v4.0.1（踩坑记录 1.2）：修复结果**默认落盘**。
    # 旧实现只改内存 —— validate 看着 warnings 少了，重启 Studio 全回来；
    # 回包里也没提示要自己补 project.save。现在默认保存（args.save=false
    # 可关闭），并把保存结果写进回包。
    if changed > 0:
        _do_save = args.get("save")
        _do_save = True if _do_save is None else bool(_do_save)
        _saved = False
        if _do_save:
            try:
                _saved = bool(wb.save_project(force=True))
                _smsg = "已保存到磁盘" if _saved else "保存失败（save_project 返回 False）"
            except Exception as _se:
                _smsg = "保存异常：%r" % (_se,)
        else:
            _smsg = "未保存（save=false；改动仅在内存，需 project.save 才落盘）"
        res["saved"] = _saved
        res["save_note"] = _smsg
        if not _saved:
            res["summary"] = (str(res.get("summary") or "") + "；" + _smsg).strip("；")
    return True, res.get("summary") or "修复完成", res


def _cmd_figure_curves(wb, args):
    """角色属性曲线 + 断点检测（用户需求）。

    ## 为什么需要

    Agent 排查「这个角色为什么突然跳了一下」时，现在的办法是
    `timeline.sample` 逐点采样再自己比对。本命令一次调用搞定，
    并且**自动标出断点**。

    ## 参数

        role      角色名（支持「爱音」匹配「FIG-爱音」，或按模型路径）
        from_sec  起（默认该角色第一个 clip 的开头）
        to_sec    止（默认最后一个 clip 的结尾）
        step      基础采样步长（秒，默认 0.1，范围 0.02~2.0）
        channels  要哪些曲线，默认全部：
                    x / y / size(scale) / rot / alpha
        svg       bool，默认 true —— 生成 SVG 折线图
        svg_path  指定输出路径（默认临时目录）

    ## 断点类型（区分严重度）

        jump       数值突变（视觉上会"跳"）           high
        gap        该角色没有 clip（画面消失）        high
        kink       一阶差分方向突变（"顿一下"）        medium
        clip_edge  jump 恰好落在片段边界（跟随问题）   标记在 jump 上
        flat       长时间完全不变（可能忘了做动画）    low

    ## 采样策略

    不用固定间隔盲采：**关键帧时刻和 clip 边界必采（含左右邻 ±1ms）**，
    中间用 `step` 均匀补。理由：断点几乎总在这些位置，
    均匀粗采样会把突变"糊"成缓变 —— 那正是查不出问题的原因。

    ## 返回

        series {channel: {t:[], v:[], min, max}}
        breaks [...]  每条带 kind / t / severity / detail
        svg           SVG 文本（也可写文件）
    """
    import figure_curves as FC
    proj = getattr(wb, "proj", None) or {}
    if not proj.get("tracks"):
        return False, "当前没有打开工程", None
    role = str(args.get("role") or "").strip()
    if not role:
        return False, ("需要 role（角色名，如「爱音」或「FIG-爱音」）。"
                       "可用 track.list 查看现有轨道"), None

    chans = args.get("channels")
    if isinstance(chans, str):
        chans = [x.strip() for x in chans.split(",") if x.strip()]
    elif not isinstance(chans, (list, tuple)):
        chans = None

    data = FC.sample_series(
        wb, proj, role,
        from_sec=args.get("from_sec"), to_sec=args.get("to_sec"),
        step=args.get("step"),
        channels=list(chans) if chans else None,
        aid=getattr(wb, "_cur_aid", None))
    if not data.get("ok"):
        return False, data.get("error") or "采样失败", data

    # SVG
    if args.get("svg") is not False:
        with contextlib.suppress(Exception):
            svg = FC.render_svg(data)
            if svg:
                data["svg"] = svg
                data["svg_size"] = len(svg)
                out = str(args.get("svg_path") or "").strip()
                if not out:
                    import preview_vision as PV
                    out = PV._uniq_name("curves", ".svg")
                try:
                    with open(out, "w", encoding="utf-8") as f:
                        f.write(svg)
                    data["svg_path"] = out
                    data["viewable"] = True
                    data["media_type"] = "image/svg+xml"
                except Exception:
                    pass

    return True, FC.summarize(data), data

def _cmd_preview_frame(wb, args):
    """渲染一帧并保存为 PNG，返回**可直接给多模态模型看**的路径。

    ## 与 `snapshot` 的区别

    `snapshot` 是「存一张图」，`preview.frame` 是「给 Agent 看一张图」：

        - 返回体明确标 `viewable: true`（调用方据此知道这是图不是数据）
        - 默认降到可读尺寸（不喂 4K 给模型，浪费 token）
        - 带结构化分析（前景位置/大小/是否出界），**不看图也能用**

    参数：
        t        秒（默认当前播放头）
        width    渲染宽（默认 960，够看清人物；给 0 = 跟工程原尺寸）
        height   高（默认按宽等比）
        crop     裁切框 [x,y,w,h]（归一化 0~1），只存这块
        subtitle bool，默认 true（要看清台词）
        analyze  bool，默认 true（附结构化分析）
        animate  bool，**默认 true**（★ P0-2）

    ## ★ P0-2：animate 为什么必须默认 true

    原来本命令只做 `PV._render(...)`，也就是裸调
    `compose_frame(wb._sources.get)`。而 `wb._sources` 里的 PuppetSource
    是工作台启动时构造的 —— 那时既没立绘预渲染也没渲染泵，`PuppetSource`
    于是把它自己定成了**剪影占位卡**（`_atlas` + `is_static=True`）。

    后果：所有 preview.frame 的图里背景正常、**人物是纯灰剪影**，而且
    不报错。Agent 因此永远看不出表情对不对、叉腰笑有没有做、放大后糊不糊
    —— 而「让 Agent 能看见画面」是 r9 文档三大能力之首。

    现在默认 animate=true，走**和导出完全相同**的姿势（详见
    `video_export.l2d_begin` / `l2d_session`）：预渲染 + 泵 + 新开
    SourceManager。返回体里的 `render_mode` 明确告诉 Agent 这次走的是
    哪条路（"animated" / "static"），免得它以为看到了真立绘。

    animate=False 保留老的快速静态路径（一幅几毫秒），有时就是要快。

    ## 为什么 width 默认 960 而不是原尺寸

    1080p 一帧是 1920x1080，喂给视觉模型要么被缩（细节丢），
    要么烧 token。960 宽在「看清是谁 + 什么姿势 + 表情」这个需求上够用，
    token 只有 1/4。要看细节传 `width=0` 用原尺寸。
    """
    import preview_vision as PV
    import video_model as _V
    proj = getattr(wb, "proj", None) or {}
    if not proj.get("tracks"):
        return False, "当前没有打开工程", None
    try:
        t = float(args.get("t") if args.get("t") is not None
                  else getattr(wb, "_t", 0.0) or 0.0)
    except (TypeError, ValueError):
        return False, "t 必须是数字", None
    if t < 0:
        return False, "t 不能为负", None

    # 尺寸
    pw = int(proj.get("width") or 1920)
    ph = int(proj.get("height") or 1080)
    try:
        want_w = int(args.get("width") if args.get("width") is not None
                     else 960)
    except (TypeError, ValueError):
        want_w = 960
    if want_w <= 0:
        W, H = pw, ph
    else:
        W = max(64, min(3840, want_w))
        H = max(36, int(round(W * ph / max(1.0, pw))))
    with contextlib.suppress(Exception):
        hh = args.get("height")
        if hh is not None:
            H = max(36, min(2160, int(hh)))

    subtitle = args.get("subtitle")
    subtitle = True if subtitle is None else bool(subtitle)

    # ★ P0-2：默认走动画路径（与导出同款）。None -> True。
    animate = args.get("animate")
    animate = True if animate is None else bool(animate)

    with PV.open_session(wb, proj, W, H, animate=animate) as sess:
        arr, err = PV._render(wb, proj, t, W, H, subtitle=subtitle,
                              session=sess)
        mode, mode_text = PV.render_mode_of(sess)
        cert = sess.get("cert") or {}
        if arr is None:
            return False, "渲染失败：%s" % err, {"t": t, "animate": animate}

        # 裁切（归一化坐标）
        crop = args.get("crop")
        crop_info = None
        if isinstance(crop, (list, tuple)) and len(crop) == 4:
            with contextlib.suppress(Exception):
                import numpy as np
                cx, cy, cw, ch = [float(x) for x in crop]
                cx = max(0.0, min(0.99, cx))
                cy = max(0.0, min(0.99, cy))
                cw = max(0.01, min(1.0 - cx, cw))
                ch = max(0.01, min(1.0 - cy, ch))
                Hh, Ww = arr.shape[0], arr.shape[1]
                x0, y0 = int(cx * Ww), int(cy * Hh)
                x1 = min(Ww, x0 + max(1, int(cw * Ww)))
                y1 = min(Hh, y0 + max(1, int(ch * Hh)))
                arr = np.ascontiguousarray(arr[y0:y1, x0:x1])
                crop_info = [x0, y0, x1, y1]

        path = PV._uniq_name("frame")
        if not PV._save_png(arr, path):
            return False, "保存 PNG 失败：%s" % path, None

    data = {
        "t": round(t, 3),
        "image_path": path,
        "image_size": [int(arr.shape[1]), int(arr.shape[0])],
        "project_size": [pw, ph],
        # ★ 关键：告诉调用方「这是一张图，能给视觉模型看」
        "viewable": True,
        "media_type": "image/png",
        # ★ P0-2：本帧走的哪条渲染路径。Agent 据此判断「人物是不是
        # 真立绘」—— 而不是又一次把灰剪影当成"表情没问题"。
        "render_mode": mode,
        "render_mode_text": mode_text,
        "animate": bool(animate),
        "lip_ready": bool(mode == "animated"),
        "hint": ("这张图可以直接交给支持视觉的模型查看。"
                 "返回体里另有结构化分析，不看图也能判断构图。"),
    }
    if mode != "animated":
        data["hint"] = ("这张图可以直接交给支持视觉的模型查看。"
                        "注意本次 render_mode=%s（人物可能是剪影/定格）：%s"
                        % (mode, mode_text))
    if crop_info:
        data["crop"] = crop_info

    if args.get("analyze") is not False:
        with contextlib.suppress(Exception):
            data["analysis"] = PV.analyze_frame(arr)
    return True, "已渲染 t=%.2fs 一帧（%dx%d，render_mode=%s）-> %s" % (
        t, arr.shape[1], arr.shape[0], mode, os.path.basename(path)), data


def _cmd_preview_compare(wb, args):
    """对比两个时刻/两次修改前后的画面，返回**结构化差异**。

    ## 这是 P1 里最有价值的命令

    Agent 改完一个东西后要能回答：

        我把人物放大了 20%，实际画面是不是确实放大了？
        有没有出界？有没有遮挡背景？

    这三个问题的答案是**结构化的**（bbox 面积变化 / touches_edge /
    fg_area_pct），**不需要多模态就能答**。同时也存两张图给人看。

    参数：
        t1, t2      两个时刻（秒）。t2 默认 = t1
        before/after 可选：直接给两张已有图片路径（用于跨命令对比）
        width       渲染宽（默认 960）
        save        是否保存两张 PNG（默认 true）
        subtitle    默认 true
        animate     bool，**默认 true**（★ P0-2，与 preview.frame 同款）

    ## ★ P0-2：为什么这个命令也必须默认动画

    对比剪影和剪影是**没有意义**的：灰剪影是一个固定的圆头圆肩图标，
    「放大 20%」「叉腰笑」「表情变了」在剪影上全都不体现。原来
    `preview.compare` 走静态路径，所以它的 bbox/面积/中心位移判定虽然
    数学上对，看到的却是占位卡的轮廓 —— Agent 据此下的结论会系统性偏移。

    现在两帧都走动画路径（**共用一个会话**，只付一次启动成本），
    返回体里带 `render_mode` 说明本次走哪条路。

    ## 为什么支持 before/after 图片路径

    有些场景要对比的不是「两个时刻」，而是「同一次操作前后」：

        preview.frame -> 存一张 before.png
        改工程
        preview.compare {"before": "...before.png", "after_t": 5.0}

    这样能对比「改了之后 vs 改之前」，而不用两次 run_command 的时序配合。
    """
    import preview_vision as PV
    import numpy as np
    proj = getattr(wb, "proj", None) or {}
    if not proj.get("tracks"):
        return False, "当前没有打开工程", None

    pw = int(proj.get("width") or 1920)
    ph = int(proj.get("height") or 1080)
    try:
        want_w = int(args.get("width") if args.get("width") is not None
                     else 960)
    except (TypeError, ValueError):
        want_w = 960
    W = pw if want_w <= 0 else max(64, min(3840, want_w))
    H = max(36, int(round(W * ph / max(1.0, pw))))
    subtitle = args.get("subtitle")
    subtitle = True if subtitle is None else bool(subtitle)
    # ★ P0-2：与 preview.frame 同款，默认 True
    animate = args.get("animate")
    animate = True if animate is None else bool(animate)

    def _load(p):
        try:
            import cv2
            im = cv2.imread(str(p))
            if im is None:
                return None, "读不出图片: %s" % p
            return cv2.cvtColor(im, cv2.COLOR_BGR2RGB), ""
        except Exception as e:
            return None, "读图异常: %r" % (e,)

    # 需要自己渲染吗（两边都给图就不用开会话，省一次启动）
    _need_render = not (args.get("before") and args.get("after"))
    _sess_cm = PV.open_session(wb, proj, W, H, animate=animate) \
        if _need_render else None
    sess = _sess_cm.__enter__() if _sess_cm is not None else None
    try:
        # ★ 两边都是外部图片时**根本没渲染**，不能报成 "static"（那会让
        # Agent 以为人物是灰剪影）。这里如实标注 "file"。
        mode, mode_text = (PV.render_mode_of(sess) if sess is not None
                           else ("file", "未渲染（两帧都来自外部图片）"))

        # ---- A 帧 ----
        ba = args.get("before")
        if ba:
            a_arr, err = _load(ba)
            if a_arr is None:
                return False, err, None
            a_desc = {"source": "file", "path": str(ba)}
        else:
            try:
                t1 = float(args.get("t1") if args.get("t1") is not None
                           else getattr(wb, "_t", 0.0) or 0.0)
            except (TypeError, ValueError):
                return False, "t1 必须是数字", None
            a_arr, err = PV._render(wb, proj, t1, W, H, subtitle=subtitle,
                                    session=sess)
            if a_arr is None:
                return False, "before 渲染失败：%s" % err, None
            a_desc = {"source": "render", "t": round(t1, 3),
                      "render_mode": mode}

        # ---- B 帧 ----
        af = args.get("after")
        if af:
            b_arr, err = _load(af)
            if b_arr is None:
                return False, err, None
            b_desc = {"source": "file", "path": str(af)}
        else:
            try:
                t2 = float(args.get("t2") if args.get("t2") is not None
                           else (args.get("t1")
                                 if args.get("t1") is not None else
                                 getattr(wb, "_t", 0.0) or 0.0))
            except (TypeError, ValueError):
                return False, "t2 必须是数字", None
            b_arr, err = PV._render(wb, proj, t2, W, H, subtitle=subtitle,
                                    session=sess)
            if b_arr is None:
                return False, "after 渲染失败：%s" % err, None
            b_desc = {"source": "render", "t": round(t2, 3),
                      "render_mode": mode}

        cmp = PV.compare_frames(a_arr, b_arr, "before", "after")
        cmp["before_info"] = a_desc
        cmp["after_info"] = b_desc
        # ★ P0-2：本次对比的渲染路径（Agent 据此判断结论可不可信）
        cmp["render_mode"] = mode
        cmp["render_mode_text"] = mode_text
        cmp["animate"] = bool(animate)
        cmp["summary"] = PV.summarize_compare(cmp)
    finally:
        if _sess_cm is not None:
            with contextlib.suppress(Exception):
                _sess_cm.__exit__(None, None, None)

    if args.get("save") is not False:
        pa = PV._uniq_name("cmp_before")
        pb = PV._uniq_name("cmp_after")
        if PV._save_png(a_arr, pa) and PV._save_png(b_arr, pb):
            cmp["images"] = {"before": pa, "after": pb,
                             "viewable": True,
                             "media_type": "image/png"}
    return True, cmp.get("summary") or "对比完成", cmp


def _cmd_preview_range(wb, args):
    """一段镜头的连续关键帧（看「这一段发生了什么」）。

    参数：
        from_sec / to_sec  区间（默认当前时刻前后各 1 秒）
        samples            取几帧（2~60，默认 6）
                           ★ P2-7：上限从 24 提到 60。用户实测 24 秒的戏要分
                           6 段分别调（每段 8 帧）才能看全。代码已是 min(60,..)，
                           这里是文档滞后。
        width              每帧宽（默认 480，拼图用）
        cols               每行几帧（默认 samples）
        save               默认 true
        animate            bool，**默认 true**（★ P0-2，与 preview.frame 同款）

    返回：
        frames[]   每帧的 t + 结构化分析
        events[]   **自动判定出的视觉事件**（切镜/黑场/人物进出/亮度突变）
        sheet_path 拼图（可选）
        render_mode "animated" / "static"（★ P0-2：本次走哪条渲染路径）
    """
    import preview_vision as PV
    import numpy as np
    proj = getattr(wb, "proj", None) or {}
    if not proj.get("tracks"):
        return False, "当前没有打开工程", None

    try:
        t_now = float(getattr(wb, "_t", 0.0) or 0.0)
    except (TypeError, ValueError):
        t_now = 0.0
    try:
        t0 = float(args.get("from_sec") if args.get("from_sec") is not None
                   else max(0.0, t_now - 1.0))
        t1 = float(args.get("to_sec") if args.get("to_sec") is not None
                   else t_now + 1.0)
    except (TypeError, ValueError):
        return False, "from_sec / to_sec 必须是数字", None
    if t1 <= t0:
        return False, "to_sec 必须大于 from_sec（%.2f <= %.2f）" % (t1, t0), None

    try:
        n = int(args.get("samples") if args.get("samples") is not None
                else 6)
    except (TypeError, ValueError):
        n = 6
    if n < 2 or n > 24:
        return False, "samples 必须在 2~24（收到 %r）" % (n,), None

    try:
        want_w = int(args.get("width") if args.get("width") is not None
                     else 480)
    except (TypeError, ValueError):
        want_w = 480
    pw = int(proj.get("width") or 1920)
    ph = int(proj.get("height") or 1080)
    W = max(64, min(1920, want_w))
    H = max(36, int(round(W * ph / max(1.0, pw))))
    # ★ P0-2：默认动画。N 帧共用**一个**会话 —— 预渲染/起泵只付一次成本
    animate = args.get("animate")
    animate = True if animate is None else bool(animate)

    # 采样点取格中心（与 contact_sheet 同款，避免总是从 t0 开始）
    step = (t1 - t0) / float(n)
    times = [round(t0 + step * (i + 0.5), 3) for i in range(n)]

    frames = []
    arrs = []
    _cm = PV.open_session(wb, proj, W, H, animate=animate)
    sess = _cm.__enter__()
    try:
        mode, mode_text = PV.render_mode_of(sess)
        for t in times:
            arr, err = PV._render(wb, proj, t, W, H, subtitle=True,
                                  session=sess)
            if arr is None:
                frames.append({"t": t, "error": err})
                continue
            arrs.append((t, arr))
            a = PV.analyze_frame(arr)
            frames.append({"t": t, "analysis": a})
    finally:
        with contextlib.suppress(Exception):
            _cm.__exit__(None, None, None)

    if not arrs:
        return False, "区间内一帧都渲染不出来", {"frames": frames,
                                          "render_mode": mode}

    # ---- 自动判定视觉事件 ----
    #
    # 这些是「不看图也能发现的东西」，Agent 应该优先关注：
    #   切镜    相邻帧 mean_diff 突增
    #   黑场/淡入淡出  black_pct 大幅变化
    #   人物进出  fg_area_pct 从 ~0 变正（或反之）
    #   亮度突变  mean 变化超过阈值
    events = []
    for i in range(1, len(arrs)):
        _ta, a1 = arrs[i - 1]
        _tb, a2 = arrs[i]
        try:
            ca = PV.compare_frames(a1, a2, "prev", "cur")
        except Exception:
            continue
        if not ca.get("ok"):
            continue
        tb = arrs[i][0]
        if ca.get("mean_diff", 0) > 24 and ca.get("changed_pct", 0) > 40:
            events.append({"kind": "cut", "t": tb,
                           "detail": "mean_diff %.1f / %.0f%%（疑似切镜）"
                           % (ca.get("mean_diff", 0),
                              ca.get("changed_pct", 0))})
        pa = ca.get("prev", {}).get("black_pct", 0)
        pb = ca.get("cur", {}).get("black_pct", 0)
        if abs(pb - pa) > 40:
            events.append({"kind": "black", "t": tb,
                           "detail": "黑场占比 %.1f%% -> %.1f%%" % (pa, pb)})
        fa = ca.get("prev", {}).get("fg_area_pct", 0)
        fb = ca.get("cur", {}).get("fg_area_pct", 0)
        if fa < 1.0 <= fb:
            events.append({"kind": "figure_in", "t": tb,
                           "detail": "前景出现（%.1f%% -> %.1f%%）"
                           % (fa, fb)})
        elif fb < 1.0 <= fa:
            events.append({"kind": "figure_out", "t": tb,
                           "detail": "前景消失（%.1f%% -> %.1f%%）"
                           % (fa, fb)})

    data = {
        "from_sec": round(t0, 3),
        "to_sec": round(t1, 3),
        "samples": len(frames),
        "frames": frames,
        "events": events,
        "event_kinds": sorted({e["kind"] for e in events}),
        # ★ P0-2：本次走哪条渲染路径（animated = 真立绘 / static = 定格·剪影）
        "render_mode": mode,
        "render_mode_text": mode_text,
        "animate": bool(animate),
    }

    # ---- 拼图 ----
    if args.get("save") is not False and arrs:
        try:
            cols = int(args.get("cols") if args.get("cols") is not None
                       else min(len(arrs), 6))
            cols = max(1, min(8, cols))
            rows = (len(arrs) + cols - 1) // cols
            sheet = np.zeros((rows * H, cols * W, 3), np.uint8)
            for idx, (_t, a) in enumerate(arrs):
                r, c = divmod(idx, cols)
                sheet[r * H:(r + 1) * H, c * W:(c + 1) * W] = a
            pa = PV._uniq_name("range")
            if PV._save_png(sheet, pa):
                data["sheet_path"] = pa
                data["sheet_size"] = [int(sheet.shape[1]),
                                      int(sheet.shape[0])]
                data["viewable"] = True
                data["media_type"] = "image/png"
        except Exception:
            pass

    msg = "区间 %.2f~%.2fs 采样 %d 帧" % (t0, t1, len(frames))
    if events:
        msg += "，发现 %d 个视觉事件（%s）" % (
            len(events), "/".join(data["event_kinds"]))
    else:
        msg += "，无明显视觉事件"
    return True, msg, data

def _cmd_preview_contact_sheet(wb, args):
    """preview.contact_sheet -> 整片缩略图总览（**一格一图 + 量化数据**）。

    ★ v3.11.20：Agent 想「看懂整片结构」时，原来只能反复调 `snapshot`
    或 `timeline.sample` —— 5 分钟的片子按 2 秒一个点就是 150 次调用。

    args:
      samples int        取几格（2~240，默认 24）
      cols    int        每行几格（1~20，默认 6）
      cell_w  int        每格像素宽（默认按 cols 自动，总宽控制在 ~1600）
      span    [s0, s1]   只做这个区间（缺省 = 整片）
      label   bool       每格左上角画时间戳（默认 true）

    返回 data:
      {grid:[{i,t,row,col,stats:{mean,min,max,black_pct},
              has_bg,figures,diff_prev}],
       image_path, image_size, cols, rows, samples, span, duration,
       step_sec, summary, warnings:[]}

    ## 为什么同时给图和数字

    Agent 绝大多数时候**看不到图**（`read_image` 只返回元数据，
    2026-12-15 实测确认）。所以光给拼图没用，必须同时给可读的量化信息：

      · 每格 `stats.mean` / `black_pct`  -> 判断黑场/白闪
      · 每格 `has_bg`                     -> 黑底 = 掉素材
      · 每格 `figures`                    -> 在场人物数
      · 相邻格 `diff_prev`                -> 硬切（大跳变）还是慢变

    实测 8话（394s）24 格只用 **0.34 秒**，拼图 1596×600。

    ## 采样时刻取「每格中心」

    不从 t=0 开始 —— 否则第一张永远是片头（常是黑帧）。
    取中心能更好代表该段。

    ## 典型用法

    先 `samples=24` 看全片骨架 -> 发现某段异常 -> 用 `span` 放大那段
    -> 再对该时刻用 `timeline.sample` 拿精确语义。
    """
    proj = getattr(wb, "proj", None) or {}
    if not proj:
        return False, "没有打开的工程", None
    try:
        import contact_sheet as CS
    except Exception as e:
        return False, "contact_sheet 不可用: %r" % (e,), None
    try:
        res = CS.build(
            wb, proj, getattr(wb, "_cur_aid", None),
            samples=args.get("samples"),
            cols=args.get("cols"),
            cell_w=args.get("cell_w"),
            span=args.get("span"),
            label=(True if args.get("label") is None
                   else bool(args.get("label"))))
    except Exception as e:
        return False, "生成缩略图总览失败: %r" % (e,), None
    if not res.get("ok"):
        return False, res.get("error") or "生成失败", None
    msg = res.get("summary") or "已生成"
    if res.get("image_path"):
        msg += "，图 %s" % os.path.basename(res["image_path"])
    return True, msg, res


def _cmd_filter_catalog(wb, args):
    """filter.catalog -> 三类滤镜目录（人物 / 场景 / 通用）。

    ★ v3.11.21：用户要求把滤镜分成三类，并加高斯模糊。

    args:
      kind   string  'role'（人物）/ 'scene'（场景）/ 'common'（通用）/
                     'both'（人物+场景，**老含义**）/ 'all'（三类全给）
                     缺省 'all'
      group  string  只对 common 生效：模糊 / 暗角 / 胶片 / 电子 / 柔光
      q      string  按名字模糊搜索

    返回 data:
      {kinds:[{kind,label,desc,count,groups}],   ← 三类元信息
       items:[{kind,name,desc,params,note,group}],
       common_groups:[{group,items:[名字...]}],
       blur_steps:[{px,label}],
       usage:"..."}

    ## 三类

      人物滤镜  19 条  只作用立绘层（边缘光、人物调色）
      场景滤镜  13 条  只作用背景层（背景压暗、环境色调）
      通用滤镜  19 条  与作用层无关（**高斯模糊**、暗角、胶片、故障、柔光）

    通用类里的「模糊」组是这次新增的重点：5 档高斯模糊
    （2/4/8/16/32 px）+ 失焦组合，也可以直接用
    `filter.set {"blur": N}` 自由调。

    > `kind='both'` 的语义**故意保持老含义**（人物+场景，32 条），
    > 不改成三类 —— 既有调用方按这个语义写，改了一起静默变。
    > 要三类全给请用 `kind='all'`。
    """
    try:
        import film_filters as FF
    except Exception as e:
        return False, "film_filters 不可用: %r" % (e,), None
    try:
        import filter_kinds as FK
    except Exception:
        FK = None

    kind = str(args.get("kind") or "all").strip().lower()
    if kind not in ("role", "scene", "common", "both", "all"):
        return False, ("kind 必须是 role / scene / common / both / all"
                       "（收到 %r）" % kind), None

    items = FF.catalog(kind, group=args.get("group"))
    q = str(args.get("q") or "").strip().lower()
    if q:
        items = [x for x in items
                 if q in str(x.get("name") or "").lower()
                 or q in str(x.get("desc") or "").lower()
                 or q in str(x.get("group") or "").lower()]

    # 精简回包：params 保留（Agent 要用），但把 also 这类 UI 字段去掉
    slim = []
    for x in items:
        row = {
            "kind": x.get("kind"),
            "name": x.get("name"),
            "desc": x.get("desc") or "",
            "params": dict(x.get("params") or {}),
        }
        if x.get("group"):
            row["group"] = x["group"]
        if x.get("note"):
            row["note"] = x["note"]
        slim.append(row)

    groups = []
    blur_steps = []
    if FK is not None:
        groups = [{"group": g, "count": len(v),
                   "items": [x.get("name") for x in v]}
                  for g, v in FK.common_by_group()]
        blur_steps = [{"px": r, "label": lab} for r, lab in FK.BLUR_STEPS]

    msg = "%s：%d 条" % (
        {"role": "人物滤镜", "scene": "场景滤镜", "common": "通用滤镜",
         "both": "人物+场景", "all": "三类全部"}.get(kind, kind), len(slim))
    return True, msg, {
        "kinds": FF.kind_meta(),
        "kind": kind,
        "items": slim,
        "count": len(slim),
        "common_groups": groups,
        "blur_steps": blur_steps,
        "usage": ("filter.set {\"clip_id\":\"c1\",\"params\":{...}} "
                  "或 filter.set {\"clip_id\":\"c1\",\"blur\":8}"),
    }


def _cmd_state(wb, _args=None):
    tracks = len(wb.proj.get("tracks", []))
    clips = sum(len(t.get("clips", [])) for t in wb.proj.get("tracks", []))
    dialogue = len(wb.proj.get("dialogue") or [])
    return True, "", {
        "tracks": tracks, "clips": clips, "dialogue": dialogue,
        "t": float(getattr(wb, "_t", 0.0)),
        "playing": bool(getattr(wb, "_playing", False)),
        "port": _port(),
        "proj_w": int(wb.proj.get("width", 0)),
        "proj_h": int(wb.proj.get("height", 0)),
        "proj_fps": float(wb.proj.get("fps", 0.0)),
    }


# ══════════════════════════════════════════════════════════════════
#  工程语义采样（v3.11.7）
# ══════════════════════════════════════════════════════════════════
#
# ## 为什么需要这一组命令
#
# `state.get` 只给「4 条轨 / 86 个片段 / 147 句台词」这种**数量**。
# Agent 拿到它，不知道画面里有什么、角色在什么位置、这一刻有没有台词。
#
# 而 `video_model` 里**早就有一套采样函数**（导出/预览都在用），
# 只是从来没暴露成命令：
#
#     layout_at_abs(clip, t)   布局（含关键帧插值）
#     alpha_at(clip, t)        不透明度（含关键帧/淡入淡出）
#     gain_at(clip, t)         音量
#     pan_at(clip, t)          声道
#     inherited_of(track, clip)「跟随」继承结果
#     _active_fx(proj, t, aid) 幕级滤镜
#
# 这里把它们拼成「某一时刻的完整画面语义」——**不新写任何采样逻辑**，
# 只是组织与命名。这一点很重要：如果这里自己算一遍，就会和导出
# 各算各的，迟早不一致。
#
# ## 设计原则
#
# ① **只读**，绝不改工程。
# ② 返回值以「Agent 能直接理解」为准，不是原始 JSON 直出。
# ③ 任何一步失败都不让整条命令失败 —— 部分信息也比没有强。

def _sem_clip_snapshot(V, VE, proj, clip, tr, t, aid):
    """单个 clip 在 t 时刻的**有效状态**（含跟随/关键帧/滤镜）。

    这是 timeline.sample 的最小单元。所有"最终呈现"的口径都在这里统一，
    避免不同命令各算一遍。
    """
    st = float(clip.get("start") or 0.0)
    du = float(clip.get("dur") or 0.0)
    rel = max(0.0, min(t - st, du)) if du > 0 else max(0.0, t - st)
    src = clip.get("source") or {}
    out = {
        "clip_id": clip.get("id"),
        "track": tr.get("name"),
        "track_kind": tr.get("kind"),
        "kind": src.get("kind"),
        "file": os.path.basename(str(src.get("path") or "").rstrip("\\/")),
        "window": {"start": round(st, 3), "dur": round(du, 3),
                   "end": round(st + du, 3)},
        "in_clip_sec": round(rel, 3),
    }

    # ---- 布局：先取自己算的，再按跟随合并 ----
    lay = {}
    with contextlib.suppress(Exception):
        lay = dict(V.layout_at_abs(clip, t))
    own_lay = dict(lay)
    inh = None
    with contextlib.suppress(Exception):
        inh = V.inherited_of(tr, clip)
    if inh is not None:
        # ★ 与导出同口径：有关键帧的通道用自己的，其余继承（v3.11.4）
        with contextlib.suppress(Exception):
            lay = V.merge_layout_with_inherited(own_lay, inh["layout"], clip)
        out["follow"] = {
            "enabled": True,
            "from_clip": inh.get("prev_id"),
            "inherited_layout": {k: round(float(v), 4)
                                 for k, v in inh["layout"].items()
                                 if k in ("x", "y", "scale", "rot")},
        }
    elif V.follow_enabled(clip):
        out["follow"] = {"enabled": True, "from_clip": None,
                         "note": "同轨前面没有片段，保持自己的属性"}
    else:
        out["follow"] = {"enabled": False}

    out["layout"] = {k: round(float(lay[k]), 4)
                     for k in ("x", "y", "scale", "rot") if k in lay}
    # keyframes 不进 layout（那是数据不是采样结果），但标注有没有
    lay_raw = clip.get("layout") or {}
    kfs = lay_raw.get("keyframes")
    if isinstance(kfs, list) and len(kfs) >= 2:
        chans = sorted({k for kf in kfs if isinstance(kf, dict)
                        for k in ("x", "y", "scale", "rot") if k in kf})
        out["layout_keyframes"] = {"count": len(kfs), "channels": chans}

    # ---- 不透明度 ----
    a = 1.0
    with contextlib.suppress(Exception):
        a = float(V.alpha_at(clip, rel))
    if inh is not None and not V.alpha_enabled(clip):
        # 自己没有 alpha 动画时用跟随值（与导出同口径）
        with contextlib.suppress(Exception):
            a = float(inh.get("alpha", a))
    out["alpha"] = round(a, 4)

    # ---- 音量 / 声道（只有能出声的源才有意义）----
    if src.get("kind") in ("audio", "video"):
        with contextlib.suppress(Exception):
            out["gain"] = round(float(V.gain_at(clip, rel)), 4)
        with contextlib.suppress(Exception):
            out["pan"] = round(float(V.pan_at(clip, rel)), 4)

    # ---- 滤镜：clip 自己的 + 幕级 effects 的，两者都要 ----
    fx = {}
    cf = clip.get("filter")
    if isinstance(cf, dict) and cf:
        fx.update(cf)
    out["filter"] = dict(fx) if fx else {}
    # 标注哪些是"关键帧/跟随"派生的，方便 Agent 判断来源
    if fx:
        srcs = []
        if isinstance(cf, dict) and cf:
            srcs.append("clip")
        out["filter_source"] = srcs or ["effects"]

    # ---- Live2D 动作/表情/口型 ----
    mv = clip.get("motion")
    ex = clip.get("expression")
    if mv or ex:
        out["performance"] = {}
        if mv:
            out["performance"]["motion"] = mv
        if ex:
            out["performance"]["expression"] = ex
    lp = clip.get("lip")
    if isinstance(lp, dict) and lp.get("voice"):
        out["lip"] = {"voice": lp.get("voice"),
                      "gain": round(float(lp.get("gain") or 1.0), 3)}

    # ---- 立绘槽位 / 运镜 ----
    if str(tr.get("name") or "").upper().startswith("FIG"):
        with contextlib.suppress(Exception):
            out["slot"] = VE._fig_slot_of_track(tr, lay)
        with contextlib.suppress(Exception):
            cam = VE.camera_at(proj, t, aid, slot=out.get("slot"))
            if cam:
                out["camera"] = {k: (round(float(v), 4)
                                     if isinstance(v, (int, float)) else v)
                                 for k, v in cam.items()}
    return out


def _cmd_project_summary(wb, args):
    """project.summary -> 工程摘要（**Agent 第一眼该看的**）。

    `state.get` 只给数量；这里给「这个工程由什么组成」：
    时长、幕、轨、角色出场、台词/配音覆盖、滤镜/关键帧使用情况、
    以及**已经能看出来的问题**（缺素材、无配音的台词比例等）。

    与 `timeline.sample` 的分工：
      · summary  = 全片视角的概览（我该从哪下手）
      · sample   = 某一刻的画面语义（这一刻发生了什么）
    """
    V, VE = _vm(), _ve()
    proj = getattr(wb, "proj", None) or {}
    if not proj:
        return False, "没有打开的工程", None

    aid = getattr(wb, "_cur_aid", None)
    dur = 0.0
    with contextlib.suppress(Exception):
        dur = float(V.project_duration(proj, aid))

    tracks = []
    with contextlib.suppress(Exception):
        tracks = V._tracks_of(proj, aid)
    v_tracks = [t for t in tracks if t.get("kind") == "video"
                and not t.get("hidden")]
    a_tracks = [t for t in tracks if t.get("kind") == "audio"
                and not t.get("hidden")]

    # ---- 角色出场统计 ----
    figures = {}
    n_clips = n_filt = n_kf = n_follow = 0
    n_fade = n_alpha_kf = 0
    n_gain = n_pan = 0
    missing_src = []
    for tr in tracks:
        tname = str(tr.get("name") or "")
        is_fig = tname.upper().startswith("FIG")
        for c in (tr.get("clips") or []):
            if not isinstance(c, dict):
                continue
            n_clips += 1
            src = c.get("source") or {}
            p = str(src.get("path") or "")
            if p and not p.startswith("color:"):
                # 2026-12-25（踩坑记录 1.7）：相对路径按工程目录解析
                p_abs = V.resolve_asset_path(
                    p, getattr(wb, "proj_dir", None))
                if not (os.path.isfile(p_abs) or os.path.isdir(p_abs)):
                    missing_src.append(p)
            if isinstance(c.get("filter"), dict) and c["filter"]:
                n_filt += 1
            if isinstance((c.get("layout") or {}).get("keyframes"), list) \
                    and len(c["layout"]["keyframes"]) >= 2:
                n_kf += 1
            if V.follow_enabled(c) and is_fig:
                n_follow += 1
            if V.alpha_enabled(c):
                n_alpha_kf += 1
            if float(c.get("fade_in_ms") or 0) >= 16 or \
                    float(c.get("fade_out_ms") or 0) >= 16:
                n_fade += 1
            if V.gain_enabled(c):
                n_gain += 1
            if V.pan_enabled(c):
                n_pan += 1
            if is_fig:
                with contextlib.suppress(Exception):
                    who = V.figure_who(tr)
                    item = figures.setdefault(who, {
                        "who": who, "track": tname, "clips": 0,
                        "total_sec": 0.0, "with_kf": 0})
                    item["clips"] += 1
                    item["total_sec"] += float(c.get("dur") or 0)
                    if isinstance(
                            (c.get("layout") or {}).get("keyframes"), list):
                        item["with_kf"] += 1

    for v in figures.values():
        v["total_sec"] = round(v["total_sec"], 2)

    # ---- 台词 / 配音 ----
    dlg = [d for d in (proj.get("dialogue") or []) if isinstance(d, dict)]
    n_dlg = len(dlg)
    n_voiced = 0
    whos = {}
    for d in dlg:
        who = str(d.get("who") or "")
        whos[who] = whos.get(who, 0) + 1
        vc = d.get("voice")
        if isinstance(vc, dict) and vc.get("path"):
            n_voiced += 1

    # ---- 画面语义抽样：每 10% 采一次，看有没有空画面 ----
    empty_at = []
    if dur > 0:
        with contextlib.suppress(Exception):
            for i in range(1, 10):
                t = dur * i / 10.0
                has_bg = False
                for tr in v_tracks:
                    c = VE._track_clip_at(tr, t)
                    if c is None:
                        continue
                    tn = str(tr.get("name") or "").upper()
                    if tn.startswith("BG") or (c.get("layout") or {}).get("cover"):
                        has_bg = True
                        break
                if not has_bg:
                    empty_at.append(round(t, 2))

    notes = []
    if missing_src:
        notes.append("★ %d 个素材路径不存在（导出会跳过这些片段）"
                     % len(set(missing_src)))
    if n_dlg and n_voiced < n_dlg:
        notes.append("%d/%d 句台词没有配音" % (n_dlg - n_voiced, n_dlg))
    if empty_at:
        notes.append("★ 这些时刻没有背景（会黑底）：%r" % (empty_at[:8],))
    if n_filt:
        notes.append("%d 个片段带滤镜" % n_filt)

    out = {
        "duration": round(dur, 2),
        "duration_text": "%d分%02d秒" % (int(dur // 60), int(dur % 60)),
        "canvas": {"w": int(proj.get("width") or 0),
                   "h": int(proj.get("height") or 0),
                   "fps": float(proj.get("fps") or 0.0)},
        "tracks": {"video": len(v_tracks), "audio": len(a_tracks),
                   "total": len(tracks)},
        "clips": n_clips,
        "characters": sorted(figures.values(), key=lambda x: -x["total_sec"]),
        "effects": {
            "filters": n_filt,
            "layout_keyframes": n_kf,
            "follow_on": n_follow,
            "alpha_animated": n_alpha_kf,
            "fades": n_fade,
            "gain_changed": n_gain,
            "pan_changed": n_pan,
        },
        "dialogue": {"total": n_dlg, "voiced": n_voiced,
                     "by_who": whos},
        "missing_assets": len(set(missing_src)),
        "notes": notes,
    }
    msg = "%s（%s）/ %d 片段 / %d 句台词（%d 有配音）" % (
        os.path.basename(str(getattr(wb, "proj_dir", "") or "")) or "未命名",
        out["duration_text"], n_clips, n_dlg, n_voiced)
    return True, msg, out


def _cmd_dialogue_inspect(wb, args):
    """dialogue.inspect -> 台词 ↔ 角色 ↔ 配音 ↔ 口型 的对应关系。

    args:
      who     string  只看某角色的台词
      limit   int     最多返回多少条（默认全部）
      only    string  "unvoiced" 只看没配音的 / "voiced" 只看有配音的

    Agent 常见需求：「这个角色有哪些台词」「哪几句还没配音」
    「这段话的配音文件是哪个」。
    """
    V = _vm()
    proj = getattr(wb, "proj", None) or {}
    if not proj:
        return False, "没有打开的工程", None
    aid = getattr(wb, "_cur_aid", None)

    want_who = str(args.get("who") or "").strip()
    only = str(args.get("only") or "").strip().lower()
    try:
        limit = int(args.get("limit") or 0)
    except (TypeError, ValueError):
        limit = 0

    # 口型绑定：立绘 clip 上挂的 lip.voice 指向哪个 voice clip
    lip_by_voice = {}
    with contextlib.suppress(Exception):
        for cid, lp in (V.lip_bindings(proj, aid) or {}).items():
            vid = lp.get("voice")
            if vid:
                lip_by_voice.setdefault(vid, []).append(cid)

    # voice_clips 的 id 是 "vc:<index>"，与 dialogue 下标对应
    vcs = []
    with contextlib.suppress(Exception):
        vcs = V.voice_clips(proj, aid)
    vc_by_idx = {}
    for vc in vcs:
        vid = str(vc.get("id") or "")
        if vid.startswith("vc:"):
            with contextlib.suppress(ValueError):
                vc_by_idx[int(vid.split(":", 1)[1])] = vc

    items = []
    dlg = proj.get("dialogue") or []
    for idx, d in enumerate(dlg):
        if not isinstance(d, dict):
            continue
        who = str(d.get("who") or "")
        if want_who and who != want_who:
            continue
        vc = vc_by_idx.get(idx)
        has_voice = isinstance(d.get("voice"), dict) and \
            bool(d["voice"].get("path"))
        if only == "unvoiced" and has_voice:
            continue
        if only == "voiced" and not has_voice:
            continue
        item = {
            "index": idx,
            "t": round(float(d.get("t") or 0.0), 3),
            "dur": round(float(d.get("dur") or 0.0), 3),
            "who": who,
            "text": str(d.get("text") or "")[:300],
            "has_voice": has_voice,
        }
        if has_voice:
            vpath = str(d["voice"].get("path"))
            # 2026-12-25（踩坑记录 1.7）：相对 voice.path 也要按工程目录判存在
            vpath_abs = V.resolve_asset_path(
                vpath, getattr(wb, "proj_dir", None))
            item["voice"] = {
                "file": os.path.basename(vpath.rstrip("\\/")),
                "dur": round(float(d["voice"].get("dur") or 0.0), 3),
                "exists": os.path.isfile(vpath_abs),
            }
            # 口型：谁绑了这个 voice
            vid = str((vc or {}).get("id") or "")
            if vid and vid in lip_by_voice:
                item["lip_bound_by"] = lip_by_voice[vid]
        items.append(item)
        if limit and len(items) >= limit:
            break

    n_total = len(dlg)
    n_voiced = sum(1 for d in dlg if isinstance(d, dict)
                   and isinstance(d.get("voice"), dict)
                   and d["voice"].get("path"))
    out = {
        "total": n_total,
        "voiced": n_voiced,
        "unvoiced": n_total - n_voiced,
        "filtered": len(items),
        "items": items,
    }
    msg = "%d 句（%d 有配音）" % (n_total, n_voiced)
    if want_who or only:
        msg += "；筛选后 %d 句" % len(items)
    return True, msg, out


def _cmd_clip_inspect(wb, args):
    """clip.inspect{clip_id} -> 单个片段的**完整属性**（含数据层原貌）。

    与 `timeline.sample` 的区别：
      · sample   给「某时刻的最终呈现」（跟随/关键帧已合并）
      · inspect  给「这个片段自己存了什么」（原始字段，含 keyframes 全量）

    Agent 改工程前应先 inspect 看原貌，再用 sample 确认生效结果。
    """
    V, VE = _vm(), _ve()
    proj = getattr(wb, "proj", None) or {}
    if not proj:
        return False, "没有打开的工程", None
    cid = str(args.get("clip_id") or args.get("id") or "").strip()
    if not cid:
        return False, "缺少 clip_id", None
    tr, c = None, None
    with contextlib.suppress(Exception):
        tr, c = V.find_clip(proj, cid)
    if c is None:
        return False, "找不到片段: %s" % cid, None

    aid = getattr(wb, "_cur_aid", None)
    st = float(c.get("start") or 0.0)
    du = float(c.get("dur") or 0.0)
    src = c.get("source") or {}

    out = {
        "clip_id": c.get("id"),
        "track": (tr or {}).get("name"),
        "track_id": (tr or {}).get("id"),
        "track_kind": (tr or {}).get("kind"),
        "start": round(st, 3),
        "dur": round(du, 3),
        "end": round(st + du, 3),
        "src_in": round(float(c.get("src_in") or 0.0), 3),
        "speed": float(c.get("speed") or 1.0),
        "source": {
            "kind": src.get("kind"),
            "file": os.path.basename(str(src.get("path") or "").rstrip("\\/")),
            "path": str(src.get("path") or ""),
            "exists": (os.path.isfile(str(src.get("path") or ""))
                       or os.path.isdir(str(src.get("path") or ""))),
        },
        "layout": {k: (round(float(v), 4) if isinstance(v, (int, float)) else v)
                   for k, v in (c.get("layout") or {}).items()},
        "has_layout_keyframes": bool(
            isinstance((c.get("layout") or {}).get("keyframes"), list)
            and len(c["layout"]["keyframes"]) >= 2),
        "filter": dict(c.get("filter") or {}),
        "follow_prev": V.follow_enabled(c),
        "follow_explicit": c.get("follow_prev") is not None,
    }
    # alpha 三层
    out["alpha"] = {
        "static": c.get("alpha"),
        "keyframes": V.alpha_keyframes(c),
        "fade_in_ms": float(c.get("fade_in_ms") or 0),
        "fade_out_ms": float(c.get("fade_out_ms") or 0),
        "enabled": V.alpha_enabled(c),
    }
    # 音频两层
    if src.get("kind") in ("audio", "video"):
        out["audio"] = {
            "gain": c.get("gain"),
            "gain_keyframes": V.gain_keyframes(c),
            "pan": c.get("pan"),
            "pan_keyframes": V.pan_keyframes(c),
        }
    # 表演
    perf = {}
    for k in ("motion", "expression"):
        if c.get(k):
            perf[k] = c.get(k)
    if c.get("lip"):
        perf["lip"] = c.get("lip")
    if perf:
        out["performance"] = perf

    # 跟随的实际结果（如果开了）
    if out["follow_prev"] and tr is not None:
        with contextlib.suppress(Exception):
            inh = V.inherited_of(tr, c)
            out["follow_result"] = None if inh is None else {
                "from_clip": inh.get("prev_id"),
                "layout": {k: round(float(v), 4)
                           for k, v in inh["layout"].items()
                           if k in ("x", "y", "scale", "rot")},
                "alpha": round(float(inh.get("alpha", 1.0)), 4),
                "filter_keys": sorted((inh.get("filter") or {}).keys()),
            }
    msg = "%s @ %s [%.2f~%.2f]" % (
        out["clip_id"], out["track"], st, st + du)
    return True, msg, out


def _cmd_timeline_sample(wb, args):
    """timeline.sample{time?, clip_id?} -> 某一时刻的**完整画面语义**。

    ★ 这是 Agent「理解工程」的核心入口（v3.11.7）。

    args:
      time      number  绝对时刻（秒）。缺省 = 当前播放头
      time_in_clip  bool  true 时把 time 解释为「某 clip 内的相对秒」
                   （需同时给 clip_id）
      clip_id   string  只采样这一个片段（不给则扫全部在场合法的）
      detail    string  "full"（默认）/ "brief"（省掉 filter 明细）

    返回 data：{time, duration, act, background, figures[], audio, dialogue,
                effects, notes[]}
    """
    V, VE = _vm(), _ve()
    proj = getattr(wb, "proj", None) or {}
    if not proj:
        return False, "没有打开的工程", None

    aid = getattr(wb, "_cur_aid", None)
    # ---- 时刻 ----
    raw_t = args.get("time")
    target_cid = str(args.get("clip_id") or "").strip()
    t = None
    if raw_t is not None:
        with contextlib.suppress(TypeError, ValueError):
            t = float(raw_t)
    if t is None:
        with contextlib.suppress(TypeError, ValueError):
            t = float(getattr(wb, "_t", 0.0))
    if t is None:
        return False, "无法确定时刻（time 非法且读不到播放头）", None

    # time_in_clip：把「clip 内相对秒」换算成绝对时刻
    if args.get("time_in_clip") and target_cid:
        with contextlib.suppress(Exception):
            _tr, _c = V.find_clip(proj, target_cid)
            if _c is not None:
                t = float(_c.get("start") or 0.0) + float(raw_t or 0.0)

    dur = 0.0
    with contextlib.suppress(Exception):
        dur = float(V.project_duration(proj, aid))
    if dur > 0 and (t < -0.001 or t > dur + 0.001):
        return False, ("time=%.3f 超出工程范围 0 ~ %.3f 秒" % (t, dur)), None
    if t < 0:
        t = 0.0

    detail = str(args.get("detail") or "full").strip().lower()
    notes = []
    out = {
        "time": round(t, 3),
        "duration": round(dur, 3),
        "act": aid,
        "canvas": {"w": int(proj.get("width") or 0),
                   "h": int(proj.get("height") or 0),
                   "fps": float(proj.get("fps") or 0.0)},
        "background": None,
        "figures": [],
        "audio": {"tracks": [], "dialogue": []},
        "effects": {},
        "notes": notes,
    }

    tracks = []
    with contextlib.suppress(Exception):
        tracks = V._tracks_of(proj, aid)

    # ---- 幕级 effects（滤镜/转场等，按 target）----
    with contextlib.suppress(Exception):
        out["effects"] = VE._active_fx(proj, t, aid) or {}

    # ---- 逐轨取该时刻生效的 clip ----
    for tr in tracks:
        if tr.get("kind") != "video" or tr.get("hidden"):
            continue
        c = None
        with contextlib.suppress(Exception):
            c = VE._track_clip_at(tr, t)
        if c is None:
            continue
        if target_cid and str(c.get("id")) != target_cid:
            continue
        snap = _sem_clip_snapshot(V, VE, proj, c, tr, t, aid)
        tname = str(tr.get("name") or "").upper()
        is_bg = tname.startswith("BG") or bool(
            (c.get("layout") or {}).get("cover"))
        is_fig = tname.startswith("FIG") or (
            (c.get("source") or {}).get("kind") == "puppet")
        if is_bg and not target_cid:
            snap["role"] = "background"
            out["background"] = snap
        elif is_fig:
            snap["role"] = "figure"
            # 角色名从轨名推（与 lip/figure 同口径）
            with contextlib.suppress(Exception):
                snap["who"] = V.figure_who(tr)
            out["figures"].append(snap)
        else:
            snap["role"] = "layer"
            out["figures"].append(snap)   # 非 BG/FIG 的视频层也算图层

    # ---- 音频轨 ----
    for tr in tracks:
        if tr.get("kind") != "audio" or tr.get("hidden"):
            continue
        c = None
        with contextlib.suppress(Exception):
            c = VE._track_clip_at(tr, t)
        if c is None:
            continue
        snap = _sem_clip_snapshot(V, VE, proj, c, tr, t, aid)
        snap["role"] = "audio"
        out["audio"]["tracks"].append(snap)

    # ---- 该时刻的台词（含配音、角色）----
    with contextlib.suppress(Exception):
        for d in (proj.get("dialogue") or []):
            if not isinstance(d, dict):
                continue
            try:
                dt = float(d.get("t") or 0.0)
                dd = float(d.get("dur") or 0.0)
            except (TypeError, ValueError):
                continue
            if dd <= 0:
                continue
            if dt - 1e-6 <= t < dt + dd - 1e-6:
                item = {"who": d.get("who") or "", 
                        "text": str(d.get("text") or "")[:200],
                        "t": round(dt, 3), "dur": round(dd, 3),
                        "progress": round((t - dt) / dd, 3) if dd else 0.0}
                vc = d.get("voice")
                if isinstance(vc, dict) and vc.get("path"):
                    item["voice"] = {
                        "file": os.path.basename(
                            str(vc.get("path")).rstrip("\\/")),
                        "dur": round(float(vc.get("dur") or 0), 3),
                    }
                out["audio"]["dialogue"].append(item)

    # ---- 摘要 ----
    if out["figures"]:
        names = [f.get("who") or f.get("track") for f in out["figures"]]
        notes.append("画面人物 %d 位：%s" % (len(out["figures"]),
                                          "、".join(str(n) for n in names)))
    if out["background"] is None:
        notes.append("该时刻没有背景层（会是黑底）")
    if out["audio"]["dialogue"]:
        notes.append("%d 句台词正在播放" % len(out["audio"]["dialogue"]))
    if not out["audio"]["tracks"] and not out["audio"]["dialogue"]:
        notes.append("该时刻没有任何音频")

    if detail == "brief":
        for f in out["figures"]:
            f.pop("filter", None)
            f.pop("filter_source", None)
        if out["background"]:
            out["background"].pop("filter", None)
            out["background"].pop("filter_source", None)

    # ---- 给人类/Agent 的一句话 ----
    msg = "t=%.2fs：" % t
    parts = []
    if out["background"]:
        parts.append("背景 %s" % out["background"]["file"])
    if out["figures"]:
        parts.append("%d 位人物" % len(out["figures"]))
    if out["audio"]["dialogue"]:
        parts.append("%d 句台词" % len(out["audio"]["dialogue"]))
    if not parts:
        parts.append("空画面")
    return True, msg + "，".join(parts), out


def _ve():
    """惰性拿 video_export（与 _vm() 同款）。"""
    import video_export as VE
    return VE


def _warn_count(msg):
    """从 import_script 的 msg「…警告 K」里取 K；解析不到回 0。"""
    s = str(msg or "")
    i = s.find("警告")
    if i < 0: return 0
    digits = ""
    for ch in s[i + len("警告"):]:
        if ch.isdigit(): digits += ch
        else: break
    return int(digits) if digits else 0


def _parse_script_import(args):
    """script.import 的**解析部分**（纯 py，在 HTTP 线程跑，不碰 Qt）。

    返回 (ok, msg, proj)。game_dir 缺省推断：脚本父目录 basename=="game"
    取父目录，否则取父目录本身（让 webgal_import 内部再判）；两者都拿不到
    有效目录则 ok=False 提示手选。
    """
    sp = str(args.get("script_path") or "").strip()
    if not sp or not os.path.isfile(sp):
        return False, "脚本文件不存在: %s" % (sp or "(空)"), None
    gd = str(args.get("game_dir") or "").strip()
    if not gd or not os.path.isdir(gd):
        d = os.path.dirname(os.path.abspath(sp))
        gd = d if os.path.basename(d) == "game" else d
    if not gd or not os.path.isdir(gd):
        return False, "找不到有效的 game 资源目录，请在脚本参数里指定 game_dir", None
    try:
        import webgal_import as WI
    except ImportError:
        return False, "导入器未就绪（webgal_import 缺失）", None
    try:
        return WI.import_script(sp, gd)
    except Exception as e:
        return False, "导入异常 %s: %s" % (type(e).__name__, e), None


def _load_proj_on_main(wb, proj, msg):
    """script.import 的**载入部分**（主线程执行）：停播放 -> 换工程 -> 压历史。

    返回 (ok, msg, data)。data = {tracks, clips, dialogue, warnings}。
    """
    try:
        if getattr(wb, "_playing", False):
            with contextlib.suppress(Exception): wb.seek(0.0)
            with contextlib.suppress(Exception): wb.stop_play()
        wb._sources.close_all()
        wb.proj = proj
        wb._loading = True
        try:
            wb._apply_project(None)
        finally:
            wb._loading = False
        wb.push_history()
        tracks = len(proj.get("tracks", []))
        clips = sum(len(t.get("clips") or []) for t in proj.get("tracks", []))
        dialogue = len(proj.get("dialogue") or [])
        with contextlib.suppress(Exception):
            from qfluentwidgets import InfoBar, InfoBarPosition
            TOAST.toast_ok(wb, "脚本导入", msg, duration=4000)
        return True, msg, {"tracks": tracks, "clips": clips,
                           "dialogue": dialogue, "warnings": _warn_count(msg)}
    except Exception as e:
        return False, "载入工程失败: %s: %s" % (type(e).__name__, e), None


def _cmd_runtime_status(wb, _args=None):
    """runtime.status{} -> runtime_pack.status()（installed/version/path/files）。"""
    try:
        import runtime_pack as RP
    except ImportError:
        return False, "runtime_pack 未就绪", None
    try:
        return True, "", RP.status()
    except Exception as e:
        return False, "runtime 状态查询失败: %r" % e, None


def _runtime_import(args):
    """runtime.import 的**导入部分**（纯 py，在 HTTP 线程跑，不碰 Qt）。

    直接调 runtime_pack.import_zip；needs_confirm 时回 (False, ..., needs_confirm)。
    """
    try:
        import runtime_pack as RP
    except ImportError:
        return False, "runtime_pack 未就绪", None
    zip_path = str(args.get("zip_path") or "").strip()
    if not zip_path or not os.path.isfile(zip_path):
        return False, "zip 文件不存在: %s" % (zip_path or "(空)"), None
    try:
        return RP.import_zip(zip_path, confirm_overwrite=bool(args.get("confirm")))
    except Exception as e:
        return False, "runtime 导入异常: %s: %s" % (type(e).__name__, e), None


def _assets_query(args):
    """assets.query{kind?,tags?,limit?=30} 的查询部分（G4 / task-41）。

    **HTTP 线程直接执行**（同 script.import 解析段的做法）：webgal_import 是
    纯 py + 文件读，1418 条索引带 (mtime,size) 缓存过滤，不碰 Qt、不占主线程。
    返回 (ok, msg, data)，data={"total", "items":[...]}；索引缺失回
    ok=False + 指引（文案在 webgal_import.assets_query / load_asset_index）。"""
    try:
        import webgal_import as WI
    except ImportError:
        return False, "素材库消费端未就绪（webgal_import 缺失）", None
    kind = args.get("kind")
    kind = str(kind).strip() if kind not in (None, "") else None
    tags = args.get("tags")
    if isinstance(tags, str): tags = [tags]
    elif tags is not None and not isinstance(tags, (list, tuple)):
        return False, "tags 必须是字符串或字符串列表", None
    limit = args.get("limit", 30)
    if limit is None: limit = 30
    try:
        return WI.assets_query(kind=kind, tags=list(tags) if tags else None,
                               limit=limit)
    except (TypeError, ValueError) as e:
        return False, "查询参数非法: %s" % e, None
    except Exception as e:
        return False, "素材查询异常 %s: %s" % (type(e).__name__, e), None


# ================= F2-L4（v3.5）：多幕 / 分支 / 变量 命令组 =================
# 设计 docs/F2分支剧情设计.md §5。四组命名空间，全部主线程（走 _HANDLERS
# 统一派发），纯 dict 操作不碰 Qt 之外的东西。
#
# 与既有命令的关系：
#   - 单幕工程（v1 形状）**完全不受影响**：任何 act.* 首次调用会把工程
#     懒升级成 v2（video_model.add_act 内部完成），upgrade 字段在回执里
#     明确告知，避免 DSH 代理误以为工程结构突变。
#   - figure.* / say / motion.* 仍然只用 act_view 投影出的"当前幕"，
#     不需要感知幕的存在（L1 的 act_view 契约就是为此设计的）。
#
# 当前幕游标：存在 wb 上（_cur_aid），不进 proj——它是编辑器会话状态，
# 不该污染工程文件。缺失/无效时一律回落到第一幕。

def _cur_aid(wb):
    """当前幕 id（v1 单幕 -> 'a1'）。无效游标回第一幕。"""
    V = _vm()
    ids = V.act_ids(wb.proj)
    aid = getattr(wb, "_cur_aid", None)
    if aid and aid in ids: return aid
    return ids[0] if ids else "a1"


def _set_cur_aid(wb, aid):
    with contextlib.suppress(Exception): wb._cur_aid = aid


def _cmd_act_list(wb, _args=None):
    """act.list -> 幕摘要 + 当前幕。"""
    V = _vm()
    return True, "", {
        "acts": V.act_list(wb.proj),
        "cur": _cur_aid(wb),
        "multi": V.is_multi_act(wb.proj),
        "vars": V.sanitize_project(wb.proj).get("vars", []) if hasattr(
            V, "sanitize_project") else [],
    }


def _cmd_act_add(wb, args):
    """act.add{name?, after?} -> 新幕（首次调用把 v1 懒升级成 v2）。"""
    V = _vm()
    was_multi = V.is_multi_act(wb.proj)
    name = args.get("name")
    after = args.get("after")
    ok, msg, aid = V.add_act(wb.proj, str(name) if name else None,
                             str(after) if after else None)
    if not ok: return False, msg or "新增幕失败", None
    _set_cur_aid(wb, aid)
    _refresh(wb)
    data = {"aid": aid, "upgraded": (not was_multi)}
    return True, msg or ("已新增幕 %s" % aid), data


def _cmd_act_switch(wb, args):
    """act.switch{aid} -> 切当前幕（只切编辑器游标，不改工程内容）。"""
    V = _vm()
    aid = str(args.get("aid") or "")
    if not aid or aid not in V.act_ids(wb.proj):
        return False, "幕不存在: %s" % (aid or "(空)"), \
            {"available": V.act_ids(wb.proj)}
    _set_cur_aid(wb, aid)
    a = V.find_act(wb.proj, aid)
    _refresh(wb)
    data = {"aid": aid, "name": (a or {}).get("name"),
            "duration": V.act_duration(a) if a else 0.0}
    return True, "已切到幕 %s" % aid, data


def _cmd_act_rename(wb, args):
    """act.rename{aid?, name} -> 改显示名（aid 不变）。"""
    V = _vm()
    aid = str(args.get("aid") or _cur_aid(wb))
    name = str(args.get("name") or "").strip()
    if not name: return False, "name 不能为空", None
    ok, msg = V.rename_act(wb.proj, aid, name)
    return bool(ok), msg, ({"aid": aid, "name": name} if ok else None)


def _cmd_act_duplicate(wb, args):
    """act.duplicate{aid?} -> 复制一幕（含 tracks/dialogue/choices/jumps）。"""
    V = _vm()
    aid = str(args.get("aid") or _cur_aid(wb))
    ok, msg, new_aid = V.duplicate_act(wb.proj, aid)
    if not ok: return False, msg, None
    _set_cur_aid(wb, new_aid)
    _refresh(wb)
    return True, msg or ("已复制为 %s" % new_aid), {"aid": new_aid, "from": aid}


def _cmd_act_remove(wb, args):
    """act.remove{aid?} -> 删一幕，级联清引用（至少保留一幕）。"""
    V = _vm()
    aid = str(args.get("aid") or _cur_aid(wb))
    ok, msg, cleared = V.remove_act(wb.proj, aid)
    if not ok: return False, msg, None
    if getattr(wb, "_cur_aid", None) == aid: _set_cur_aid(wb, V.act_ids(wb.proj)[0])
    _refresh(wb)
    return True, msg or "已删除幕 %s" % aid, {"cleared_refs": cleared}


def _act_of(wb, args):
    """取目标幕：显式 aid > 当前幕。返回 (act_dict|None, aid)。"""
    V = _vm()
    aid = str(args.get("aid") or _cur_aid(wb))
    return V.find_act(wb.proj, aid), aid


def _cmd_choice_set(wb, args):
    """choice.set{aid?, cid?, t?, prompt?, options[]} -> 增/改一个选择点。

    options: [{text, target, set?, when?}]，上限 MAX_OPTIONS_PER_CHOICE，
             choices 总量上限 MAX_CHOICES_PER_ACT（video_model 常量）。
    cid 省略=新建；给了且存在=原位更新。
    """
    V = _vm()
    act, aid = _act_of(wb, args)
    if act is None: return False, "幕不存在: %s" % aid, {"available": V.act_ids(wb.proj)}
    opts = args.get("options")
    if opts is not None and not isinstance(opts, (list, tuple)):
        return False, "options 必须是列表", None
    cid = str(args.get("cid") or "").strip()
    if cid:
        target = None
        for ch in act.get("choices") or []:
            if ch.get("cid") == cid:
                target = ch
                break
        if target is None: return False, "选择点不存在: %s" % cid, None
    else:
        if len(act.get("choices") or []) >= V.MAX_CHOICES_PER_ACT:
            return False, "本幕选择点已达上限 %d" % V.MAX_CHOICES_PER_ACT, None
        cid = "c%d" % (len(act.get("choices") or []) + 1)
        target = {"cid": cid, "t": None, "prompt": "", "options": []}
        act.setdefault("choices", []).append(target)
    if args.get("t") is not None:
        try:
            target["t"] = max(0.0, float(args["t"]))
        except (TypeError, ValueError):
            return False, "t 非法", None
    if args.get("prompt") is not None: target["prompt"] = str(args["prompt"])
    if opts is not None:
        if len(opts) > V.MAX_OPTIONS_PER_CHOICE:
            return False, "选项数超上限 %d" % V.MAX_OPTIONS_PER_CHOICE, None
        clean = []
        for o in opts:
            if not isinstance(o, dict): return False, "options 元素必须是对象", None
            txt = str(o.get("text") or "").strip()
            if not txt: return False, "选项 text 不能为空", None
            e = {"text": txt, "target": str(o.get("target") or "")}
            if o.get("set"):
                # option.set 契约 = 字符串列表（video_model._sanitize_str_list）。
                # 接受 "k=v;k2=v" 字符串或 ["k=v","k2=v"] 列表两种入参。
                sv = o["set"]
                if isinstance(sv, (list, tuple)):
                    e["set"] = [str(x).strip() for x in sv
                                if str(x or "").strip()]
                else:
                    e["set"] = [x.strip() for x in str(sv).split(";")
                                if x.strip()]
            if o.get("when"): e["when"] = str(o["when"])
            clean.append(e)
        target["options"] = clean
    wb.push_history() if hasattr(wb, "push_history") else None
    _refresh(wb)
    return True, "已写入选择点 %s（%d 选项）" % (cid, len(target["options"])), \
        {"aid": aid, "cid": cid, "choice": dict(target)}


def _cmd_choice_remove(wb, args):
    """choice.remove{aid?, cid} -> 删选择点。"""
    V = _vm()
    act, aid = _act_of(wb, args)
    if act is None: return False, "幕不存在: %s" % aid, None
    cid = str(args.get("cid") or "")
    lst = act.get("choices") or []
    for i, ch in enumerate(lst):
        if ch.get("cid") == cid:
            lst.pop(i)
            _refresh(wb)
            return True, "已删除选择点 %s" % cid, {"aid": aid, "cid": cid}
    return False, "选择点不存在: %s" % cid, None


def _cmd_jump_set(wb, args):
    """jump.set{aid?, t, when?, target} -> 设条件跳转（if:cond:target;）。"""
    V = _vm()
    act, aid = _act_of(wb, args)
    if act is None: return False, "幕不存在: %s" % aid, None
    try:
        t = max(0.0, float(args.get("t", 0.0)))
    except (TypeError, ValueError):
        return False, "t 非法", None
    target_scene = str(args.get("target") or "").strip()
    if not target_scene: return False, "target 不能为空", None
    # target 允许是本工程幕 id（导出时映射成 scene 名），也允许是外部 scene 名
    V.act_ids(wb.proj)
    j = {"t": t, "when": str(args.get("when") or ""), "target": target_scene}
    act.setdefault("jumps", []).append(j)
    wb.push_history() if hasattr(wb, "push_history") else None
    _refresh(wb)
    return True, "已设跳转 @%.2fs -> %s" % (t, target_scene), \
        {"aid": aid, "jump": j}


def _cmd_jump_remove(wb, args):
    """jump.remove{aid?, index} -> 按下标删跳转。"""
    V = _vm()
    act, aid = _act_of(wb, args)
    if act is None: return False, "幕不存在: %s" % aid, None
    try:
        idx = int(args.get("index", -1))
    except (TypeError, ValueError):
        return False, "index 非法", None
    lst = act.get("jumps") or []
    if not (0 <= idx < len(lst)): return False, "index 越界（共 %d 条）" % len(lst), None
    lst.pop(idx)
    _refresh(wb)
    return True, "已删除第 %d 条跳转" % idx, {"aid": aid}


def _cmd_act_next(wb, args):
    """act.next{aid?, target|null} -> 设/清单幕结尾的续幕（导出 changeScene）。"""
    V = _vm()
    act, aid = _act_of(wb, args)
    if act is None: return False, "幕不存在: %s" % aid, None
    tgt = args.get("target")
    if tgt in (None, ""):
        act["next"] = None
        _refresh(wb)
        return True, "已清除幕 %s 的续接" % aid, {"aid": aid, "next": None}
    tgt = str(tgt)
    ids = V.act_ids(wb.proj)
    if tgt not in ids: return False, "目标幕不存在: %s" % tgt, {"available": ids}
    if tgt == aid: return False, "不能接回自己", None
    act["next"] = tgt
    _refresh(wb)
    return True, "幕 %s 结尾续接到 %s" % (aid, tgt), {"aid": aid, "next": tgt}


def _cmd_var_set(wb, args):
    """var.set{name, default?} -> 声明/更新一个分支变量（工程级）。"""
    V = _vm()
    name = str(args.get("name") or "").strip()
    if not name: return False, "name 不能为空", None
    # 变量名要做标识符安全化（导出会写进 setVar:name=...;）
    if not re.match(r"^[A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*$", name):
        return False, "name 只能由字母/数字/下划线/汉字组成且不以数字开头", None
    if not V.is_multi_act(wb.proj):
        # 变量是 v2 特性：v1 工程先懒升级，保证 sanitize 能保留 vars
        V.add_act(wb.proj, "幕一")
    vars_ = wb.proj.get("vars")
    if not isinstance(vars_, list):
        vars_ = []
        wb.proj["vars"] = vars_
    default = args.get("default", 0)
    for v in vars_:
        if v.get("name") == name:
            v["default"] = default
            _refresh(wb)
            return True, "已更新变量 %s" % name, {"name": name, "default": default}
    vars_.append({"name": name, "default": default})
    wb.push_history() if hasattr(wb, "push_history") else None
    _refresh(wb)
    return True, "已声明变量 %s = %r" % (name, default), \
        {"name": name, "default": default, "total": len(vars_)}


def _cmd_var_list(wb, _args=None):
    """var.list -> 全部变量声明。"""
    vars_ = wb.proj.get("vars")
    return True, "", {"vars": list(vars_) if isinstance(vars_, list) else []}


def _cmd_act_script(wb, args):
    """act.script -> 生成当前工程的 WebGAL 分支脚本预览（不写盘）。

    只跑导出器的脚本生成部分（branch=False 的轻量路径），给 DSH 代理
    在对话里直接看结果。aid 省略=全部幕。
    """
    V = _vm()
    try:
        import webgal_export as WE
    except ImportError:
        return False, "导出器未就绪（webgal_export 缺失）", None
    fn = getattr(WE, "render_branch_script", None)
    if fn is None: return False, "导出器尚未实现多幕脚本预览（F2-L2 未落地）", None
    try:
        res = fn(wb.proj, getattr(wb, "_proj_dir", None))
    except Exception as e:
        return False, "脚本预览异常: %s: %s" % (type(e).__name__, e), None
    if isinstance(res, tuple) and len(res) >= 2:
        ok, data = res[0], res[1]
        return bool(ok), "" if ok else str(data), \
            (data if isinstance(data, dict) else {"script": data})
    return True, "", {"script": res}


def _cmd_assets_check(wb, args):
    """K2（task-73）素材体检（纯读，无 Qt）。args: {kind?, limit?}

    ok 恒 True = 命令执行成功；缺失与否看 data.total / msg（与
    assets.query 读命令惯例一致）。"""
    import asset_audit as A
    if wb is None or getattr(wb, "proj", None) is None: return False, "无工程，无法体检", None
    pdir = getattr(wb, "proj_dir", None) or getattr(wb, "_proj_dir", None)
    rep = A.audit_project(wb.proj, proj_dir=pdir)
    kind = str(args.get("kind") or "").strip().lower()
    full = rep["missing"]
    if kind: full = [m for m in full if m["kind"] == kind]
    limit = args.get("limit")
    try:
        limit = int(limit) if limit else 0
    except (TypeError, ValueError):
        limit = 0
    shown = full[:limit] if limit > 0 else full
    summary = A.format_report(dict(rep, missing=full))
    data = {"missing": shown, "total": len(full),
            "placeholder": rep["placeholder"], "real": rep["real"],
            "counts": rep["counts"], "lib": rep["lib"], "summary": summary}
    if not full: return True, "素材体检：无缺失", data
    return True, "素材体检缺 %d 项（占位符 %d / 真缺失 %d）——%s" % (
        len(full), rep["placeholder"], rep["real"], summary or "详见 data"), data


# ================= v3.6.2：运镜 / 光效 / 投影 / 批量操作 的联动入口 =================
# 这四个能力原本只在 GUI 里能点。DSH 要真正「用」它们，必须有命令通道：
# AI 不能（也不该）去模拟鼠标点按钮。所以这里把它们的**核心产出**
# 暴露成命令——运镜写 effects、光效写 effects、投影建贴图轨、批处理改工程。


def _cmd_track_depth(wb, args):
    """设置轨道的 3D 深度（远近），决定它在镜头运动下的位移/缩放强度和离焦模糊量。

    ## 为什么需要

    用户要求「给不同轨道添加 3d 效果属性（以远近程度确定在镜头下缩放的
    大小和移动的距离）」。

    深度 0.0 = 最远（背景底图），1.0 = 最近（最前立绘）。它同时影响两件事：

        · 视差：镜头推拉/平移时，depth=0 位移只有 35%、depth=1 是 125%
          -> 推轨时背景慢、前景快，才有"往里走"的纵深感
        · 聚焦：离焦点越远模糊越多（配 focus.set 用）

    ## 参数

        tracks    {"BG": 0.0, "FIG-爱音": 0.9} 按轨道名批量设
        track     单个轨道名（配 depth 用）
        depth     0~1
        auto      true = 按轨道顺序自动分层（BG=0.0，立绘 0.85 递减）
        clear     true = 清掉所有轨道的 depth（回到无 3D 的老行为）

    ## 兼容性

    没设 depth 的轨道**完全不参与**视差与聚焦 —— 老工程、老导出结果
    逐像素不变。这条是硬要求。
    """
    import video_model as V
    proj = getattr(wb, "proj", None)
    if not isinstance(proj, dict):
        return False, "没有打开的工程", None
    aid = getattr(wb, "_cur_aid", None)
    tracks = [t for t in V._tracks_of(proj, aid) if isinstance(t, dict)]

    if args.get("clear"):
        n = 0
        for t in tracks:
            if "depth" in t:
                t.pop("depth", None)
                n += 1
        with contextlib.suppress(Exception):
            wb.push_history()
        with contextlib.suppress(Exception):
            wb._after_edit()
        return True, "已清掉 %d 条轨道的深度（回到无 3D 行为）" % n, {
            "cleared": n}

    if args.get("auto"):
        figs = [t for t in tracks if t.get("kind") == "video"
                and not str(t.get("name") or "").upper().startswith("BG")]
        out = {}
        for t in tracks:
            if t.get("kind") != "video":
                continue
            nm = str(t.get("name") or "")
            if nm.upper().startswith("BG"):
                d = 0.0
            else:
                try:
                    idx = figs.index(t)
                except ValueError:
                    idx = 0
                d = round(0.85 - (0.30 / max(1, len(figs) - 1)) * idx, 3) \
                    if len(figs) > 1 else 0.85
            t["depth"] = d
            out[nm] = d
        with contextlib.suppress(Exception):
            wb.push_history()
        with contextlib.suppress(Exception):
            wb._after_edit()
        return True, ("已自动分层 %d 条轨道" % len(out)), {"depths": out}

    want = args.get("tracks")
    single = args.get("track")
    if isinstance(want, dict) and want:
        applied = {}
        miss = []
        for t in tracks:
            nm = str(t.get("name") or "")
            tid = str(t.get("id") or "")
            for key in (nm, tid):
                if key in want:
                    try:
                        d = max(0.0, min(1.0, float(want[key])))
                    except (TypeError, ValueError):
                        continue
                    t["depth"] = round(d, 4)
                    applied[nm or tid] = t["depth"]
                    break
        for k in want:
            if k not in applied:
                miss.append(k)
        if not applied:
            return False, ("没有匹配到轨道：%r\n现有轨道：%r"
                           % (list(want), [str(t.get("name")) for t in tracks])), None
        with contextlib.suppress(Exception):
            wb.push_history()
        with contextlib.suppress(Exception):
            wb._after_edit()
        _m = "已设 %d 条轨道深度" % len(applied)
        if miss:
            _m += "；%d 个名字没匹配上：%r" % (len(miss), miss[:5])
        return True, _m, {"depths": applied, "missed": miss}

    if single and args.get("depth") is not None:
        try:
            d = max(0.0, min(1.0, float(args.get("depth"))))
        except (TypeError, ValueError):
            return False, "depth 必须是 0~1 的数字", None
        hit = None
        for t in tracks:
            if str(t.get("name") or "") == str(single) or \
                    str(t.get("id") or "") == str(single):
                hit = t
                break
        if hit is None:
            return False, ("找不到轨道 %r\n现有：%r"
                           % (single,
                              [str(t.get("name")) for t in tracks])), None
        hit["depth"] = round(d, 4)
        with contextlib.suppress(Exception):
            wb.push_history()
        with contextlib.suppress(Exception):
            wb._after_edit()
        return True, "已设 %s 的深度 = %r" % (single, hit["depth"]), {
            "track": single, "depth": hit["depth"]}

    # 只查询
    rows = {}
    for t in tracks:
        if t.get("kind") == "video":
            rows[str(t.get("name") or "")] = t.get("depth")
    return True, ("轨道深度：%r" % (rows,)), {"depths": rows}


def _cmd_focus_set(wb, args):
    """镜头聚焦（景深）：选一层清晰，其余按离焦距离模糊。

    ## 用户需求

    > 目前不是有高斯模糊嘛，可以给镜头弄一个聚焦的功能

    ## 原理

        blur = aperture * |轨道depth - focus| * 12px

    `focus` 是焦点所在深度（0~1），`aperture` 是光圈（0=全清晰）。
    轨道得有 `depth` 才会参与 —— 用 `track.depth` 先设好。

    ## 参数

        focus      0~1，焦点深度
        aperture   光圈（默认 1.0；0 = 全清晰，2 = 更浅的景深）
        track      让这条轨清晰（给了就用它的 depth 当焦点）
        t          生效时刻（秒），默认播放头
        duration   过渡时长（毫秒）。给了就是**跟焦**：从上一个焦点平滑移过来
        ease       过渡缓动
        clear      true = 清掉所有聚焦指令

    ## 示例

        # 让爱音清晰、背景虚化
        track.depth {"auto": true}
        focus.set {"track": "FIG-爱音", "aperture": 1.2}

        # 跟焦：1.5 秒内把焦点从背景移到前景
        focus.set {"focus": 0.9, "aperture": 1.2, "duration": 1500,
                   "ease": "easeInOut"}
    """
    import focus as F
    proj = getattr(wb, "proj", None)
    if not isinstance(proj, dict):
        return False, "没有打开的工程", None
    eff = proj.get("effects")
    if not isinstance(eff, list):
        eff = proj["effects"] = []

    if args.get("clear"):
        keep = [e for e in eff
                if not F.parse_cmd((e or {}).get("cmd"))]
        proj["effects"] = keep
        with contextlib.suppress(Exception):
            wb.push_history()
        with contextlib.suppress(Exception):
            wb._after_edit()
        return True, "已清掉 %d 条聚焦指令" % (len(eff) - len(keep)), {
            "removed": len(eff) - len(keep)}

    t = args.get("t")
    if t is None:
        t = float(getattr(wb, "_t", 0.0) or 0.0)
    try:
        t = float(t)
    except (TypeError, ValueError):
        return False, "t 必须是数字（秒）", None

    track = str(args.get("track") or "").strip()
    focus = args.get("focus")
    aperture = args.get("aperture")
    try:
        ap = float(aperture) if aperture is not None else 1.0
    except (TypeError, ValueError):
        return False, "aperture 必须是数字", None
    if ap < 0 or ap > 8:
        return False, "aperture 应在 0~8（收到 %r）" % (ap,), None

    # focus 没给但有 track -> 用轨道深度
    if focus is None and track:
        import video_model as V
        for tr in V._tracks_of(proj, getattr(wb, "_cur_aid", None)):
            if str(tr.get("name") or "") == track or \
                    str(tr.get("id") or "") == track:
                focus = F.depth_of(tr)
                if focus is None:
                    return False, ("轨道 %r 还没有设深度，先调 "
                                   "track.depth" % track), None
                break
    if focus is None:
        return False, "需要 focus（0~1）或 track（指定清晰的轨道）", None
    try:
        fo = max(0.0, min(1.0, float(focus)))
    except (TypeError, ValueError):
        return False, "focus 必须是 0~1 的数字", None

    try:
        dur = int(args.get("duration") if args.get("duration") is not None
                  else 0)
    except (TypeError, ValueError):
        dur = 0
    dur = max(0, min(60000, dur))
    ease = args.get("ease")
    if ease:
        with contextlib.suppress(Exception):
            import easing as EZ
            if not EZ.is_valid(ease):
                return False, ("ease %r 不认识，可用：%s"
                               % (ease, ", ".join(sorted(EZ.EASES.keys())))), None
            ease = EZ.norm(ease)

    cmd = F.build_cmd(fo, ap, duration=dur, ease=ease)
    eff.append({"t": round(t, 4), "cmd": cmd})
    eff.sort(key=lambda e: float((e or {}).get("t") or 0.0))
    with contextlib.suppress(Exception):
        wb.push_history()
    with contextlib.suppress(Exception):
        wb._after_edit()
    with contextlib.suppress(Exception):
        wb.timeline.refresh()

    # 自证：回报这一刻每条轨道的模糊量
    import video_model as V
    tracks = [tr for tr in V._tracks_of(proj, getattr(wb, "_cur_aid", None))
              if tr.get("kind") == "video"]
    blurs, info = F.focus_targets(tracks, fo, ap)
    _m = ("已设聚焦：焦点 %.2f，光圈 %.2f%s"
          % (fo, ap,
             ("，%dms 过渡" % dur) if dur else ""))
    if info.get("focused"):
        _m += "；清晰层 %r" % (info["focused"][:3],)
    if info.get("blurred"):
        _m += "；虚化 %r" % (info["blurred"],)
    return True, _m, {
        "t": t, "focus": fo, "aperture": ap,
        "duration": dur, "ease": ease or None,
        "cmd": cmd,
        "focused": info.get("focused"),
        "blurred": info.get("blurred"),
    }

def _cmd_layout_inspect(wb, args):
    """查某个 clip 的布局关键帧密度（判断是否值得稀疏化）。

    ## 为什么需要

    用户报「500ms 密轨导致改一段要重算整段」。稀疏化之前得先知道
    **到底有多密、能不能压** —— 这个命令就是用量化数据回答它。

        clip_id   指定 clip；不给则统计整个工程

    返回每一项：
        clip_id / track / frames / times_span_ms / intervals[]
        uniform        是否等间隔
        max_same_value  最长连续同值（说明这段其实没动画）
    """
    import video_model as V
    import layout_simplify as LS

    cid = str(args.get("clip_id") or "").strip()
    proj = getattr(wb, "proj", None)
    if not isinstance(proj, dict):
        return False, "没有打开的工程", None

    rows = []
    for tr in V._tracks_of(proj, getattr(wb, "_cur_aid", None)):
        for c in (tr.get("clips") or []):
            if cid and str(c.get("id")) != cid:
                continue
            lay = c.get("layout") or {}
            kfs = lay.get("keyframes")
            if not isinstance(kfs, list) or len(kfs) < 2:
                continue
            t = LS.times_of(kfs)
            gaps = [round(t[i + 1] - t[i], 1) for i in range(len(t) - 1)]
            uniq = sorted(set(g for g in gaps if g > 0))
            # 最长连续同值（对 x 通道）
            max_same = 0
            cur_same = 1
            prev = LS._val(kfs[0], "x", 0.0)
            for k in kfs[1:]:
                v = LS._val(k, "x", 0.0)
                if abs(v - prev) < 1e-9:
                    cur_same += 1
                    max_same = max(max_same, cur_same)
                else:
                    cur_same = 1
                prev = v
            rows.append({
                "clip_id": str(c.get("id")),
                "track": str(tr.get("name") or ""),
                "frames": len(kfs),
                "span_ms": round(t[-1], 1),
                "intervals": uniq[:8],
                "uniform": len(uniq) <= 1,
                "max_same_x": max_same,
            })

    if not rows:
        return False, ("没有带布局关键帧的片段%s"
                       % ("（clip_id=%s）" % cid if cid else "")), None

    rows.sort(key=lambda r: -r["frames"])
    tot_frames = sum(r["frames"] for r in rows)
    _m = "共 %d 个片段、%d 帧布局关键帧" % (len(rows), tot_frames)
    if cid:
        r0 = rows[0]
        _m = ("%s：%d 帧，间隔 %r，%s；最长连续同值 %d 帧"
              % (r0["track"], r0["frames"], r0["intervals"],
                 "等间隔" if r0["uniform"] else "不等间隔",
                 r0["max_same_x"]))
    return True, _m, {"clips": rows, "count": len(rows),
                      "total_frames": tot_frames}


def _cmd_layout_simplify(wb, args):
    """稀疏化布局关键帧（删掉落在直线上的中间帧）。

    ## 解决什么

    用户报：

    > 布局键帧是 500ms 密轨，改一段就得重算整段。只改其中六个点会让
    > 曲线变成锯齿状（未改的帧还留着旧的爬升值），所以只能整段重算。

    根因是这些密轨里**大部分帧是多余的** —— 它们落在前后两帧的连线上，
    采样时算出来的值和"没有这一帧"完全一样。

    本命令把它们删掉，**采样值逐点不变**（内部用 `verify_equivalent`
    在整段上均匀取 64 个点双向比对，差异必须 <= tol）。

    删完之后 Agent 只需改几个真正的拐点，不用整段重算。

    ## 参数

        clip_id    指定 clip；不给则处理整幕所有带关键帧的 clip
        tol        共线容差（默认 1e-4，约 1080p 下 0.1 像素）
        dry_run    默认 **true**（只报告不写）；显式 false 才真改
        samples    等价验证采样点数（默认 64）
        verify     默认 true；关掉会快一些但失去自证

    ## 返回

        clips[]    每个 clip 的 {clip_id, before, after, removed,
                                merged, note, equivalent, max_diff}
        summary    一句话
        changed    是否真的改动了工程

    ## 安全边界

    · **不改首末帧**（入口/出口状态有语义）
    · **不动有 ease 的段两端**（删了曲线就变了）
    · 每个 clip 改完后立刻自证等价；**不等价的回滚**
    """
    import video_model as V
    import layout_simplify as LS

    proj = getattr(wb, "proj", None)
    if not isinstance(proj, dict):
        return False, "没有打开的工程", None

    cid = str(args.get("clip_id") or "").strip()
    try:
        tol = float(args.get("tol") if args.get("tol") is not None
                    else LS.DEFAULT_TOL)
    except (TypeError, ValueError):
        return False, "tol 必须是数字", None
    if not (0.0 < tol < 0.1):
        return False, "tol 应在 (0, 0.1) 之间（收到 %r）" % (tol,), None
    dry = args.get("dry_run")
    dry = True if dry is None else bool(dry)
    try:
        samples = int(args.get("samples") if args.get("samples") is not None
                      else 64)
    except (TypeError, ValueError):
        samples = 64
    samples = max(8, min(256, samples))
    do_verify = args.get("verify")
    do_verify = True if do_verify is None else bool(do_verify)

    aid = getattr(wb, "_cur_aid", None)
    out = []
    before_total = after_total = 0
    changed = False

    for tr in V._tracks_of(proj, aid):
        for c in (tr.get("clips") or []):
            if cid and str(c.get("id")) != cid:
                continue
            lay = c.get("layout")
            if not isinstance(lay, dict):
                continue
            kfs = lay.get("keyframes")
            if not isinstance(kfs, list) or len(kfs) < 3:
                continue
            new, info = LS.simplify_keyframes(kfs, tol=tol)
            item = {
                "clip_id": str(c.get("id")),
                "track": str(tr.get("name") or ""),
                "before": len(kfs),
                "after": len(new),
                "removed": info.get("removed", 0),
                "merged": info.get("merged", 0),
                "note": info.get("note", ""),
                "equivalent": None,
                "max_diff": None,
            }
            before_total += len(kfs)
            if info.get("removed", 0) <= 0:
                item["equivalent"] = True
                out.append(item)
                after_total += len(kfs)
                continue
            if do_verify:
                eq, rep = LS.verify_equivalent(kfs, new,
                                               samples=samples)
                item["equivalent"] = bool(eq)
                item["max_diff"] = rep.get("max_diff")
                if not eq:
                    # ★ 不等价 -> **不写**。宁可不压，也不能改画面。
                    item["after"] = len(kfs)
                    item["removed"] = 0
                    item["note"] = ("★ 等价验证失败，已放弃压缩：%s"
                                    % (rep.get("error") or rep.get("max_diff")))
                    after_total += len(kfs)
                    out.append(item)
                    continue
            else:
                item["equivalent"] = None
            after_total += len(new)
            if not dry:
                lay["keyframes"] = new
                changed = True
            out.append(item)

    if not out:
        return False, ("没有可处理的片段%s（需要 >= 3 帧布局关键帧）"
                       % ("（clip_id=%s）" % cid if cid else "")), None

    if changed:
        with contextlib.suppress(Exception):
            wb.push_history()
        with contextlib.suppress(Exception):
            wb._after_edit()
        with contextlib.suppress(Exception):
            wb.timeline.refresh()

    saved = before_total - after_total
    bad = [x for x in out if x.get("equivalent") is False]
    _m = ("%s：%d 个片段，%d -> %d 帧（省 %d）"
          % ("预演" if dry else "已稀疏化", len(out),
             before_total, after_total, saved))
    if bad:
        _m += "；%d 个等价失败已跳过" % len(bad)
    return True, _m, {
        "clips": out,
        "count": len(out),
        "frames_before": before_total,
        "frames_after": after_total,
        "saved": saved,
        "dry_run": dry,
        "changed": changed,
        "equivalent_failed": len(bad),
    }

def _cmd_camera_move(wb, args):
    """一次性描述一次运镜运动：从 A 到 B，可同时平移+缩放，带缓动。

    ## 为什么需要它

    `camera.apply` 已经能接受 keyframes 数组，也能设缓动。但要让
    Agent/用户表达「从左边 0.8 倍、慢慢移到中间并推到 1.4 倍做特写」，
    得手写：

        {"keyframes": [
          {"duration": 0, "position": {"x": -200, "y": 0},
           "scale": {"x": 0.8, "y": 0.8}, "ease": "easeInOut"},
          {"duration": 1800, "position": {"x": 0, "y": 0},
           "scale": {"x": 1.4, "y": 1.4}}
        ]}

    本命令把它压成一句话。

    ## 参数

        target  "bg-main"（舞台/背景）| "fig-center" | "fig-left"
                | "fig-right" | "both"（默认）
        from    {x?, y?, scale?}   起点；缺省按 camera_path.DEFAULTS
        to      {x?, y?, scale?}   终点；至少给一个
        dur     毫秒（默认 1500，范围 100~20000）
        ease    缓动曲线（默认 "easeInOut"；传 "linear"/false 关闭）
        t       生效时刻（秒），默认当前播放头
        wait    兼容 camera.apply（本命令总是同步写，无实际作用）

    ## 三个都支持同时给 —— 这就是「边移边推」

        {"cmd":"camera.move","args":{
           "target":"fig-center",
           "from":{"x":-180,"y":30,"scale":0.9},
           "to":{"x":0,"y":-60,"scale":1.45},
           "dur":1800,"ease":"easeOutCubic"}}

    实测这个例子在 t=900ms 处采样得到 x=-90 / y=-15 / scale=1.175
    （三条通道同时按缓动插值，不是分段的）。

    ## 返回

        keyframes[]  生成的关键帧（便于调用方核对）
        command      实际下发给 camera.apply 的参数
        samples[]    起点/中点/终点三处采样（自证运动方向与幅度）
    """
    import camera_path as CP

    # ---- target ----
    target = str(args.get("target") or "both").strip()
    if target not in CP.VALID_TARGETS and target != "both":
        return False, ("target 只能是 %s 或 both（收到 %r）"
                       % ("/".join(CP.VALID_TARGETS), target)), None

    # ---- from / to ----
    def _pack(d, where):
        if d is None:
            return {"x": 0.0, "y": 0.0, "scale": 1.0}
        if not isinstance(d, dict):
            raise ValueError("%s 必须是对象 {x, y, scale}" % where)
        out = {"x": 0.0, "y": 0.0, "scale": 1.0}
        for k in ("x", "y", "scale"):
            if k in d and d[k] is not None:
                try:
                    out[k] = float(d[k])
                except (TypeError, ValueError):
                    raise ValueError("%s.%s 必须是数字" % (where, k))
        return out

    try:
        a = _pack(args.get("from"), "from")
        to_raw = args.get("to")
        if not isinstance(to_raw, dict) or not to_raw:
            return False, ("需要 to（至少给一个：x / y / scale），"
                           "如 {\"scale\":1.4} 或 {\"x\":120,\"scale\":1.2}"), None
        b = _pack(to_raw, "to")
    except ValueError as e:
        return False, str(e), None

    # to 至少要和 from 有一处不同，否则是空动作
    if (abs(a["x"] - b["x"]) < 1e-9 and abs(a["y"] - b["y"]) < 1e-9
            and abs(a["scale"] - b["scale"]) < 1e-9):
        return False, "from 与 to 完全相同，这是空动作", None

    # ---- 数值合理性 ----
    for name, v in (("from.scale", a["scale"]), ("to.scale", b["scale"])):
        if not (0.05 <= v <= 8.0):
            return False, ("%s 超出合理范围 0.05~8.0（收到 %r）"
                           % (name, v)), None
    for name, v in (("from.x", a["x"]), ("from.y", a["y"]),
                    ("to.x", b["x"]), ("to.y", b["y"])):
        if abs(v) > 5000:
            return False, ("%s 超出合理范围 ±5000 像素（收到 %r）"
                           % (name, v)), None

    # ---- dur ----
    try:
        dur = int(args.get("dur") if args.get("dur") is not None else 1500)
    except (TypeError, ValueError):
        return False, "dur 必须是整数（毫秒）", None
    if dur < 100 or dur > 20000:
        return False, "dur 必须在 100~20000 毫秒（收到 %r）" % (dur,), None

    # ---- ease ----
    ease = args.get("ease")
    if ease is None:
        ease = "easeInOut"
    if ease is False or str(ease).strip().lower() in ("", "none", "linear"):
        ease_n = ""
    else:
        try:
            import easing as EZ
            if not EZ.is_valid(ease):
                return False, ("ease %r 不认识。可用：%s"
                               % (ease, ", ".join(sorted(EZ.EASES.keys())))), None
            ease_n = EZ.norm(ease)
        except Exception as e:
            return False, "easing 模块不可用: %r" % (e,), None

    # ---- 组关键帧 ----
    kf0 = {"duration": 0,
           "position": {"x": round(a["x"], 3), "y": round(a["y"], 3)},
           "scale": {"x": round(a["scale"], 4),
                     "y": round(a["scale"], 4)}}
    if ease_n:
        kf0["ease"] = ease_n
    kf1 = {"duration": dur,
           "position": {"x": round(b["x"], 3), "y": round(b["y"], 3)},
           "scale": {"x": round(b["scale"], 4),
                     "y": round(b["scale"], 4)}}
    kfs = [kf0, kf1]

    # ---- 自证采样（起点/中点/终点）----
    samples = []
    with contextlib.suppress(Exception):
        for ms in (0, dur // 2, dur):
            st = CP.sample_at(kfs, ms)
            samples.append({
                "ms": ms,
                "x": round(float((st.get("position") or {}).get("x", 0)), 2),
                "y": round(float((st.get("position") or {}).get("y", 0)), 2),
                "scale": round(float((st.get("scale") or {}).get("x", 1)), 4),
            })

    # ---- 交给 camera.apply（不重复实现写工程逻辑）----
    sub = {"keyframes": kfs, "target": target}
    if args.get("t") is not None:
        sub["t"] = args.get("t")
    ok, msg, data = _HANDLERS["camera.apply"](wb, sub)
    if not ok:
        return False, "写下运镜失败：%s" % msg, None

    nd = dict(data or {}) if isinstance(data, dict) else {"inner": data}
    nd["camera_move"] = {
        "from": {k: round(v, 4) for k, v in a.items()},
        "to": {k: round(v, 4) for k, v in b.items()},
        "dur": dur, "ease": ease_n or "linear", "target": target,
    }
    nd["keyframes"] = kfs
    nd["samples"] = samples

    # 一句话说清「动了什么」
    _bits = []
    _dx = b["x"] - a["x"]
    _dy = b["y"] - a["y"]
    _ds = b["scale"] - a["scale"]
    if abs(_dx) > 1e-9:
        _bits.append("横移 %+g px" % round(_dx, 1))
    if abs(_dy) > 1e-9:
        _bits.append("纵移 %+g px" % round(_dy, 1))
    if abs(_ds) > 1e-9:
        _bits.append("缩放 %gx -> %gx" % (a["scale"], b["scale"]))
    return True, ("已加运镜（%s，%dms%s）：%s"
                  % (target, dur,
                     ("，" + ease_n) if ease_n else "",
                     "，".join(_bits))), nd

def _cmd_camera_apply(wb, args):
    """应用一段多段运镜（写 proj["effects"] 的 setTempAnimation）。

    ★ v3.11.18：支持缓动（速度曲线）—— 原来运镜在成片里是**匀速**的。

    args:
      preset: 模板名（缓慢推进/缓慢拉远/向左取景/…/恢复全部运镜）
      keyframes: 直接给关键帧数组（优先于 preset），形如
                 [{"duration":0,"scale":{"x":1,"y":1}},
                  {"duration":800,"scale":{"x":1.15,"y":1.15}}]
      target: "bg-main"（背景/整个舞台）| "fig-center"（立绘）| "both"
      t: 生效时刻（秒），默认当前播放头
      ease: 缓动曲线名（v3.11.18）
            固定曲线：linear / easeIn / easeOut / easeInOut /
                      backOut / bounceOut / elasticOut / …
            自定义：  "bezier(0.4,0,0.2,1)"（CSS 语法，可过冲）
      ease_all: true = 所有段同一曲线（默认 true）
      index: 只给第几段设缓动（配 ease 用，与 ease_all 互斥）

    返回 data 里带上生成的指令，便于 AI 校验。

    ## 为什么以前是匀速（一个被注释误导的 bug）

    `camera_path.sample_at` 的旧注释写着：
    「引擎 setTempAnimation 的 ease 由引擎负责，这里的采样只用于
      编辑器预览与校验，不需要实现缓动曲线」。

    **但视频导出没有引擎** —— `video_export.camera_at()` 直接调那个
    函数。所以成片里的运镜从头到尾都是线性插值。

    这条注释"看起来对"（WebGAL 引擎确实有 ease），但它假设了「本函数
    只服务预览」。一旦导出也走这条路，假设就破了。
    """
    import camera_path as CP
    import video_model as V  # noqa: F401
    target = str(args.get("target") or "both")
    t = args.get("t")
    try:
        t = float(t) if t is not None else float(getattr(wb, "_t", 0.0) or 0.0)
    except (TypeError, ValueError):
        t = float(getattr(wb, "_t", 0.0) or 0.0)

    kfs = args.get("keyframes")
    preset = str(args.get("preset") or "")
    # ★ v3.11.18：缓动（速度曲线）
    #
    # 之前运镜是**匀速**的 —— 原因在 camera_path.sample_at 的旧注释：
    # 「引擎 setTempAnimation 的 ease 由引擎负责」，但**视频导出没有引擎**，
    # 导出端直接调那个函数，所以成片里运镜一直是线性。
    # 现在 sample_at 认 ease，这里把 ease 写进每一帧。
    ease = args.get("ease")
    ease_all = args.get("ease_all")     # true = 所有段同一曲线
    if ease is not None:
        try:
            import easing as EZ
        except Exception:
            return False, "easing 模块不可用", None
        if not EZ.is_valid(ease):
            return False, ("未知缓动 %r。可用固定曲线: %s；或自定义 "
                           "bezier(x1,y1,x2,y2)"
                           % (ease, ", ".join(EZ.EASES.keys()))), None
        ease = EZ.norm(ease)

    def _with_ease(arr):
        """把 ease 写进关键帧（起点帧携带该段曲线）。"""
        if not ease:
            return arr
        out = [dict(k) for k in arr]
        # 最后一帧后面没有段，不需要 ease
        for k in out[:-1]:
            k["ease"] = ease
        if not ease_all and len(out) > 2 and args.get("index") is not None:
            # 只改指定段
            try:
                i = int(args.get("index"))
            except (TypeError, ValueError):
                i = -1
            for j, k in enumerate(out[:-1]):
                if j != i:
                    k.pop("ease", None)
        return out

    paths = []
    # target 归一：both=背景 + **全部立绘槽位**；bg-main 只写背景；
    # fig-* 只写对应槽位。
    #
    # ★ 2026-12-23 修「target=both 时侧位立绘收不到运镜」。
    #
    # 原来 both 只写 bg-main + fig-center 两个槽位。而立绘是**按自己
    # 的位置**解析槽位的（_fig_slot_of_track：x<0.4 -> fig-left，
    # x>0.6 -> fig-right）。于是站在左右的立绘 camera_at(slot=fig-left)
    # 永远返 None -> 它们**完全不随镜头移动**，而中间的立绘在动。
    # 实测：一条 target=both 的横移，FIG-左 / FIG-右 位移 = None。
    #
    # 现在 both 把 fig-center / fig-left / fig-right 都写上，三个槽位
    # 各自独立生效 —— 引擎语义一致（每个 fig-* 是一个图层）。
    if target in ("both", "", None):
        want_layers = ("stage", "fig")
        fig_targets = ("fig-center", "fig-left", "fig-right")
    elif str(target).startswith("bg"):
        want_layers = ("stage",)
        fig_targets = ()
    elif str(target) in ("fig-left", "fig-right"):
        want_layers = ("fig",)
        fig_targets = (str(target),)
    else:
        want_layers = ("fig",)
        fig_targets = ("fig-center",)
    _layers = [("stage", CP.TARGET_STAGE)]
    _layers += [("fig", t) for t in fig_targets]
    for layer, tgt in _layers:
        if layer not in want_layers: continue
        if isinstance(kfs, list) and kfs: use = CP.normalize_keys(kfs)
        elif preset: use = CP.template_keys(preset, layer)
        else: return False, "需要 preset 或 keyframes 之一", None
        if not use:
            return False, "找不到模板: %s（可用：%s）" % (
                preset, ", ".join(CP.TEMPLATE_NAMES)), None
        # ★ 缓动在这里注入（在 total_ms 判断之前，保持一致）
        use = _with_ease(use)
        if CP.total_ms(use) <= 0 and preset != "恢复全部运镜": continue
        paths.append({"level": layer, "target": tgt,
                      "cmd": CP.build_cmd(use, target=tgt),
                      "keyframes": use, "total_ms": CP.total_ms(use)})
    if not paths: return False, "这段运镜没有时长（全是瞬切），没有可应用的内容", None

    from PySide6.QtWidgets import QApplication
    wb._t = t
    effs = wb.proj.get("effects")
    if not isinstance(effs, list): effs = wb.proj["effects"] = []
    for p in paths:
        effs.append({"t": round(t, 3), "cmd": p["cmd"]})
    with contextlib.suppress(Exception): effs.sort(key=lambda x: float(x.get("t") or 0.0))
    wb.push_history()
    wb._after_edit()
    QApplication.processEvents()
    return True, "已应用运镜：%s（%.2fs，%d 条路径）%s" % (
        preset or "自定义关键帧", t, len(paths),
        ("，缓动 %s" % ease) if ease else ""), {
            "t": t, "ease": ease or None,
            "paths": [{"level": p["level"], "target": p["target"],
                       "cmd": p["cmd"], "total_ms": p["total_ms"],
                       "keyframes": p["keyframes"]}
                      for p in paths]}


def _cmd_light_apply(wb, args):
    """应用一条氛围光效预设（成对写 bg + fig 的 setTransform）。

    args:
      preset: 预设名（黄昏长影/烛火暖光/月夜银蓝/舞台双束聚光/…）
      t: 生效时刻，默认播放头
      layer: "both"（默认）| "bg" | "fig"
    """
    import light_effects as LE
    name = str(args.get("preset") or args.get("name") or "")
    p = LE.by_name(name)
    if not p:
        return False, "未知光效: %s（可用：%s）" % (
            name, ", ".join(LE.LIGHT_NAMES)), None
    try:
        _t = args.get("t")
        t = float(_t) if _t is not None else float(getattr(wb, "_t", 0.0) or 0.0)
    except (TypeError, ValueError):
        t = float(getattr(wb, "_t", 0.0) or 0.0)
    layer = str(args.get("layer") or "both")
    effs = wb.proj.get("effects")
    if not isinstance(effs, list): effs = wb.proj["effects"] = []
    cmds = []
    for lay, tgt in (("bg", "bg-main"), ("fig", "fig-center")):
        if layer != "both" and layer != lay: continue
        cmd = LE.to_transform_cmd(name, target=tgt)
        if cmd:
            cmds.append({"layer": lay, "target": tgt, "cmd": cmd})
            effs.append({"t": round(t, 3), "cmd": cmd})
    if not cmds: return False, "该预设没有可作用的层（target 不匹配）", None
    with contextlib.suppress(Exception): effs.sort(key=lambda x: float(x.get("t") or 0.0))
    wb._cur_light_name = name      # 供加投影时决定影子浓度
    wb.push_history()
    wb._after_edit()
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    return True, "已应用光效「%s」（%.2fs，%d 条）" % (name, t, len(cmds)), {
        "t": t, "preset": name, "cmds": [c["cmd"] for c in cmds],
        "limits": LE.LIMITS["unsupported"],
    }


def _cmd_light_list(wb, args):
    """列出可用的光效预设 + 能力边界（AI 选预设前应先查这个）。"""
    import light_effects as LE
    data = {
        "presets": [{"name": p["name"], "desc": p["desc"],
                     "target": p["target"], "note": p["note"]}
                    for p in LE.LIGHT_PRESETS],
        "supported": LE.LIMITS["supported"],
        "unsupported": LE.LIMITS["unsupported"],
        "reason": LE.LIMITS["reason"],
    }
    return True, "共 %d 条光效预设" % len(LE.LIGHT_PRESETS), data


def _cmd_shadow_add(wb, args):
    """给角色加地面投影（贴图实现，官方引擎真能渲染）。

    args:
      who: 角色名（对应 FIG-<角色> 轨）；不传则取第一条立绘
      concentration/softness/width_pct: 可选覆盖默认参数
    """
    import character_shadow as CS
    import video_model as V
    who = str(args.get("who") or "").strip()
    aid = getattr(wb, "_cur_aid", None)
    figs = []
    for tr in V._tracks_of(wb.proj, aid):
        if not isinstance(tr, dict) or tr.get("kind") != "video": continue
        nm = str(tr.get("name") or "")
        if not nm.upper().startswith("FIG"): continue
        ch = nm[4:].lstrip("-_")
        if who and ch != who: continue
        for c in (tr.get("clips") or []):
            figs.append((ch, tr, c))
    if not figs: return False, "没有找到立绘 clip（先 figure.add）", None
    ch, tr, c = figs[0]
    lay = V.layout_at(c)
    cur_light = getattr(wb, "_cur_light_name", None)
    conc = args.get("concentration")
    if conc is None: conc = CS.preset_concentration(cur_light) if cur_light else 0.38
    try:
        conc = float(conc)
    except (TypeError, ValueError):
        conc = 0.38
    soft = args.get("softness")
    try:
        soft = float(soft) if soft is not None else 0.55
    except (TypeError, ValueError):
        soft = 0.55
    s_layout = CS.place_shadow(lay, wb.proj.get("width", 1920),
                               wb.proj.get("height", 1080),
                               concentration=conc, softness=soft)
    import os as _os
    base = getattr(wb, "proj_dir", None) or _os.path.expanduser("~")
    png = CS.make_shadow_png(_os.path.join(base, "_shadow_%s.png"
                                          % (ch or "default")),
                             concentration=conc, softness=soft)
    sname = CS.shadow_track_name(ch)
    strack = None
    for t2 in V._tracks_of(wb.proj, aid):
        if isinstance(t2, dict) and str(t2.get("name")) == sname:
            strack = t2
            break
    created = False
    if strack is None:
        try:
            _ok, _msg, _tid = V.add_track(wb.proj, "video", sname, aid=aid)
            if _ok:
                for t2 in V._tracks_of(wb.proj, aid):
                    if isinstance(t2, dict) and str(t2.get("id")) == str(_tid):
                        strack = t2
                        break
                created = True
        except Exception:
            strack = None
    if strack is None: return False, "创建投影轨失败", None
    try:
        sc = V.new_clip(V.new_source("image", png),
                        float(c.get("start") or 0.0),
                        float(c.get("dur") or 5.0))
        sc["layout"] = dict(s_layout)
        strack.setdefault("clips", []).append(sc)
        trucks = wb.proj.get("tracks") or []
        if strack in trucks and tr in trucks:
            trucks.remove(strack)
            trucks.insert(trucks.index(tr), strack)
    except Exception as e:
        return False, "添加投影失败: %s" % e, None
    wb.push_history()
    with contextlib.suppress(Exception): wb.timeline.refresh()
    wb._after_edit()
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    return True, "已给「%s」加投影（浓度 %.0f%%）" % (ch, conc * 100), {
        "who": ch, "track": sname, "png": png,
        "concentration": conc, "softness": soft,
        "layout": s_layout, "track_created": created,
    }


def _cmd_shadow_remove(wb, args):
    """移除投影轨。args: who（只删这个角色）或不传（删全部 SHADOW-*）。"""
    who = str(args.get("who") or "").strip()
    want = ("SHADOW-%s" % who).upper() if who else "SHADOW-"
    tracks = wb.proj.get("tracks") or []
    keep, removed = [], []
    for t in tracks:
        nm = str(t.get("name") or "").upper()
        if nm.startswith(want): removed.append(t.get("name"))
        else: keep.append(t)
    if not removed: return True, "没有匹配的投影轨", {"removed": []}
    wb.proj["tracks"] = keep
    wb.push_history()
    with contextlib.suppress(Exception): wb.timeline.refresh()
    wb._after_edit()
    return True, "已移除 %d 条投影轨" % len(removed), {"removed": removed}


def _cmd_batch_run(wb, args):
    """执行一个批量脚本操作。

    args:
      action: fix_ids | add_next | auto_exit | retime
              | apply_filter | clear_filter
      scope:  apply_filter/clear_filter 用：all | fig | bg
      filter: apply_filter 用，参数字典；不传则用「当前滤镜」
      max_gap: add_next 用（默认 2.5 秒）
    """
    import batch_ops as BO
    action = str(args.get("action") or "")
    aid = getattr(wb, "_cur_aid", None)
    try:
        if action in ("apply_filter", "clear_filter"):
            scope = str(args.get("scope") or "all")
            which = scope if scope in ("all", "fig", "bg") else "all"
            filt = None
            if action == "apply_filter":
                filt = args.get("filter")
                if not isinstance(filt, dict) or not filt:
                    filt = getattr(wb, "_cur_filter_preset", None)
                if not filt:
                    return False, ("没有可用的滤镜参数：传 filter={...}，"
                                   "或先在滤镜页选一个"), None
            newp, st = BO.apply_filter_batch(wb.proj, filt, which=which,
                                             aid=aid)
            msg = ("%s %d 个片段" % ("套用滤镜到" if filt else "清除滤镜",
                                     st["updated"]))
        elif action == "fix_ids":
            newp, st = BO.fix_ids(wb.proj, aid=aid)
            msg = "补全 %d 个 clip id、%d 个轨道 id" % (
                st["clips_fixed"], st["tracks_fixed"])
        elif action == "add_next":
            kw = {}
            if args.get("max_gap") is not None:
                with contextlib.suppress((TypeError, ValueError)):
                    kw["max_gap"] = float(args["max_gap"])
            newp, st = BO.add_next_to_dialogue(wb.proj, aid=aid, **kw)
            msg = "为 %d 句连续台词加上 -next" % st["updated"]
        elif action == "auto_exit":
            newp, st = BO.auto_exit_figures(wb.proj, aid=aid)
            msg = "收尾 %d 条立绘轨（%d 个 clip）" % (
                st["tracks_touched"], st["clips_trimmed"])
        elif action == "retime":
            kw = {}
            for k in ("chars_per_sec", "min_dur", "keep_longer"):
                if args.get(k) is not None: kw[k] = args[k]
            newp, st = BO.retime_dialogue(wb.proj, aid=aid, **kw)
            msg = "按字数调整 %d 句台词时长" % st["updated"]
        else:
            return False, ("未知 action: %s（可用：fix_ids / add_next / "
                           "auto_exit / retime / apply_filter / clear_filter）"
                           % action), None
    except Exception as e:
        return False, "批处理异常: %s: %s" % (type(e).__name__, e), None

    changed = any((st or {}).values())
    if changed:
        wb.proj = newp
        wb.push_history()
        with contextlib.suppress(Exception): wb.timeline.refresh()
        wb._after_edit()
        from PySide6.QtWidgets import QApplication
        QApplication.processEvents()
    return True, msg + ("" if changed else "（无改动）"), {
        "action": action, "stats": st, "changed": changed,
    }


def _cmd_track_add(wb, args):
    """新建轨道。args: kind=video|audio, name, act(aid 可选)。"""
    V = _vm()
    kind = str(args.get("kind") or "video")
    if kind not in ("video", "audio"): return False, "kind 只能是 video/audio", None
    name = str(args.get("name") or ("%s轨" % kind))
    aid = args.get("act") or getattr(wb, "_cur_aid", None)
    ok, msg, tid = V.add_track(wb.proj, kind, name, aid=aid)
    if not ok: return False, msg, None
    wb.push_history()
    wb._after_edit()
    return True, "已建轨 %s（%s）" % (name, tid), {"track_id": tid, "name": name}


def _cmd_dialogue_edit(wb, args):
    """dialogue.edit{index, text?, who?, t?, dur?, voice_mute?} -> 编辑已有台词。"""
    V = _vm()
    aid = getattr(wb, "_cur_aid", None)
    view = V.act_view(wb.proj, aid)
    dl = view.get("dialogue")
    if not isinstance(dl, list):
        return False, "工程没有台词表", None
    try:
        idx = int(args.get("index"))
    except (TypeError, ValueError):
        return False, "需要整数 index", None
    if not (0 <= idx < len(dl)):
        return False, "index 越界（共 %d 条）" % len(dl), None
    it = dl[idx]
    if not isinstance(it, dict):
        return False, "dialogue[%d] 不是对象" % idx, None
    changed = []
    if "text" in args and args["text"] is not None:
        it["text"] = str(args["text"])
        changed.append("text")
    if "who" in args and args["who"] is not None:
        it["who"] = str(args["who"])
        changed.append("who")
    if "t" in args and args["t"] is not None:
        try:
            it["t"] = round(max(0.0, float(args["t"])), 3)
            changed.append("t")
        except (TypeError, ValueError):
            return False, "t 必须是数字", None
    if "dur" in args and args["dur"] is not None:
        try:
            it["dur"] = round(max(0.0, float(args["dur"])), 3)
            changed.append("dur")
        except (TypeError, ValueError):
            return False, "dur 必须是数字", None
    if "voice_mute" in args and args["voice_mute"] is not None:
        ok_m, msg_m = V.voice_set_mute(wb.proj, idx, bool(args["voice_mute"]), aid)
        if not ok_m:
            return False, msg_m, None
        changed.append("voice.mute")
    if not changed:
        return False, "没有提供任何要修改的字段", None
    with contextlib.suppress(Exception):
        wb.push_history()
    with contextlib.suppress(Exception):
        wb._after_edit()
    with contextlib.suppress(Exception):
        wb.render_frame(wb._t)
    return True, "已修改 dialogue[%d]（%s）" % (idx, ", ".join(changed)), {
        "index": idx,
        "entry": dict(it),
    }


def _cmd_dialogue_remove(wb, args):
    """dialogue.remove{index} -> 删除指定下标的台词。"""
    V = _vm()
    aid = getattr(wb, "_cur_aid", None)
    view = V.act_view(wb.proj, aid)
    dl = view.get("dialogue")
    if not isinstance(dl, list):
        return False, "工程没有台词表", None
    try:
        idx = int(args.get("index"))
    except (TypeError, ValueError):
        return False, "需要整数 index", None
    if not (0 <= idx < len(dl)):
        return False, "index 越界（共 %d 条）" % len(dl), None
    removed = dl.pop(idx)
    with contextlib.suppress(Exception):
        wb.push_history()
    with contextlib.suppress(Exception):
        wb._after_edit()
    with contextlib.suppress(Exception):
        wb.render_frame(wb._t)
    return True, "已删除 dialogue[%d]" % idx, {"index": idx, "removed": removed}


def _cmd_effects_list(wb, args):
    """effects.list{kind?, target?, from_sec?, to_sec?, limit?} -> 查询 effects 列表。"""
    import re as _re
    V = _vm()
    aid = getattr(wb, "_cur_aid", None)
    effects = list(V.act_view(wb.proj, aid).get("effects") or [])
    want_kind = str(args.get("kind") or "").strip().lower()
    want_tgt = str(args.get("target") or "").strip().lower()
    f0 = args.get("from_sec")
    f1 = args.get("to_sec")
    try:
        t_lo = float(f0) if f0 is not None else None
        t_hi = float(f1) if f1 is not None else None
    except (TypeError, ValueError):
        return False, "from_sec/to_sec 必须是数字", None
    try:
        limit = int(args.get("limit") or 0)
    except (TypeError, ValueError):
        limit = 0
    rows = []
    for idx, ef in enumerate(effects):
        if not isinstance(ef, dict):
            continue
        cmd = str(ef.get("cmd") or "")
        et = float(ef.get("t") or 0.0)
        head = cmd.split(":", 1)[0].strip() if ":" in cmd else cmd[:20]
        tm = _re.search(r"-target=(\S+?)(?:\s|;|$)", cmd)
        tgt = tm.group(1) if tm else ""
        if want_kind and want_kind not in head.lower():
            continue
        if want_tgt and want_tgt != tgt.lower():
            continue
        if t_lo is not None and et < t_lo - 1e-6:
            continue
        if t_hi is not None and et > t_hi + 1e-6:
            continue
        rows.append({"index": idx, "t": round(et, 3), "kind": head, "target": tgt, "cmd": cmd})
    total_matched = len(rows)
    if limit > 0:
        rows = rows[:limit]
    return True, "共 %d 条 effects（命中 %d 条）" % (len(effects), total_matched), {
        "total": len(effects),
        "matched": total_matched,
        "items": rows,
    }


def _cmd_effects_remove(wb, args):
    """effects.remove{index? | indices? | kind?, target?, from_sec?, to_sec?} -> 精准删除特效。"""
    import re as _re
    V = _vm()
    aid = getattr(wb, "_cur_aid", None)
    view = V.act_view(wb.proj, aid)
    effects = view.get("effects")
    if not isinstance(effects, list):
        return False, "工程没有 effects", None
    del_idxs = set()
    if args.get("index") is not None:
        try:
            idx = int(args["index"])
        except (TypeError, ValueError):
            return False, "index 必须是整数", None
        if not (0 <= idx < len(effects)):
            return False, "index 越界（共 %d 条）" % len(effects), None
        del_idxs.add(idx)
    elif args.get("indices") is not None:
        raw = args["indices"]
        if not isinstance(raw, list):
            return False, "indices 必须是整数数组", None
        for r in raw:
            try:
                ii = int(r)
            except (TypeError, ValueError):
                return False, "indices 项必须是整数", None
            if 0 <= ii < len(effects):
                del_idxs.add(ii)
    else:
        want_kind = str(args.get("kind") or "").strip().lower()
        want_tgt = str(args.get("target") or "").strip().lower()
        f0 = args.get("from_sec")
        f1 = args.get("to_sec")
        if not want_kind and not want_tgt and f0 is None and f1 is None:
            return False, "必须指定 index、indices，或至少一个筛选条件（kind/target/from_sec/to_sec）", None
        try:
            t_lo = float(f0) if f0 is not None else None
            t_hi = float(f1) if f1 is not None else None
        except (TypeError, ValueError):
            return False, "from_sec/to_sec 必须是数字", None
        for idx, ef in enumerate(effects):
            if not isinstance(ef, dict):
                continue
            cmd = str(ef.get("cmd") or "")
            et = float(ef.get("t") or 0.0)
            head = cmd.split(":", 1)[0].strip() if ":" in cmd else cmd[:20]
            tm = _re.search(r"-target=(\S+?)(?:\s|;|$)", cmd)
            tgt = tm.group(1) if tm else ""
            if want_kind and want_kind not in head.lower():
                continue
            if want_tgt and want_tgt != tgt.lower():
                continue
            if t_lo is not None and et < t_lo - 1e-6:
                continue
            if t_hi is not None and et > t_hi + 1e-6:
                continue
            del_idxs.add(idx)
    if not del_idxs:
        return True, "未匹配到要删除的特效", {"removed": 0, "remaining": len(effects)}
    view["effects"] = [ef for i, ef in enumerate(effects) if i not in del_idxs]
    with contextlib.suppress(Exception):
        wb.push_history()
    with contextlib.suppress(Exception):
        wb._refresh_fx_panel()
    with contextlib.suppress(Exception):
        wb._after_edit()
    with contextlib.suppress(Exception):
        wb.render_frame(wb._t)
    return True, "已删除 %d 条特效（剩余 %d 条）" % (len(del_idxs), len(view["effects"])), {
        "removed": len(del_idxs),
        "remaining": len(view["effects"]),
    }


def _cmd_track_move(wb, args):
    """track.move{track, delta? | to_index?} -> 调整轨道叠放顺序（靠前=底层）。"""
    V = _vm()
    aid = getattr(wb, "_cur_aid", None)
    want = str(args.get("track") or "").strip()
    if not want:
        return False, "需要 track（轨道 id 或名称）", None
    tracks = V._tracks_of(wb.proj, aid)
    tid = None
    for tr in tracks:
        if tr.get("id") == want or tr.get("name") == want:
            tid = tr.get("id")
            break
    if not tid:
        return False, "找不到轨道: %s" % want, None
    ok, msg, new_i = V.move_track(
        wb.proj, tid,
        delta=args.get("delta"),
        to_index=args.get("to_index"),
        aid=aid,
    )
    if not ok:
        return False, msg, None
    with contextlib.suppress(Exception):
        wb.push_history()
    with contextlib.suppress(Exception):
        wb._after_edit()
    with contextlib.suppress(Exception):
        wb.timeline.refresh()
    with contextlib.suppress(Exception):
        wb.render_frame(wb._t)
    order = [t.get("name") or t.get("id") for t in V._tracks_of(wb.proj, aid)]
    return True, msg, {"track_id": tid, "new_index": new_i, "order": order}


def _cmd_track_list(wb, args):
    """列出当前幕的轨道与 clip（AI 编排前先查）。"""
    V = _vm()
    aid = getattr(wb, "_cur_aid", None)
    out = []
    for tr in V._tracks_of(wb.proj, aid):
        if not isinstance(tr, dict): continue
        clips = []
        for c in (tr.get("clips") or []):
            if not isinstance(c, dict): continue
            src = c.get("source") or {}
            clips.append({
                "id": c.get("id"), "start": c.get("start"),
                "dur": c.get("dur"), "src_in": c.get("src_in"),
                "kind": src.get("kind"),
                "path": src.get("path"),
                "motion": c.get("motion"),
                "expression": c.get("expression"),
                "filter": c.get("filter"),
                "layout": c.get("layout"),
            })
        out.append({"id": tr.get("id"), "name": tr.get("name"),
                    "kind": tr.get("kind"), "hidden": tr.get("hidden"),
                    "clips": clips})
    return True, "共 %d 条轨道" % len(out), {"tracks": out,
                                        "duration": V.project_duration(wb.proj)}


def _cmd_clip_add(wb, args):
    """往轨道加 clip。

    args: track(name 或 id)、path、start、dur、src_in、kind(image/video/audio/puppet)
    不传 track 时按素材类型自动选（image/video -> 视频轨，audio -> 音频轨）。
    """
    V = _vm()
    import os as _os
    path = str(args.get("path") or "")
    if not path or not _os.path.exists(path): return False, "素材不存在: %s" % path, None
    kind = str(args.get("kind") or "")
    if not kind:
        ext = _os.path.splitext(path)[1].lower()
        if ext in (".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac"): kind = "audio"
        elif ext in (".mp4", ".mov", ".avi", ".mkv", ".webm"): kind = "video"
        elif _os.path.isdir(path): kind = "puppet"
        else: kind = "image"
    aid = getattr(wb, "_cur_aid", None)
    want = str(args.get("track") or "")
    tr = None
    for t in V._tracks_of(wb.proj, aid):
        if not isinstance(t, dict): continue
        if want and (str(t.get("id")) == want or str(t.get("name")) == want):
            tr = t
            break
    if tr is None and want: return False, "找不到轨道: %s" % want, None
    if tr is None:
        # 自动选：音频找 audio 轨，其余找第一条 video 轨，都没有就建
        need_kind = "audio" if kind == "audio" else "video"
        for t in V._tracks_of(wb.proj, aid):
            if isinstance(t, dict) and t.get("kind") == need_kind:
                tr = t
                break
        if tr is None:
            ok, msg, tid = V.add_track(wb.proj, need_kind,
                                       "%s轨" % ("音频" if need_kind == "audio"
                                                else "视频"), aid=aid)
            if not ok: return False, "建轨失败: %s" % msg, None
            for t in V._tracks_of(wb.proj, aid):
                if isinstance(t, dict) and str(t.get("id")) == str(tid):
                    tr = t
                    break
    if tr is None: return False, "无法确定目标轨道", None
    try:
        src = V.new_source(kind, path)
        start = float(args.get("start") or 0.0)
        dur = args.get("dur")
        if dur is None: dur = float(src.get("src_dur") or 0.0) or 5.0
        dur = float(dur)
        c = V.new_clip(src, start, dur, src_in=float(args.get("src_in") or 0.0))
        # 布局：两种给法并存 —— ①整个 dict ②散着的 x/y/scale/rot
        # ①优先（dict 里的值直接覆盖），②作为 dict 缺省项补充。
        # **scale 在两条路上都生效**（原来只有②生效，两条路语义不一致，
        # 调用方会以为「传了就管用」）。
        lay = args.get("layout")
        c["layout"] = dict(c.get("layout") or {})
        if isinstance(lay, dict):
            c["layout"].update(lay)
        for k in ("x", "y", "scale", "rot"):
            v = args.get(k)
            if v is not None:
                c["layout"][k] = float(v)
        tr.setdefault("clips", []).append(c)
    except Exception as e:
        return False, "添加 clip 失败: %s: %s" % (type(e).__name__, e), None
    wb.push_history()
    wb._after_edit()
    return True, "已加 clip（%s %.2f~%.2fs）" % (kind, start, start + dur), {
        "clip_id": c.get("id"), "track": tr.get("name"),
        "start": start, "dur": dur,
    }


def _find_clip_checked(wb, cid, track_hint=None):
    """按 id 找 clip；找不到或有歧义时给出可行动的提示。

    **为什么要 track_hint**：clip id 只在「应该」全工程唯一，但导入的旧
    工程/手写的工程常有重复（batch fix_ids 就是修这个的）。重复时
    find_clip 只返回第一个，改到错误的轨上会静默失效——测试 B7/B8
    就是这么暴露的：move/trim 都报成功，但目标 clip 没变。
    传 track（名字或 id）可消歧。
    """
    V = _vm()
    aid = getattr(wb, "_cur_aid", None)
    hits = []
    for tr in V._tracks_of(wb.proj, aid):
        if not isinstance(tr, dict): continue
        for c in (tr.get("clips") or []):
            if isinstance(c, dict) and str(c.get("id")) == str(cid):
                hits.append((tr, c))
    if not hits: return None, None, "找不到 clip: %s" % cid
    if track_hint:
        want = str(track_hint)
        hits = [(t, c) for t, c in hits
                if str(t.get("id")) == want or str(t.get("name")) == want]
        if not hits: return None, None, "在轨道 %s 上找不到 clip %s" % (track_hint, cid)
    if len(hits) > 1:
        names = [t.get("name") for t, _ in hits]
        return None, None, ("clip id %s 在多个轨道重复（%s）——"
                            "请用 track 参数指定，或先跑 batch.run "
                            "action=fix_ids" % (cid, "、".join(str(n) for n in names)))
    return hits[0][0], hits[0][1], ""


def _cmd_clip_move(wb, args):
    """移动 clip。args: id, start（可选 delta 秒）, track（消歧）。"""
    cid = str(args.get("id") or "")
    if not cid: return False, "缺少 id", None
    tr, c, err = _find_clip_checked(wb, cid, args.get("track"))
    if c is None: return False, err, None
    if args.get("start") is not None: c["start"] = max(0.0, float(args["start"]))
    elif args.get("delta") is not None:
        c["start"] = max(0.0, float(c.get("start") or 0) + float(args["delta"]))
    else: return False, "需要 start 或 delta", None
    wb.push_history()
    wb._after_edit()
    return True, "已移动 clip 到 %.2fs（轨 %s）" % (c["start"], tr.get("name")), {
        "start": c["start"], "track": tr.get("name")}


def _cmd_clip_trim(wb, args):
    """裁剪 clip。args: id, dur / src_in, track（消歧）。"""
    cid = str(args.get("id") or "")
    tr, c, err = _find_clip_checked(wb, cid, args.get("track"))
    if c is None: return False, err, None
    if args.get("dur") is not None:
        d = float(args["dur"])
        if d <= 0: return False, "dur 必须 > 0", None
        c["dur"] = d
    if args.get("src_in") is not None: c["src_in"] = max(0.0, float(args["src_in"]))
    wb.push_history()
    wb._after_edit()
    return True, "已调整 clip（dur=%.2f src_in=%.2f，轨 %s）" % (
        c.get("dur") or 0, c.get("src_in") or 0, tr.get("name")), {
            "dur": c.get("dur"), "src_in": c.get("src_in"),
            "track": tr.get("name")}


def _cmd_clip_remove(wb, args):
    """删除 clip。args: id, track（消歧）。"""
    cid = str(args.get("id") or "")
    tr, c, err = _find_clip_checked(wb, cid, args.get("track"))
    if c is None: return False, err, None
    try:
        tr["clips"].remove(c)
    except ValueError:
        return False, "删除失败（不在该轨）", None
    wb.push_history()
    wb._after_edit()
    return True, "已删除 clip %s（轨 %s）" % (cid, tr.get("name")), {"id": cid}


def _cmd_clip_rapidcut(wb, args):
    """clip.rapidcut -> 把一个片段按指定节奏切成多段（批量快切）。

    ★ v3.11.13：参考片高潮段 24 个镜头、平均 0.603s、最短 6 帧。
    手工切 24 刀极麻烦，而 `clip.split` 一次只能切一刀、切完 id 会变。

    args（四种给法，一次只用一种）:
      durations  [number]  每段时长（秒）。最后一段吃剩余部分
      frames     [int]     每段帧数（按工程 fps 换算成秒）
      count      int       均分成 N 段
      span       [s0, s1]  可选：只在片段的这个区间内切（缺省 = 整段）

    返回 data: {clip_id, cuts:[秒], segments:[{id,start,dur}], fps, note}

    ## 实现要点

    **倒序切分** —— 正序切第一刀后右段起点变了，后续切点全要重算；
    倒序切则所有切点坐标始终有效。这是本命令与「连续调 24 次 split」
    最本质的区别。
    """
    V = _vm()
    cid = str(args.get("clip_id") or args.get("id") or "").strip()
    tr, c, err = _find_clip_checked(wb, cid, args.get("track"))
    if c is None:
        return False, err, None

    try:
        s0 = float(c.get("start") or 0.0)
        d0 = float(c.get("dur") or 0.0)
    except (TypeError, ValueError):
        return False, "片段起止时间非法", None
    if d0 <= 0.05:
        return False, "片段太短（%.3fs），无法快切" % d0, None

    try:
        fps = float(wb.proj.get("fps") or 30.0)
    except (TypeError, ValueError):
        fps = 30.0
    if fps <= 0:
        fps = 30.0

    # ---- 切分区间 ----
    span = args.get("span")
    lo, hi = s0, s0 + d0
    if isinstance(span, (list, tuple)) and len(span) >= 2:
        try:
            a, b = float(span[0]), float(span[1])
        except (TypeError, ValueError):
            return False, "span 必须是两个数字", None
        # 允许给绝对时刻或片段内相对秒（都 <= 片段时长时按相对）
        if a < s0 or b > s0 + d0:
            a, b = s0 + a, s0 + b
        lo = max(s0, min(a, b))
        hi = min(s0 + d0, max(a, b))
    total = hi - lo
    if total <= 0.05:
        return False, "切分区间太短（%.3f ~ %.3f）" % (lo, hi), None

    # ---- 算出每段时长 ----
    note = ""
    seg_durs = []
    if args.get("durations") is not None:
        raw = args.get("durations")
        if not isinstance(raw, (list, tuple)) or not raw:
            return False, "durations 必须是非空数组", None
        try:
            seg_durs = [float(x) for x in raw]
        except (TypeError, ValueError):
            return False, "durations 里必须都是数字", None
        if any(x <= 0 for x in seg_durs):
            return False, "durations 里有 <=0 的值", None
    elif args.get("frames") is not None:
        raw = args.get("frames")
        if not isinstance(raw, (list, tuple)) or not raw:
            return False, "frames 必须是非空数组", None
        try:
            seg_durs = [float(x) / fps for x in raw]
        except (TypeError, ValueError):
            return False, "frames 里必须都是数字", None
        if any(x <= 0 for x in seg_durs):
            return False, "frames 里有 <=0 的值", None
        note = "按 %gfps 换算" % fps
    elif args.get("count") is not None:
        try:
            n = int(args.get("count"))
        except (TypeError, ValueError):
            return False, "count 必须是整数", None
        if n < 2 or n > 240:
            return False, "count 必须在 2~240（收到 %d）" % n, None
        seg_durs = [total / n] * n
        note = "均分 %d 段" % n
    else:
        return False, ("需要 durations / frames / count 之一"), None

    # 时长和与区间的差
    ssum = sum(seg_durs)
    if ssum > total + 1e-6:
        # 截断到区间末尾
        acc = 0.0
        cut = []
        for x in seg_durs:
            if acc + x >= total - 1e-6:
                cut.append(total - acc)
                break
            cut.append(x)
            acc += x
        seg_durs = [x for x in cut if x > 1e-6]
        note = (note + "；" if note else "") + \
            "时长和 %.3fs 超过区间 %.3fs，已截断" % (ssum, total)
    elif ssum < total - 1e-6:
        seg_durs.append(total - ssum)
        note = (note + "；" if note else "") + \
            "末段补齐剩余 %.3fs" % (total - ssum)

    if len(seg_durs) < 2:
        return False, "切完只剩 1 段（时长给得太大）", None
    # 每段至少 2 帧，否则肉眼看不到
    min_dur = 2.0 / fps
    too_short = [x for x in seg_durs if x < min_dur - 1e-6]
    if too_short:
        return False, ("有 %d 段短于 2 帧（%.3fs），快切没有意义；"
                       "最小 %.3fs" % (len(too_short), min_dur, min(seg_durs))), None

    # ---- 算切点（绝对时刻，不含两头）----
    cuts = []
    acc = lo
    for x in seg_durs[:-1]:
        acc += x
        if lo + 0.02 < acc < hi - 0.02:
            cuts.append(round(acc, 4))
    if not cuts:
        return False, "没算出有效切点（区间太短）", None

    # ---- 先统一修 id（只做一次，避免每次 split 重定位）----
    tr_name = str(tr.get("name") or "")
    with contextlib.suppress(Exception):
        import batch_ops as _BO
        _newp, _st = _BO.fix_ids(wb.proj)
        if any((_st or {}).values()):
            wb.proj = _newp
            c = None
            for _t in V._tracks_of(wb.proj, getattr(wb, "_cur_aid", None)):
                if not isinstance(_t, dict):
                    continue
                if str(_t.get("name")) != tr_name:
                    continue
                for _c in (_t.get("clips") or []):
                    if not isinstance(_c, dict):
                        continue
                    if abs(float(_c.get("start") or 0) - s0) < 1e-6:
                        tr, c = _t, _c
                        break
                if c is not None:
                    break
    if c is None:
        return False, "切分前重新定位失败（工程结构已变）", None

    # ---- ★ 倒序切分 ----
    cur_id = str(c.get("id"))
    done = []
    for t in sorted(cuts, reverse=True):
        try:
            r = V.split_clip(wb.proj, cur_id, t)
        except Exception as e:
            return False, ("切分失败于 %.2fs: %s: %s"
                           % (t, type(e).__name__, e)), None
        if isinstance(r, tuple) and len(r) >= 3:
            ok, msg, right_id = r[0], r[1], (r[2] if len(r) > 2 else None)
        elif isinstance(r, tuple) and len(r) == 2:
            ok, msg, right_id = r[0], r[1], None
        else:
            ok, msg, right_id = bool(r), "已切分", None
        if not ok:
            return False, "切分失败于 %.2fs: %s" % (t, msg), None
        done.append(t)
        # 继续切左半段（倒序时左半段是下一次的目标）
        if right_id:
            # 确认 cur_id 仍是左半段（split_clip 保留原 id 给左段）
            pass

    with contextlib.suppress(Exception):
        wb.push_history()
    with contextlib.suppress(Exception):
        wb.timeline.refresh()
    with contextlib.suppress(Exception):
        wb._after_edit()

    # ---- 回读实际分段 ----
    segs = []
    with contextlib.suppress(Exception):
        for tc in V._tracks_of(wb.proj, getattr(wb, "_cur_aid", None)):
            if not isinstance(tc, dict):
                continue
            if str(tc.get("name")) != tr_name:
                continue
            for cc in (tc.get("clips") or []):
                if not isinstance(cc, dict):
                    continue
                cs = float(cc.get("start") or 0)
                cd = float(cc.get("dur") or 0)
                if cs >= lo - 0.01 and cs + cd <= hi + 0.02:
                    segs.append({"id": cc.get("id"),
                                 "start": round(cs, 3),
                                 "dur": round(cd, 3)})
            break
    segs.sort(key=lambda x: x["start"])

    msg = "已切成 %d 段（%d 刀）" % (len(seg_durs), len(done))
    if note:
        msg += "；" + note
    return True, msg, {
        "clip_id": c.get("id"),
        "cuts": done,
        "segments": segs,
        "count": len(segs) or len(seg_durs),
        "fps": fps,
        "span": [round(lo, 3), round(hi, 3)],
        "durations": [round(x, 3) for x in seg_durs],
        "note": note,
    }


def _cmd_clip_split(wb, args):
    """在 t 处切分 clip。args: id, t, track（消歧）。"""
    cid = str(args.get("id") or "")
    tr, c, err = _find_clip_checked(wb, cid, args.get("track"))
    if c is None: return False, err, None
    t = float(args.get("t") or 0.0)
    s0 = float(c.get("start") or 0)
    d0 = float(c.get("dur") or 0)
    tr_name = str(tr.get("name") or "")
    if not (s0 + 0.05 < t < s0 + d0 - 0.05):
        return False, "切点不在 clip 内部（%.2f 不在 %.2f~%.2f）" % (
            t, s0, s0 + d0), None
    V = _vm()
    # **split_clip 内部自己调 find_clip(proj, id)**，会绕过本层的 track
    # 消歧——重复 id 时切的是别的轨上那个。所以：
    #   ① 先跑 fix_ids 把 id 修唯一（返回新 proj，引用全变）
    #   ② 用 (轨名, start) 在新 proj 里重新定位目标 clip
    # 否则会出现「报成功但目标 clip 没变」（测试 B9 踩到）。
    with contextlib.suppress(Exception):
        import batch_ops as _BO
        _newp, _st = _BO.fix_ids(wb.proj)
        if any((_st or {}).values()):
            wb.proj = _newp
            tr = c = None
            for _t in V._tracks_of(wb.proj, getattr(wb, "_cur_aid", None)):
                if not isinstance(_t, dict) or \
                        str(_t.get("name")) != str(tr_name):
                    continue
                for _c in (_t.get("clips") or []):
                    if isinstance(_c, dict) and \
                            abs(float(_c.get("start") or 0) - s0) < 1e-6:
                        tr, c = _t, _c
                        break
                if c is not None: break
    if c is None: return False, "切分前重新定位失败（工程结构已变）", None
    cid2 = str(c.get("id"))
    try:
        # split_clip 返回 (ok, msg, 右段id) —— 3 元组，不是 2 元组
        r = V.split_clip(wb.proj, cid2, t)
        if isinstance(r, tuple) and len(r) >= 3: ok, msg = r[0], r[1]
        elif isinstance(r, tuple) and len(r) == 2: ok, msg = r
        else: ok, msg = bool(r), "已切分"
    except Exception as e:
        return False, "切分失败: %s: %s" % (type(e).__name__, e), None
    if not ok: return False, msg, None
    wb.push_history()
    wb._after_edit()
    return True, "已在 %.2fs 切分" % t, {"t": t, "detail": str(msg)}


def _cmd_filter_get(wb, args):
    """读单个 clip 的滤镜参数。args: clip_id?

    v3.11.1 新增。为什么需要：
      `film.filter` 只能「套预设」，调用方无法知道**当前这个 clip 到底
      有什么滤镜参数**，也没法做增量修改（改一个键、其余保持）。
      以前要读只能先 `state.get` 再自己从 tracks 里翻 clip。

    返回里带 `params`（原始参数，无滤镜时为 null）与 `keys`（便于判断）。
    """
    import video_model as V
    c = None
    cid = str(args.get("clip_id") or "").strip()
    if cid:
        _tr, c = V.find_clip(wb.proj, cid)
        if not isinstance(c, dict):
            return False, "找不到 clip: %s" % cid, None
    else:
        # 没给就用当前选中
        sid = getattr(wb, "_sel_clip", None)
        if sid:
            _tr, c = V.find_clip(wb.proj, sid)
        if not isinstance(c, dict):
            return False, "需要 clip_id（或先选中一个 clip）", None
    f = (c or {}).get("filter")
    f = dict(f) if isinstance(f, dict) else None
    return True, ("有滤镜（%d 个键）" % len(f)) if f else "该 clip 无滤镜", {
        "clip_id": c.get("id"),
        "params": f,
        "keys": sorted(f.keys()) if f else [],
    }


def _cmd_filter_keyframe(wb, args):
    """filter.keyframe{clip_id, t?, params?, remove?} -> 增/改/删单个滤镜关键帧。

    ★ v3.11.10：镜内滤镜渐变（参考片实测有 5 段镜头内部的明度渐变，
    这是之前做不了的手法）。

    args:
      clip_id   必填
      t         可选，**clip 内相对**时刻（秒）。缺省 = 当前播放头
      params    可选，这一帧的整组滤镜参数 dict。remove 时忽略
      remove    true -> 删除该处的关键帧

    数据形状：`clip["filter_keyframes"] = [{"t":毫秒, "v":{参数}}, ...]`。
    语义：**值在两个关键帧之间逐键插值**（缺的键用相邻帧补齐，
    布尔键按 p<0.5 取前半帧）。≥2 帧才生效；有关键帧时忽略静态
    `clip["filter"]`。

    与 `filter.set` 的分工：
      · `filter.set`       改静态值（整段一个滤镜）
      · `filter.keyframe`  改某一时刻的值（做渐变）
    """
    V = _vm()
    c, err = _clip_of(wb, args)
    if c is None:
        return False, err, None
    try:
        dur = float(c.get("dur") or 0.0)
        st = float(c.get("start") or 0.0)
    except (TypeError, ValueError):
        return False, "片段时长非法", None
    if dur <= 0:
        return False, "片段时长为 0", None

    # t：缺省取播放头（相对 clip）
    if args.get("t") is not None:
        try:
            tl = float(args.get("t"))
        except (TypeError, ValueError):
            return False, "t 非法", None
    else:
        try:
            tl = float(getattr(wb, "_t", 0.0)) - st
        except (TypeError, ValueError):
            return False, "无法取播放头时刻", None
    if tl < -1e-6 or tl > dur + 1e-6:
        return False, ("t=%.3f 超出片段范围 0~%.3f 秒" % (tl, dur)), None
    tl = max(0.0, min(dur, tl))

    if args.get("remove"):
        ok, msg = V.remove_filter_keyframe(c, tl * 1000.0)
        if not ok:
            return False, msg, None
        _refresh(wb)
        return True, msg, {"clip_id": c.get("id"),
                           "keyframes": V.filter_keyframes(c)}

    raw = args.get("params")
    if not isinstance(raw, dict) or not raw:
        return False, "params 必须是非空对象（这一帧的滤镜参数）", None
    ok, msg = V.set_filter_keyframe(c, tl * 1000.0, raw)
    if not ok:
        return False, msg, None
    _refresh(wb)
    return True, msg, {
        "clip_id": c.get("id"),
        "keyframes": V.filter_keyframes(c),
        "count": len(V.filter_keyframes(c)),
        "effective": V.filter_keyframes_enabled(c),
    }


def _cmd_filter_set(wb, args):
    """设置单个 clip 的滤镜参数。args: clip_id?, params? / set? / clear?

    v3.11.1 新增。与 `film.filter` 的分工：
      · `film.filter`  套**预设**（17 个电影感方案，bg/fig 成对）
      · `filter.set`   直接写**任意参数**（改一个键/整体替换/清除）

    参数语义（**一次只做一种**，混给直接报错，避免"以为设了其实没设"）：
      · `params`  整体替换为这个 dict
      · `set`     增量合并（只改给出的键，其余保留）
      · `clear`   true = 删掉 filter（回到原片观感）

    写入前用 video_model 的同一套校验（`_sanitize_filter`），
    非法键会被丢弃而不是写进工程 —— 与 UI 套滤镜的口径一致。
    """
    import video_model as V
    cid = str(args.get("clip_id") or "").strip()
    c = None
    if cid:
        _tr, c = V.find_clip(wb.proj, cid)
    else:
        sid = getattr(wb, "_sel_clip", None)
        if sid:
            _tr, c = V.find_clip(wb.proj, sid)
    if not isinstance(c, dict):
        return False, "需要 clip_id（或先选中一个 clip）", None

    has_params = args.get("params") is not None
    has_set = args.get("set") is not None
    has_clear = bool(args.get("clear"))
    # ★ v3.11.21：`blur` 算一种模式，但**允许与 `set` 组合**。
    #
    # 为什么：`blur` 和 `set` 都是**增量**语义（都基于当前 filter 合并），
    # 天然可以一次给。用户想「亮一点 + 模糊一点」时应该能一条命令搞定：
    #     {"clip_id":"c1","set":{"brightness":1.2},"blur":8}
    #
    # 而 `params` 是**整体替换**、`clear` 是**清空** —— 它们与 blur 冲突
    # （替换后 blur 该不该留？清空后 blur 写哪？都说不清），所以互斥。
    has_blur = args.get("blur") is not None
    if has_blur and has_set and not has_params and not has_clear:
        # 合法的组合模式：先合并 set，再写 blur
        n_modes = 1
        _combo = True
    else:
        n_modes = sum(1 for x in (has_params, has_set, has_clear, has_blur)
                      if x)
        _combo = False
    if n_modes != 1:
        return False, ("params / set / clear / blur 一次只能给一种"
                       "（blur 可以与 set 组合；收到 %d 种）"
                       % n_modes), None

    if has_blur:
        # 改模糊程度：**增量**写 blur，保留其它滤镜键。
        # `set` 也在给的时候先合并它（组合模式）。
        try:
            import filter_kinds as _FK
            _b = _FK.clamp_blur(args.get("blur"))
        except Exception:
            _b = 0
        cur = c.get("filter")
        merged_b = dict(cur) if isinstance(cur, dict) else {}
        if _combo:
            _raw_set = args.get("set")
            if isinstance(_raw_set, dict):
                merged_b.update(_raw_set)
        if _b > 0:
            merged_b["blur"] = _b
        else:
            merged_b.pop("blur", None)
        clean_b = V._sanitize_filter(merged_b) if merged_b else {}
        if clean_b:
            c["filter"] = clean_b
        else:
            c.pop("filter", None)
        _refresh = getattr(wb, "_after_edit", None)
        if callable(_refresh):
            with contextlib.suppress(Exception):
                wb.push_history()
                wb.timeline.refresh()
                _refresh()
        _lbl = ""
        with contextlib.suppress(Exception):
            import filter_kinds as _FK2
            _lbl = _FK2.blur_label(_b)
        if _b <= 0:
            return True, "已移除 %s 的模糊" % c.get("id"), {
                "clip_id": c.get("id"), "blur": 0,
                "params": dict(c.get("filter") or {})}
        _msg = ("已把 %s 的高斯模糊设为 %dpx（%s）"
                % (c.get("id"), _b, _lbl))
        if _combo:
            _msg += "，并合并了 %d 个其它参数" % len(
                args.get("set") or {})
        return True, _msg, {
            "clip_id": c.get("id"), "blur": _b,
            "params": dict(c.get("filter") or {})}

    if has_clear:
        c.pop("filter", None)
        _refresh = getattr(wb, "_after_edit", None)
        if callable(_refresh):
            with contextlib.suppress(Exception):
                wb.push_history()
                wb.timeline.refresh()
                _refresh()
        return True, "已清除 %s 的滤镜" % c.get("id"), {
            "clip_id": c.get("id"), "params": None}

    if has_params:
        raw = args.get("params")
        if not isinstance(raw, dict):
            return False, "params 必须是对象", None
        merged = dict(raw)
    else:
        raw = args.get("set")
        if not isinstance(raw, dict):
            return False, "set 必须是对象", None
        cur = c.get("filter")
        merged = dict(cur) if isinstance(cur, dict) else {}
        merged.update(raw)

    # 与 UI/工程读入同一套校验：非法键丢弃、数值夹区间
    clean = V._sanitize_filter(merged)
    if not clean:
        return False, ("参数全部无效（可用键见 film.filter list / "
                       "FILM_FILTERS 的 fig 参数）"), None
    # ★ v3.11.8：改前抓基线，改后给 effect（让 Agent 能自证生效）
    #
    # ⚠ `_before` 必须**先初始化成 {}** 再进 suppress。
    # 如果只在 suppress 里赋值，探针一抛异常它就 NameError ——
    # 而下面 `_before.get(...)` 在另一个 suppress 里，
    # 那会变成一个被吞掉的 NameError，等于 effect 静默消失。
    # （今天已经因为「suppress 掩盖未定义名」栽过 4 次，这里不再犯。）
    _lv = str(args.get("verify") or "sample").strip().lower()
    _t_abs = float(getattr(wb, "_t", 0.0) or 0.0)
    _tr, _ = V.find_clip(wb.proj, c.get("id"))
    _eff = None
    _before = {}
    with contextlib.suppress(Exception):
        import effect_verify as _EV
        _before = _EV.catch_before(wb, c, _tr, _t_abs, level=_lv) or {}
    c["filter"] = clean
    # 手动写工程后刷新 UI（与 alpha.set 的做法一致）
    if callable(getattr(wb, "_after_edit", None)):
        with contextlib.suppress(Exception):
            wb.push_history()
            wb.timeline.refresh()
            wb._after_edit()
    with contextlib.suppress(Exception):
        import effect_verify as _EV
        _eff = _EV.build(c, _tr, _t_abs,
                         before_data=_before.get("data"),
                         before_eff=_before.get("eff"),
                         before_frame=_before.get("frame"),
                         intended=dict(merged), key="filter",
                         level=_lv, wb=wb)
    dropped = sorted(set(merged) - set(clean))
    msg = "已设 %s 的滤镜（%d 个键）" % (c.get("id"), len(clean))
    if dropped:
        msg += "；忽略无效键：%s" % ", ".join(dropped)
    # ★ v3.11.11：有些键能存进工程、但**视频导出不读**（引擎特有）。
    # 这类最坑：命令返回 ok、数据也写进去了，导出画面却没那个效果。
    _deadhint = ""
    try:
        import filter_support as _FS
        _di = _FS.check_params(clean)
        if _di.get("dead"):
            _deadhint = _di.get("hint") or ""
            msg += "；⚠ %d 个键导出不生效" % len(_di["dead"])
    except Exception:
        _di = None
    return True, msg, {
        "clip_id": c.get("id"), "params": dict(clean),
        "dropped": dropped,
        "effect": _eff,
        "dead_keys": (_di or {}).get("dead") or [],
        "dead_hint": _deadhint,
    }


def _cmd_film_filter(wb, args):
    """套电影感滤镜。args: name（预设名）/ list=true 列出全部。"""
    import film_filters as FF
    if args.get("list"):
        return True, "共 %d 个电影感滤镜" % len(FF.FILM_FILTERS), {
            "filters": [{"name": f["name"], "desc": f.get("desc")}
                        for f in FF.FILM_FILTERS]}
    name = str(args.get("name") or "")
    if not name: return False, "需要 name（传 list=true 可查看全部）", None
    if FF.by_name(name) is None: return False, "未知滤镜: %s" % name, None
    wb._apply_film_filter(name)
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    return True, "已套用「%s」" % name, {"name": name,
                                     "preset": getattr(wb, "_cur_filter_preset",
                                                       None)}


def _cmd_stage_effect(wb, args):
    """插入舞台特效（206 个演出特效之一）。args: name 或 code。"""
    import stage_effects as SE
    if args.get("list"):
        cats = [{"category": c, "count": len(SE.by_category(c))}
                for c, _n in SE.CATEGORIES]
        return True, "共 %d 个特效 / %d 个分类" % (
            len(SE.STAGE_EFFECTS), len(SE.CATEGORIES)), {
                "categories": cats, "count": len(SE.STAGE_EFFECTS)}
    name = str(args.get("name") or "")
    code = args.get("code")
    eff = None
    if name:
        eff = SE.by_name(name)
        if eff is None: return False, "未知特效: %s（传 list=true 查看分类）" % name, None
    elif code: eff = {"name": "自定义", "code": [str(code)]}
    else: return False, "需要 name 或 code（传 list=true 查看分类）", None
    wb._apply_stage_effect(eff)
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    return True, "已插入特效「%s」" % eff.get("name"), {"name": eff.get("name")}


def _cmd_transition_set(wb, args):
    """设全片转场。args: name（预设名）/ list=true 列出。

    v3.7.12 修复：原来调 wb._apply_transition() —— 那**只写**
    proj["transition"]（WebGAL 引擎侧），视频导出的 proj["bg_transition"]
    根本没动。所以通过 DSH 联动设转场后，游戏里变了、导出的视频没变，
    用户以为「转场没生效」。改成调 UI 卡片同款 _apply_transition_effect()，
    一次同时写两侧，一个选择两边一致。

    另外支持 args["kind"]=crossfade|none 直接设背景渐变转场（视频侧），
    满足「把场景转场改成渐变」这种不需要引擎动画的场景。
    """
    import transitions as TR
    if args.get("list"):
        return True, "共 %d 个转场" % len(TR.catalog()), {
            "transitions": TR.catalog()}
    # 直接指定视频侧背景转场类型（crossfade=渐变 / none=关）
    kind = str(args.get("kind") or "").strip().lower()
    if kind in ("crossfade", "none"):
        apply = getattr(wb, "_apply_bg_transition", None)
        if not callable(apply):
            return False, "工作台不支持背景转场设置", None
        apply(kind)
        from PySide6.QtWidgets import QApplication
        QApplication.processEvents()
        return True, "已设背景转场「%s」" % kind, {"kind": kind,
                                             "bg_transition": wb.proj.get("bg_transition")}
    name = str(args.get("name") or "")
    if not name: return False, "需要 name 或 kind（传 list=true 可查看）", None
    # UI 卡片同款：WebGAL + 视频侧一次写全
    apply = getattr(wb, "_apply_transition_effect", None)
    if callable(apply):
        apply(name)
    else:
        wb._apply_transition(name)   # 老版本工作台兜底
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    return True, "已设转场「%s」" % name, {
        "name": name,
        "transition": wb.proj.get("transition"),
        "bg_transition": wb.proj.get("bg_transition")}


def _cmd_bgm_fade(wb, args):
    """设 BGM 淡入/淡出（**两键独立**，v3.7.16 拆分）。

    args（任一给才改对应那头，未给的保持原值）：
      fade_in   淡入毫秒（0 = 关掉淡入）
      fade_out  淡出毫秒（0 = 关掉淡出）
      enable=false  整体关闭（两头都删）
    """
    if args.get("enable") is False:
        cfg = {}
        msg = "BGM 淡入/淡出已整体关闭"
    else:
        def _ms(k):
            try:
                return max(0, min(10000, int(float(args.get(k)))))
            except (TypeError, ValueError):
                return None
        fi = _ms("fade_in")
        fo = _ms("fade_out")
        if fi is None and fo is None:
            return False, "需要 fade_in 或 fade_out（毫秒）", None
        cfg = {}
        if fi is not None: cfg["fade_in"] = fi
        if fo is not None: cfg["fade_out"] = fo
    apply = getattr(wb, "_apply_bgm_fade", None)
    if not callable(apply):
        return False, "工作台不支持 BGM 淡入淡出设置", None
    apply(cfg)
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    return True, "已更新 BGM 淡入/淡出", {"bgm_fade": wb.proj.get("bgm_fade")}


def _cmd_export_run(wb, args):
    """导出。args: kind=video|audio|srt, path（可选）。
    video 会起后台线程；audio/srt 同步完成。
    """
    import os as _os
    kind = str(args.get("kind") or "video")
    base = getattr(wb, "proj_dir", None) or _os.path.expanduser("~")
    stem = _os.path.splitext(_os.path.basename(str(base)))[0] or "export"
    path = str(args.get("path") or "")
    if not path:
        ext = {"video": ".mp4", "audio": ".wav", "srt": ".srt"}.get(kind, ".mp4")
        path = _os.path.join(base, stem + ext)
    if kind == "video":
        # v3.8.3 修「联动导出的立绘全是剪影」（剧本创作会话实测定位）：
        # 原来这里写死 `_start_export(path, 1.0, None, None, None)` ——
        # 第 5 个参数是 **animate**，传 None 而 `_start_export` 里是
        # `if animate:`，None 是假值 -> 渲染泵永远不启动 ->
        # `_l2d_animate=False` -> PuppetSource.frame() 跳过动画分支 ->
        # 落到 _atlas（灰色剪影占位卡）。
        #
        # 致命之处在于它**不报错**：画面里有东西（alpha 覆盖 28%），
        # 只是纯色剪影。要导完 100 分钟看片才发现。
        #
        # 而 UI 导出走的是对话框的 bool，所以 UI 正常、联动不正常 ——
        # 同进程两次导出结果不同，看起来像「碰运气」。
        #
        # 现在：默认 True（要口型就必须有它），并暴露 fps/workers/animate。
        anim = args.get("animate")
        if anim is None:
            anim = True
        _fps = args.get("fps")
        _workers = args.get("workers")
        # v3.8.3 分段导出：segment_sec > 0 时按 N 秒一段切，崩溃后能续传。
        # 剧本创作会话实测「导出 78 分钟，中途崩溃全部白费」，
        # 这是那条需求的入口。默认 0 = 老行为（单文件直出）。
        _seg = args.get("segment_sec")
        try:
            _seg_v = float(_seg or 0)
        except (TypeError, ValueError):
            _seg_v = 0.0
        try:
            # v3.8.6：暴露 scale（剧本创作会话实测反馈「export.run 不接受 scale」）。
            # 原来这里写死 1.0，而 _start_export 的签名本来就有这个参数，
            # 只是联动层没传 —— 于是想导低分辨率降内存的人无从下手。
            # 注意：**scale 只影响输出尺寸，不影响 L2D 渲染分辨率**
            # （l2d_pump 用模型原始分辨率渲染，合成后再缩放到画布），
            # 所以它不能用来降 L2D 的内存峰值，只能减小文件体积。
            # v3.8.7：时间段导出（UI 同步支持）
            #   from_sec / to_sec  区间秒数；缺省 = 全片
            #   两者都给且 to>from 才生效，否则忽略（不让调用方猜错）
            # v3.10.2：统一区间校验（非有限数 / 越界 / 缺一）
            _tr_dur = None
            try:
                import video_model as _VM
                _tr_dur = float(_VM.project_duration(
                    getattr(wb, "proj", None) or {}, None))
            except Exception:
                _tr_dur = None
            # v3.10.3：fps 用于「不足 1 帧」校验
            try:
                _tr_fps = float((getattr(wb, "proj", None) or {}).get("fps") or 0) or None
            except Exception:
                _tr_fps = None
            _tr, _tr_err = _parse_time_range(args, dur=_tr_dur, fps=_tr_fps)
            if _tr_err:
                return False, _tr_err, None
            # v3.8.7：是否带音轨。默认 True（老行为不变）
            _wa = args.get("with_audio")
            _wa = True if _wa is None else bool(_wa)
            _scale_raw = args.get("scale")
            if _scale_raw is None:
                _scale_v = 1.0
            else:
                try:
                    _scale_v = float(_scale_raw)
                except (TypeError, ValueError):
                    return False, "scale 必须是数字（0.1~1.0）", None
                if not (0.1 <= _scale_v <= 1.0):
                    return False, "scale 只支持 0.1~1.0（1.0 = 跟工程分辨率）", None
            # v4.0.1（踩坑记录 2.4）：`export.run` 也认 width/height（与
            # export.parallel 参数集对齐）。旧版这里没有这两个键：
            # 传了要么静默按 scale=1.0 导全尺寸、要么（更老版本 `**args`
            # 直传）整个进程退出。现在按工程宽高等比换算成 scale，
            # 非等比/越界明确报错而不是静默。
            _wh_w = args.get("width")
            _wh_h = args.get("height")
            if _wh_w is not None or _wh_h is not None:
                try:
                    _prj_w = float((getattr(wb, "proj", None) or {}).get("width") or 1920)
                    _prj_h = float((getattr(wb, "proj", None) or {}).get("height") or 1080)
                    if _wh_w is not None and _wh_h is not None:
                        _ow, _oh = float(_wh_w), float(_wh_h)
                    elif _wh_w is not None:
                        _ow = float(_wh_w)
                        _oh = _prj_h * (_ow / _prj_w)
                    else:
                        _oh = float(_wh_h)
                        _ow = _prj_w * (_oh / _prj_h)
                    if _ow <= 0 or _oh <= 0:
                        return False, "width/height 必须为正数", None
                    _sx, _sy = _ow / _prj_w, _oh / _prj_h
                    if abs(_sx - _sy) > max(0.005, 0.01 * max(_sx, _sy)):
                        return False, ("export.run 只支持等比缩放（要 %gx%g，"
                                       "推出的宽高比与工程 %gx%g 不一致）。"
                                       "非等比输出请改用 export.parallel"
                                       "（它支持独立的 width/height）"
                                       % (_ow, _oh, _prj_w, _prj_h)), None
                    if _scale_raw is not None and abs(float(_scale_v) - _sx) > 0.01:
                        return False, ("width/height 推出的缩放 %.4f 与显式 "
                                       "scale %.4f 冲突，只传一种即可"
                                       % (_sx, _scale_v)), None
                    _scale_v = round(_sx, 4)
                    if not (0.1 <= _scale_v <= 1.0):
                        return False, ("export.run 的缩放只支持 0.1~1.0"
                                       "（width/height 推出 %.4f）；"
                                       "要放大输出请用 export.parallel"
                                       % _scale_v), None
                except (TypeError, ValueError):
                    return False, "width/height 必须是数字", None
            # ★ P2：登记到 job_registry，让 job.list / job.logs 能看到
            #
            # 单进程导出的真实进度在 `video_export.export_progress()` 的快照里
            # （那个模块自己维护），这里只登记"有这么一个任务" +
            # 基本信息。查询时由 job.list 被动拉一次快照合并 ——
            # 不额外起轮询线程（轮询线程要管理生命周期，会漏）。
            import job_registry as _JR2
            _jrun = _JR2.start(
                "export", label=_os.path.basename(str(path)) or "",
                total=0,
                meta={"path": path, "scale": _scale_v, "fps": _fps,
                      "workers": _workers, "segment_sec": _seg_v})
            _JR2.log(_jrun, "开始单进程导出 -> %s" % path)
            wb._start_export(path, _scale_v, _fps, _workers, bool(anim),
                             segment_sec=_seg_v, time_range=_tr,
                             with_audio=_wa)
        except TypeError:
            # 老签名没有 segment_sec（理论不会发生，防御性）
            wb._start_export(path, 1.0, _fps, _workers, bool(anim))
            _seg_v = 0.0
            _scale_v = 1.0
        except Exception as e:
            return False, "启动导出失败: %s" % e, None
        # v3.8.6：回包带上「导的是哪份工程」的指纹，让调用方能自证
        # （剧本创作会话两次「导出的是旧内容」都是靠人肉核对发现的）。
        #
        #   project_fingerprint：与 export_segments.proj_hash 同口径，
        #     直接跟 manifest/state 里的值比就知道是不是同一份
        #   clips / dialogue：最快的人眼核对数字
        #   overwriting / old_size：目标文件原本是否存在、多大
        #     —— 原来这里是静默 os.remove + 重建，调用方无从判断
        _fp = None
        _nclips = _ndlg = None
        try:
            import export_segments as _SEG2
            _proj_now = getattr(wb, "proj", None) or {}
            _fp = _SEG2.proj_hash(_proj_now, None)
            _nclips = sum(len(t.get("clips") or [])
                          for t in (_proj_now.get("tracks") or []))
            _ndlg = len(_proj_now.get("dialogue") or [])
        except Exception:
            pass
        _existed = False
        _old_size = 0
        try:
            if _os.path.isfile(path):
                _existed = True
                _old_size = _os.path.getsize(path)
        except OSError:
            pass
        _warn = ""
        if _existed:
            _warn = "（**覆盖**了已存在文件，原 %d 字节）" % _old_size
        return True, ("已启动视频导出 -> %s（animate=%s，workers=%s%s%s）%s"
                      % (path, bool(anim), _workers or "默认",
                         "，分段 %.0fs" % _seg_v if _seg_v > 0 else "",
                         "，缩放 %.2f" % _scale_v if _scale_v != 1.0 else "",
                         _warn)), {
            "path": path, "async": True,
            "animate": bool(anim),
            "workers": _workers or None,
            "fps": _fps or None,
            "scale": _scale_v,
            "segment_sec": _seg_v or None,
            "time_range": list(_tr) if _tr else None,
            "with_audio": _wa,
            "project_fingerprint": _fp,
            "clips": _nclips,
            "dialogue": _ndlg,
            "overwriting": _existed,
            "old_size": _old_size,
            # P2：任务 id —— 拿它去 job.logs / job.get 查
            "job_id": locals().get("_jrun", "")}
    if kind in ("audio", "srt"):
        try:
            wb._export_sidecar(kind, path)
        except Exception as e:
            return False, "导出失败: %s" % e, None
        # 找到实际产出（可能降级成 .wav）
        real = path
        if not _os.path.isfile(real):
            alt = _os.path.splitext(path)[0] + ".wav"
            if _os.path.isfile(alt): real = alt
        return True, "已导出 %s -> %s" % (kind, real), {"path": real,
                                                    "exists": _os.path.isfile(real)}
    return False, "kind 只能是 video/audio/srt", None


def _cmd_export_stop(wb, args):
    """export.stop{}：**强制停止**正在跑的视频导出。

    v3.8.2 新增。此前联动只有 export.run（视频是异步的），AI 启了长导出
    之后**没有任何手段叫停**，只能等它跑完或用户手点界面。用户要求补上。

    参数：
      wait   bool   默认 false。给了就等工作线程真的退出再回包
      timeout number wait=true 时的等待上限（秒），默认 5，上限 60

    停止是**协作式**的：置标志 + 中止渲染泵，工作线程在下一片帧的循环头
    检查到标志后收尾（关线程池、释放编码器、发 done(False,"已取消")），
    界面走既有的 _export_done 清理路径（收泵、恢复导出按钮）——不是
    把线程硬杀，所以不留半成品状态，半成品文件由调用方自己删。

    音频/字幕（kind=audio/srt）是**同步**的，在主线程队列里当场跑完，
    不存在「运行中被取消」的状态 —— 这时返回 ok=true + `noop`，说明
    没有可停止的异步任务。
    """
    worker = getattr(wb, "_export_worker", None)
    _running = worker is not None and worker.isRunning()
    if not _running:
        # v4.0.1（踩坑记录 2.7）：并行导出（export.parallel / 多进程）没有
        # wb._export_worker —— 走 export_parallel 的取消登记（主循环轮询
        # cancel 事件后杀子进程退出，不再「杀掉立刻补位」）。
        with contextlib.suppress(Exception):
            import export_parallel as _EP
            if _EP.active_paths():
                _want = float(args.get("timeout") or 5.0)
                _want = max(0.0, min(60.0, _want))
                _hit = _EP.cancel_active(args.get("path") or None)
                if _hit:
                    if not args.get("wait"):
                        return True, "已请求停止并行导出（%s）" % "、".join(_hit), {
                            "stopped": True, "requested": True,
                            "parallel": True, "paths": _hit}
                    _t0p = time.monotonic()
                    while _EP.active_paths() and (time.monotonic() - _t0p) < _want:
                        time.sleep(0.1)
                    if _EP.active_paths():
                        return True, ("已请求停止，但 %.0f 秒内并行导出仍未退出"
                                      % _want), {
                            "stopped": False, "requested": True,
                            "parallel": True, "paths": _hit,
                            "remaining": _EP.active_paths(), "reason": "timeout"}
                    return True, "已停止并行导出（%s）" % "、".join(_hit), {
                        "stopped": True, "parallel": True, "paths": _hit}
        if worker is None:
            return True, "当前没有正在进行的视频导出", {"stopped": False,
                                                        "reason": "no_worker"}
        return True, "视频导出已结束，没有正在运行的导出", {"stopped": False,
                                                            "reason": "not_running"}
    path = str(getattr(worker, "path", "") or "")
    # 置取消标志。abort 唤醒可能卡在渲染泵上的合成线程，否则要等到
    # REQUEST_TIMEOUT 超时才生效。
    try:
        worker.cancel()
    except Exception as e:
        return False, "取消失败：%s" % e, {"stopped": False, "reason": "cancel_error"}

    if not args.get("wait"):
        return True, "已请求停止视频导出（%s）" % (path or "未指定路径"), {
            "stopped": True, "requested": True, "path": path}

    want = float(args.get("timeout") or 5.0)
    want = max(0.0, min(60.0, want))
    t0 = time.monotonic()
    while worker.isRunning() and (time.monotonic() - t0) < want:
        time.sleep(0.1)
    if worker.isRunning():
        return True, "已请求停止，但 %.0f 秒内工作线程仍未退出" % want, {
            "stopped": False, "requested": True, "path": path,
            "reason": "timeout"}
    return True, "已停止视频导出（%s）" % (path or "未指定路径"), {
        "stopped": True, "path": path}


# ================= v3.8.3 全权掌控：重启与选工程 =================
#
# 用户要求「你可以重启木偶并且选择项目打开」，且明确**不要鉴权**。
# 两条命令分工：
#   app.open_project  在当前进程里直接换工程（首选，快、无残留窗口）
#   app.restart       真正重启进程（换工程失败/需要重载运行时/用户要求时用）

def _cmd_app_open_project(wb, args):
    """app.open_project{dir}：在当前进程里打开/切换视频工程。**不重启。**

    与菜单「文件 → 打开工程」同口径（`VideoWorkbench.load_dir`），
    也做了保存守卫：当前工程有未保存改动时**默认拒绝**，避免静默丢改动。

    参数：
      dir     string  工程目录（必填，需含 video_project.json）
      save    bool    有未保存改动时先保存再切（默认 false）
      force   bool    丢掉未保存改动直接切（默认 false）
    """
    import os as _os
    d = str(args.get("dir") or args.get("path") or "").strip()
    if not d or not _os.path.isdir(d):
        return False, "工程目录不存在：%s" % (d or "(空)"), None
    if not _os.path.isfile(_os.path.join(d, "video_project.json")):
        return False, "不是视频工程（缺 video_project.json）：%s" % d, None

    # ---- 未保存改动守卫：默认拒绝，别静默丢用户的改动 ----
    dirty = False
    try:
        dirty = bool(wb.project_dirty())
    except Exception:
        dirty = False
    if dirty:
        if args.get("force"):
            pass                                   # 明确要求丢弃
        elif args.get("save"):
            try:
                if not wb.save_project(force=True):
                    return False, "切工程前保存失败，已中止（可传 force 丢弃改动）", None
            except Exception as e:
                return False, "切工程前保存异常：%s，已中止" % e, None
        else:
            return False, ("当前工程有未保存改动。传 save=true 先保存，"
                           "或 force=true 丢弃改动后再切"), {
                "dir": d, "dirty": True}

    try:
        ok = wb.load_dir(d)
    except Exception as e:
        return False, "打开工程失败：%s: %s" % (type(e).__name__, e), None
    if not ok:
        return False, "打开工程失败（load_dir 返回 False）：%s" % d, None
    n_clips = sum(len(t.get("clips") or [])
                  for t in (wb.proj.get("tracks") or []))
    return True, "已打开工程 %s" % _os.path.basename(d), {
        "dir": d, "tracks": len(wb.proj.get("tracks") or []),
        "clips": n_clips, "restarted": False}


def _cmd_app_restart(wb, args):
    """app.restart{dir?}：**重启木偶制作**（可指定重启后打开哪个工程）。

    用户要求「你可以重启木偶并且选择项目打开」。实现：写「待打开工程」
    记录 -> startDetached 起新进程 -> 当前进程走正常退出序列。

    参数：
      dir     string  重启后要打开的工程目录（可选；给了就跳过欢迎页直接进）
      delay   number  延迟几秒再退（默认 0.5，给 HTTP 回包留时间）
      force   bool    有未保存改动也重启（默认 false）
      save    bool    重启前先保存当前工程（默认 false）

    ⚠️ 本命令会**让应用退出**：回包发出去之后进程才退（delay 就是干这个的）。
    """
    import os as _os
    import app_control as AC

    d = str(args.get("dir") or args.get("proj_dir") or "").strip()
    if d:
        if not _os.path.isdir(d):
            return False, "工程目录不存在：%s" % d, None
        if not _os.path.isfile(_os.path.join(d, "video_project.json")):
            return False, "不是视频工程（缺 video_project.json）：%s" % d, None

    # ---- 未保存改动守卫 ----
    dirty = False
    try:
        dirty = bool(wb.project_dirty())
    except Exception:
        dirty = False
    if dirty and not (args.get("force") or args.get("save")):
        return False, ("当前工程有未保存改动。传 save=true 先保存，"
                       "或 force=true 丢弃改动后再重启"), {
            "dirty": True, "restarted": False}
    if dirty and args.get("save"):
        try:
            if not wb.save_project(force=True):
                return False, "重启前保存失败，已中止（可传 force 丢弃改动）", None
        except Exception as e:
            return False, "重启前保存异常：%s，已中止" % e, None

    # ---- 记下重启后要打开的工程（一次性、带 TTL）----
    if d:
        ok, msg = AC.write_next_project(d)
        if not ok:
            return False, "无法记录目标工程：%s" % msg, None

    # ---- 起新进程 ----
    ok, how, pid = AC.spawn_new_instance()
    if not ok:
        with contextlib.suppress(Exception):
            AC.clear_next_project()      # 没起来就别留脏记录
        return False, "拉起新进程失败：%s" % how, None

    delay = float(args.get("delay") or 0.5)
    delay = max(0.0, min(30.0, delay))

    # ---- 延迟退出（先让 HTTP 回包发出去）----
    def _quit_later():
        try:
            from PySide6.QtWidgets import QApplication
            # 退出序列照常跑（aboutToQuit 里会停联动服务、销毁 WebEngine）
            QApplication.instance().quit()
        except Exception:
            pass

    with contextlib.suppress(Exception):
        from PySide6.QtCore import QTimer
        QTimer.singleShot(int(delay * 1000), _quit_later)

    return True, ("正在重启（新进程 pid=%s，%.1fs 后本进程退出%s）"
                  % (pid or "?", delay,
                     "，重启后打开 %s" % _os.path.basename(d) if d else "")), {
        "restarted": True, "pid": pid, "argv": how,
        "next_project": d, "delay": delay,
        "async": True,
        "hint": "本进程即将退出；命令通道会短暂断开，稍后重连即可"}


def _cmd_export_progress(wb, args):
    """export.progress{}：查当前/最近一次视频导出的进度。

    v3.8.3 新增（剧本创作会话实测需求）：
    以前 export.run 只回 {path, async:true}，之后完全不知道进度，
    只能靠「文件大小反推」—— 而 mux 在末尾才写索引，反推很不准。

    返回 data：
      active         是否正在导出
      completed      最近一次是否已结束（区分「没跑过」与「跑完了」）
      ok             完成的成败（None=还没结束）
      msg            完成消息（成功含音轨说明，失败含原因）
      path           输出路径
      frames_done    已写帧数
      frames_total   总帧数
      pct            百分比（0~100，按帧算）
      speed_fps      实测编码速度（帧/秒）
      eta_sec        预计剩余秒（-1=不可估算）
      elapsed        已耗时秒
      stage          composing（合成编码中）/ muxing（合流音轨）/ done
    纯内存读取：不碰 Qt、不进主线程队列，HTTP 线程直返。
    """
    try:
        import video_export as _VE
    except Exception as e:
        return False, "视频导出模块不可用: %s" % e, None
    d = _VE.export_progress()
    total = int(d.get("frames_total") or 0)
    done = int(d.get("frames_done") or 0)
    d["pct"] = round(done * 100.0 / total, 2) if total > 0 else 0.0
    # 人话摘要，便于 AI 直接引用
    if d.get("active"):
        if d.get("stage") == "muxing":
            msg = "合流音轨中（画面 %d/%d 帧已完成）" % (done, total)
        else:
            eta = d.get("eta_sec")
            eta_s = ("" if not isinstance(eta, (int, float)) or eta < 0
                     else "，预计还需 %d 分 %02d 秒" % (int(eta) // 60,
                                                    int(eta) % 60))
            msg = "导出中 %d/%d 帧（%.1f%%），%.1f 帧/秒%s" % (
                done, total, d["pct"], d.get("speed_fps") or 0.0, eta_s)
    elif d.get("completed"):
        msg = ("导出已结束：" + ("成功" if d.get("ok") else "失败")
               + ("（%s）" % d["msg"] if d.get("msg") else ""))
    else:
        msg = "没有正在进行的导出，也没有已完成记录"
    return True, msg, d


def _cmd_export_resume(wb, args):
    """export.resume{dir?}：**从上次中断处继续导出**。

    v3.8.3 新增（用户实测需求）：剧本创作会话导 78 分钟的片子，
    中途崩溃后只能从头再来 —— 它今天已经因为崩溃/改需求废掉了 5 次。

    机制：分段导出（`export.run {"segment_sec": N}`）会在
    `<成品目录>\\_segments\\export_manifest.json` 里记录每段的完成状态。
    进程崩溃后重新调本命令，会：

      · 读 manifest，逐段校验（文件在不在、帧数对不对）
      · 已完成的段**跳过不重导**
      · 只补没完成的段
      · 最后合并成完整成品

    参数：
      dir         工程/成品目录；留空则用当前工程的 proj_dir
      segment_sec 分段长度；留空则沿用 manifest 里记录的原值
      animate     bool，默认 true
      workers     int
      path        成品路径；留空则沿用 manifest 里记录的 out_path

    返回里 `skipped` 是跳过的段数，`pending` 是还要导的段数。
    """
    import os as _os
    import video_export as _VE

    d = str(args.get("dir") or "").strip()
    if not d:
        d = str(getattr(wb, "proj_dir", None) or "")

    # _segments 目录跟着**成品路径**走（不是我一开始以为的工程目录）——
    # video_export 里是 `os.path.dirname(self.path) + "/_segments"`。
    # 所以先按用户给的成品路径找，再退回工程目录、当前导出进度里的 path。
    cands = []
    _p = str(args.get("path") or "").strip()
    if _p:
        cands.append(_os.path.join(_os.path.dirname(_os.path.abspath(_p)),
                                  "_segments"))
    if d:
        cands.append(_os.path.join(d, "_segments"))
        # 常见布局：<工程目录>/<某子目录>/成品.mp4
        with contextlib.suppress(Exception):
            for name in sorted(_os.listdir(d)):
                sub = _os.path.join(d, name, "_segments")
                if _os.path.isdir(sub):
                    cands.append(sub)
    # 最后再问一次内存里的进度快照（正在导的那个）
    with contextlib.suppress(Exception):
        _pp = str(_VE.export_progress().get("path") or "")
        if _pp:
            cands.append(_os.path.join(
                _os.path.dirname(_os.path.abspath(_pp)), "_segments"))

    segdir = None
    mp = None
    for c in cands:
        cand = _os.path.join(c, "export_manifest.json")
        if _os.path.isfile(cand):
            segdir, mp = c, cand
            break
    if mp is None:
        return False, ("没有可续传的分段记录。找过这些位置：\n  %s\n"
                       "（需要先用 export.run 带 segment_sec 导出过一次；\n"
                       " 也可以直接用 path 指定上次的成品文件路径）"
                       % "\n  ".join(cands)), None

    try:
        import json as _json
        with open(mp, encoding="utf-8") as f:
            meta = _json.load(f)
    except Exception as e:
        return False, "manifest 读取失败：%r" % (e,), None

    # ---- 复核各段状态 ----
    try:
        import export_segments as _SEG
        # v3.10.2：续传时把区间指纹也带上，否则 resume 会跳过校验
        mf = _SEG.SegmentManifest(
            segdir, total_frames=int(meta.get("total_frames") or 0),
            fps=float(meta.get("fps") or 0),
            segment_frames=int(meta.get("segment_frames") or 0),
            out_path=str(meta.get("out_path") or ""),
            range_sig=str(meta.get("range_sig") or ""))
        mf.data.update(meta)
    except Exception as e:
        return False, "分段模块不可用：%r" % (e,), None

    done_n, total_n = mf.verify()
    pend = mf.pending()
    if total_n <= 0:
        return False, "manifest 里没有分段记录", None

    # v3.8.3：工程一致性校验。改了工程再续传 = 拿旧段拼新片，
    # 音画错乱且不报错 —— 必须拦下来。
    if total_n > 0:
        try:
            _cur_sig = _SEG.proj_hash(getattr(wb, "proj", None) or {},
                                      getattr(wb, "_cur_aid", None))
            # v4.0.1（踩坑记录 2.6）：续传检验传**manifest 自己的**
            # range_sig / render_sig —— resume 的本义是「按记录里的区间和
            # 配置续传」，传空区间会被判成「本次全片」而拒绝区间导出的段
            # （旧段数据完全有效却被拒，提示还叫人重导）。
            _meta_r = str(meta.get("range_sig") or "")
            _meta_rs = str(meta.get("render_sig") or "")
            _ok_sig, _why = mf.check_project(_cur_sig, _meta_r, _meta_rs)
            if not _ok_sig:
                return False, (
                    "%s\n\n请用 export.run 重新导出（会自动清掉旧段）。"
                    % _why), {
                    "stale": True, "manifest": mp,
                    "manifest_hash": mf.data.get("proj_hash"),
                    "current_hash": _cur_sig}
        except Exception as _e:
            # 校验本身失败不阻断（宁可能续就续），但要说出来
            pass

    if not pend:
        # 全段完成但还没合并 -> 只补合并，不重编码
        return True, ("所有 %d 段都已完成，只差合并。"
                      "用 export.run 重新触发一次即可（会走快速合并）"
                      % total_n), {
            "completed": True, "skipped": done_n, "pending": 0,
            "total": total_n, "manifest": mp}

    # ---- 有未完成段：走正常导出流程，段切换逻辑会自动跳过已完成的 ----
    seg_sec = args.get("segment_sec")
    try:
        seg_sec = float(seg_sec) if seg_sec else float(
            meta.get("segment_frames") or 0) / max(
            1e-6, float(meta.get("fps") or 30))
    except (TypeError, ValueError):
        seg_sec = float(meta.get("segment_frames") or 0) / max(
            1e-6, float(meta.get("fps") or 30))

    out_path = str(args.get("path") or meta.get("out_path") or "")
    if not out_path:
        # manifest 没记就按 dir 推一个
        out_path = _os.path.join(d or _os.path.dirname(segdir), "resume.mp4")

    # v4.0.1（踩坑记录 2.6）：按 manifest 记录的 range_sig（"起帧:+帧数"）
    # 还原导出区间 —— 区间导出中断后 resume 也能直接续，不用手动填
    # from_sec/to_sec；全片 manifest（range_sig 空）则 time_range=None。
    _tr_resume = None
    _rng_txt = ""
    _m_rng = str(meta.get("range_sig") or "")
    if _m_rng and ":" in _m_rng:
        try:
            _a0, _b0 = _m_rng.split(":", 1)
            _f0r, _nr = int(_a0), int(str(_b0).lstrip("+"))
            _fpsr = float(meta.get("fps") or 0) or 30.0
            if _nr > 0 and _f0r >= 0:
                _tr_resume = (_f0r / _fpsr, (_f0r + _nr) / _fpsr)
                _rng_txt = "（区间 %.2f~%.2fs）" % _tr_resume
        except (TypeError, ValueError):
            _tr_resume = None

    anim = args.get("animate")
    if anim is None:
        anim = True
    try:
        try:
            wb._start_export(out_path, 1.0, args.get("fps"),
                             args.get("workers"), bool(anim),
                             segment_sec=seg_sec, time_range=_tr_resume)
        except TypeError:
            # 老签名没有 time_range（防御）
            wb._start_export(out_path, 1.0, args.get("fps"),
                             args.get("workers"), bool(anim),
                             segment_sec=seg_sec)
    except Exception as e:
        return False, "续传启动失败：%s" % e, None

    return True, ("继续导出%s：跳过已完成的 %d 段，还要导 %d 段（共 %d 段）"
                  % (_rng_txt, done_n, len(pend), total_n)), {
        "async": True, "path": out_path,
        "skipped": done_n, "pending": len(pend), "total": total_n,
        "segment_sec": seg_sec, "manifest": mp,
        "time_range": list(_tr_resume) if _tr_resume else None,
        "next_parts": [i for i, _s, _c in pend[:5]]}


def _cmd_project_audit_timeline(wb, args):
    """project.audit_timeline{}：检查时间轴与背景切换是否对得上。

    v3.8.3 新增（剧本创作会话的实测痛点）：它改台词时间轴后，
    背景 clip 没跟着改，成片「背景已到河滩、台词还在店里」，
    人工核对 160 句才找出 38 秒累积错位。

    **两条规则，都不判断语义**（程序不知道「走出店门」该配哪张图）：
      B 该切没切：台词含场景变更词，但附近没有背景切换
      A 切了但时机错：背景切换点不在任何台词边界附近

    定位是「缩小人工检查范围」，不是替人判断。

    参数：
      tol_b  规则 B 容差秒（默认 3.0）
      tol_a  规则 A 容差秒（默认 2.0）
      words  词表 JSON 路径；留空用内置 22 词
      limit  每类最多报几条（默认 20）

    返回 data.b / data.a，各含 issues 列表（含 t/word/why 等）。
    """
    try:
        import timeline_audit as TA
    except Exception as e:
        return False, "时间轴校验模块不可用: %s" % e, None
    proj = getattr(wb, "proj", None) or {}
    aid = getattr(wb, "_cur_aid", None)
    words = str(args.get("words") or "").strip() or None
    try:
        lim = int(args.get("limit") or 20)
    except (TypeError, ValueError):
        lim = 20
    r = TA.audit_timeline(
        proj, aid, words_path=words,
        tol_b=args.get("tol_b"), tol_a=args.get("tol_a"))
    b, a = r.get("b") or {}, r.get("a") or {}
    nb, na = len(b.get("issues") or []), len(a.get("issues") or [])
    if r.get("ok"):
        msg = ("时间轴没问题（检查 %d 句台词，%d 个背景切换点）"
               % (b.get("checked") or 0, b.get("bg_points") or 0))
    else:
        msg = TA.audit_timeline_text(proj, aid, words)
        if not msg:
            msg = "发现 %d 处可疑（规则B %d / 规则A %d）" % (nb + na, nb, na)
    return True, msg, {
        "ok": bool(r.get("ok")),
        "b": {k: b.get(k) for k in
              ("ok", "checked", "bg_points", "tolerance", "issues")},
        "a": {k: a.get(k) for k in ("ok", "checked", "tolerance", "issues")},
        "count_b": nb, "count_a": na}


def _cmd_export_parallel(wb, args):
    """export.parallel{}：**多进程并行导出**（按时间分段，段间真并行）。

    v3.8.4 新增。与 export.run 的区别：
      export.run       单进程，内部帧级并行（4 线程争一个渲染泵）
      export.parallel  多进程，每段一个独立进程（各自独立 GIL + 独立渲染泵）

    ## 实测加速比（**2026-12-10 重测，v3.10.2**）

    条件：4话 200~255s（55 秒 / 1650 帧），1080p，双人同框 + 字幕 + 滤镜，
    两条路径**都烧录字幕**，多进程段长 60 秒，3 轮取中位。

    详见 `docs/DSH联动命令参考.md` 的 export.parallel 一节。
    历史数据（2026-12-02，只测了 2 进程、32270 帧切 5 段）显示 2 进程 1.09x，
    那不代表 4 进程也没收益 —— 关键是「段长 × 进程数」要匹配。

    参数：
      path         成品路径；留空按工程目录推
      segment_sec  每段秒数（默认 300 = 5 分钟）
                   段太短不划算：子进程冷启动 1~3 秒
      parallel     并行进程数 1~4（默认 2）
      workers      每进程的合成线程数（默认 4）
      animate      bool，默认 true（要口型必须有）
      scale        1.0 = 跟工程分辨率
      aid          多幕工程的幕 id
      from_sec     只导该秒数之后（与 to_sec 配对，缺一忽略）
      to_sec       只导到该秒数（须 > from_sec）
      wait         bool，默认 false（true 会阻塞直到导完，可能很久）

    注意：本命令**立刻返回**（async），进度用 export.progress 查。
    """
    import os as _os
    import threading as _th

    try:
        import export_parallel as _EP
    except Exception as e:
        return False, "并行导出模块不可用：%s" % e, None

    import video_model as _V

    proj = getattr(wb, "proj", None) or {}
    if not proj.get("tracks"):
        return False, "当前没有打开工程", None

    base = getattr(wb, "proj_dir", None) or _os.path.expanduser("~")
    stem = _os.path.splitext(_os.path.basename(str(base)))[0] or "export"
    path = str(args.get("path") or "") or _os.path.join(base, stem + ".mp4")

    # 注意：这里不能用 `args.get("x") or 默认值` 的写法。
    # Python 里 0 是假值，`0 or 2` 得到 2 —— 用户显式传 parallel=0
    # 会被静默改成 2，看起来"没生效"且不报错（实测踩到）。
    # 正确做法：先判 None。
    _raw_seg = args.get("segment_sec")
    try:
        seg_sec = float(_raw_seg) if _raw_seg is not None else 300.0
    except (TypeError, ValueError):
        seg_sec = 300.0
    # 下限放宽到 20 秒：子进程冷启动实测 1~3 秒，
    # 20 秒段启动开销占 5~15%，可接受；60 秒下限过严会让短工程无法分段。
    if seg_sec < 20:
        seg_sec = 20.0

    _raw_par = args.get("parallel")
    try:
        parallel = int(_raw_par) if _raw_par is not None else 2
    except (TypeError, ValueError):
        parallel = 2
    parallel = max(1, min(_EP.MAX_PARALLEL, parallel))

    _raw_w = args.get("workers")
    try:
        workers = int(_raw_w) if _raw_w is not None else 4
    except (TypeError, ValueError):
        workers = 4
    workers = max(1, min(16, workers))

    _raw_sc = args.get("scale")
    try:
        scale = float(_raw_sc) if _raw_sc is not None else 1.0
    except (TypeError, ValueError):
        scale = 1.0
    if scale <= 0:
        scale = 1.0
    anim = args.get("animate")
    if anim is None:
        anim = True
    aid = args.get("aid", getattr(wb, "_cur_aid", None))

    # v3.10.2：时间段导出（与 export.run 同口径：from_sec / to_sec）。
    #
    # 原来 export.parallel **完全不收时间段**，只导全片 ——
    # 于是「只导 55 秒区间 + 2 进程」这种用法根本用不上，
    # 调用方只能退回单进程的 export.run。
    #
    # 两者都给且 to > from 才生效，否则忽略（不让调用方猜错）。
    #
    # v3.10.2：统一区间校验（非有限数 / 越界 / 缺一）。
    # 传 dur 进去，让 to_sec 超出片尾时自动裁掉，
    # 起点越过片尾时明确报错 —— 而不是静默导 1 帧越界画面。
    _tr_dur = None
    try:
        _tr_dur = float(_V.project_duration(proj, aid))
    except Exception:
        _tr_dur = None
    # v3.10.3：fps 用于「不足 1 帧」校验
    try:
        _tr_fps = float(proj.get("fps") or 0) or None
    except Exception:
        _tr_fps = None
    _tr, _tr_err = _parse_time_range(args, dur=_tr_dur, fps=_tr_fps)
    if _tr_err:
        return False, _tr_err, None

    fps = float(proj.get("fps") or 30)
    W = max(2, int(round(int(proj.get("width") or 1920) * scale)) & ~1)
    H = max(2, int(round(int(proj.get("height") or 1080) * scale)) & ~1)
    seg_frames = max(15, int(round(seg_sec * fps)))

    # 工程快照：子进程要自己 load，所以先落一份 json
    proj_snapshot = _os.path.join(
        _os.path.dirname(_os.path.abspath(path)) or ".", "_parallel_proj.json")
    try:
        import json as _json
        _os.makedirs(_os.path.dirname(proj_snapshot) or ".", exist_ok=True)
        with open(proj_snapshot, "w", encoding="utf-8") as f:
            _json.dump(proj, f, ensure_ascii=False)
    except Exception as e:
        return False, "工程快照写入失败：%s" % e, None

    # v3.10.2：total 要按**实际导出区间**算，否则配 time_range 时
    # 进度条分母、段数都按全片算 —— 显示「1/40 段」实际只导 2 段。
    _full_total = max(1, int(round(_V.project_duration(proj, aid) * fps)))
    if _tr is not None:
        _f0 = max(0, int(round(_tr[0] * fps)))
        _f1 = min(_full_total, int(round(_tr[1] * fps)))
        total = max(1, _f1 - _f0)
    else:
        total = _full_total

    # ★ 2026-12-16（用户）：「一分钟以内的视频就不用分段了」
    #
    # 判定用**实际要导的时长**（配 time_range 时是区间长度，不是全片）。
    # 60 秒以内直接单片直出：
    #   · 分段边界有 I 帧，PSNR 掉到 28.4 dB（GOP 固有代价）
    #   · 子进程冷启动 1~3 秒，短片上占比太高
    #   · 短片撞上崩溃的概率远低于上述代价
    #
    # 口径统一在 `export_segments.should_segment()` —— 两个入口
    # （export.run / export.parallel）必须给出同一个结论。
    #
    # 注意：`_SEG2` 是别的函数里的局部导入，这里要自己导入一次。
    import export_segments as _SEG3
    _seg_total_sec = total / max(1e-9, fps)
    _do_seg, _no_seg_reason = _SEG3.should_segment(_seg_total_sec, seg_sec)
    if not _do_seg:
        nparts = 1
        # 直接按单段走（run_parallel 内部看到 1 段会退化成普通流程）
        seg_frames = max(int(total), int(seg_frames))
        _parallel_eff = 1
    else:
        nparts = max(1, (total + seg_frames - 1) // seg_frames)
        _parallel_eff = parallel

    box = {"done": None, "err": ""}
    wait_it = bool(args.get("wait"))

    # ★ P2：登记到 job_registry，让 `job.list` / `job.logs` 能看到这个任务。
    #
    # 为什么不能只靠 video_export 的进度快照：那个快照**只存一个任务**
    # （后启的覆盖先启的）。同时跑导出 + 语音批量时前者会冲掉后者。
    # 登记表按 job_id 分开存，互不覆盖。
    import job_registry as _JR
    _jid = _JR.start(
        "export_parallel",
        label=str(args.get("label") or os.path.basename(str(path)) or ""),
        total=total,
        meta={"path": path, "parts": nparts, "parallel": _parallel_eff,
              "segment_sec": seg_sec, "fps": fps,
              "size": [W, H], "segmented": bool(_do_seg)})
    _JR.log(_jid, "开始并行导出：%d 进程 × %d 段，%d 帧 @ %dx%d"
            % (_parallel_eff, nparts, total, W, H))

    def worker():
        try:
            import video_export as _VE
            # v3.8.5：**启动时就重置进度快照**。
            # 原来只在结束时写一次 -> 导出全程 export.progress 显示的是
            # 上一次的状态（或"没有正在进行的导出"），轮询方看不出在跑。
            # 剧本创作会话实测：短工程完全捕不到进度。
            with __import__("contextlib").suppress(Exception):
                _VE.export_progress_reset(path, fps=fps, frames_total=total)
                _VE.export_progress_set_stage("parallel")

            # 段完成时把进度换算成帧数写进快照，让 export.progress 有意义。
            # run_parallel 每完成一段回调一次 (done_parts, total_parts, msg)。
            # run_parallel 的 on_progress 签名为 (done, total, msg)，
            # 其中 (done, total) 在**帧级**回调时是「已写帧 / 总帧数」，
            # 在段级回调时同样是帧数（内部已换算）。
            #
            # 注意：并行导出是乱序完成的，回调值可能**回退**
            # （实测序列 100 -> 50 -> 100 -> 200），因为「扫描到的已写帧」
            # 和「已完成段的累计帧」是两条线，交织上报。
            # 进度条不能倒退，所以这里取 max 单调化。
            _last_prog = {"v": -1}

            def _on_prog(done_f, total_f, msg=""):
                with __import__("contextlib").suppress(Exception):
                    if not isinstance(done_f, int) or done_f < 0:
                        _VE.export_progress_set_stage("merging")
                        _JR.update(_jid, stage="merging")
                        _JR.log(_jid, "进入合并阶段")
                        return
                    # 用外层已算好的 total（总帧数）。
                    # 原来写的是 total_frames_hint —— 那个变量**从未定义**，
                    # 于是这里每帧抛 NameError 被 suppress 吞掉，
                    # 进度永远不更新（实测排查半小时才定位）。
                    v = min(int(total or 0) or 10 ** 9, max(0, done_f))
                    if v < _last_prog["v"]:
                        v = _last_prog["v"]      # 单调不回退
                    _last_prog["v"] = v
                    _VE.export_progress_update(v, stage="parallel")
                    # P2：同步到登记表
                    _JR.update(_jid, done=v, total=total, stage="parallel")
                    if msg:
                        _JR.log(_jid, str(msg))

            ok, msg, info = _EP.run_parallel(
                proj, path, fps, (W, H), seg_frames,
                proj_path=proj_snapshot, aid=aid, animate=bool(anim),
                workers=workers, scale=scale, parallel=_parallel_eff,
                timeout_per_part=7200, on_progress=_on_prog,
                time_range=_tr,     # v3.10.2：只导指定秒数区间
                proj_dir=getattr(wb, "proj_dir", None))
            box["done"] = (ok, msg, info)
            _JR.finish(_jid, bool(ok), str(msg))
            _JR.log(_jid, "结束：%s" % ("成功" if ok else "失败"),
                    "info" if ok else "error")
            with __import__("contextlib").suppress(Exception):
                _VE.export_progress_set_stage("done" if ok else "failed")
                _VE.export_progress_done(ok, msg)
        except Exception as e:
            box["done"] = (False, "并行导出异常：%r" % (e,), {})
            box["err"] = repr(e)
            _JR.finish(_jid, False, "并行导出异常：%r" % (e,))
            _JR.log(_jid, "异常：%r" % (e,), "error")
            with __import__("contextlib").suppress(Exception):
                import video_export as _VE2
                _VE2.export_progress_done(False, "并行导出异常：%r" % (e,))

    th = _th.Thread(target=worker, daemon=True, name="par-export")
    th.start()

    if wait_it:
        th.join()
        ok, msg, info = box["done"] or (False, "无结果", {})
        # v3.10.2：wait 路径回的是 run_parallel 的 info，那里已经有
        # time_range / frames_total / frames_full（见 export_parallel）。
        # 这里补上本次调用的进程数与段时长，免得调用方只能看到 parts。
        if isinstance(info, dict):
            info.setdefault("parallel", _parallel_eff)
            info.setdefault("segment_sec", seg_sec)
        return ok, msg, info

    # v3.10.2：文案与 info 都带上区间信息，否则配 from_sec/to_sec 时
    # 调用方看到「%d 段」不知道那是区间内的段数还是全片的。
    _rng_txt = ("，区间 %.1f~%.1fs" % _tr) if _tr else ""
    # ★ 2026-12-16：不分段时不要把「每段 N 秒」写进消息 ——
    # 那是用户传的参数，但实际没切段，写出来会让人以为分了段。
    if not _do_seg:
        _msg = ("已启动导出（单片直出，%.1fs / %d 帧%s）-> %s；%s"
                % (_seg_total_sec, total, _rng_txt, path, _no_seg_reason))
    else:
        _msg = ("已启动并行导出（%d 进程 × %d 段，每段 %.0f 秒%s）-> %s"
                % (_parallel_eff, nparts, seg_sec, _rng_txt, path))
    return True, _msg, {
        "path": path, "async": True, "parallel": _parallel_eff,
        "parts": nparts, "segment_sec": seg_sec,
        "segmented": bool(_do_seg),
        "no_segment_reason": _no_seg_reason if not _do_seg else "",
        # P2：任务 id —— 调用方拿它去 job.logs 查详细日志
        "job_id": _jid,
        "workers": workers, "animate": bool(anim),
        "frames_total": total,
        "time_range": list(_tr) if _tr else None,
        "frames_full": _full_total}


def _cmd_project_save(wb, args):
    """保存工程。args: path（可选，另存为）/ force（强制覆盖磁盘较新时也存）。

    v3.7.16：默认**不会**覆盖比内存新的磁盘文件（用户报「project.save 会把
    内存里的旧状态写回磁盘覆盖我的修改」）。要强存传 force=true。

    v3.8.6（DSH 联动反馈的两个 bug）：

    BUG ① `save_as()` 不收参数
        原来这里写 `wb.save_as(str(args["path"]))`，但 `save_as(self)`
        只弹对话框、不接受路径 -> `TypeError: save_as() takes 1
        positional argument but 2 were given`。
        `save_as` 已改成收 path（给了就不弹框）。

    BUG ② 返回值回的是 `proj_dir` 而不是**实际写入的文件**
        隔壁实测：`project.save` 返回 `{'dir': '.../projects/5'}`，
        但真实工程在 `.../projects/5话`。静默写到别处比报错更危险 —
        调用方无法核对，下次 load 会读到旧文件。
        现在返回 `{'dir', 'file', 'existed'}`，`file` 是绝对路径，
        调用方可以直接 `os.path.isfile` 验证。

    BUG ③ `proj_dir` 为空时不该弹对话框
        `save_project(force=...)` 在 `proj_dir` 为空时会 `getExistingDirectory`
        —— 联动场景没有用户点框，那不是「保存成功」而是卡住或落到随机目录。
        这里显式要求 path，缺失就明确报错。
    """
    want_path = str(args.get("path") or "").strip()
    try:
        if want_path:
            r = wb.save_as(want_path)
            # save_as 返回 bool（save_project 的返回）或 None
            if r is False:
                return False, "保存失败：写入 %s 未成功" % want_path, None
        else:
            if not getattr(wb, "proj_dir", None):
                # 没有工程目录：不能靠弹框（联动场景没人点）
                return False, ("当前工程还没有目录。请传 path 指定保存目录"
                               "（例如 projects/5话）。"), None
            ok = wb.save_project(force=bool(args.get("force")))
            if not ok:
                return False, "保存被拒绝：磁盘文件比内存新（已被外部修改）。" \
                              "确认要覆盖请传 force=true", None
    except Exception as e:
        return False, "保存失败: %s" % e, None

    # ---- 返回**实际落盘路径**，供调用方校验 ----
    d = getattr(wb, "proj_dir", None) or ""
    abs_dir = os.path.abspath(d) if d else ""
    abs_file = os.path.join(abs_dir, "video_project.json") if abs_dir else ""
    existed = bool(abs_file) and os.path.isfile(abs_file)
    return True, "已保存", {
        "dir": abs_dir.replace("\\", "/"),
        "file": abs_file.replace("\\", "/"),
        "existed": existed,
        "size": (os.path.getsize(abs_file) if existed else 0),
    }


def _cmd_project_dof_blur(wb, args):
    """project.dof_blur {on?}：景深模糊**总开关**。

    ★ 2026-12-25（用户：「给景深模糊整个开关,不用一直开着模糊」）：

    - 不带 on（或缺省）→ 只查询当前状态，不改工程。
    - on=true  → 开启：移除 proj["dof_blur"] 字段（JSON 回到老工程形态）。
    - on=false → 关闭：proj["dof_blur"]=False，合成时**全部三类**景深
      模糊短路——① setFocus 聚焦离焦、② setBlur 槽位虚化、③ 相机自动
      景深；但景深视差（近大远小）与运镜不受影响。
    - 只改内存工程；要落盘请接着 project.save。
    - 缺省 True：没写字段的老工程一切照旧。
    """
    proj = getattr(wb, "proj", None)
    if proj is None:
        return False, "当前没有打开的工程", None
    if "on" in args:
        try:
            if bool(args.get("on")):
                proj.pop("dof_blur", None)
            else:
                proj["dof_blur"] = False
            # 触发预览重绘（脏标记），让开关立即在预览里可见
            for m in ("mark_dirty", "invalidate", "update", "repaint"):
                f = getattr(wb, m, None)
                if callable(f):
                    try:
                        f()
                        break
                    except Exception:
                        continue
        except Exception as e:
            return False, "切换景深模糊开关失败: %s" % e, None
    on = bool(proj.get("dof_blur", True))
    return True, "景深模糊已%s" % ("开启" if on else "关闭"), {
        "dof_blur": on,
        "hint": ("" if on else "导出前如需恢复模糊，project.dof_blur {\"on\":true}"),
    }


def _cmd_preview_frame_errors(wb, args):
    """preview.frame_errors：读**取帧失败**累计表（只读诊断）。

    compose_frame 每轨取帧失败会被 try/except 吞掉继续合成（导出/预览
    不中断），明细记录在 video_export._FRAME_ERRS 里。这条命令把它读
    出来给 Agent 看 —— 「某条立绘轨突然不渲染」这类问题的第一手证据。

    返回 rows: [{n, clip, kind, path, err, where}]，
    按次数降序。n=0 不存在（只在有失败时有行）。
    """
    try:
        import video_export as VE
        rows = VE.frame_errors()
    except Exception as e:
        return False, "读取取帧失败表出错: %s" % e, None
    limit = args.get("limit")
    try:
        limit = int(limit) if limit else 50
    except Exception:
        limit = 50
    return True, ("%d 条取帧失败记录" % len(rows)) if rows else "无取帧失败", {
        "rows": rows[:max(1, limit)],
        "total": len(rows),
    }


def _cmd_history(wb, args):
    """撤销/重做。args: action=undo|redo。"""
    a = str(args.get("action") or "undo")
    try:
        (wb.undo if a == "undo" else wb.redo)()
    except Exception as e:
        return False, "%s 失败: %s" % (a, e), None
    return True, "已%s" % ("撤销" if a == "undo" else "重做"), {"action": a}


def _cmd_timeline_play(wb, args):
    """播放控制。args: action=play|pause|stop|toggle, t（seek 用）。"""
    a = str(args.get("action") or "toggle")
    try:
        if args.get("t") is not None:
            wb.seek(float(args["t"]))
            return True, "已跳到 %.2fs" % float(args["t"]), {"t": wb._t}
        if a == "play":
            if not getattr(wb, "_playing", False): wb.toggle_play()
        elif a in ("pause", "stop"):
            if getattr(wb, "_playing", False): wb.toggle_play()
        else: wb.toggle_play()
    except Exception as e:
        return False, "播放控制失败: %s" % e, None
    return True, "已执行 %s" % a, {"playing": getattr(wb, "_playing", False),
                                "t": getattr(wb, "_t", 0.0)}


_HANDLERS = {
    "project.new": _cmd_project_new,
    "project.load": _cmd_project_load,
    # v3.11.27：列出可用工程（C++ 端欢迎页/工程选择用）
    "project.list": _cmd_project_list,
    "scene.set_bg": _cmd_scene_set_bg,
    "figure.add": _cmd_figure_add,
    "figure.move": _cmd_figure_move,
    # v3.11.16：布局关键帧缓动（速度曲线）
    "figure.ease": _cmd_figure_ease,

    "figure.curves": _cmd_figure_curves,    "ease.list": _cmd_figure_ease_list,
    "figure.remove": _cmd_figure_remove,
    # v3.11.18：不透明度（静态 / 关键帧动画 / 淡入淡出）
    "alpha.get": _cmd_alpha_get,
    "alpha.keyframe": _cmd_alpha_keyframe,
    "alpha.set": _cmd_alpha_set,
    # v3.11.3：欢迎页可用命令（也在 _handle 的 _WELCOME_CMDS 白名单里）
    "app.state": lambda wb, args: run_welcome_command("app.state", args),
    "app.ping": lambda wb, args: run_welcome_command("app.ping", args),
    # ★ v3.11.3：`app.open_project` **不能**在这里注册成欢迎页版本 ——
    # 它本来就有完整实现（`_cmd_app_open_project`，带未保存改动守卫 /
    # save / force）。注册成 lambda 会把它覆盖掉、丢掉守卫。
    # 欢迎页阶段的打开走 `_handle` 里 `_WB is None` 那条分支。
    "app.new_project": lambda wb, args: run_welcome_command(
        "app.new_project", args),
    "app.welcome": lambda wb, args: run_welcome_command("app.welcome", args),
    # v3.11.2：音频音量/声道（静态 + 关键帧平滑）
    "audio.get": _cmd_audio_get,
    "audio.set": _cmd_audio_set,
    # v3.11.2：人物「跟随前一个片段」
    "follow.get": _cmd_follow_get,
    "follow.set": _cmd_follow_set,
    "motion.play": _cmd_motion_play,
    "motion.set": _cmd_motion_set,
    "expression.set": _cmd_expression_set,
    "catalog.get": _cmd_catalog_get,
    "say": _cmd_say,
    "timeline.seek": _cmd_timeline_seek,
    "snapshot": _cmd_snapshot,
    "webgal.export": _cmd_webgal_export,
    "runtime.status": _cmd_runtime_status,
    "state.get": _cmd_state,
    # v3.11.7：工程语义采样（Agent「理解工程」的核心入口）
    "timeline.sample": _cmd_timeline_sample,
    "project.summary": _cmd_project_summary,
    "project.revision": _cmd_project_revision,

    "job.list": _cmd_job_list,

    "op.audit": _cmd_op_audit,
    "op.log": _cmd_op_log,
    "op.clear": _cmd_op_clear,
    "job.logs": _cmd_job_logs,
    "job.get": _cmd_job_get,
    "dialogue.inspect": _cmd_dialogue_inspect,
    "clip.inspect": _cmd_clip_inspect,
    # v3.11.9：工程自动体检（六类，导出前统一入口）
    "project.validate": _cmd_project_validate,
    # v3.11.19：工程自动修复（validate 的闭环）
    "project.repair_plan": _cmd_project_repair_plan,
    "project.repair_apply": _cmd_project_repair_apply,
    # v3.11.20：整片缩略图总览
    "preview.contact_sheet": _cmd_preview_contact_sheet,

    "preview.frame": _cmd_preview_frame,
    "preview.frame_errors": _cmd_preview_frame_errors,
    "preview.compare": _cmd_preview_compare,
    "preview.range": _cmd_preview_range,
    # v3.11.14：编辑事务与计划（阶段 4）
    "edit.begin": _cmd_edit_begin,
    "edit.commit": _cmd_edit_commit,
    "edit.rollback": _cmd_edit_rollback,
    "edit.status": _cmd_edit_status,
    "edit.plan": _cmd_edit_plan,
    # v3.11.11：画幅预设（21:9 等）
    "aspect.list": _cmd_aspect_list,
    # G4：assets.query 主线程兜底入口（正常走 _handle 的 HTTP 线程专用分支，
    # 这里保证 run_command 直调/D2 面板等场景同样可用——纯读，无 Qt）
    "assets.query": lambda wb, args: _assets_query(args),
    # K2（task-73）：素材体检（纯读；正常走 _handle 的 HTTP 线程分支，
    # 这里保证 run_command 直调同样可用）
    "assets.check": _cmd_assets_check,
    # ---- F2-L4（v3.5）：多幕 / 分支 / 变量 ----
    "act.list": _cmd_act_list,
    "act.add": _cmd_act_add,
    "act.switch": _cmd_act_switch,
    "act.rename": _cmd_act_rename,
    "act.duplicate": _cmd_act_duplicate,
    "act.remove": _cmd_act_remove,
    "act.next": _cmd_act_next,
    "act.script": _cmd_act_script,
    "choice.set": _cmd_choice_set,
    "choice.remove": _cmd_choice_remove,
    "jump.set": _cmd_jump_set,
    "jump.remove": _cmd_jump_remove,
    "var.set": _cmd_var_set,
    "var.list": _cmd_var_list,
    # ---- v3.6.2：运镜 / 光效 / 投影 / 批量操作 ----
    "camera.apply": _cmd_camera_apply,
    "camera.move": _cmd_camera_move,
    "layout.inspect": _cmd_layout_inspect,
    "layout.simplify": _cmd_layout_simplify,
    "track.depth": _cmd_track_depth,
    "focus.set": _cmd_focus_set,
    "light.apply": _cmd_light_apply,
    "light.list": _cmd_light_list,
    "shadow.add": _cmd_shadow_add,
    "shadow.remove": _cmd_shadow_remove,
    "batch.run": _cmd_batch_run,
    # ---- v3.6.2 第二批：轨道/剪辑/滤镜/特效/转场/导出/存档/历史/播放 ----
    "track.add": _cmd_track_add,
    "track.list": _cmd_track_list,
    "track.move": _cmd_track_move,
    "dialogue.edit": _cmd_dialogue_edit,
    "dialogue.remove": _cmd_dialogue_remove,
    "effects.list": _cmd_effects_list,
    "effects.remove": _cmd_effects_remove,
    "clip.add": _cmd_clip_add,
    "clip.move": _cmd_clip_move,
    "clip.trim": _cmd_clip_trim,
    "clip.remove": _cmd_clip_remove,
    "clip.split": _cmd_clip_split,
    # v3.11.13：批量快切（参考片高潮段 24 镜 0.6s）
    "clip.rapidcut": _cmd_clip_rapidcut,
    "film.filter": _cmd_film_filter,
    # v3.11.1：clip 级滤镜读写（film.filter 只能套预设，这两条可改任意参数）
    "filter.get": _cmd_filter_get,
    "filter.set": _cmd_filter_set,
    "filter.keyframe": _cmd_filter_keyframe,
    # v3.11.21：三类滤镜目录 + 高斯模糊
    "filter.catalog": _cmd_filter_catalog,
    "stage.effect": _cmd_stage_effect,
    "transition.set": _cmd_transition_set,
    "bgm.fade": _cmd_bgm_fade,
    "export.run": _cmd_export_run,
    # v3.8.2：强制停止正在跑的视频导出（此前联动只能启动、无法叫停）
    "export.stop": _cmd_export_stop,
    # v3.8.3：查导出进度（帧数/速度/ETA），纯内存读取
    "export.progress": _cmd_export_progress,
    # v3.8.3：从上次中断处继续导出（分段导出的恢复入口）
    "export.resume": _cmd_export_resume,
    # v3.8.4：多进程并行导出（时间分段，段间真并行）
    "export.parallel": _cmd_export_parallel,
    # v3.8.3：时间轴与背景切换一致性检查（纯只读）
    "project.audit_timeline": _cmd_project_audit_timeline,
    "project.save": _cmd_project_save,
    "project.dof_blur": _cmd_project_dof_blur,
    # ---- v3.8.3 全权掌控：重启与选工程 ----
    "app.open_project": _cmd_app_open_project,
    "app.restart": _cmd_app_restart,
    "history.do": _cmd_history,
    "timeline.play": _cmd_timeline_play,
    # ---- 语音（v3.6.2 后）：转发到 voice_commands ----
    # 正常走 HTTP 线程直跑（见 _handle 的 voice.* 分支）；这里注册是为了
    # run_command 直调也能用（D2 面板 / 自动化脚本场景）。
    "voice.status": lambda wb, args: _voice_dispatch("voice.status", args),
    "voice.probe": lambda wb, args: _voice_dispatch("voice.probe", args),
    "voice.list": lambda wb, args: _voice_dispatch("voice.list", args),
    "voice.stats": lambda wb, args: _voice_dispatch("voice.stats", args),
    "voice.validate": lambda wb, args: _voice_dispatch("voice.validate", args),
    # v3.11.15：语音合成（8话 109 句待配的解法）
    "voice.map": _cmd_voice_map,
    "voice.synth": _cmd_voice_synth,
    "voice.batch": _cmd_voice_batch,
    "voice.import": lambda wb, args: _voice_dispatch("voice.import", args),
    "voice.remove": lambda wb, args: _voice_dispatch("voice.remove", args),
    "voice.refs": lambda wb, args: _voice_dispatch("voice.refs", args),
    "voice.refs.add": lambda wb, args: _voice_dispatch("voice.refs.add", args),
    "voice.refs.rm": lambda wb, args: _voice_dispatch("voice.refs.rm", args),
    "voice.refs.pick": lambda wb, args: _voice_dispatch("voice.refs.pick", args),
    "voice.refs.sel": lambda wb, args: _voice_dispatch("voice.refs.sel", args),
    "voice.refs.unsel": lambda wb, args: _voice_dispatch("voice.refs.unsel", args),
    # ---- v3.6.4：口型匹配（**改 wb.proj**，必须走主线程，不进 HTTP_ONLY）----
    "lip.status": lambda wb, args: _lip_dispatch(wb, "lip.status", args),
    "lip.list": lambda wb, args: _lip_dispatch(wb, "lip.list", args),
    "lip.bind": lambda wb, args: _lip_dispatch_render(wb, "lip.bind", args),
    "lip.unbind": lambda wb, args: _lip_dispatch_render(wb, "lip.unbind", args),
    # ---- v3.7.0：口型自动匹配 / 一键重算 / 覆盖率查询 ----
    "lip.auto": lambda wb, args: _lip_dispatch_render(wb, "lip.auto", args),
    "lip.split": lambda wb, args: _lip_dispatch_render(wb, "lip.split", args),
    "lip.recalc": lambda wb, args: _lip_dispatch_render(wb, "lip.recalc", args),
    "lip.cover": lambda wb, args: _lip_dispatch(wb, "lip.cover", args),
}

# ★ v3.11.12：给「能定位到 clip 的写命令」统一包一层 effect 自证。
# 做成装饰器而不是逐个改，见 _effect_wrap 的说明。
_EFFECT_WRAPPED = {
    "alpha.set":      ("alpha", "sample"),
    "alpha.keyframe": ("alpha", "sample"),
    "audio.set":      ("gain", "sample"),
    "motion.set":     (None, "data"),
    "expression.set": (None, "data"),
}
for _k, (_sk, _lv) in _EFFECT_WRAPPED.items():
    if _k in _HANDLERS:
        _HANDLERS[_k] = _effect_wrap(_HANDLERS[_k], shadow_key=_sk,
                                     level=_lv)



def _lip_dispatch(wb, cmd, args):
    """口型命令转调（lip_commands 独立模块）。

    与 _voice_dispatch 的区别：口型要读写 `wb.proj`，**必须在主线程**，
    所以不做 HTTP 直跑（HTTP_ONLY 里也没有它们）。
    """
    import lip_commands as LC
    return LC.run(wb, cmd, args)


def _lip_dispatch_render(wb, cmd, args):
    """写类口型命令：执行成功后刷新预览，让嘴立刻跟上。

    刷新失败一律静默 —— 命令本身已经成功了，不能因为重绘出错就报失败
    （会让 AI 以为没绑上、反复重试）。
    """
    ok, msg, data = _lip_dispatch(wb, cmd, args)
    if ok:
        with contextlib.suppress(Exception):
            wb.render_frame(float(getattr(wb, "_t", 0.0) or 0.0))
    return ok, msg, data


def _voice_dispatch(cmd, args):
    """语音命令转调（voice_commands 独立模块，见其 docstring）。

    返回 (ok, msg, data)。这些命令全是纯文件系统 / 网络 I/O，不碰 Qt。
    """
    import voice_commands as VC
    return VC.run(cmd, args)


def _unwrap_ps_arrays(v, depth=0):
    """把 PowerShell `ConvertTo-Json` 的数组包装拆掉。

    ## 为什么需要

    PowerShell 遇到 `Object[]` 会序列化成：

        {"value": [ ... ], "Count": 2}

    于是 Agent 传 `keyframes=$kf` 到服务端就成了对象而不是数组，
    报「keyframes 必须是数组」—— 看起来像调用方数据格式错，
    实际是传输层多包了一层壳。

    这不是木偶的 bug，但木偶是受害方，而且报错信息会把人引到错方向。

    ## 判据（要严，避免误伤）

    只有**恰好**含 `value`（可另带 `Count`）且 `value` 是 list 时才拆。
    多一个别的键就不动 —— 那种情况更可能是调用方真的想传一个
    带 `value` 字段的对象。

    ## 为什么放在 args 预处理而不是各命令里

    放各命令里必漏（这个项目已经因为「各处各写一遍」漏过跟随逻辑）。
    在唯一入口统一处理，新命令自动受益。
    """
    if depth > 6:
        return v
    if isinstance(v, dict):
        # 先递归子项
        out = {k: _unwrap_ps_arrays(x, depth + 1) for k, x in v.items()}
        keys = set(out.keys())
        # 严格判据：只允许 value / Count 两个键
        if "value" in out and keys <= {"value", "Count"} \
                and isinstance(out.get("value"), list):
            return [_unwrap_ps_arrays(x, depth + 1)
                    for x in out["value"]]
        return out
    if isinstance(v, list):
        return [_unwrap_ps_arrays(x, depth + 1) for x in v]
    return v


def _looks_like_mojibake(args, depth=0):
    """检测参数里有没有编码损坏的痕迹。

    ## 为什么需要（P2-6）

    用户实测：PowerShell 用 Invoke-WebRequest -Body 字符串
    发中文时，未指定 UTF-8 就会把中文变成问号：

        role="爱音"  ->  服务端收到 "??"
        报错: 找不到角色 '??' 的轨道

    这个报错**把人引到错方向** —— 看起来像角色名写错，
    实际是传输层编码丢了。

    ## 判据

    字符串里含连续的问号（2 个以上）且原字符串本身没有中文
    —— 因为真的想传 "??" 这种名字极罕见，而丢失后
    一定是连续的问号。宁可多提一句提示，也不要让人查半天。

    返回命中的字段名列表（空则无疑似）。
    """
    import re as _re
    hits = []
    if depth > 4:
        return hits

    def _scan(v, path):
        if isinstance(v, str):
            if v.count("?") >= 2 and not _re.search(u"[\u4e00-\u9fff]", v):
                # 排除明显不是名字的长串（如正则、URL query）
                if len(v) <= 120 and "://" not in v:
                    hits.append(path)
        elif isinstance(v, dict):
            for k, x in list(v.items())[:60]:
                _scan(x, (path + "." + str(k)) if path else str(k))
        elif isinstance(v, list):
            for i, x in enumerate(v[:40]):
                _scan(x, "%s[%d]" % (path, i))

    _scan(args, "")
    return hits


def _run_command_inner(wb, cmd, args):
    """真正的执行体（不含审计）。

    ★ P0-1：这里用 `mark_cmd` 标记「正在执行命令」。
    事务层的 `bump_revision` 据此区分两种 revision 推进：

        事务内命令的推进（本函数包裹期间）  -> 记为本事务自己的写入
        用户在 UI 上直接拖动（不经过这里）  -> 记为外部修改

    没有这个标记时，两者都会在栈非空时到达 bump，无法区分 ——
    结果是 commit 要么永远冲突（P0-1 的现象），要么永远不冲突
    （用户改动被覆盖）。
    """
    fn = _HANDLERS.get(str(cmd or ""))
    if fn is None: return False, "未知命令: %s" % cmd, None
    # ★ P1-3：解掉 PowerShell 的数组包装
    args = _unwrap_ps_arrays(args)
    try:
        import edit_txn as _ET_MARK
        _ET_MARK.mark_cmd(enter=True)
    except Exception:
        _ET_MARK = None
    try:
        ok, msg, data = fn(wb, args)
    except Exception as e:
        return False, "命令执行异常: %s: %s" % (type(e).__name__, e), None
    finally:
        if _ET_MARK is not None:
            with contextlib.suppress(Exception):
                _ET_MARK.mark_cmd(enter=False)
    # ★ P2-6：失败时先看一眼参数里有没有编码损坏。
    #
    # 用户实测：PowerShell 不带 UTF-8 发中文，role="爱音" 变成 "??"，
    # 服务端报「找不到角色 '??' 的轨道」——看起来像角色名写错，
    # 实际是传输层丢了编码。这个报错把人引到错方向。
    #
    # 只在**失败**时检查（成功时多一句话只会干扰）。
    if not ok:
        with contextlib.suppress(Exception):
            _moj = _looks_like_mojibake(args)
            if _moj:
                msg = ("%s\n\n⚠ 参数里 %s 看起来像**编码损坏**"
                       "（连续问号、无中文）。"
                       "很可能不是你的参数写错，而是发送时没指定 UTF-8："
                       "PowerShell 请用 -Body ([Text.Encoding]::UTF8.GetBytes(json))"
                       "，curl 请加 --data-binary 并确保文件是 UTF-8。"
                       % (msg, "、".join(_moj[:3])))
    return ok, msg, data


def run_command(wb, cmd, args):
    """主线程执行一条命令，返回 (ok, msg, data)。

    ★ P2：外面挂了一层**审计**（`op_audit`）。

    为什么挂在 run_command 上而不是逐个命令改：
        它是**唯一入口**，一处挂上全部生效。
        逐个改必漏 —— 这一轮已经因为「各处各写一遍」漏过一次
        （跟随逻辑散在 4 处，漏了实时预览那条）。

    审计失败**绝不影响**命令本身（内部全 suppress）。
    """
    return _run_command_inner(wb, cmd, args)


def drain():
    """主线程：排空待处理命令队列（由 _schedule 触发）。"""
    wb = _WB
    if wb is None: return
    while True:
        try:
            cmd, args, reply = _PENDING.get_nowait()
        except queue.Empty:
            return
        ok, msg, data = run_command(wb, cmd, args)
        with contextlib.suppress(Exception): reply.put({"ok": ok, "msg": msg, "data": data})


def _schedule(wb, fn):
    """把 fn 投递回 wb 所在线程（主线程）执行。

    优先 QObject.after；本机 PySide6 实测 QWidget 无 after，退化用
    QTimer.singleShot(0, wb, fn)（**必须带 receiver**，否则单 Shot 会绑定到
    调用方线程——HTTP 线程没有事件循环，定时器永不触发）。Qt 只在这里惰性
    import，模块 import 期保持纯 stdlib。"""
    with contextlib.suppress(Exception):
        wb.after(0, fn)
        return
    from PySide6.QtCore import QTimer
    QTimer.singleShot(0, wb, fn)


# ══════════════════════════════════════════════════════════════════
#  欢迎页模式（v3.11.3）
# ══════════════════════════════════════════════════════════════════
#
# 用户要求：「可以在欢迎页就默认开启 dsh 联动，另外把打开工程的命令也加入联动表」
#
# 欢迎页阶段还没有 VideoWorkbench（打开工程才建），所以：
#   · `_WB = None` 也要能把服务跑起来（`start(None)`）
#   · 少数「不需要工作台」的命令放行（下面 _WELCOME_HANDLERS）
#   · 打开工程后由主程序 `attach(wb)` 把真实工作台挂上来
#
# `_APP_HOOK` 由主程序注入，用来「回到主线程执行」而不持有 wb 引用。

_APP_HOOK = None          # {"schedule": fn(fn_to_run), "welcome": fn(cmd,args)}
_WELCOME_HANDLERS = {}


def set_app_hook(schedule=None, welcome=None, open_project=None,
                 welcome_back=None, new_project=None):
    """主程序注入「欢迎页模式」所需的回调（都是可选的）。

    schedule(fn) -> None
        把 fn 投递回 Qt 主线程执行。欢迎页阶段没有 wb，不能像
        `_schedule(wb, fn)` 那样拿 wb 当 receiver 上下文，所以单独一条。

    welcome(cmd, args) -> (ok, msg, data) | None
        在主线程执行「欢迎页能用的命令」。返回 None 表示不认识该命令，
        由本模块的默认实现兜。

    open_project(dir) -> (ok, msg, data)
        在欢迎页打开某个工程（切到工作台）。这是 **app.open_project**
        真正干活的地方 —— 本模块不知道该建哪种窗口。

    new_project(width, height, fps, name) -> (ok, msg, data)
        在欢迎页新建一个空工程并进工作台（**app.new_project**）。

    welcome_back() -> (ok, msg, data)
        从工作台回到欢迎页。
    """
    global _APP_HOOK
    _APP_HOOK = {}
    if schedule is not None:
        _APP_HOOK["schedule"] = schedule
    if welcome is not None:
        _APP_HOOK["welcome"] = welcome
    if open_project is not None:
        _APP_HOOK["open_project"] = open_project
    if welcome_back is not None:
        _APP_HOOK["welcome_back"] = welcome_back
    if new_project is not None:
        _APP_HOOK["new_project"] = new_project
    return True


def _schedule_app(fn):
    """把 fn 投递回主线程（欢迎页模式）。

    优先用主程序注入的 schedule；没有就自己用 QCoreApplication 当 receiver。

    ⚠ **必须带 receiver**：`QTimer.singleShot(0, fn)`（不带 receiver）
    会把定时器绑到**调用方线程**，而调用方是 HTTP 线程 —— 它没有事件
    循环，定时器永远不触发，命令就一直是「超时」。

    ⚠ **不要用 `app` 这个名字**：本模块里没有 `app` 变量，写了就是
    `NameError`（`l2d_rig_qt._welcome_gate` 里踩过一次）。
    用 `QCoreApplication.instance()`：它永远存活在创建它的线程（主线程）。
    """
    hk = _APP_HOOK or {}
    sched = hk.get("schedule")
    if callable(sched):
        sched(fn)
        return
    from PySide6.QtCore import QCoreApplication, QTimer
    inst = QCoreApplication.instance()
    if inst is None:
        raise RuntimeError("没有 QCoreApplication，无法调度到主线程")
    QTimer.singleShot(0, inst, fn)


def run_welcome_command(cmd, args):
    """在主线程执行一条「欢迎页可用」的命令 -> (ok, msg, data)。

    优先问主程序注入的 welcome 回调（它知道怎么切窗），
    否则用本模块的默认实现。
    """
    hk = _APP_HOOK or {}
    fn = hk.get("welcome")
    if callable(fn):
        try:
            r = fn(str(cmd or ""), args or {})
            if r is not None:
                return r
        except Exception as e:
            return False, "欢迎页回调异常: %r" % (e,), None
    return _welcome_default(cmd, args or {})


def _welcome_default(cmd, args):
    """欢迎页命令的默认实现（主程序没注入时的兜底 + 自检用）。"""
    if cmd == "app.ping":
        return True, "pong（欢迎页模式）", {"welcome": True}
    if cmd == "app.state":
        return True, ("欢迎页" if not is_bound() else "工作台"), {
            "welcome": not is_bound(),
            "bound": is_bound(),
            "port": _PORT,
        }
    if cmd == "app.open_project":
        d = str(args.get("dir") or args.get("path") or "").strip()
        if not d:
            return False, "缺少 dir（工程目录）", None
        if not os.path.isdir(d):
            return False, "目录不存在: %s" % d, None
        hk = _APP_HOOK or {}
        opener = hk.get("open_project")
        if not callable(opener):
            return False, ("主程序未注入「打开工程」回调，无法在欢迎页打开。"
                           "请在设置里先手动打开一次工程。"), None
        return opener(d)
    if cmd == "app.new_project":
        # 欢迎页新建工程（用户要求「把新建工程的权限也放入联动表」）
        #
        # ★ 注意不能写 `args.get("fps") or 30` —— 那是「falsy 即默认」，
        # 会把 fps=0 / width=0 这种**明确给了的非法值**悄悄变成默认值，
        # 于是「传 0 却建出 1920x1080@30」而不是报错。
        # 这里用 `is None` 判「有没有给」。
        hk = _APP_HOOK or {}
        creator = hk.get("new_project")
        args = args or {}

        def _pick(*keys, **kw):
            default = kw.get("default")
            for k in keys:
                if args.get(k) is not None:
                    return args.get(k), True
            return default, False

        # ★ v3.11.11：优先按画幅名（与 project.new 同口径）
        aspect = str(args.get("aspect") or "").strip()
        if aspect:
            try:
                import aspect_presets as AP
                _hint = args.get("height_hint")
                w, h, _desc = AP.resolve(
                    aspect, height=int(_hint) if _hint else None)
            except ValueError as e:
                return False, str(e), None
            except Exception as e:
                return False, "画幅解析失败: %r" % (e,), None
            try:
                fps = float(args.get("fps") if args.get("fps") is not None
                            else 30)
            except (TypeError, ValueError):
                return False, "fps 必须是数字", None
        else:
            raw_w, _gw = _pick("width", "w", default=1920)
            raw_h, _gh = _pick("height", "h", default=1080)
            raw_fps, _gf = _pick("fps", default=30)
            try:
                w = int(raw_w)
                h = int(raw_h)
                fps = float(raw_fps)
            except (TypeError, ValueError):
                return False, ("width/height/fps 必须是数字（收到 %r/%r/%r）"
                               % (raw_w, raw_h, raw_fps)), None

        if not (16 <= w <= 8192 and 16 <= h <= 8192):
            return False, ("width/height 超出范围 16~8192（收到 %dx%d）"
                           % (w, h)), None
        if not (1.0 <= fps <= 240.0):
            return False, "fps 超出范围 1~240（收到 %g）" % fps, None
        if not callable(creator):
            return False, ("主程序未注入「新建工程」回调，无法在欢迎页新建。"
                           "请先手动进一次工作台。"), None
        return creator(w, h, fps, str(args.get("name") or ""))
    if cmd == "app.welcome":
        hk = _APP_HOOK or {}
        back = hk.get("welcome_back")
        if not callable(back):
            return False, "主程序未注入「回到欢迎页」回调", None
        return back()
    if cmd == "runtime.status":
        return True, "运行时 %s" % sys.version.split()[0], {
            "python": sys.version.split()[0],
            "port": _PORT,
            "bound": is_bound(),
        }
    return False, "欢迎页模式不支持该命令: %s" % cmd, None


# ---------------- HTTP ----------------
class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):     # 静音，不污染控制台
        pass

    def _send(self, code, payload):
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception:
            with contextlib.suppress(Exception): self.close_connection = True

    def _handle(self, cmd, args):
        wb = _WB
        if wb is None:
            # ★ v3.11.3（用户要求「在欢迎页就默认开启 DSH 联动」）：
            #
            # 欢迎页阶段还没有 VideoWorkbench（要等打开工程才建）。原来这里
            # 一律回 503「未绑定工作台」，于是「欢迎页开联动」等于「开了但
            # 什么都不能做」。
            #
            # 现在：**欢迎页也能用的命令**放行，其余仍明确回 503 并说明原因。
            # 放行的是那些不需要工作台的：
            #   · app.open_project —— 让 AI 能在欢迎页直接打开某个工程
            #   · app.state        —— 查当前是欢迎页还是工作台
            #   · app.welcome      —— 回到欢迎页
            #   · runtime.status   —— 进程信息
            _WELCOME_CMDS = ("app.open_project", "app.new_project",
                             "app.state", "app.welcome",
                             "runtime.status", "app.ping")
            if str(cmd or "") in _WELCOME_CMDS:
                # ★ 分两类，别一律排进主线程：
                #
                #   · 纯查询（app.ping / app.state / runtime.status）——
                #     只读本模块的内部状态，不碰 Qt，**HTTP 线程直接跑**。
                #     好处：即使 QApplication 还没建（极端启动期、或单元
                #     测试）也能回包，不会因为「排不进主线程」而假装不可用。
                #   · 会切窗的（app.open_project / app.new_project /
                #     app.welcome）—— 必须回主线程。
                _NEEDS_MAIN = ("app.open_project", "app.new_project",
                               "app.welcome")
                if str(cmd or "") not in _NEEDS_MAIN:
                    try:
                        ok, msg, data = _welcome_default(str(cmd or ""),
                                                         args or {})
                    except Exception as e:
                        ok, msg, data = False, "欢迎页命令异常: %r" % (e,), None
                    self._send(200 if ok else 400,
                               {"ok": ok, "msg": msg, "data": data})
                    return
                reply = queue.Queue()
                try:
                    _schedule_app(lambda: reply.put(
                        run_welcome_command(cmd, args)))
                    ok, msg, data = reply.get(timeout=_timeout_for(cmd))
                except queue.Empty:
                    ok, msg, data = (False, "欢迎页命令超时(%gs)"
                                     % _REPLY_TIMEOUT, None)
                except Exception as e:
                    ok, msg, data = False, "欢迎页命令失败: %r" % (e,), None
                self._send(200 if ok else 400,
                           {"ok": ok, "msg": msg, "data": data})
                return
            self._send(503, {"ok": False,
                             "msg": "未绑定工作台（当前在欢迎页）。"
                                    "可用命令：app.open_project / app.state / "
                                    "app.welcome / runtime.status",
                             "data": {"welcome": True}})
            return
        reply = queue.Queue()
        # 语音命令（voice_commands）：全部是纯文件系统 / 网络 I/O，**不碰 Qt**，
        # 且 voice.probe 要等 TCP 超时（最长 4s）—— 进主线程队列会把 UI 卡住。
        # 与 assets.query / runtime.import 同款处理：HTTP 线程直跑、直接回包。
        #
        # ★★ v3.11.21 修：**不能无条件拦截所有 voice.\*** ★★
        #
        # 原来这里写的是 `if cmd.startswith("voice.")`，导致**任何** voice.*
        # 都被丢给 `voice_commands.run()`。而那个模块只认识它自己那 13 条
        # （status/probe/list/stats/validate/import/remove/refs*）。
        #
        # 后果：v3.11.15 我在 `_HANDLERS` 里新注册的 voice.map / voice.synth /
        # voice.batch 三条**永远走不到命令表** —— 调它们只会得到
        # 「未知语音命令: voice.map」。命令表里有、函数也有，就是到不了。
        #
        # 为什么自己的测试没抓到：`test_voice_cmds.py` 直接调
        # `RC.run_command()`，绕过了 HTTP 层的这段分发。而
        # `test_dsh_ease.py` 虽然起了真实 HTTP，但测的是 ease/camera/figure，
        # 没测 voice。
        #
        # 修法：**先问 voice_commands 认不认**，认才交给它；不认就落到
        # 下面的命令表。这样以后再加 voice.* 命令不会重蹈覆辙。
        _vcmd = str(cmd or "")
        if _vcmd.startswith("voice."):
            _known = False
            with contextlib.suppress(Exception):
                import voice_commands as _VC
                _known = _vcmd in getattr(_VC, "HANDLERS", {})
            if _known:
                try:
                    ok, msg, data = _voice_dispatch(cmd, args)
                except Exception as e:
                    ok, msg, data = False, "语音命令异常: %s" % e, None
                self._send(200, {"ok": ok, "msg": msg, "data": data})
                return
            # 不在 voice_commands 里 -> 可能是我后来新注册在命令表的
            # （voice.map / synth / batch 就是这样）。命令表也不认才报未知。
            #
            # ★ 这里必须保留「未知语音命令回 200」的老行为 —— 协议统一：
            # 命令层面失败也回 HTTP 200，让调用方从 ok/msg 判断。
            # 第一版修完直接落到通用 fallback，未知命令变成了 HTTP 500，
            # test_voice_commands 立刻抓到（它断言「未知语音命令也回 200」）。
            if _vcmd not in _HANDLERS:
                self._send(200, {"ok": False,
                                 "msg": "未知语音命令: %s" % _vcmd,
                                 "data": None})
                return
            # 命令表认 -> 让它往下走正常流程
        # task-41/G4：assets.query 在 HTTP 线程纯 py 读索引过滤（不碰 Qt、
        # 不进主线程队列——高频查询别排队长）
        if cmd == "assets.query":
            try:
                ok, msg, data = _assets_query(args)
            except Exception as e:
                ok, msg, data = False, "素材查询异常: %s" % e, None
            self._send(200, {"ok": ok, "msg": msg, "data": data})
            return
        # task-36/E4：runtime.import 的导入在 HTTP 线程跑（runtime_pack 纯 py，
        # 只做文件系统，不碰 Qt），直接回包，无需回主线程。
        if cmd == "runtime.import":
            try:
                ok, msg, data = _runtime_import(args)
            except Exception as e:
                ok, msg, data = False, "runtime 导入异常: %s" % e, None
            self._send(200, {"ok": ok, "msg": msg, "data": data})
            return
        # task-34：script.import 的解析在 HTTP 线程跑（webgal_import 纯 py 无
        # Qt，阻塞不碰 UI，天然安全）；只有产出的 proj 载入回主线程。其余
        # 命令走通用入队 -> 主线程 drain。
        if cmd == "script.import":
            try:
                ok, msg, proj = _parse_script_import(args)
            except Exception as e:
                ok, msg, proj = False, "解析异常 %s: %s" % (type(e).__name__, e), None
            if not ok or proj is None:
                self._send(200, {"ok": bool(ok), "msg": msg, "data": None})
                return

            def _loader():
                try:
                    ok, lmsg, data = _load_proj_on_main(wb, proj, msg)
                    reply.put({"ok": ok, "msg": lmsg, "data": data})
                except Exception as e:
                    reply.put({"ok": False, "msg": "载入异常: %r" % e, "data": None})

            try:
                _schedule(wb, _loader)
            except Exception as e:
                self._send(500, {"ok": False, "msg": "调度失败: %s" % e})
                return
            try:
                res = reply.get(timeout=_REPLY_TIMEOUT)
            except queue.Empty:
                self._send(504, {"ok": False, "msg": "主线程处理超时(%gs)" % _REPLY_TIMEOUT})
                return
            self._send(200, res)
            return
        try:
            _PENDING.put((cmd, args, reply))
        except Exception as e:
            self._send(500, {"ok": False, "msg": "入队失败: %s" % e})
            return
        try:
            _schedule(wb, drain)
        except Exception as e:
            self._send(500, {"ok": False, "msg": "调度失败: %s" % e})
            return
        _to = _timeout_for(cmd)
        try:
            res = reply.get(timeout=_to)
        except queue.Empty:
            self._send(504, {"ok": False,
                             "msg": "主线程处理超时(%gs) —— 命令 %r 较慢，""可先用 dry_run 或减小 limit" % (_to, cmd)})
            return
        self._send(200, res)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/ping":
            # v3.8.2：补 project 字段 —— 端口冲突时另一个实例能报出
            # 「是哪个工程在跑」，比只说"端口被占"有用得多。
            proj = ""
            with contextlib.suppress(Exception):
                wb = _WB
                if wb is not None:
                    proj = str(getattr(wb, "proj_dir", "") or "")
                    if proj:
                        import os as _os
                        proj = _os.path.basename(proj.rstrip("/\\")) or proj
            self._send(200, {"ok": True, "version": _read_version(),
                             "port": _port(), "project": proj,
                             "pid": os.getpid()})
        elif path == "/state": self._handle("state.get", {})
        else: self._send(404, {"ok": False, "msg": "未知路由: %s" % path})

    def do_POST(self):
        path = self.path.split("?")[0]
        # v4.0.0：**MCP over HTTP**（JSON-RPC 2.0）。
        # MCP 客户端可能带 Origin（浏览器 / Streamable HTTP），故这里**不套用**
        # /cmd 的 Origin 拒绝；仍由 127.0.0.1 绑定 + 对端 loopback 校验保证仅本机。
        if path == "/mcp":
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                self._send(403, {"ok": False, "msg": "仅允许本机访问 /mcp"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                self._send(400, {"ok": False, "msg": "Content-Length 非法"})
                return
            if length < 0 or length > _MAX_BODY:
                self._send(413 if length > _MAX_BODY else 400,
                           {"ok": False, "msg": "请求体长度非法"})
                return
            try:
                raw = self.rfile.read(length) if length > 0 else b""
                req = json.loads(raw.decode("utf8")) if raw else {}
            except Exception as e:
                self._send(400, {"ok": False, "msg": "JSON 解析失败: %s" % e})
                return
            import muppet_mcp
            resp = muppet_mcp.handle_request(
                req, muppet_mcp.make_http_dispatch(_port()))
            if resp is None:
                # JSON-RPC 通知（如 notifications/initialized）：202 空响应
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send(200, resp)
            return
        # v3.8.2：**同时接受 /cmd 与 /command**。
        # 历史包袱：文档自 v3.6 起一直写 `/command`（给 AI 看的对外承诺），
        # 而服务端只认 `/cmd` —— 照文档调必然 404「未知路由」。反过来，
        # D:\scripts 下上百个既有脚本全都连 `/cmd`，直接改名会一次性打断它们。
        # 所以两个都收：/command 是对外文档口径，/cmd 是既有脚本口径。
        if path not in ("/cmd", "/command"):
            self._send(404, {"ok": False, "msg": "未知路由: %s（支持 /cmd 与 /command）" % path})
            return
        # v3.4.0 安全加固（联网审计挂账清偿）：
        # 1) Origin 一律拒绝——浏览器跨站脚本打本机 API 的 CSRF 面；
        #    curl/DSH/本机脚本不发 Origin，功能不受影响。
        if self.headers.get("Origin"):
            self._send(403, {"ok": False, "msg": "拒绝带 Origin 的请求（仅本机工具直连）"})
            return
        # 2) Content-Type 若声明必须含 json（挡 text/plain 简单表单类请求）。
        ctype = str(self.headers.get("Content-Type") or "")
        if ctype and "json" not in ctype.lower():
            self._send(415, {"ok": False, "msg": "Content-Type 必须是 application/json"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self._send(400, {"ok": False, "msg": "Content-Length 非法"})
            return
        if length < 0:
            self._send(400, {"ok": False, "msg": "Content-Length 非法"})
            return
        if length > _MAX_BODY:
            self._send(413, {"ok": False, "msg": "请求体超过 %d 字节上限" % _MAX_BODY})
            return
        try:
            raw = self.rfile.read(length) if length > 0 else b""
            req = json.loads(raw.decode("utf8")) if raw else {}
            if not isinstance(req, dict): raise ValueError("请求体不是 JSON object")
        except Exception as e:
            self._send(400, {"ok": False, "msg": "JSON 解析失败: %s" % e})
            return
        cmd = str(req.get("cmd") or "")
        args = req.get("args")
        if not isinstance(args, dict): args = {}
        if not cmd:
            self._send(400, {"ok": False, "msg": "缺少 cmd"})
            return
        self._handle(cmd, args)


def attach(wb):
    """把联动服务重新挂到某个工作台（v3.11.3）。

    ## 为什么需要

    欢迎页阶段**还没有 VideoWorkbench**（要等用户打开工程才建）。但用户
    要求「在欢迎页就默认开启 DSH 联动」—— 那就得允许 `_WB = None`
    先把服务跑起来，等工程打开后再把真实工作台挂上来。

    原来是 `start(wb)` 时一次性 `_WB = wb`，之后只能靠 `stop()` + 重新
    `start()` 换（端口会有极短窗口不可用）。这里提供幂等的重挂入口。

    传 None 表示「退回欢迎页模式」（解除绑定，但服务继续跑）。

    返回 (ok, msg)。
    """
    global _WB
    _WB = wb
    if wb is None:
        return True, "已解除工作台绑定（欢迎页模式）"
    return True, "已挂载工作台"


def bound_wb():
    """当前绑定的工作台（未绑定返回 None）。"""
    return _WB


def is_bound():
    """是否已有工作台可用（欢迎页阶段为 False）。"""
    return _WB is not None


def start(wb=None):
    """启动 DSH 联动服务（模块级单例，幂等）。返回实际端口。

    v3.8.2（用户：「8765 只能被一个木偶匹配」）：**启动前先判断端口归属**，
    不再等 bind 抛 OSError 才发现。

    三种情况分开报，用户/调用方看得懂：

      ① 本进程已在跑        -> 直接返回端口（幂等，原行为）
      ② 端口被**另一个木偶**占着 -> 抛 PortInUseByMuppet（带那个木偶的
        工程名/版本），提示改用别的实例或换端口
      ③ 端口被**别的程序**占着   -> 抛 PortInUse（带程序可能是什么的猜测）

    为什么要单独区分 ②③：原实现只能报
        "DSH 联动端口 8765 启动失败: [WinError 10048] 通常每个套接字地址..."
    用户完全不知道是"自己已经开了一个木偶"还是"别的软件占着 8765"。
    """
    global _SERVER, _THREAD, _WB, _PORT
    if _SERVER is not None:
        return _PORT
    _PORT = _port()

    # ---- 启动前探测 ----
    if _port_occupied(_PORT):
        other = _existing_muppet(_PORT)
        if other:
            raise PortInUseByMuppet(_PORT, other)
        raise PortInUse(_PORT)

    try:
        server = ThreadingHTTPServer(("127.0.0.1", _PORT), _Handler)
    except OSError as e:
        # 探测与 bind 之间被抢（极小概率）：再判一次归属，给最有用的信息
        other = _existing_muppet(_PORT)
        if other:
            raise PortInUseByMuppet(_PORT, other)
        raise RuntimeError("DSH 联动端口 %d 启动失败: %s" % (_PORT, e))
    server.daemon_threads = True
    # **必须先绑定工作台再起线程**：原实现这里是 `_WB = wb`（在 try 之前），
    # 我改写时漏掉了这一行 —— 结果服务起来了但 _WB 为 None，
    # 每个 /cmd 都回 503「未绑定工作台」（test_voice_commands 抓到）。
    # 顺序也有讲究：先赋值再 serve_forever，否则首个请求可能看到 None。
    _WB = wb
    _SERVER = server
    _THREAD = threading.Thread(target=server.serve_forever, daemon=True,
                               name="muppet-remote")
    _THREAD.start()
    return _PORT


class PortInUseByMuppet(RuntimeError):
    """端口被**另一个木偶实例**占着。

    调用方（菜单/自动恢复）捕获它给出"已经有一个木偶在跑"的提示，
    而不是笼统的"启动失败"。属性：
        port   端口号
        info   /ping 返回的 dict（含 version / project，可能有）
    """

    def __init__(self, port, info=None):
        self.port = int(port)
        self.info = dict(info or {})
        ver = self.info.get("version") or "?"
        proj = self.info.get("project") or ""
        who = "木偶 v%s" % ver
        if proj:
            who += "（工程：%s）" % proj
        super().__init__(
            "端口 %d 已被另一个木偶实例占用：%s。\n"
            "一个端口只服务一个木偶 —— 请关掉那个实例，"
            "或用环境变量 MUPPET_REMOTE_PORT 给本实例换个端口（如 8865）。"
            % (self.port, who))


class PortInUse(RuntimeError):
    """端口被非木偶程序占着（或占着但没响应 /ping）。"""

    def __init__(self, port):
        self.port = int(port)
        super().__init__(
            "端口 %d 已被其他程序占用（/ping 无响应，不是木偶）。\n"
            "请关掉占用该端口的程序，或用环境变量 MUPPET_REMOTE_PORT "
            "换个端口。" % self.port)


def stop():
    """停止服务（幂等）：shutdown + 线程退出。"""
    global _SERVER, _THREAD, _WB
    server = _SERVER
    if server is None: return
    _SERVER = None
    _WB = None
    with contextlib.suppress(Exception): server.shutdown()
    with contextlib.suppress(Exception): server.server_close()
    t = _THREAD
    if t is not None and t.is_alive(): t.join(timeout=3)
    _THREAD = None


def is_running():
    return _SERVER is not None


if __name__ == "__main__":
    # 最小自测：起服务，等 Ctrl+C（不连工作台，仅验证端口/路由）
    import sys
    port = _port()
    s = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    print("remote_control 自测监听 http://127.0.0.1:%d/ping" % port)
    try:
        s.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        s.server_close()


# ══════════════════════════════════════════════════════════════════
#  P2：审计包装（放文件末尾，确保 _HANDLERS 已定义）
# ══════════════════════════════════════════════════════════════════
#
# ## 为什么不在 run_command 定义处直接装饰
#
# 两个原因：
#   ① `op_audit` 要在**运行时**才 import（避免循环依赖：
#      op_audit 里会 import command_effects / edit_txn）
#   ② 放末尾能看到整个模块，读代码的人不用往上翻
#
# ## 为什么用 if 而不是 with suppress
#
# 第一版写的是：
#
#     with contextlib.suppress(Exception):
#         import op_audit as _OA
#         run_command = _OA.wrap_run_command(_run_command_inner)
#
# pyflakes 会报 `redefinition of unused 'run_command'` —— 虽然能工作，
# 但静态检查每次都要报一条，久而久之没人看门禁了。
# 改成 if 分支 + 显式注释，语义相同且干净。

try:
    import op_audit as _OA
    _AUDIT_OK = True
except Exception:
    _OA = None
    _AUDIT_OK = False

if _AUDIT_OK:
    # 有意替换：run_command 从此带上审计。
    _run_command_unaudited = _run_command_inner
    run_command = _OA.wrap_run_command(_run_command_inner)
