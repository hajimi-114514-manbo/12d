# -*- coding: utf-8 -*-
"""参考音频库：GPT-SoVITS 克隆音色用的「样本音频」。

参考音频是什么
--------------
GPT-SoVITS 是**克隆式** TTS：音色权重（ckpt+pth）决定「像谁」，而
**参考音频**决定「这一次用哪一段话来克隆」。没有参考音频就出不了声
（引擎报 `ref_audio_path is required`）。

之前的做法很粗：只用引擎自带的 `ref.wav`，或者 `voices/` 目录里的
第一个 wav —— 换角色音色时参考音频还是别人的，克隆出来的音色会串。

现在参考音频是一等公民：按**角色**分目录存放，一个角色可以有多段，
合成时按角色挑一段。

放在哪
------
<语音引擎根>/refs/<角色名>/<说话内容>.wav

文件名用**说话内容**（用户的要求）—— 「怎么了怎么了，性感的我让你
害羞了吗.wav」这种。好处：
  · 试听时一眼知道这段是什么
  · 参考音频通常要配 prompt_text（参考音频里说的那句字），
    文件名就是那句话，不用另记
  · 段号命名（001_xxs_ys.wav）看不出内容，重名也没法排查

为什么不做成「音色的一部分」
--------------------------
参考音频和音色权重是**两码事**：
  · 权重是「这个角色的声音」，一份就够（CC-BY-NC，不可二次配布）
  · 参考音频是「用哪段话克隆」，可以有很多段
而且参考音频的来源更杂（用户自己从动画里分离的、官方提供的），
版权口径可能不同，混在一起不好管。

对外 API：
    refs_dir()                    -> 参考音频根目录
    roles()                      -> ["千早爱音", ...] 有参考音频的角色
    refs_for(role)               -> [{"name","path","dur","size"}]
    find_ref(role, name)         -> dict|None
    import_ref(src, role, name) -> (ok, msg)
    remove_ref(role, name)       -> (ok, msg)
    pick_ref(role, name="")      -> str  给某个角色挑一段参考（合成用）
    select_ref(role, name)       -> (ok,msg,info)  **选定**该角色用哪一段
    clear_selection(role="")     -> (ok,msg,data)  清掉已选（留空=全部）
    selection_of(role)           -> str  该角色已选的文件名
    selections()                 -> dict 全部已选
    stats()                      -> 统计
    warm_cache()                 -> 预热元数据缓存（UI 可放后台线程）

性能说明（v3.11.16）
--------------------
参考音频 99.7% 是 flac（8707/8722，2.38 GB）。旧实现三个坑：
  1. 每个文件 fork 一次 `ffmpeg -i` 读时长（26 ms/次 -> 全库 227 s）；
  2. 每个文件算一遍 sha256 做去重（全库读满 2.38 GB）；
  3. 没有缓存，pick_ref/stats 每次调用都全扫。
现在：flac 头原生解析（STREAMINFO）、去重只在同名相撞时才算 hash、
目录项用 scandir 取 size/mtime、元数据落盘 <voice>/.refs_cache.json
（按 size+mtime 失效）。实测：pick_ref 39.56 s -> 0.002~0.02 s，
stats 452.73 s -> 冷建库秒级、之后 < 0.5 s。
"""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import threading
import time

import voice_paths as VP

# Windows 文件名非法字符
_BAD_CHARS = '<>:"/\\|?*'
# 参考音频时长下限（太短的克隆不出稳定音色；GPT-SoVITS 官方建议 3~10 秒）
_MIN_DUR = 1.0
# 上限（太长会让 /tts 变慢，且超过 30 秒引擎会自己切）
_MAX_DUR = 30.0


def _clean(name):
    """把任意字符串变成可用作文件名的名字（保留中文）。"""
    s = str(name or "").strip()
    for c in _BAD_CHARS:
        s = s.replace(c, "_")
    s = re.sub(r"\s+", " ", s)
    return s.rstrip(". ")


def _voice_base(root=None):
    """语音素材的根目录（参考音频与音色权重共用）。

    优先级：
      1. 显式传入的 root
      2. MUPPET_VOICE_DIR 环境变量
      3. 引擎目录（ensure_voice）—— **只在引擎已装时有效**
      4. 用户数据目录 %APPDATA%/MuppetStudio/voice（兜底）

    为什么要有第 4 步：参考音频是**素材**，用户可能先导入参考音频、
    后装引擎。如果 refs_root 依赖 ensure_voice()，引擎没装时
    refs_root() 返回 ""，用户导入的参考音频就「消失」了。
    素材和工具应该解耦 —— 引擎是「工具」，参考音频是「素材」。
    """
    if root:
        return root
    # v3.7.6：用户手工选了「语音包目录」时，参考音频也跟着走 ——
    # 音色权重和它的参考音频是**一套素材**，用户把它们放同一个目录最自然，
    # 分开存反而要来回搬。没选过时行为与旧版完全一致。
    try:
        picked = VP.remembered_pack_dir()
        if picked:
            return picked
    except Exception:
        pass
    env = os.environ.get("MUPPET_VOICE_DIR", "").strip()
    if env:
        return env
    # voice_dir() 返回第一个候选（优先 %APPDATA%\MuppetStudio\voice），
    # **不要求引擎已装** —— 这正是我们要的（素材先于工具）。
    try:
        d = VP.voice_dir(scan=False) or ""
        if d:
            return d
    except Exception:
        pass
    return os.path.join(os.path.expandvars(r"%APPDATA%"),
                        "MuppetStudio", "voice")


def _all_bases(root=None):
    """所有可能的素材根目录（按优先级）。

    参考音频可能落在两个地方：
      1. 引擎目录下的 refs/（跟引擎走 —— 这是主位置）
      2. 用户数据目录下的 voice\refs（引擎没装时的兜底）

    两个都收，是为了**迁移期不丢东西**：用户先在没引擎的机器上导了参考音频，
    后来装了引擎，素材位置变了，但不该「看不见」。
    """
    out = []
    if root:
        out.append(root)
    else:
        env = os.environ.get("MUPPET_VOICE_DIR", "").strip()
        if env:
            out.append(os.path.normpath(env))
        try:
            eng = VP.ensure_voice(scan=False) or ""
            if eng:
                out.append(eng)
        except Exception:
            pass
    # 用户数据目录**始终**要算进去 —— MUPPET_VOICE_DIR 硬限定了引擎位置，
    # 但素材可能已经落在用户数据目录（引擎没装时导入的）。漏掉它，
    # 设了 MUPPET_VOICE_DIR 的用户会突然「素材全没了」。
    try:
        appdir = os.path.join(os.path.expandvars(r"%APPDATA%"),
                              "MuppetStudio")
        out.append(os.path.join(appdir, "voice"))
    except Exception:
        pass
    seen = set()
    uniq = []
    for b in out:
        if b and b not in seen:
            seen.add(b)
            uniq.append(b)
    return uniq


def refs_root(root=None):
    """参考音频根目录：<voice>/refs（主位置）。

    写入用这个；读取用 refs_roots()（两个位置都读）。
    """
    base = _voice_base(root)
    if not base:
        return ""
    return os.path.join(base, "refs")


def refs_roots(root=None):
    """所有可读的参考音频根目录。"""
    out = []
    for b in _all_bases(root):
        d = os.path.join(b, "refs")
        if os.path.isdir(d) and d not in out:
            out.append(d)
    return out


# ---- 支持的音频扩展名 ---------------------------------------------------
# v3.8.3（用户：「转 MP3 很对，不过拼也继续做…转 flac 的话要确认 sovits 能认」）
#
# 为什么要多格式：参考音频全是 44.1k 立体声 16bit wav，**约 172 KB/s**。
# 9 个角色合计 8.98 GB。而 SoVITS 读参考用的是 **ffmpeg**
# （tools/my_utils.py::load_audio -> ffmpeg.input(file)... ac=1, ar=sr），
# ffmpeg 什么格式都认 —— 所以存 flac（无损，省一半）或 mp3（有损但
# 参考只用来提音色嵌入，够用，省 80%）完全可行。
#
# 实测 SoVITS 运行时 libsndfile 1.2.0 也支持 FLAC/MP3/OGG，双保险。
#
# 优先级：同名的 wav/flac/mp3 同时存在时，按这个顺序取第一个。
AUDIO_EXTS = (".wav", ".flac", ".mp3", ".ogg", ".m4a", ".aiff", ".aif")


def _is_audio(name):
    """文件名是不是支持的音频（大小写不敏感）。"""
    return str(name or "").lower().endswith(AUDIO_EXTS)


def _stem_of(name):
    """去掉扩展名（用于「按内容去重」和「按名字找」，跨格式可比）。"""
    s = str(name or "")
    low = s.lower()
    for e in AUDIO_EXTS:
        if low.endswith(e):
            return s[:-len(e)]
    return s


# ---- 语种 --------------------------------------------------------------
# 参考音频的语种决定 prompt_lang（引擎要求两者一致，否则韵律对不齐）。
# 存法：refs/<角色>/<语种>/<说话内容>.<ext>
# 老结构 refs/<角色>/<说话内容>.<ext> 视为 zh（向后兼容，不用改名）。
LANGS = ("zh", "ja")
LANG_DEFAULT = "zh"
LANG_NAMES = {"zh": "中文", "ja": "日文", "en": "英文"}



def _norm_lang(lang):
    """规范化语种标记。认不出的一律当默认（中文）。"""
    s = str(lang or "").strip().lower()
    if not s:
        return LANG_DEFAULT
    alias = {"chinese": "zh", "cn": "zh", "中文": "zh", "zh-cn": "zh",
             "japanese": "ja", "jp": "ja", "日文": "ja", "日语": "ja",
             "ja-jp": "ja", "english": "en", "en-us": "en", "英文": "en"}
    s = alias.get(s, s)
    return s if s in LANGS or s == "en" else LANG_DEFAULT


def _role_dir(role, root=None, lang=""):
    """角色目录。传 lang 时返回 refs/<角色>/<语种>/。"""
    d = refs_root(root)
    if not d:
        return ""
    base = os.path.join(d, _clean(role))
    if lang:
        return os.path.join(base, _norm_lang(lang))
    return base


def _lang_dirs(role, root=None):
    """该角色下所有「语种目录」-> [(lang, abs_dir)]。

    老结构（wav 直接躺在角色目录下）算 zh。
    """
    d = _role_dir(role, root)
    out = []
    if not d or not os.path.isdir(d):
        return out
    try:
        names = os.listdir(d)
    except Exception:
        return []
    # 老结构：角色目录下直接有 .wav
    if any(_is_audio(n) for n in names):
        out.append((LANG_DEFAULT, d))
    for n in sorted(names):
        p = os.path.join(d, n)
        if not os.path.isdir(p):
            continue
        if n.lower() in LANGS or n.lower() == "en":
            out.append((n.lower(), p))
    return out


def _wav_info(path):
    """读 wav 的时长/采样率/声道；读不出返回 None。

    **自己解析 RIFF 头，不用 wave 模块** —— wave 只认 PCM（format 1），
    遇到 32-bit 浮点（format 3）直接抛 wave.Error('unknown format: 3')。
    而 32-bit float WAV 是很常见的（ffmpeg 默认输出、K重音轨切片、
    很多切片工具都这样）。踩过：千早爱音的参考音频就是这个格式，
    用 wave 读会让整批参考音频「读不出来」。

    支持 format 1（PCM）和 format 3（IEEE float），以及 WAVE_FORMAT_EXTENSIBLE
    （0xFFFE，按子格式判断）。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(12)
            if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return None
            fmt = None
            data_size = None
            while True:
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                cid = hdr[:4]
                try:
                    csz = int.from_bytes(hdr[4:8], "little")
                except Exception:
                    break
                if cid == b"fmt ":
                    body = f.read(csz)
                    if len(body) >= 16:
                        # 逐字段解，**跳过** br(8:12 byte rate) 与
                        # ba(12:14 block align) —— 它们由 ch/sr/bits 可推导，
                        # 用不上。原写法一次解 6 个元组，其中两个从没被使用
                        # （pyflakes 报 unused）。
                        tag = int.from_bytes(body[0:2], "little")
                        ch = int.from_bytes(body[2:4], "little")
                        sr = int.from_bytes(body[4:8], "little")
                        bits = int.from_bytes(body[14:16], "little")
                        # WAVE_FORMAT_EXTENSIBLE: 真实格式在 SubFormat 前两字节
                        if tag == 0xFFFE and len(body) >= 26:
                            tag = int.from_bytes(body[24:26], "little")
                        fmt = {"tag": tag, "ch": ch, "sr": sr, "bits": bits}
                elif cid == b"data":
                    data_size = csz
                    break
                else:
                    f.seek(csz + (csz & 1), 1)
            if not fmt or not data_size or fmt["sr"] <= 0:
                return None
            bps = max(1, fmt["bits"] // 8)
            frames = data_size // (bps * max(1, fmt["ch"]))
            return {"dur": frames / float(fmt["sr"]), "sr": fmt["sr"],
                    "ch": fmt["ch"], "bits": fmt["bits"], "tag": fmt["tag"]}
    except Exception:
        return None


def _flac_info(path):
    """原生解析 FLAC 的 STREAMINFO -> {dur,sr,ch,bits,tag}；读不出返回 None。

    为什么不用 ffmpeg（v3.11.16 性能修复）
    ------------------------------------
    参考音频 8707/8722 是 flac。旧代码 `_audio_info` 对非 wav 一律
    `ffmpeg -hide_banner -i <file>` 起子进程读 Duration —— 实测单次
    **26 ms**，8707 个文件 = **227 s**，这是 stats() 452 s 的主要来源
    （另一部分是对每个文件算 sha256，要读满 2.38 GB）。

    STREAMINFO 是 FLAC 的**第一个** metadata 块，固定 34 字节，里面
    就有 采样率/声道/位深/总采样数 —— 读前 8 KB 就能算出**精确**时长，
    不开子进程、不解码。

    实测：0.05 ms（热）/ 1.2 ms（冷，磁盘+杀软），比 ffmpeg 快 20 倍以上。
    时长与 ffmpeg 报告值的差异 <= 5 ms —— 差异全在 ffmpeg 只报到百分秒
    （00:00:05.12），本解析按 total_samples/sample_rate 算，比它更准。
    """
    try:
        with open(path, "rb") as f:
            if f.read(4) != b"fLaC":
                return None
            while True:
                hdr = f.read(4)
                if len(hdr) < 4:
                    return None
                is_last = hdr[0] & 0x80
                btype = hdr[0] & 0x7F
                blen = int.from_bytes(hdr[1:4], "big")
                if btype == 0:                      # STREAMINFO
                    if blen < 34:
                        return None
                    body = f.read(34)
                    if len(body) < 34:
                        return None
                    # 第 10~17 字节是紧排位域：
                    #   sample_rate(20) channels-1(3) bits-1(5) total_samples(36)
                    packed = int.from_bytes(body[10:18], "big")
                    sr = (packed >> 44) & 0xFFFFF
                    ch = ((packed >> 41) & 0x7) + 1
                    bits = ((packed >> 36) & 0x1F) + 1
                    total = packed & 0xFFFFFFFFF
                    if sr <= 0 or total <= 0:
                        # total_samples=0 表示「长度未知」（流式编码）-> 交给 ffmpeg
                        return None
                    return {"dur": total / float(sr), "sr": sr, "ch": ch,
                            "bits": bits, "tag": -1}
                if is_last:
                    return None
                f.seek(blen, 1)
    except Exception:
        return None


def _ffmpeg_info(path):
    """用 ffmpeg -i 读时长（wav/flac 之外的格式，或原生解失败时的兜底）。

    注意别改名成 `_audio_info` —— 历史上这里自递归过一次，
    `_audio_info <-> _audio_info` 直接 RecursionError，四个角色的
    refs_for 全炸（见 `_audio_info` 的注释）。
    """
    import subprocess
    exe = ""
    with contextlib.suppress(Exception):
        import video_export as _VE
        exe = _VE.ffmpeg_path() or ""
    if not exe:
        with contextlib.suppress(Exception):
            import shutil as _sh
            exe = _sh.which("ffmpeg") or ""
    if not exe:
        return None
    with contextlib.suppress(Exception):
        p = subprocess.run([exe, "-hide_banner", "-i", str(path)],
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=15)
        txt = (p.stderr or "") + (p.stdout or "")
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", txt)
        if not m:
            return None
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        sr = ch = bits = 0
        ma = re.search(r"Audio:\s*([^,]+),\s*(\d+)\s*Hz,\s*([^,]+)", txt)
        if ma:
            sr = int(ma.group(2))
            cs = ma.group(3).strip()
            ch = 1 if "mono" in cs else (2 if "stereo" in cs else 0)
        if sr <= 0:
            return None
        return {"dur": float(dur), "sr": sr, "ch": ch or 0,
                "bits": bits or 0, "tag": -1}
    return None


def _audio_info_raw(path):
    """现读文件头（不查缓存）。wav 走 RIFF 解析、flac 走 STREAMINFO，其余 ffmpeg。"""
    low = str(path or "").lower()
    if low.endswith(".flac"):
        info = _flac_info(path)
        if info is not None:
            return info
        return _ffmpeg_info(path)          # 极少数非标准 flac
    # 注意：这里必须调 `_wav_info`（RIFF 解析器），**不能调自己**。
    # 我上一版批量替换调用点时把这一行也换成了 _audio_info，
    # 结果 `_audio_info <-> _audio_info` 自递归 -> RecursionError，
    # 四个角色的 refs_for 全部炸掉（幸好验证时抓到了）。
    info = _wav_info(path)
    if info is not None:
        return info
    return _ffmpeg_info(path)


# ---- 元数据缓存（v3.11.16 性能修复的核心）-------------------------------
# 问题：stats() 要统计 8722 个文件的时长，pick_ref() 也曾为了「排第一段」
#       把一整个角色的文件头都读一遍。每次调用全部重扫 = 452 s / 39 s。
# 做法：<voice>/.refs_cache.json 存 {路径: [size, mtime_ns, dur, sr, ch, bits, tag]}，
#       命中条件是 (size, mtime_ns) 都没变 —— 文件被覆盖、重导、改名都能感知，
#       不需要靠「目录 mtime」猜（目录 mtime 在内容被覆盖时不会变，靠不住）。
# 为什么放 <voice>/ 而不是 <voice>/refs/：refs/ 下只应该有素材，
#       多一个文件会让「按目录统计/手工整包拷贝」多一份噪音。
# 并发：多进程/多窗口各自持有一份内存副本，落盘用 os.replace 原子替换，
#       谁最后写谁赢 —— 每条都按 (size,mtime) 校验，读到的值不会错，
#       最多是「同一份元数据算了两遍」。缓存坏了/写不进就当没有，绝不抛。
_CACHE_FILE = ".refs_cache.json"
_CACHE_VER = 1

_meta = {}          # normcase(path) -> [size, mtime_ns, dur, sr, ch, bits, tag]
_meta_dirty = 0     # 自上次落盘以来新增/更新的条数
_meta_loaded = set()  # 已经尝试加载过的缓存文件路径
_meta_saved_at = 0.0
_meta_lock = threading.RLock()

# 冷启动批量补缓存时开几个线程读文件头：单线程 10.3 s 全是
# 磁盘/杀软延迟（每个文件只读 8 KB），8 线程实测能压到 1~3 s。
# 命中缓存时一个线程都不开。
_BATCH = 128
_IO_THREADS = min(8, (os.cpu_count() or 4))


def _cache_path(root=None):
    """缓存文件路径（<voice>/.refs_cache.json）；找不到根就返回 ""。"""
    base = _voice_base(root)
    return os.path.join(base, _CACHE_FILE) if base else ""


def _cache_load(root=None):
    """首次使用时加载磁盘缓存（同一个路径只尝试一次）。坏文件当空缓存。"""
    p = _cache_path(root)
    if not p or p in _meta_loaded:
        return
    _meta_loaded.add(p)
    try:
        with io.open(p, encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return                              # 没有 / 坏了 -> 当空缓存（不抛）
    if not isinstance(raw, dict) or raw.get("v") != _CACHE_VER:
        return
    files = raw.get("files")
    if not isinstance(files, dict):
        return
    with _meta_lock:
        for k, v in files.items():
            if isinstance(v, list) and len(v) >= 7 and k not in _meta:
                _meta[k] = v


def _cache_save(root=None, force=False):
    """落盘。只写 refs/ 下的条目（validate_ref 会把临时文件也塞进内存缓存）。

    写失败静默 —— 缓存只是加速，不是数据。
    """
    global _meta_dirty, _meta_saved_at
    p = _cache_path(root)
    if not p or not _meta_dirty:
        return
    now = time.time()
    # 小步更新先攒着（1.5 s 内 / 不足 16 条不写），避免每导入一个文件就写 900 KB
    if not force and _meta_dirty < 16 and (now - _meta_saved_at) < 1.5:
        return
    prefixes = [os.path.normcase(os.path.join(b, "refs"))
                for b in _all_bases(root)]
    with _meta_lock:
        files = {k: v for k, v in _meta.items()
                 if any(k.startswith(pre + os.sep) for pre in prefixes)}
        _meta_dirty = 0
    tmp = p + ".tmp"
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with io.open(tmp, "w", encoding="utf-8") as f:
            json.dump({"v": _CACHE_VER, "files": files}, f,
                      ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, p)      # 原子替换：别的进程不会读到写了一半的 json
        _meta_saved_at = now
    except Exception:
        with contextlib.suppress(Exception):
            os.remove(tmp)
        with _meta_lock:
            _meta_dirty = len(files)        # 没写成就留到下次


def _fill_meta(items, root=None):
    """批量补齐元数据缓存，只补没命中的（items = [(path, size, mtime_ns)]）。

    为什么要线程：冷启动 8722 个头单线程 10.3 s，全是磁盘延迟而非 CPU；
    每个文件只读 8 KB，8 线程并行能显著缩短。flac 之外（走 ffmpeg 子进程）
    一律不开线程 —— 8 个 ffmpeg 同时起反而更慢更吃内存。
    """
    global _meta_dirty
    miss = []
    with _meta_lock:
        for (p, sz, mt) in items:
            ent = _meta.get(os.path.normcase(p))
            if ent is not None and ent[0] == sz and ent[1] == mt:
                continue
            miss.append((p, sz, mt))
    if not miss:
        return
    fast = [p for (p, _s, _m) in miss if str(p).lower().endswith(".flac")]
    slow = [p for (p, _s, _m) in miss if not str(p).lower().endswith(".flac")]
    got = {}
    if len(fast) >= _BATCH and _IO_THREADS > 1:
        try:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=_IO_THREADS) as ex:
                vals = list(ex.map(_flac_info, fast))
            got = {p: v for p, v in zip(fast, vals) if v is not None}
        except Exception:
            got = {}                        # 线程池出问题就退回串行
    for p in fast:
        if p not in got:
            got[p] = _audio_info_raw(p)     # 原生解不出 -> 退回 ffmpeg
    for p in slow:
        got[p] = _audio_info_raw(p)
    with _meta_lock:
        for (p, sz, mt) in miss:
            info = got.get(p)
            if info is None:
                continue                    # 读不出来的不缓存，下次再试
            _meta[os.path.normcase(p)] = [
                sz, mt, info["dur"], info["sr"], info["ch"],
                info["bits"], info.get("tag", -1)]
            _meta_dirty += 1


def _info_of(path, size=None, mtime_ns=None):
    """带缓存的音频信息。调用方负责先 `_cache_load(root)`。"""
    global _meta_dirty
    if size is None or mtime_ns is None:
        try:
            st = os.stat(path)
        except OSError:
            return None
        size, mtime_ns = st.st_size, st.st_mtime_ns
    k = os.path.normcase(path)
    with _meta_lock:
        ent = _meta.get(k)
    if ent is not None and ent[0] == size and ent[1] == mtime_ns:
        return {"dur": ent[2], "sr": ent[3], "ch": ent[4],
                "bits": ent[5], "tag": ent[6]}
    info = _audio_info_raw(path)
    if info is not None:
        with _meta_lock:
            _meta[k] = [size, mtime_ns, info["dur"], info["sr"], info["ch"],
                        info["bits"], info.get("tag", -1)]
            _meta_dirty += 1
    return info


def _audio_info(path):
    """任意支持的音频 -> {dur, sr, ch, bits, tag}；读不出返回 None。

    v3.8.3：wav 走 `_wav_info`（自己解 RIFF，快且不依赖外部进程）；
            flac 走 `_flac_info`（自己解 STREAMINFO，见上面的注释）；
            其它格式（mp3/ogg/m4a/aiff…）用 **ffmpeg 读**。

    为什么用 ffmpeg 而不是 soundfile：
      · SoVITS 本身就用 ffmpeg 读参考（tools/my_utils.py::load_audio），
        这边用同一套口径，两边看到的时长/声道才一致；
      · ffmpeg 是本项目自带的（tools/ffmpeg/ffmpeg.exe），不引入新依赖。

    v3.11.16：加了内存+磁盘缓存，同一文件第二次问不再碰磁盘。
    """
    _cache_load()
    return _info_of(path)



def roles(root=None):
    """有参考音频的角色名列表（所有根目录合并）。

    **要递归下语种子目录**：refs/<角色>/ja/*.wav 这种结构下，
    角色目录本身没有 wav —— 只看一层会把它们漏掉（踩过：
    导入要乐奈的日文素材后，她压根不出现在列表里）。
    """
    out = []
    for d in refs_roots(root):
        try:
            for n in sorted(os.listdir(d)):
                p = os.path.join(d, n)
                if not os.path.isdir(p) or n in out:
                    continue
                if _has_any_wav(p, depth=2):
                    out.append(n)
        except Exception:
            pass
    return out


def _has_any_wav(d, depth=1):
    """目录（含下 depth 层子目录）里有没有 wav。"""
    try:
        for n in os.listdir(d):
            p = os.path.join(d, n)
            if os.path.isfile(p) and _is_audio(n):
                return True
            if depth > 1 and os.path.isdir(p) and _has_any_wav(p, depth - 1):
                return True
    except Exception:
        pass
    return False


def _iter_raw(role, root=None):
    """按 refs_for 的**插入顺序**产出 (lang, name, path, size, mtime_ns)。

    只读目录项，**不读文件头、不算 sha256** —— 这是 pick_ref 能进
    < 1 s 的关键（旧代码为了「取第一段」，把整角色 500~6500 个文件的
    时长都解析了一遍）。

    size/mtime 直接取 scandir 的 DirEntry.stat()：Windows 上
    FindNextFile 已经把这两个字段带回来了，不额外发 syscall；
    旧代码每个文件一次 os.path.getsize（8722 次 stat，实测 0.52 s）。

    顺序必须与旧 refs_for 完全一致：base 顺序 -> （角色目录下直接躺着的
    老结构文件算 zh，排最前）-> 语种子目录按名字排序 -> 目录内文件名排序。
    """
    role = _clean(role)
    for base in _all_bases(root):
        role_dir = os.path.join(base, "refs", role)
        if not os.path.isdir(role_dir):
            continue
        try:
            with os.scandir(role_dir) as it:
                ents = list(it)
        except OSError:
            continue
        pairs = []
        # 老结构：wav/flac 直接躺在角色目录下（算 zh）
        if any(_is_audio(e.name) for e in ents):
            pairs.append((LANG_DEFAULT, ents))
        subdirs = []
        for e in ents:
            try:
                if e.is_dir():
                    subdirs.append(e.name)
            except OSError:
                pass
        for n in sorted(subdirs):                   # 只认已知语种目录
            if n.lower() not in LANGS:
                continue
            try:
                with os.scandir(os.path.join(role_dir, n)) as it:
                    pairs.append((n.lower(), list(it)))
            except OSError:
                pass
        for lg, items in pairs:
            for e in sorted(items, key=lambda x: x.name):
                if not _is_audio(e.name):
                    continue
                try:
                    st = e.stat()
                except OSError:
                    continue
                yield (lg, e.name, e.path, st.st_size, st.st_mtime_ns)


def _dedup(raws):
    """按「文件名 + 内容」去重（保持插入顺序）。返回保留的条目。

    v3.11.16：旧代码对**每个**文件都算 sha256 —— 8722 个文件要把 2.38 GB
    全读一遍。而去重 key 是 (文件名, hash)，**文件名不同永远不会撞**，
    所以只有同名才有去重的必要，hash 改成撞了才算。

    注意「保留谁」：旧代码保留的是**插入顺序**里的第一个（base 顺序 ->
    语种目录 -> 文件名），不是排序后的第一个。`_raw_sorted` 必须复用本函数，
    否则「同名同内容的两份分别落在 zh/ja 目录」时，pick_ref 会选到旧实现
    去重掉的那一份（真实库里没有同名文件，但这是行为正确性问题）。
    """
    groups = {}       # name -> [(path, fp_or_None)]
    seen_paths = set()
    kept = []
    for item in raws:
        lg, n, p, sz, mt = item
        if p in seen_paths:
            continue
        seen_paths.add(p)
        grp = groups.get(n)
        if grp is None:
            groups[n] = [(p, None)]         # 首个同名条目：先不算 hash
            kept.append(item)
            continue
        fp = fingerprint(p)
        if not fp:
            # 与旧行为一致：算不出 hash 的丢弃（旧代码 key 退化成路径，
            # 而路径刚才已经加进 seen，于是同样被 continue 掉）。
            # 差别：旧代码连**首个**同名条目也会因 hash 失败被丢，
            # 现在首个总是保留 —— 读不出 hash 但能读头的文件不再凭空消失。
            continue
        dup = False
        for i, (q, qfp) in enumerate(grp):
            if qfp is None:
                qfp = fingerprint(q)
                grp[i] = (q, qfp)           # 只在需要比对时才补算
            if qfp and qfp == fp:
                dup = True
                break
        if dup:
            continue
        grp.append((p, fp))
        kept.append(item)
    return kept


def _raw_sorted(role, root=None, lang=None):
    """该角色的候选，按 refs_for 的输出顺序排好（只读目录，不读文件头）。

    为什么这样排序能等价于 `refs_for(...)[0]`：
    refs_for 最后 `out.sort(key=(lang, name))` 是**稳定排序**，所以
    (lang, name) 相同的条目保持插入顺序 —— 而 `_dedup` 也正是保留
    插入顺序里的第一个，所以「去重后再排序」与「排序后再取第一个」
    必然一致，与旧实现逐字节相同。

    ## v3.11.22：`lang` 可选过滤

    `lang=None`（默认）-> 行为与旧版**完全一致**（ja 优先，因为 "ja" < "zh"）。
    `lang="zh"` / `"ja"` -> **只在该语种里挑**。

    为什么需要：原排序让 `pick_ref("千早爱音")` 永远返回日文参考音频
    （她有 ja 521 段、zh 5 段），于是**中文台词会用日文参考合成**，
    带日式口音。不是崩溃，是效果不对 —— 这类最难发现。

    ⚠ 但不能改默认排序：改了会让所有已有工程选中的文件变，
    属于静默行为变更。所以做成**可选参数**，由调用方按台词语种显式指定。
    """
    raws = _dedup(list(_iter_raw(role, root)))
    raws.sort(key=lambda r: (r[0], r[1]))
    if lang:
        want = str(lang).strip().lower()
        hit = [r for r in raws if str(r[0]).lower() == want]
        if hit:
            return hit
        # 该语种没有 -> **回退到全部**（调用方用 _pick_lang_of 判断是否降级）
        return raws
    return raws


def _first_raw_path(role, root=None, lang=None):
    """该角色「第一段」的路径（pick_ref 的兜底分支）。"""
    raws = _raw_sorted(role, root, lang)
    return raws[0][2] if raws else ""


def lang_of_path_safe(path):
    """某路径的语种（读不出来返回 ""）。"""
    try:
        return lang_of_path(path) or ""
    except Exception:
        return ""


def detect_text_lang(text):
    """粗判台词语种 -> "ja" / "zh" / ""（判不出）。

    只看有没有假名 —— 有假名一定是日文；没有假名且有汉字/中文标点 -> zh。
    英文/数字夹杂不影响（默认 zh 更安全，因为工程里中文台词更常见）。

    为什么不用 langdetect 之类：本机没装，且这里只需要二分。
    """
    t = str(text or "")
    if not t:
        return ""
    # 平假名 U+3040-309F / 片假名 U+30A0-30FF
    for ch in t:
        o = ord(ch)
        if 0x3040 <= o <= 0x30FF:
            return "ja"
    # 中文标点或汉字
    for ch in t:
        o = ord(ch)
        if (0x4E00 <= o <= 0x9FFF or ch in "，。！？、；：“”‘’（）"):
            return "zh"
    return ""


def _find_raw_path(role, name, root=None):
    """按名字找路径，匹配规则与 find_ref 一致，但不解析时长/不算 hash。"""
    want = _stem_of(name)
    want_clean = _clean(name)
    best = None
    for (lg, n, p, _sz, _mt) in _raw_sorted(role, root):
        if (n == name or _stem_of(n) == want or _stem_of(n) == want_clean):
            # 已按 (lang, name) 排好序，第一个命中的就是旧 find_ref 的返回
            best = p
            break
    return best or ""


def refs_for(role, root=None, lang=None):
    """某角色的参考音频列表（所有根目录 + 所有语种合并）。

    lang 给定时只返回该语种（"ja" 等）；不给返回全部，每条带 lang 字段。

    返回 [{"name","path","dur","size","sr","ch","lang","prompt_text",
           "prompt_ok"}]，按语种 + 名字排序。
    """
    out = []
    want = _norm_lang(lang) if lang else ""
    _cache_load(root)
    # 语种过滤要在去重**之前**：旧代码是在 pair 层过滤的，
    # 被过滤掉的文件从未参与过去重。
    raws = [r for r in _iter_raw(role, root) if not want or r[0] == want]
    kept = _dedup(raws)
    _fill_meta([(p, sz, mt) for (_lg, _n, p, sz, mt) in kept], root)
    for (lg, n, p, sz, mt) in kept:
        info = _info_of(p, sz, mt) or {"dur": 0.0, "sr": 0, "ch": 0, "bits": 0}
        e = {"name": n, "path": p, "dur": round(info["dur"], 3),
             "size": sz, "sr": info["sr"],
             "ch": info["ch"], "bits": info["bits"], "lang": lg}
        # prompt_text 一起给出来 —— DSH 联动要求「必须有」，
        # AI 得能从列表里看出哪段配不出文本（不能选那些）
        e["prompt_text"] = prompt_of(p)
        e["prompt_ok"] = bool(e["prompt_text"])
        out.append(e)
    out.sort(key=lambda x: (x.get("lang", ""), x.get("name", "")))
    _cache_save(root)
    return out


def find_ref(role, name, root=None):
    """按名字找某角色的一段参考音频。"""
    for r in refs_for(role, root):
        # v3.8.3：按 stem 比对，跨格式都能找到（.wav/.flac/.mp3 同名视为同一段）
        if (r["name"] == name
                or _stem_of(r["name"]) == _stem_of(name)
                or _stem_of(r["name"]) == _clean(name)):
            return r
    return None


def validate_ref(path):
    """检查一段参考音频能不能用。返回 (ok, msg, info)。"""
    p = str(path or "")
    if not p or not os.path.isfile(p):
        return False, "文件不存在", None
    if not _is_audio(p):
        # v3.8.3：接受 wav/flac/mp3/ogg/m4a/aiff（SoVITS 用 ffmpeg 读，都支持）
        return False, ("不是支持的音频格式（%s）：" % "/".join(AUDIO_EXTS)), None
    info = _audio_info(p)
    if not info:
        return False, "wav 读不出来（格式不对或已损坏）", None
    if info["dur"] < _MIN_DUR:
        return False, ("太短了（%.2f 秒，至少要 %.0f 秒）—— "
                       "参考音频太短克隆不出稳定音色"
                       % (info["dur"], _MIN_DUR)), info
    if info["dur"] > _MAX_DUR:
        return False, ("太长了（%.1f 秒，超过 %.0f 秒）—— "
                       "建议切到 30 秒以内" % (info["dur"], _MAX_DUR)), info
    return True, "%.2f 秒 / %dHz / %d 声道" % (
        info["dur"], info["sr"], info["ch"]), info


def import_ref(src, role, name="", root=None):
    """导入一段参考音频到 <voice>/refs/<角色>/。

    name 留空时用源文件名（去掉扩展名）—— 源文件名通常就是说话内容。

    返回 (ok, msg, info)。
    """
    src = str(src or "")
    role = _clean(role)
    if not role:
        return False, "角色名不能为空", None
    ok, msg, info = validate_ref(src)
    if not ok:
        return False, msg, None

    d = _role_dir(role, root)
    try:
        os.makedirs(d, exist_ok=True)
    except Exception as e:
        return False, "无法创建参考音频目录：%s" % e, None

    stem = _clean(name or os.path.splitext(os.path.basename(src))[0])
    if not stem:
        return False, "名字不能为空", None
    dst = os.path.join(d, stem + ".wav")
    # 重名不覆盖 —— 参考音频常有同一句话的多个版本
    if os.path.exists(dst):
        i = 2
        while os.path.exists(os.path.join(d, "%s_%d.wav" % (stem, i))):
            i += 1
        dst = os.path.join(d, "%s_%d.wav" % (stem, i))
    try:
        shutil.copy2(src, dst)
    except Exception as e:
        return False, "复制失败：%s" % e, None

    return True, "已导入 %s（%.2f 秒）" % (os.path.basename(dst), info["dur"]), {
        "role": role, "name": os.path.basename(dst), "path": dst,
        "dur": round(info["dur"], 3), "sr": info["sr"], "ch": info["ch"],
    }


def remove_ref(role, name, root=None):
    """删除一段参考音频。"""
    r = find_ref(role, name, root)
    if not r:
        return False, "找不到这段参考音频"
    try:
        os.remove(r["path"])
    except Exception as e:
        return False, "删除失败：%s" % e
    # 角色目录空了顺手删掉，别留空壳
    d = _role_dir(role, root)
    with contextlib.suppress(Exception):
        if d and os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
    return True, "已删除 %s" % r["name"]


# ---- 已选的参考音频（跨会话记住）---------------------------------------
# <voice>/refs/_selected.json  ->  {"角色": "文件名.wav"}
# 为什么要记：用户对同一个角色会反复用同一段（哪段清楚、哪段带杂音，
# 试一次就知道了），每次都从列表里挑太烦。DSH 联动和 UI 共用这份口径。

_SEL_NAME = "_selected.json"


def _sel_path(root=None):
    d = refs_root(root)
    return os.path.join(d, _SEL_NAME) if d else ""


def _load_selection(root=None):
    """读已选表；文件坏了就当空的（不抛）。"""
    p = _sel_path(root)
    if not p or not os.path.isfile(p):
        return {}
    try:
        import json
        d = json.load(io.open(p, encoding="utf-8"))
        return dict(d) if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_selection(d, root=None):
    """写已选表。"""
    p = _sel_path(root)
    if not p:
        return False, "找不到参考音频目录"
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        import json
        io.open(p, "w", encoding="utf-8").write(
            json.dumps(d, ensure_ascii=False, indent=1, sort_keys=True))
        return True, "已保存"
    except Exception as e:
        return False, "保存失败：%s" % e


def select_ref(role, name, root=None):
    """把某个角色的参考音频「选定」为 name。

    name 必须是该角色**已有**的一段（防止选到不存在的）。
    """
    role = _clean(role)
    if not role:
        return False, "角色名不能为空", None
    name = str(name or "").strip()
    if not name:
        return False, "缺少参考音频文件名", None
    r = find_ref(role, name, root)
    if not r:
        return False, "角色「%s」没有这段参考音频：%s" % (role, name), None
    d = _load_selection(root)
    d[role] = r["name"]
    ok, msg = _save_selection(d, root)
    if not ok:
        return False, msg, None
    return True, "已选定 %s / %s（%.2f 秒）" % (role, r["name"], r["dur"]), {
        "role": role, "name": r["name"], "path": r["path"],
        "dur": r["dur"],
    }


def clear_selection(role, root=None):
    """清掉某个角色的已选（回到「取第一段」的兜底行为）。

    role 留空 -> 清掉全部。
    """
    role = _clean(role)
    d = _load_selection(root)
    if not role:
        if not d:
            return True, "本来就没有已选项", {"cleared": []}
        cleared = sorted(d.keys())
        ok, msg = _save_selection({}, root)
        return ok, ("已清空 %d 个角色的选择" % len(cleared)) if ok else msg,             {"cleared": cleared}
    if role not in d:
        return True, "角色「%s」本来就没有已选项" % role, {"cleared": []}
    d.pop(role, None)
    ok, msg = _save_selection(d, root)
    return ok, ("已清掉 %s 的选择" % role) if ok else msg, {"cleared": [role]}


def selection_of(role, root=None):
    """某角色已选的参考音频文件名（没选返回 ""）。"""
    return str(_load_selection(root).get(_clean(role)) or "")


def selections(root=None):
    """全部已选表 {"角色": "文件名"}。"""
    return dict(_load_selection(root))


def pick_ref(role, name="", root=None, lang=None):
    """给某个角色挑一段参考音频（合成时用）。

    顺序：
      1. 显式传入的 name（调用方明确指定，最高优先）
      2. **该角色已选的**（select_ref 记下来的，跨会话保持）
      3. 该角色的第一段（按名字排序）
      4. "" —— 调用方自己决定报错还是回退

    「已选」为什么要有：用户会反复用同一个角色，每次都从 3 段里挑太烦；
    而且选哪段对克隆效果影响很大（有的段清楚、有的段带背景音）。
    记下来之后，DSH 联动和 UI 都能用同一个口径。

    **回退是有代价的**：引擎的 ref.wav 是别的角色的声音，用它克隆会串音色。
    所以调用方拿到 "" 时应该明确报错，而不是静默用别人的声音。

    v3.11.16 性能修复：旧实现三步里**每一步**都会走 `find_ref` / `refs_for`，
    而那两个函数会为该角色**所有**文件解析时长（flac 还要 fork ffmpeg）。
    实测 千早爱音 526 个文件 39.56 s、羽泽鸫 6510 个文件更是要十几分钟。
    `voice.map` 一次挑两个角色就超过 DSH 的 10 s 回复超时 -> 504，
    表现为「服务不通」，实际是被这里拖死的。

    现在只读目录项、取「第一段」时按 (lang, name) 找最小项，不碰文件头，
    所以整个角色扫一遍是毫秒级。返回的路径与旧实现逐字节一致（见
    `_raw_sorted` 为什么等价于 `refs_for(...)[0]` 的证明）。
    """
    if name:
        # 指定了但找不到 —— 不静默换别的，让调用方知道
        return _find_raw_path(role, name, root)
    sel = selection_of(role, root)
    if sel:
        p = _find_raw_path(role, sel, root)
        if p:
            # ★ v3.11.22：显式要了 lang 但「已选」的语种不符 -> 不走已选，
            # 因为没有比「语种对了」更重要的理由（日文参考配中文台词
            # 会带口音，比"每次换一段"更糟）。
            if not lang or (lang_of_path_safe(p) or "").lower() == \
                    str(lang).strip().lower():
                return p
    return _first_raw_path(role, root, lang)


def pick_ref_ex(role, name="", root=None, lang=None):
    """同 pick_ref，但**告诉你实际用了什么语种 / 有没有降级**。

    返回 (path, used_lang, note)：
      note == ""        正常（用的就是你要的语种，或没指定）
      note == "no_lang" 该角色没有这个语种的参考音频，已回退
    """
    want = str(lang or "").strip().lower()
    p = pick_ref(role, name, root, lang)
    if not p:
        return "", "", "empty"
    used = lang_of_path_safe(p).lower()
    if not want:
        return p, used, ""
    if used == want:
        return p, used, ""
    return p, used, "no_lang"


def warm_cache(root=None):
    """预热元数据缓存（一次性把全部角色的时长算好）。

    给 UI 放后台线程用：第一次打开参考音频面板时，冷启动要把
    8722 个 flac 的头读一遍（实测 1~10 s，看磁盘/杀软），
    之后所有 stats()/refs_for() 都走缓存（< 1 s）。
    """
    _cache_load(root)
    n = 0
    for role in roles(root):
        n += len(refs_for(role, root))
    _cache_save(root, force=True)
    return n


def fallback_ref(root=None):
    """引擎自带的 ref.wav（最后的退路）。

    注意：这个 ref.wav 是**凑友希娜**的声音（引擎自带的通用参考）——
    拿它克隆别的角色会串音色，所以只在实在没有该角色参考音频时用，
    而且调用方要把这件事告诉用户。
    """
    # ref.wav 在**引擎目录**里，不在素材目录里 —— 两者是不同的东西：
    #   素材目录 refs/  : %APPDATA%\MuppetStudio\voice\refs（用户导入的）
    #   引擎目录        : 装了引擎的那一层（引擎自带 ref.wav）
    # 之前用 _voice_base() 找错了地方，导致「回退到引擎 ref.wav」永远失败。
    bases = []
    if root:
        bases.append(root)
    try:
        eng = VP.ensure_voice(scan=False) or ""
        if eng:
            bases.append(eng)
    except Exception:
        pass
    bases.append(_voice_base(root))
    for b in bases:
        if not b:
            continue
        p = os.path.join(b, "ref.wav")
        if os.path.isfile(p):
            return p
    return ""


def stats(root=None):
    """统计（含语种分布）。

    v3.11.16：走元数据缓存。旧实现让每个文件 fork 一次 ffmpeg 读时长，
    8722 个文件实测 **452 s**；现在冷启动（第一次，要读文件头）秒级，
    之后读 <voice>/.refs_cache.json，< 1 s。
    """
    _cache_load(root)
    d = refs_root(root)
    out = {"root": d or "", "roots": refs_roots(root),
           "roles": 0, "count": 0, "dur": 0.0, "size": 0, "langs": {}}
    for role in roles(root):
        out["roles"] += 1
        for r in refs_for(role, root):
            out["count"] += 1
            out["dur"] += r["dur"]
            out["size"] += r["size"]
            lg = r.get("lang") or LANG_DEFAULT
            out["langs"][lg] = out["langs"].get(lg, 0) + 1
    out["dur"] = round(out["dur"], 2)
    _cache_save(root, force=True)      # 统计完把这次算的头落盘，下次就别再算
    return out


def fingerprint(path):
    """文件 sha256（用于去重/校验）。"""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                b = f.read(1 << 20)
                if not b:
                    break
                h.update(b)
    except OSError:
        return ""
    return h.hexdigest()


# ---- 角色名归一化 -------------------------------------------------------
# 音色名和参考音频目录里的角色名**写法可能不一样**：
#   音色      Mujica_豊川祥子_白_v2pp   （丰川祥子 = 日文原字）
#   参考音频  丰川祥子                （简体中文）
# 所以要归一化后再比。
#
# 归一化做三件事：
#   1. 去前后缀（MyGO_ / Mujica_ / _v2pp / _白 / _黒 / _夹 …）
#   2. 简繁统一（用 opencc，引擎自带；没有就退回原样）
#   3. 去掉所有非字母数字汉字的字符
#
# 匹配时用**最长匹配**：角色「长崎素世_夹」必须优先于「长崎素世」，
# 否则夹子音的参考音频会被普通的那份抢走。

# 只剥**版本号**后缀。_白/_黒/_夹 是**服装/版本区分**，属于角色身份的一部分，
# 不能剥 —— 否则「长崎素世_夹」和「长崎素世」归一化后一样，
# 最长匹配就分不出夹子音那份参考音频了。
_SFX = ("_v2proplus", "_v2pp", "_v2", "_v3", "_v4", "_v1")
_PREFIX = ("mygo_", "mujica_", "ave_", "roselia_", "afterglow_",
           "ppp_", "hhw_", "ras_", "pasupare_", "monika_")

# 简繁对照（只覆盖本作会用到的角色名）。
# 不用 opencc —— 开发机的 Python 3.12 没装，而引擎 runtime 里的 opencc
# 只在**引擎进程**里可用（工作室进程读不到）。一张小表够用，
# 真遇到表外的字就退回「原样 + 双向都试」。
_T2S = {
    "豊": "丰", "川": "川", "祥": "祥", "子": "子",
    "愛": "爱", "早": "早", "千": "千",
    "長": "长", "崎": "崎", "素": "素", "世": "世",
    "椎": "椎", "名": "名", "立": "立", "希": "希",
    "高": "高", "松": "松", "灯": "灯",
    "初": "初", "華": "华", "三": "三", "角": "角",
    "八": "八", "幡": "幡", "海": "海", "鈴": "铃",
    "若": "若", "葉": "叶", "睦": "睦",
    "祐": "祐", "天": "天", "寺": "寺", "若": "若", "麥": "麦",
    "要": "要", "楽": "乐", "奈": "奈",
}


def _t2s(s):
    """简 -> 繁 的反向（繁 -> 简）。没在表里的字原样保留。"""
    return "".join(_T2S.get(ch, ch) for ch in s)


def normalize_role(name):
    """把角色名归一化，用于跨来源匹配。

    "Mujica_豊川祥子_白_v2pp" -> "丰川祥子白"
    "丰川祥子"               -> "丰川祥子"
    """
    s = str(name or "").strip()
    if not s:
        return ""
    low = s.lower()
    for pre in _PREFIX:
        if low.startswith(pre):
            s = s[len(pre):]
            low = s.lower()
            break
    for suf in _SFX:
        if low.endswith(suf):
            s = s[:-len(suf)]
            low = s.lower()
            break
    s = _t2s(s)
    # 只保留字母数字和汉字
    s = "".join(ch for ch in s if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    return s.lower()


def match_role(candidates, target):
    """在候选角色名里找出最匹配 target 的那个。

    candidates: ["千早爱音", "长崎素世", "长崎素世_夹", ...]
    target:     "长崎素世_夹"

    规则：
      1. 归一化后完全相等 -> 命中
      2. 归一化后**互为前缀**，取更长的那个（长崎素世_夹 优先于 长崎素世）
      3. 否则不匹配
    """
    t = normalize_role(target)
    if not t:
        return None
    best = None
    for c in candidates:
        cn = normalize_role(c)
        if not cn:
            continue
        if cn == t:
            return c
        if cn.startswith(t) or t.startswith(cn):
            if best is None or len(cn) > len(normalize_role(best)):
                best = c
    return best


def role_index(refs=None):
    """建立「参考音频角色」索引，供跨来源匹配。

    返回 {"归一化名": 原始角色名}
    """
    import voice_refs as _self
    out = {}
    for r in (_self.roles() if refs is None else refs):
        n = normalize_role(r)
        if n and n not in out:
            out[n] = r
    return out


# ---- prompt_text（参考音频里说的那句话）--------------------------------
# 为什么必须填
# ------------
# GPT-SoVITS 的 /tts 有个 prompt_text 参数，它是**参考音频里说的那句话**。
# 传空会让引擎降级到 naive_infer（日志里那句
# "Warning: Prompt free is not supported batch_infer! switch to naive_infer"），
# 参考音频的文本韵律不参与对齐，合成容易吞字、口齿不清。
#
# 为什么能从文件名推出来
# ----------------------
# 我们的参考音频**就是用说话内容命名的**（voice_refs 的设计约定），
# 所以文件名去掉扩展名就是那段话本身，不用再单独存一份 prompt_text。
#
# 为什么不用另存 json
# -------------------
# 单独存「文件名 -> 文本」的映射会有一致性问题（改名了就不同步）。
# 文件名即文本，只有一份真相。
#
# 什么情况推不出来
# ----------------
#   · 引擎自带的 ref.wav（名字是 ref，不代表任何话）-> 返回 ""
#   · 用户用纯编号命名的段（001_xxx.wav）-> 返回 ""（调用方要知道这是降级）

# 文件名里不该进 prompt_text 的东西：编号前缀、时间戳后缀
_BAD_NAME = re.compile(
    r"^(\d{2,3}[_-])|"                      # 开头编号 001_
    r"([_-]\d+\.?\d*s.*$)|"                # 结尾 _182.42s_4.2s
    r"(\.wav$)",                             # 扩展名
    re.I)


def prompt_of(path):
    """从参考音频路径推出 prompt_text（那段话本身）。

    推不出来返回 ""（调用方要按「降级到 naive_infer」处理并告诉用户）。
    """
    p = str(path or "")
    if not p:
        return ""
    name = os.path.splitext(os.path.basename(p))[0].strip()
    if not name:
        return ""
    # 引擎自带的通用参考音频：名字不代表内容
    if name.lower() in ("ref", "reference", "ref_audio"):
        return ""
    # 纯编号 / 时间戳命名 -> 不可用
    if _BAD_NAME.search(os.path.basename(p)):
        cleaned = _BAD_NAME.sub("", os.path.basename(p))
        cleaned = os.path.splitext(cleaned)[0].strip("_- ")
        if not cleaned or cleaned.isdigit():
            return ""
        return cleaned
    return name


def prompt_for_role(role, name="", root=None):
    """给某角色挑参考音频，并返回 (路径, prompt_text)。

    两者配套返回，避免调用方只拿路径却忘了 prompt_text。
    """
    p = pick_ref(role, name, root)
    return p, prompt_of(p) if p else ""


def require_prompt(role, name="", root=None, override=""):
    """严格版：**必须**有 prompt_text，否则拒绝。

    DSH 联动（AI 控制）用这个，而不是 prompt_for_role —— 因为 AI 看不见
    听感，一旦静默降级成 naive_infer，它只会觉得「输出好像有点怪」，
    没法自己发现是参考音频的问题。宁可报错让它换个参考音频。

    返回 (ok, path, prompt_text, msg)：
      ok=True  ->  path 和 prompt_text 都可用
      ok=False ->  msg 说明差什么（path 可能仍非空，但 prompt_text 缺失）

    override 显式传了文本时以它为准（AI 可以从 voice.refs 的
    `prompt_text` 字段取，或自己写）。
    """
    p = pick_ref(role, name, root)
    if not p:
        return False, "", "", ("角色「%s」没有参考音频" % role)
    pt = str(override or "").strip() or prompt_of(p)
    if not pt:
        return False, p, "", (
            "参考音频「%s」推不出 prompt_text（文件名不是说话内容）。"
            "DSH 联动要求必须提供 prompt_text —— 请改用按内容命名的参考音频，"
            "或在 args.prompt_text 里显式给出「参考音频里说的那句话」。"
            % os.path.basename(p))
    return True, p, pt, "ok"


def lang_of_path(path):
    """从参考音频路径反查语种。

    判据：路径里有没有 refs/<角色>/<语种>/ 这一层。
    老结构（wav 直接躺在角色目录下）算 zh。

    为什么要这个：合成时 prompt_lang 必须和**参考音频**的语种一致
    （不是台词的语种）。调用方通常只拿到路径，得能反查出来。
    """
    p = str(path or "").replace("\\", "/")
    parts = [x for x in p.split("/") if x]
    # 从后往前找语种目录名（refs/<角色>/<语种>/<文件>）
    for i in range(len(parts) - 2, -1, -1):
        low = parts[i].lower()
        if low in LANGS or low == "en":
            # 该语种目录下必须还有文件（即它不是文件名本身）
            if i < len(parts) - 1:
                return low
    return LANG_DEFAULT


def refs_by_lang(root=None):
    """按语种分组统计 {"zh": [...], "ja": [...]}（每项是角色->段数）。

    给 UI / DSH 看「库里到底有哪些语种的素材」。
    """
    out = {}
    for role in roles(root):
        for r in refs_for(role, root):
            lg = r.get("lang") or LANG_DEFAULT
            out.setdefault(lg, {})
            out[lg][role] = out[lg].get(role, 0) + 1
    return out
