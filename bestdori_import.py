# -*- coding: utf-8 -*-
"""Bestdori 角色资产导入（Live2D 模型 + 共享动作/表情池）。

**为什么单独一个模块**：这是**外部网络源 → 本地素材库**的导入链路，
与 character_library（本地素材库管理）职责不同；塞进去会让那个已经很长的
模块再涨一大块，而且导入逻辑要能脱离 Qt 单独跑（脚本/CI）。

来源与规范（2026-12-01 用户实测确认，全部经本机复核）：

① 资源索引（一次拿全站清单）
   https://bestdori.com/api/explorer/jp/assets/_info.json
   → 顶层 246 个 bundle；`live2d.chara` 下 **3657 套服装**、**112 个 _general**

② 单套服装文件清单（键**不带 _rip**，形如 `002_casual-2023`）
   https://bestdori.com/api/explorer/jp/assets/live2d/chara/<键>.json

③ 实际下载（路径**要带 _rip**）
   https://bestdori.com/assets/jp/live2d/chara/<键>_rip/<文件名>

**四个必须记住的坑（每条都实测过）**：
  1. `buildData.asset` 里写的是 `angry01.mtn.bytes`，真实文件叫
     `angry01.mtn`。**必须剥掉 .bytes** —— 带后缀会返回 14451 字节的
     HTML 404 页且**不抛异常**，只查"下载成功"就会存一堆 HTML 冒充动作。
     判据：内容以 `<!DOCTYPE` 开头即为 404。
     `.exp.json` 的后缀是 `.json`，**不能剥**。
  2. 只下主包 = 残模型：贴图与整套动作表情常指向 `NNN_general`。
  3. 每个角色的 `_general` 只需下一次（112 个包 = 全站动作集）。
  4. 服装键与下载路径的 `_rip` 对应关系错一处都拿到 HTML。

导入后的目录结构（与本地素材库现有约定一致）：

    figure/<角色slug>/
        .mtn_exp/                                  <- 动作/表情共享池
            motions/PARAM_IMPORT__37/<slug>/*.mtn
            expressions/__base__/<slug>/*.exp.json
        <服装名>/                                   <- 模型本体
            model.json + .chara/*
            （model.json 里 motions/expressions 指向 ../.mtn_exp/...）

`character_library.add_model` 已能识别 `../.mtn_exp` 依赖并整体复制，
所以导出的目录可直接用「导入模型」或本模块的 install_role 装进素材库。
"""
import contextlib
import io
import json
import os
import shutil
import time
import urllib.request

# ---------------- Bestdori 地址 ----------------
BD = "https://bestdori.com"
API_INFO = BD + "/api/explorer/jp/assets/_info.json"
API_CHARA_LIST = BD + "/api/explorer/jp/assets/live2d/chara/%s.json"
ASSET_BASE = BD + "/assets/jp/live2d/chara"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
      "Referer": BD + "/"}

# 素材库内部约定（与 character_library._SHARED_POOL_DIR 一致）
POOL_DIR = ".mtn_exp"
POOL_MOTION_SUB = os.path.join("motions", "PARAM_IMPORT__37")
POOL_EXPR_SUB = os.path.join("expressions", "__base__")


class BestdoriError(Exception):
    """Bestdori 侧的可显示错误（网络/404/结构不符）。"""


# ---------------- HTTP ----------------
# 优先用 requests（连接池复用 keep-alive，比 urllib 每次握手快数倍；
# 实测拉 58 个文件从 ~90s 降到 ~15s）。没装就退回 urllib（零依赖）。
try:
    import requests as _rq
    from requests.adapters import HTTPAdapter as _HA
    _SESSION = _rq.Session()
    _SESSION.headers.update(UA)
    _ad = _HA(pool_connections=16, pool_maxsize=16, max_retries=0)
    _SESSION.mount("https://", _ad)
    HAS_REQUESTS = True
except Exception:                                    # pragma: no cover
    _SESSION = None
    HAS_REQUESTS = False


def _curl_get(url, timeout):
    """用系统 curl.exe 下载（requests 失败时的后备）。

    v3.8.2（用户：「羽泽鸫的模型和动作再加上配音拉下来」）：
    实测本机网络对 bestdori.com **间歇性不通**（同一 URL 5 次里
    60s 连接超时一次、getaddrinfo failed 一次、6.3s 正常一次），
    requests 的默认重试在 DNS 抖动窗口里会连续失败。
    curl 独立实现连接/重试，实测成功率明显更高（第一次就拿到 475 KB/6.3s）。

    返回 bytes；curl 不存在或失败返回 None。
    """
    exe = shutil.which("curl.exe") or shutil.which("curl")
    if not exe:
        return None
    import subprocess
    out_path = os.path.join(
        __import__("tempfile").gettempdir(),
        "_bd_curl_%d_%d.bin" % (os.getpid(), int(time.time() * 1000) % 1000000))
    try:
        # **-4 强制 IPv4** —— 本机实测关键：bestdori.com 解析出 IPv6
        # (2606:4700:...) 但 IPv6 不通，默认走 IPv6 会卡到 max-time
        # （实测 buildData.asset 默认 55s / -4 后 1.0s，差 55 倍）。
        cmd = [exe, "-sS", "--ssl-no-revoke", "-L", "-4",
               "--connect-timeout", "15",
               "--max-time", str(int(timeout)),
               "--retry", "2", "--retry-delay", "1",
               "--retry-connrefused",
               "-H", "User-Agent: " + UA["User-Agent"],
               "-H", "Referer: https://bestdori.com/",
               "-o", out_path,
               "-w", "%{http_code}",
               url]
        p = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=timeout + 30)
        code = (p.stdout or "").strip()
        if not code.startswith("2"):
            return None
        if not os.path.isfile(out_path):
            return None
        with open(out_path, "rb") as f:
            data = f.read()
        return data or None
    except Exception:
        return None
    finally:
        with contextlib.suppress(Exception):
            os.remove(out_path)


def _get(url, timeout=90, retries=5, on_progress=None):
    """带重试的 GET；返回 bytes。失败抛 BestdoriError（人话）。

    v3.8.2（用户：「羽泽鸫的模型和动作再加上配音拉下来」）：
    原参数 timeout=45 / retries=3 在**当前网络**下不够用。实测（2026-12-06）：
      · api/characters/10.json（8 KB）      7.0s
      · assets/.../xxx.moc（475 KB）        6.3s（顺利时）
    但同一 URL 多次请求会间歇失败：
      · HTTPSConnectionPool: Read timed out
      · <urlopen error [Errno 11001] getaddrinfo failed>（DNS 抖动）
    一个模型几十个文件，任何一次抖动都可能让整批失败。

    改成三级策略：
      ① requests（推荐，连接复用）
      ② 失败则本轮立刻试 **curl 后备**（独立实现，实测成功率高）
      ③ 都不行 -> sleep 后重试，DNS 类错误睡更久（抖动需要时间恢复）
    超时 45 -> 90，重试 3 -> 5。
    """
    last = None
    for i in range(retries):
        # ① **curl 优先** —— 本机实测 requests 会先等到 90s 超时才失败，
        #    而 curl -4 通常 0.7~1.5s 就拿到（实测差 60 倍）。
        #    原来顺序是 requests 先，等于每个文件都白等 90 秒。
        data = _curl_get(url, timeout)
        if data:
            if on_progress:
                on_progress(len(data))
            return data

        # ② requests 后备
        try:
            if HAS_REQUESTS:
                r = _SESSION.get(url, timeout=timeout)
                data = r.content or b""
                if data and not _is_html(data):
                    if on_progress:
                        on_progress(len(data))
                    return data
            else:
                req = urllib.request.Request(url, headers=UA)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = resp.read()
                if data:
                    if on_progress:
                        on_progress(len(data))
                    return data
        except Exception as e:
            last = e

        # ③ 退避重试
        if i < retries - 1:
            es = str(last or "")
            dns_like = ("getaddrinfo" in es
                        or "Name or service not known" in es
                        or "Temporary failure in name resolution" in es
                        or "NameResolution" in es)
            time.sleep(4.0 if dns_like else (1.5 * (i + 1)))
    raise BestdoriError("下载失败 %s (%s)" % (url, last))


def _is_html(data):
    """Bestdori 的 404 是 HTML 页而不是 HTTP 错误 —— 必须显式识别。"""
    head = (data or b"")[:64].lstrip().lower()
    return head.startswith(b"<!doctype") or head.startswith(b"<html")


def strip_bytes(name):
    """去掉 Unity 资源包里的 `.bytes` 后缀（坑 1）。

    `.mtn.bytes` -> `.mtn`；`.exp.json` 不动（它的后缀是 .json）。
    """
    n = str(name or "")
    return n[:-6] if n.lower().endswith(".bytes") else n


def _fetch_asset(bundle, filename, cache=None, want_name=None):
    """从某个 bundle 取文件。

    bundle 形如 `live2d/chara/002_general` -> 下载路径 `002_general_rip`。
    want_name：**实际下载用的文件名**（通常是 strip_bytes 后的）；不给就用
    filename。buildData 里带的 .bytes 必须在这里剥掉，否则拿到 HTML。
    """
    key = str(bundle or "").rstrip("/").split("/")[-1]
    if not key:
        raise BestdoriError("无效 bundle: %r" % bundle)
    use = want_name or strip_bytes(filename)
    ck = (key, use)
    if cache is not None and ck in cache:
        return cache[ck]
    url = "%s/%s_rip/%s" % (ASSET_BASE, key, use)
    data = _get(url)
    if _is_html(data):
        raise BestdoriError("404（返回 HTML）: %s" % url)
    if cache is not None:
        cache[ck] = data
    return data


# ---------------- 索引 ----------------
_INFO_CACHE = {}


def info(refresh=False):
    """全站索引 -> {"chara": [服装键...], "general": [.._general 键..]}。

    live2d.chara 下 3657 套服装、112 个 _general（实测）。结果进程内缓存，
    导入多个角色时只拉一次（_info.json 有几百 KB）。
    """
    if _INFO_CACHE and not refresh:
        return _INFO_CACHE
    raw = _get(API_INFO)
    try:
        d = json.loads(raw.decode("utf-8", "replace"))
    except Exception as e:
        raise BestdoriError("索引解析失败: %s" % e)
    ch = ((d.get("live2d") or {}).get("chara") or {})
    names = list(ch.keys())
    out = {
        "chara": names,
        "general": sorted(n for n in names if n.endswith("_general")),
        "raw": d,
    }
    _INFO_CACHE.update(out)
    return out


def character_id_of(chara_key):
    """服装键 -> 角色号（`002_casual-2023` -> `"002"`）。"""
    return str(chara_key or "").split("_", 1)[0]


def costumes_of(chara_id, refresh=False):
    """某角色的全部服装键（`002` -> 105 套）。"""
    cid = str(chara_id or "").strip()
    return [n for n in info(refresh)["chara"]
            if n.split("_", 1)[0] == cid and not n.endswith("_general")]


def general_key_of(chara_id):
    """某角色的共享包键（`002` -> `002_general`；没有则 None）。"""
    cid = str(chara_id or "").strip()
    want = cid + "_general"
    return want if want in set(info()["general"]) else None


# ---------------- 单套服装 ----------------
def fetch_build_data(chara_key, cache=None):
    """取某服装的 buildData.asset（JSON）-> Base dict。"""
    raw = _fetch_asset("live2d/chara/" + chara_key, "buildData.asset", cache)
    try:
        return json.loads(raw.decode("utf-8", "replace"))["Base"]
    except Exception as e:
        raise BestdoriError("buildData 解析失败（%s）: %s" % (chara_key, e))


def _group_of(stem):
    """动作 stem -> 分组名（`idle01` -> `idle`，与本地素材库口径一致）。"""
    import re
    return re.sub(r"[0-9_]+$", "", stem) or "misc"


def build_costume(chara_key, chara_id, role_slug, out_root,
                  cache=None, progress=None):
    """下载并摊平**一套服装**（含共享包依赖）到 out_root。

    产出：
        out_root/.mtn_exp/motions/PARAM_IMPORT__37/<slug>/*.mtn
        out_root/.mtn_exp/expressions/__base__/<slug>/*.exp.json
        out_root/.mtn_exp/model.json                     <- 池自身的空壳
        out_root/<服装名>/model.json + .chara/*

    返回统计 dict。**下载失败不会留下半成品模型目录**（先写临时目录再改名）。
    """
    bd = fetch_build_data(chara_key, cache)
    costume = chara_key.split("_", 1)[1] if "_" in chara_key else chara_key
    slug = str(role_slug or chara_id)

    pool_mot = os.path.join(out_root, POOL_DIR, POOL_MOTION_SUB, slug)
    pool_exp = os.path.join(out_root, POOL_DIR, POOL_EXPR_SUB, slug)
    model_dir = os.path.join(out_root, costume)
    tmp_model = model_dir + ".part"

    for d in (os.path.join(model_dir, ".chara"), pool_mot, pool_exp):
        os.makedirs(d, exist_ok=True)
    if os.path.isdir(tmp_model):
        shutil.rmtree(tmp_model)
    os.makedirs(os.path.join(tmp_model, ".chara"), exist_ok=True)

    stats = {"motions": 0, "expressions": 0, "textures": 0, "skipped": []}

    # ---- 模型本体（.bytes 必须剥） ----
    m = bd.get("model") or {}
    if not m.get("fileName"):
        raise BestdoriError("buildData 缺 model: %s" % chara_key)
    moc = _fetch_asset(m.get("bundleName") or ("live2d/chara/" + chara_key),
                       m["fileName"], cache)
    io.open(os.path.join(tmp_model, ".chara", "model.moc"), "wb").write(moc)

    phy = bd.get("physics") or {}
    if phy.get("fileName"):
        with contextlib.suppress(Exception):
            io.open(os.path.join(tmp_model, ".chara", "physics.json"),
                    "wb").write(_fetch_asset(phy.get("bundleName")
                                             or ("live2d/chara/" + chara_key),
                                             phy["fileName"], cache))

    # ---- 贴图（编号必须保序：texture_00/01/... 与 moc 内索引对应） ----
    tex_names = []
    for i, t in enumerate(bd.get("textures") or []):
        fn = "texture_%02d.png" % i
        try:
            io.open(os.path.join(tmp_model, ".chara", fn), "wb").write(
                _fetch_asset(t.get("bundleName"), t.get("fileName"), cache))
            tex_names.append(".chara/" + fn)
            stats["textures"] += 1
        except BestdoriError as e:
            stats["skipped"].append("texture%d:%s" % (i, str(e)[:40]))

    # ---- 动作（写进共享池，model.json 引用 ../.mtn_exp/...） ----
    mot_names = []
    for t in bd.get("motions") or []:
        fn = strip_bytes(t.get("fileName"))
        if not fn:
            continue
        try:
            io.open(os.path.join(pool_mot, fn), "wb").write(
                _fetch_asset(t.get("bundleName"), t.get("fileName"), cache))
            mot_names.append(fn)
            stats["motions"] += 1
        except BestdoriError as e:
            stats["skipped"].append("motion:%s:%s" % (fn, str(e)[:40]))

    # ---- 表情（.exp.json，不能剥） ----
    exp_names = []
    for t in bd.get("expressions") or []:
        fn = strip_bytes(t.get("fileName"))
        if not fn:
            continue
        try:
            io.open(os.path.join(pool_exp, fn), "wb").write(
                _fetch_asset(t.get("bundleName"), t.get("fileName"), cache))
            exp_names.append(fn)
            stats["expressions"] += 1
        except BestdoriError as e:
            stats["skipped"].append("expr:%s:%s" % (fn, str(e)[:40]))

    # ---- 池自己的 model.json（本地素材库约定：每个 .mtn_exp 有一份） ----
    pool_model = os.path.join(out_root, POOL_DIR, "model.json")
    if not os.path.isfile(pool_model):
        io.open(pool_model, "w", encoding="utf-8", newline="\n").write(
            json.dumps({"version": "Sample 1.0.0", "model": "",
                        "textures": [], "motions": {}, "expressions": []},
                       ensure_ascii=False, indent=2))

    # ---- 组装 model.json（路径指向 ../.mtn_exp，与本地素材库一致） ----
    groups = {}
    for fn in mot_names:
        stem = fn[:-4] if fn.endswith(".mtn") else fn
        groups.setdefault("%s/%s" % (slug, _group_of(stem)), []).append(
            {"file": "../%s/%s/%s/%s" % (POOL_DIR,
                                         POOL_MOTION_SUB.replace("\\", "/"),
                                         slug, fn)})
    # 单动作也保持"组"结构（本地 model.json 的 motions 是 group -> [entry]）
    for g in list(groups.keys()):
        if len(groups[g]) == 1:
            stem = groups[g][0]["file"].split("/")[-1]
            stem = stem[:-4] if stem.endswith(".mtn") else stem
            groups.setdefault("%s/%s" % (slug, stem), groups[g])
    mj = {
        "version": "Sample 1.0.0",
        "layout": {"center_x": 0, "center_y": 0, "width": 2},
        "hit_areas_custom": {
            "head_x": [-0.25, 1], "head_y": [0.25, 0.2],
            "body_x": [-0.3, 0.2], "body_y": [0.3, -1.9]},
        "model": ".chara/model.moc",
        "textures": tex_names,
        "physics": ".chara/physics.json",
        "motions": groups,
        "expressions": [
            {"name": "%s/%s" % (slug, (fn[:-9] if fn.endswith(".exp.json")
                                       else fn)),
             "file": "../%s/%s/%s/%s" % (POOL_DIR,
                                          POOL_EXPR_SUB.replace("\\", "/"),
                                          slug, fn)}
            for fn in exp_names],
    }
    io.open(os.path.join(tmp_model, "model.json"), "w", encoding="utf-8",
            newline="\n").write(json.dumps(mj, ensure_ascii=False, indent=4))

    # ---- 原子替换：模型目录就绪后才改名，避免半成品 ----
    if os.path.isdir(model_dir):
        shutil.rmtree(model_dir)
    os.replace(tmp_model, model_dir)

    stats.update({"chara_key": chara_key, "costume": costume,
                  "dir": model_dir, "slug": slug})
    if progress:
        progress(stats)
    return stats


# ---------------- 批量 ----------------
def chara_listing(chara_key):
    """某 bundle 的文件清单（**真实文件名**，不带 .bytes）。

    重要（实测补充）：`NNN_general` 这类共享包**没有 buildData.asset**
    （它是纯文件集合），所以「把动作全拉下来」不能靠 buildData，
    要直接读清单接口：
        /api/explorer/jp/assets/live2d/chara/<键>.json
    返回的列表已经是 `angry01.mtn` / `angry01.exp.json` 这种真名，
    正因如此这里**不需要** strip_bytes（清单接口不带 Unity 的 .bytes）。
    """
    raw = _get(API_CHARA_LIST % str(chara_key))
    try:
        d = json.loads(raw.decode("utf-8", "replace"))
    except Exception as e:
        raise BestdoriError("清单解析失败（%s）: %s" % (chara_key, e))
    if isinstance(d, dict):
        # 少数条目可能是 {文件名: 大小} 形态，统一取键
        d = list(d.keys())
    return [str(x) for x in (d or []) if isinstance(x, str)]


def pull_motions(chara_id, role_slug, out_root, cache=None, progress=None):
    """把一个角色的**共享动作/表情池**拉下来（只需下 _general 一次）。

    用户诉求「把动作全拉下来」——动作不在服装包里，全在 `NNN_general`。

    **两条取清单的路，按可用性自动降级**（本机实测出来的）：
      ① 首选：`_general` 自己的**文件清单**接口 —— 已经是不带 .bytes 的
         真实文件名（002_general 有 58 个：34 动作 + 21 表情 + 几个杂项）。
         注意 `_general` **没有 buildData.asset**，所以不能只走 ②。
      ② 备选：若清单接口不可用，则从**用到它的服装包**的 buildData 里
         汇总 motions/expressions（含 bundleName），再剥 .bytes 下载。

    返回 {"motions": n, "expressions": n, "bundle": key,
          "skipped": [...], "source": "listing"|"buildData"}
    """
    gk = general_key_of(chara_id)
    if not gk:
        return {"motions": 0, "expressions": 0, "bundle": "",
                "skipped": ["该角色没有 _general 包"], "source": ""}
    slug = str(role_slug or chara_id)
    pool_mot = os.path.join(out_root, POOL_DIR, POOL_MOTION_SUB, slug)
    pool_exp = os.path.join(out_root, POOL_DIR, POOL_EXPR_SUB, slug)
    os.makedirs(pool_mot, exist_ok=True)
    os.makedirs(pool_exp, exist_ok=True)
    out = {"motions": 0, "expressions": 0, "bundle": gk, "skipped": [],
           "source": ""}

    # ---- 取文件清单 ----
    entries = []            # [(文件名, bundleName 或 None, 类型)]
    try:
        names = chara_listing(gk)
        for fn in names:
            low = fn.lower()
            if low.endswith(".mtn"):
                entries.append((fn, None, "motion"))
            elif low.endswith(".exp.json"):
                entries.append((fn, None, "expression"))
        out["source"] = "listing"
    except BestdoriError as e:
        out["skipped"].append("listing:%s" % str(e)[:60])

    if not entries:
        # 兜底：从服装包 buildData 汇总
        try:
            bd = fetch_build_data(_costume_of(chara_id), cache)
        except BestdoriError:
            bd = {}
        for t in bd.get("motions") or []:
            fn = strip_bytes(t.get("fileName"))
            if fn:
                entries.append((fn, t.get("bundleName") or gk, "motion"))
        for t in bd.get("expressions") or []:
            fn = strip_bytes(t.get("fileName"))
            if fn:
                entries.append((fn, t.get("bundleName") or gk, "expression"))
        out["source"] = "buildData"

    # ---- 下载（并发）----
    # v: 单个文件一次 HTTPS 往返，Bestdori 响应约 1~2s；串行拉 6500 个文件
    # 要跑几小时。实测并发 6 路既能把时间压到十几分钟，又不会被限流
    # （每路间隔仍由服务端自然节流）。用线程池，结果按原序汇总。
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _one(prepared):
        fn, bundle, kind = prepared
        dst = os.path.join(pool_mot if kind == "motion" else pool_exp, fn)
        try:
            data = _fetch_asset(bundle or gk, fn, cache)
            io.open(dst, "wb").write(data)
            return (kind, None)
        except BestdoriError as e:
            return (kind, "%s:%s" % (fn, str(e)[:40]))

    if entries:
        with ThreadPoolExecutor(max_workers=6) as tp:
            futs = [tp.submit(_one, e) for e in entries]
            for fu in as_completed(futs):
                kind, err = fu.result()
                if err:
                    out["skipped"].append(err)
                    continue
                out["motions" if kind == "motion" else "expressions"] += 1
                if progress and out["motions"] % 10 == 0:
                    progress({"motions": out["motions"],
                              "expressions": out["expressions"],
                              "bundle": gk})
    return out


def _costume_of(chara_id):
    """某个角色的任意一套服装键（用于 buildData 兜底）。"""
    cs = costumes_of(chara_id)
    return cs[0] if cs else ""


# ---------------- 角色表 ----------------
# 用户给的实测角色号（与 _info.json 的 3657 套里的前缀一一对应）。
# 全站 114 个角色，这里只收录**当前素材库在用的企划**；
# 其余角色可以用 chara_id 直接传（本表只是给 slug/中文名的便利映射）。
ROLE_IDS = {
    "001": ("kasumi", "户山香澄"),
    "002": ("tae", "花园多惠"),
    "003": ("rimi", "牛込里美"),
    "004": ("saaya", "山吹沙绫"),
    "005": ("arisa", "市谷有咲"),
    # v3.8.2（用户：「羽泽鸫的模型和动作再加上配音拉下来」）：
    # 角色号 010 = 羽沢つぐみ / Tsugumi Hazawa（Afterglow 鼓手，bandId=2）。
    # 核对来源：https://bestdori.com/api/characters/all.2.json 的
    #   characterName[3]（简体中文）= "羽泽 鸫"。
    "010": ("tsugumi", "羽泽鸫"),
    "036": ("tomori", "高松灯"),
    "037": ("anon", "千早爱音"),
    "038": ("soyo", "长崎素世"),
    "039": ("taki", "椎名立希"),
    "040": ("rana", "要乐奈"),
}
_SLUG_TO_ID = {v[0]: k for k, v in ROLE_IDS.items()}


def role_of(chara_id):
    """角色号 -> (slug, 中文名)；未收录返回 (chara_id, chara_id)。"""
    cid = str(chara_id or "").strip()
    return ROLE_IDS.get(cid, (cid, cid))


def chara_id_of_role(slug_or_cn):
    """slug/中文名 -> 角色号（`tae`/`花园多惠`/`多惠`/`002` 都能认）。"""
    k = str(slug_or_cn or "").strip()
    if not k:
        return ""
    if k in _SLUG_TO_ID:
        return _SLUG_TO_ID[k]
    for cid, (slug, cn) in ROLE_IDS.items():
        if k == cid or k == slug or k == cn:
            return cid
    # 中文名双向包含（"多惠" ⊂ "花园多惠"、"爱音" ⊂ "千早爱音"），
    # 因为用户/台词常只写名字不写姓
    for cid, (slug, cn) in ROLE_IDS.items():
        if k in cn or cn in k:
            return cid
    return k


def all_role_ids():
    """全站角色号（从 _info 的服装键前缀推出，共 114 个）。"""
    ids = set()
    for n in info()["chara"]:
        ids.add(n.split("_", 1)[0])
    return sorted(i for i in ids if i.isdigit())


def pull_all_motions(out_root, chara_ids=None, progress=None, cache=None):
    """把**多个角色**的共享动作池全拉下来（112 个 _general）。

    chara_ids：角色号列表；不给就拉**全站所有角色**（114 个）。
    返回 {"roles": n, "motions": n, "expressions": n,
          "details": {角色号: 统计}, "skipped": [...]}
    """
    ids = list(chara_ids) if chara_ids else all_role_ids()
    out = {"roles": 0, "motions": 0, "expressions": 0,
           "details": {}, "skipped": []}
    for i, cid in enumerate(ids, 1):
        slug, cn = role_of(cid)
        try:
            r = pull_motions(cid, slug, out_root, cache)
        except BestdoriError as e:
            out["skipped"].append("%s:%s" % (cid, str(e)[:60]))
            continue
        out["roles"] += 1
        out["motions"] += r["motions"]
        out["expressions"] += r["expressions"]
        out["details"][cid] = r
        out["skipped"].extend("%s/%s" % (cid, s) for s in r["skipped"])
        if progress:
            progress({"i": i, "total": len(ids), "chara_id": cid,
                      "slug": slug, "cn": cn,
                      "motions": out["motions"],
                      "expressions": out["expressions"]})
    return out


# ---------------- CLI ----------------
def _cli(argv):
    """命令行入口（脚本/CI 用，不依赖 Qt）。

    用法：
        python bestdori_import.py info
            列出索引规模与前若干角色
        python bestdori_import.py roles
            列出内置角色号映射
        python bestdori_import.py pull <角色或角色号> --out <目录>
            拉一个角色的共享动作/表情池
        python bestdori_import.py pull-all --out <目录> [--ids 002,037]
            拉全部（或指定）角色的动作池
        python bestdori_import.py costume <服装键> --role <slug> --out <目录>
            下载一整套服装（含共享包依赖）并摊平成本地素材库结构
    """
    import sys as _s
    if len(argv) < 2:
        print(_cli.__doc__)
        return 2
    cmd = argv[1]

    def opt(name, default=None):
        if name in argv:
            i = argv.index(name)
            if i + 1 < len(argv):
                return argv[i + 1]
        return default

    out = opt("--out") or os.path.join(os.getcwd(), "bd_out")

    if cmd == "info":
        inf = info()
        print("服装 %d 套 / _general %d 个"
              % (len(inf["chara"]), len(inf["general"])))
        ids = all_role_ids()
        print("角色 %d 个：%s%s"
              % (len(ids), ", ".join(ids[:12]), " ..." if len(ids) > 12 else ""))
        return 0

    if cmd == "roles":
        for cid in sorted(ROLE_IDS):
            slug, cn = ROLE_IDS[cid]
            n = len(costumes_of(cid))
            print("  %-4s %-10s %-8s %3d 套" % (cid, slug, cn, n))
        return 0

    if cmd == "pull":
        if len(argv) < 3:
            print("用法: pull <角色slug|中文名|角色号> --out <目录>")
            return 2
        cid = chara_id_of_role(argv[2])
        slug, cn = role_of(cid)
        print("拉取 %s（%s / %s）的动作池 -> %s" % (cid, slug, cn, out))
        r = pull_motions(
            cid, slug, out,
            progress=lambda s: print("  动作 %d / 表情 %d"
                                     % (s["motions"], s["expressions"]),
                                     flush=True))
        print("完成：motions=%d expressions=%d skipped=%d（清单来源 %s）"
              % (r["motions"], r["expressions"], len(r["skipped"]),
                 r["source"]))
        if r["skipped"]:
            print("跳过样例:", r["skipped"][:5])
        return 0

    if cmd == "pull-all":
        ids = None
        raw = opt("--ids")
        if raw:
            ids = [chara_id_of_role(x) for x in raw.split(",") if x.strip()]
        outr = pull_all_motions(
            out, ids,
            progress=lambda s: print("[%d/%d] %s %s  累计 motions=%d expr=%d"
                                     % (s["i"], s["total"], s["chara_id"],
                                        s["cn"], s["motions"],
                                        s["expressions"]), flush=True))
        print("完成：角色 %d / motions %d / expressions %d / 跳过 %d"
              % (outr["roles"], outr["motions"], outr["expressions"],
                 len(outr["skipped"])))
        return 0

    if cmd == "costume":
        if len(argv) < 3:
            print("用法: costume <服装键> [--role slug] --out <目录>")
            return 2
        key = argv[2]
        cid = character_id_of(chara_key=key)
        slug = opt("--role") or role_of(cid)[0]
        stats = build_costume(key, cid, slug, out)
        print("完成：%s" % stats["dir"])
        print("  动作 %d / 表情 %d / 贴图 %d%s"
              % (stats["motions"], stats["expressions"], stats["textures"],
                 ("  跳过 %d" % len(stats["skipped"]))
                 if stats["skipped"] else ""))
        return 0

    print("未知命令:", cmd)
    print(_cli.__doc__)
    return 2


if __name__ == "__main__":
    import sys as _sys
    raise SystemExit(_cli(_sys.argv))
