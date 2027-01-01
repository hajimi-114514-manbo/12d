# -*- coding: utf-8 -*-
"""RTX/CUDA GPU 滤镜与景深模糊加速引擎（可选，惰性初始化，无 CUDA 自动回退 CPU）。

设计原则：
  1. **零启动开销**：import 本模块不导入 torch；仅在真正导出调用 `available()` 时才探测。
  2. **自动兜底**：无 NVIDIA GPU / 未装 CUDA PyTorch / 环境变量 `MUPPET_EXPORT_GPU=0` /
     遇到小众特殊滤镜（glitchFilm / rgbFilm / dotFilm / noise / pixelSize）或任意异常时，
     返回 False 由调用方无缝回退 CPU 路径，绝不中断导出。
  3. **数学对齐**：PIXI AdjustmentFilter（gamma=1/gamma 前置 + Rec.709 仿射）、
     Kawase 等效分档 bloom（含立绘预乘外发光与 alpha 抬高）、真 alpha 偏移采样
     Screen bevel、vignette、oldFilm、大核景深高斯模糊均与 CPU 实现同式对齐。
  4. **单次显存往返**：整条滤镜链在 GPU 内连续执行，仅上传一次 uint8、下载一次 uint8，
     消除 CPU 侧 25MB float32 内存带宽瓶颈。
"""
import math
import os
import threading

import numpy as np

_INIT_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
# 限制同时进入 CUDA 的线程数（Windows WDDM 下 16 线程同时提交会引发驱动队列抖动
# 与显存/页锁内存暴涨；2 路并发流即可吃满 RTX 4060 且保持低延迟）
_GPU_SEM = threading.Semaphore(2)
_TLS = threading.local()

_STATE = None          # None=未探测, True=可用, False=不可用
_TORCH = None
_F = None
_DEV = None
_DEVICE_NAME = ""
_SOBEL_X = None
_SOBEL_Y = None
_LUMA_W = None
_GAUSS_CACHE = {}      # (k, round(sigma, 4)) -> (kh, kv)
_VIGN_CACHE = {}       # (h, w, round(va, 3)) -> tensor (1, 1, h, w)

_FX_SEPIA_M = np.array([[0.393, 0.769, 0.189],
                        [0.349, 0.686, 0.168],
                        [0.272, 0.534, 0.131]], np.float32)
_FX_BLOOM_K = 1.1

# 暂不走 GPU 的小众/随机滤镜（命中直接返回 False 回退 CPU，保持 100% 等价）
_CPU_ONLY_KEYS = ("glitchFilm", "rgbFilm", "noise", "dotFilm")


def enabled_by_env():
    v = str(os.environ.get("MUPPET_EXPORT_GPU", "1") or "1").strip().lower()
    return v not in ("0", "false", "off", "no")


def available():
    """惰性探测 CUDA 是否可用（结果缓存）。"""
    global _STATE, _TORCH, _F, _DEV, _DEVICE_NAME, _SOBEL_X, _SOBEL_Y, _LUMA_W
    if _STATE is not None:
        return _STATE
    if not enabled_by_env():
        _STATE = False
        return False
    with _INIT_LOCK:
        if _STATE is not None:
            return _STATE
        try:
            import torch
            import torch.nn.functional as F
            if not torch.cuda.is_available():
                _STATE = False
                return False
            dev = torch.device("cuda")
            # 轻预热一次验证真实可用（防止驱动/架构不匹配）
            _ = torch.zeros((1,), device=dev, dtype=torch.float32)
            _TORCH = torch
            _F = F
            _DEV = dev
            _DEVICE_NAME = str(torch.cuda.get_device_name(0) or "CUDA GPU")
            _SOBEL_X = torch.tensor(
                [[-1.0, 0.0, 1.0],
                 [-2.0, 0.0, 2.0],
                 [-1.0, 0.0, 1.0]], device=dev, dtype=torch.float32
            ).view(1, 1, 3, 3)
            _SOBEL_Y = torch.tensor(
                [[-1.0, -2.0, -1.0],
                 [0.0, 0.0, 0.0],
                 [1.0, 2.0, 1.0]], device=dev, dtype=torch.float32
            ).view(1, 1, 3, 3)
            _LUMA_W = torch.tensor([0.299, 0.587, 0.114],
                                   device=dev, dtype=torch.float32)
            _STATE = True
            return True
        except Exception:
            _STATE = False
            return False


def device_name():
    available()
    return _DEVICE_NAME


def _stream():
    s = getattr(_TLS, "stream", None)
    if s is None:
        s = _TLS.stream = _TORCH.cuda.Stream(device=_DEV)
    return s


def _num(v, d=0.0):
    if isinstance(v, bool):
        return d
    try:
        return float(v)
    except Exception:
        return d


def _gauss_1d_kernels(k, sigma):
    """返回可分离 1D 高斯核 (kh[1,1,1,k], kv[1,1,k,1])，结果常驻 GPU 缓存。"""
    k = max(3, int(k) | 1)
    if sigma <= 0.0:
        sigma = 0.3 * ((k - 1) * 0.5 - 1.0) + 0.8
    key = (k, round(float(sigma), 4))
    with _CACHE_LOCK:
        hit = _GAUSS_CACHE.get(key)
    if hit is not None:
        return hit
    half = k // 2
    xs = np.arange(-half, half + 1, dtype=np.float32)
    g = np.exp(-0.5 * (xs / float(sigma)) ** 2)
    g /= float(g.sum())
    t = _TORCH.from_numpy(g).to(_DEV)
    kh = t.view(1, 1, 1, k)
    kv = t.view(1, 1, k, 1)
    with _CACHE_LOCK:
        if len(_GAUSS_CACHE) > 128:
            _GAUSS_CACHE.clear()
        _GAUSS_CACHE[key] = (kh, kv)
    return kh, kv


def _sep_blur_chw(chw, k, sigma=0.0):
    """对 (1, C, H, W) float32 张量做 reflect 填充可分离高斯模糊（对齐 cv2.GaussianBlur）。"""
    c = int(chw.shape[1])
    h, w = int(chw.shape[2]), int(chw.shape[3])
    k = max(3, int(k) | 1)
    pad = k // 2
    kh, kv = _gauss_1d_kernels(k, sigma)
    # PyTorch reflect padding 要求 pad < dim；小图自动退 replicate
    mode_w = "reflect" if pad < w else "replicate"
    mode_h = "reflect" if pad < h else "replicate"
    out = _F.pad(chw, (pad, pad, 0, 0), mode=mode_w)
    out = _F.conv2d(out, kh.expand(c, 1, 1, k), groups=c)
    out = _F.pad(out, (0, 0, pad, pad), mode=mode_h)
    out = _F.conv2d(out, kv.expand(c, 1, k, 1), groups=c)
    return out


def _fast_blur_chw(chw, k):
    """大核模糊在 GPU 上降采样执行（与 CPU _fast_gaussian_blur 同口径）。"""
    h, w = int(chw.shape[2]), int(chw.shape[3])
    if k < 9 or h < 8 or w < 8:
        return _sep_blur_chw(chw, k, 0.0)
    sigma = 0.3 * ((k - 1) * 0.5 - 1.0) + 0.8
    ds = 4 if (k >= 25 and h >= 16 and w >= 16) else 2
    sw, sh = max(2, w // ds), max(2, h // ds)
    sm = _F.interpolate(chw, size=(sh, sw), mode="area")
    sk = max(3, int(round(k / float(ds))) | 1)
    sm = _sep_blur_chw(sm, sk, sigma / float(ds))
    return _F.interpolate(sm, size=(h, w), mode="bilinear", align_corners=False)


def _vignette_tensor(h, w, va):
    key = (int(h), int(w), round(float(va), 3))
    with _CACHE_LOCK:
        hit = _VIGN_CACHE.get(key)
    if hit is not None:
        return hit
    yy = _TORCH.arange(h, device=_DEV, dtype=_TORCH.float32).view(h, 1)
    xx = _TORCH.arange(w, device=_DEV, dtype=_TORCH.float32).view(1, w)
    cx, cy = w / 2.0, h / 2.0
    r = _TORCH.sqrt(((xx - cx) / max(1.0, cx)) ** 2
                    + ((yy - cy) / max(1.0, cy)) ** 2) / 1.4142
    fall = 1.0 - min(1.0, max(0.0, float(va))) * _TORCH.clamp(
        (r - 0.55) / 0.45, 0.0, 1.0)
    fall = fall.view(1, 1, h, w)
    with _CACHE_LOCK:
        if len(_VIGN_CACHE) > 24:
            _VIGN_CACHE.clear()
        _VIGN_CACHE[key] = fall
    return fall


def _can_gpu_fx(p):
    if not isinstance(p, dict):
        return False
    for k in _CPU_ONLY_KEYS:
        if p.get(k):
            return False
    if _num(p.get("pixelSize")) >= 2:
        return False
    return True


def _apply_color_chw(chw, p):
    """在 (1, 3, H, W) 上执行 PIXI `AdjustmentFilter` 同式调色链：

    gamma(指数 1/gamma) -> sepia -> saturation(Rec.709) -> contrast
    -> colorRGB -> brightness，与 `video_export._fx_color` 逐式一致。
    """
    ga = _num(p.get("gamma"), 1.0)
    chw = _TORCH.clamp(chw, 0.0, 255.0)
    if ga != 1.0:
        g = 1.0 / max(0.05, ga)
        chw = 255.0 * _TORCH.pow(chw * (1.0 / 255.0), g)
    sp = _num(p.get("sepia"))
    br = _num(p.get("brightness"), 1.0)
    ct = _num(p.get("contrast"), 1.0)
    cr = _num(p.get("colorRed"), 255.0) / 255.0
    cg = _num(p.get("colorGreen"), 255.0) / 255.0
    cb = _num(p.get("colorBlue"), 255.0) / 255.0
    sa = _num(p.get("saturation"), 1.0)

    if not (sp <= 0 and br == 1.0 and ct == 1.0
            and (cr, cg, cb) == (1.0, 1.0, 1.0) and sa == 1.0):
        M = np.eye(3, dtype=np.float32)
        c = np.zeros(3, dtype=np.float32)
        if sp > 0:
            k = min(1.0, sp) * 0.5
            M = M * (1.0 - k) + (_FX_SEPIA_M.T * 1.07) * k
            c += 8.0 * k
        if sa != 1.0:
            W = np.array([0.2125, 0.7154, 0.0721], np.float32)
            M = sa * M + (1.0 - sa) * np.outer(np.ones(3, np.float32), W @ M)
            c = sa * c + (1.0 - sa) * float(W @ c) * np.ones(3, np.float32)
        if ct != 1.0:
            M *= ct
            c = c * ct + (1.0 - ct) * 127.5
        M[0] *= cr
        M[1] *= cg
        M[2] *= cb
        c[0] *= cr
        c[1] *= cg
        c[2] *= cb
        if br != 1.0:
            M *= br
            c *= br
        # 1x1 conv2d 等价逐像素 M @ rgb + c
        w_t = _TORCH.from_numpy(M).to(_DEV).view(3, 3, 1, 1)
        b_t = _TORCH.from_numpy(c).to(_DEV)
        chw = _F.conv2d(chw, w_t, b_t)
    return _TORCH.clamp(chw, 0.0, 255.0)


def _bloom_params(p):
    """解析 WebGAL `AdvancedBloomFilter` 参数；bloom<=0 返回 None。"""
    b = _num(p.get("bloom"))
    if b <= 0:
        return None
    bb = max(0.0, _num(p.get("bloomBlur"), 0.0))
    bt = max(0.0, _num(p.get("bloomThreshold"), 0.0))
    bri = max(0.0, _num(p.get("bloomBrightness"), 1.0))
    return b, bb, bt, bri


def _bloom_blur_chw(chw, bb):
    """Kawase 等效高斯模糊（与 CPU `_bloom_blur` 同 sigma/分档/核公式）。"""
    if bb <= 0.0:
        return chw
    sigma = math.sqrt(1.56 * bb * bb + 2.0 * bb + 1.0)
    ds = 1 if bb < 3 else (2 if bb < 8 else 4)
    sig_s = sigma / float(ds)
    k = max(3, min(61, int(round(sig_s * 6.0)) | 1))
    h, w = int(chw.shape[2]), int(chw.shape[3])
    if ds > 1:
        small = _F.interpolate(chw, size=(max(1, h // ds), max(1, w // ds)),
                               mode="area")
    else:
        small = chw
    blurred = _sep_blur_chw(small, k, sig_s)
    if ds > 1:
        return _F.interpolate(blurred, size=(h, w), mode="bilinear",
                              align_corners=False)
    return blurred


def _bloom_bright_chw(chw, bt, a_t=None):
    """按 PIXI `(max+min)*0.5` 亮度定义提取亮区。"""
    if bt <= 1e-4:
        return chw
    if bt >= 1.0:
        return _TORCH.zeros_like(chw)
    lum = (chw.max(dim=1, keepdim=True).values
           + chw.min(dim=1, keepdim=True).values) * 0.5
    if a_t is None:
        thr = bt * 255.0
        den = max(1.0, 255.0 - thr)
    else:
        thr = bt * 255.0 * a_t
        den = _TORCH.clamp(255.0 * a_t - thr, min=1.0)
    wgt = _TORCH.clamp((lum - thr) / den, 0.0, 1.0)
    return chw * wgt


def _apply_bloom_chw(chw, p):
    """背景层 bloom：`rgb*bri + glow*b`。"""
    cfg = _bloom_params(p)
    if cfg is None:
        return chw
    b, bb, bt, bri = cfg
    bright = _bloom_bright_chw(chw, bt)
    glow = _bloom_blur_chw(bright, bb)
    return _TORCH.clamp(chw * bri + glow * b, 0.0, 255.0)


def _apply_bloom_rgba_chw(chw, a_t, p):
    """立绘层 bloom：预乘空间外发光并抬高轮廓外 alpha；返回 (chw, out_a_t)。"""
    cfg = _bloom_params(p)
    if cfg is None:
        return chw, a_t
    b, bb, bt, bri = cfg
    premul = chw * a_t
    bright = _bloom_bright_chw(premul, bt, a_t)
    glow_premul = _bloom_blur_chw(bright, bb)
    gb = glow_premul * b
    out_premul = premul * bri + gb
    glow_a = _TORCH.clamp(gb.max(dim=1, keepdim=True).values * (1.0 / 255.0),
                          0.0, 1.0)
    out_a = _TORCH.clamp(a_t + (1.0 - a_t) * glow_a, 0.0, 1.0)
    out_rgb = _TORCH.where(
        out_a > 1e-4,
        _TORCH.clamp(out_premul / _TORCH.clamp(out_a, min=1e-4), 0.0, 255.0),
        _TORCH.zeros_like(chw))
    return out_rgb, out_a


def _apply_bevel_chw(chw, alpha_11hw, p):
    """对齐 CPU `_fx_bevel_core`：真 alpha 偏移采样 + Screen，无暗边。

    分支 A（真 RGBA alpha）：`light[y,x] = a[y-ty, x-tx]`，grid_sample 采样，
    soft>0 时 11-tap 方向平均，`w = clamp((a-light)*bevel, 0, 1)`，
    Screen 混合 `chw + w*(255-chw)*bevelRGB/255`。
    分支 B（全不透明背景）：亮度图 Sobel + 高斯平滑 + 温和 Screen，零暗边。
    """
    la_in = _num(p.get("bevel"))
    th_in = _num(p.get("bevelThickness"))
    _has_color = any(p.get(k) is not None
                     for k in ("bevelRed", "bevelGreen", "bevelBlue"))
    _has_any = (la_in > 1e-4 or th_in > 1e-4 or _has_color
                or p.get("bevelSoftness") is not None
                or p.get("bevelRotation") is not None)
    if not _has_any:
        return chw
    h, w = int(chw.shape[2]), int(chw.shape[3])
    if h < 3 or w < 3:
        return chw
    lr = _num(p.get("bevelRed"), 255.0) / 255.0
    lg = _num(p.get("bevelGreen"), 255.0) / 255.0
    lb = _num(p.get("bevelBlue"), 255.0) / 255.0
    color = _TORCH.tensor([lr, lg, lb], device=_DEV,
                          dtype=_TORCH.float32).view(1, 3, 1, 1)
    deg = _num(p.get("bevelRotation"), 0.0)
    rad = deg * math.pi / 180.0
    lx, ly = math.cos(rad), math.sin(rad)
    soft = min(1.0, max(0.0, _num(p.get("bevelSoftness"), 0.0)))

    real_alpha = False
    if alpha_11hw is not None:
        a_max = float(alpha_11hw.max().item())
        a_min = float(alpha_11hw.min().item())
        real_alpha = (a_max > 1e-6 and a_min <= 0.999)

    if real_alpha:
        a = alpha_11hw
        la = la_in if la_in > 1e-4 else 1.0
        th = th_in if th_in > 1e-4 else 12.0
        tx, ty = th * lx, th * ly
        yy = _TORCH.arange(h, device=_DEV, dtype=_TORCH.float32).view(h, 1)
        xx = _TORCH.arange(w, device=_DEV, dtype=_TORCH.float32).view(1, w)
        base_gx = 2.0 * (xx + 0.5) / w - 1.0
        base_gy = 2.0 * (yy + 0.5) / h - 1.0

        def _sample(s):
            gx = base_gx - (2.0 * tx * s / w)
            gy = base_gy - (2.0 * ty * s / h)
            grid = _TORCH.stack([gx.expand(h, w), gy.expand(h, w)],
                                dim=-1).unsqueeze(0)
            return _F.grid_sample(a, grid, mode="bilinear",
                                  padding_mode="zeros", align_corners=False)

        if soft <= 1e-4:
            light = _sample(1.0)
        else:
            light = None
            for i in range(11):
                s = 1.0 - soft + soft * (2.0 * i / 10.0)
                light = _sample(s) if light is None else light + _sample(s)
            light = light * (1.0 / 11.0)
        wgt = _TORCH.clamp((a - light) * la, 0.0, 1.0)
        return _TORCH.clamp(chw + wgt * (255.0 - chw) * color, 0.0, 255.0)

    # 分支 B：全不透明背景，亮度当轮廓源
    a = _TORCH.clamp((chw[:, 0:1] * 0.299 + chw[:, 1:2] * 0.587
                      + chw[:, 2:3] * 0.114) * (1.0 / 255.0), 0.0, 1.0)
    ap = _F.pad(a, (1, 1, 1, 1), mode="reflect")
    gx = _F.conv2d(ap, _SOBEL_X)
    gy = _F.conv2d(ap, _SOBEL_Y)
    dot = -(gx * lx + gy * ly)
    thick = max(1.0, th_in if th_in > 1e-4 else 12.0)
    sigma = max(0.5, thick * (0.35 + 0.65 * soft)) / 2.0
    k = max(3, int(round(sigma * 3.0)) | 1)
    band = _sep_blur_chw(dot.abs(), k, sigma)
    bmax = float(band.max().item())
    if bmax <= 1e-6:
        return chw
    light = _TORCH.clamp(dot, min=0.0) * (band * (1.0 / bmax))
    lm = float(light.max().item())
    if lm <= 1e-6:
        return chw
    light = light * (1.0 / lm)
    strength = 0.08 if la_in <= 1e-4 else 0.25 * min(1.0, la_in)
    return _TORCH.clamp(chw + light * (255.0 - chw) * color * strength,
                        0.0, 255.0)


def _fx_blur_chw(chw, k):
    """对齐 CPU `_fx_chain_post_bloom` 的 blur（k>=9 时 1/2 分辨率）。"""
    h, w = int(chw.shape[2]), int(chw.shape[3])
    if k >= 9 and h >= 4 and w >= 4:
        kh = max(1, k // 2)
        if kh % 2 == 0:
            kh += 1
        small = _F.interpolate(chw, size=(max(1, w // 2), max(1, h // 2)),
                               mode="area")
        bl = _sep_blur_chw(small, kh, 0.0)
        return _F.interpolate(bl, size=(h, w), mode="bilinear",
                              align_corners=False)
    return _sep_blur_chw(chw, k, 0.0)


def _apply_common_tail_chw(chw, p, ctx):
    """bloom 之后的公共算子：oldFilm -> blur -> vignetting。"""
    if p.get("oldFilm"):
        t_val = float((ctx or {}).get("t") or 0.0)
        chw = chw * (0.93 + 0.07 * math.sin(t_val * 12.0))
    b = _num(p.get("blur"))
    if b > 0:
        k = max(1, int(round(b))) * 2 + 1
        chw = _fx_blur_chw(chw, k)
    if p.get("vignetting"):
        va = p.get("vignette")
        if va is None:
            va = p.get("vignettingAlpha")
        fall = _vignette_tensor(chw.shape[2], chw.shape[3], _num(va, 0.5))
        chw = chw * fall
    return chw


def gpu_fx_chain_rgba(frgba, p, ctx):
    """立绘 RGBA（uint8，就地修改）GPU 整链滤镜。成功返回 True，回退返回 False。"""
    if not available() or not _can_gpu_fx(p):
        return False
    if frgba is None or frgba.ndim != 3 or frgba.shape[2] != 4:
        return False
    h, w = frgba.shape[:2]
    if h * w < 4096:          # 极小图直接走 CPU 更快
        return False
    try:
        with _GPU_SEM:
            st = _stream()
            with _TORCH.cuda.stream(st), _TORCH.no_grad():
                arr_c = np.ascontiguousarray(frgba)
                t4 = _TORCH.from_numpy(arr_c).to(_DEV, non_blocking=False)
                chw = t4[..., :3].permute(2, 0, 1).unsqueeze(0).to(_TORCH.float32)
                a_t = t4[..., 3].to(_TORCH.float32).unsqueeze(0).unsqueeze(0) * (1.0 / 255.0)

                # 顺序对齐 WebGAL：color -> bevel -> bloom_rgba -> tail
                # CPU 侧 bevel 尾部写回 uint8，这里同口径取整；无 bevel 时
                # 保持 float 直通 bloom（避免多余量化漂移）
                chw = _apply_color_chw(chw, p)
                if any(k.startswith("bevel") for k in p):
                    chw = _apply_bevel_chw(chw, a_t, p).round()
                chw, a_t = _apply_bloom_rgba_chw(chw, a_t, p)
                chw = _apply_common_tail_chw(chw, p, ctx)
                chw = _TORCH.clamp(chw, 0.0, 255.0)

                out_rgb = chw.squeeze(0).permute(1, 2, 0).round().clamp_(0, 255).to(_TORCH.uint8)
                al = _num(p.get("alpha"), 1.0)
                if al != 1.0:
                    a_t = a_t * min(1.0, max(0.0, al))
                out_a = (a_t.squeeze(0).squeeze(0) * 255.0).round().clamp_(0, 255).to(_TORCH.uint8)
                t4[..., :3] = out_rgb
                t4[..., 3] = out_a
                st.synchronize()
                frgba[...] = t4.cpu().numpy()
        return True
    except Exception:
        return False


def gpu_fx_chain_bg(bg_u8, p, ctx, focus_blur=0.0):
    """背景 RGB（uint8）GPU 整链滤镜（可选融合 focus_blur），返回新 uint8 RGB 或 None。"""
    if not available() or not _can_gpu_fx(p):
        return None
    if bg_u8 is None or bg_u8.ndim != 3 or bg_u8.shape[2] != 3:
        return None
    try:
        with _GPU_SEM:
            st = _stream()
            with _TORCH.cuda.stream(st), _TORCH.no_grad():
                arr_c = np.ascontiguousarray(bg_u8)
                t3 = _TORCH.from_numpy(arr_c).to(_DEV, non_blocking=False)
                chw = t3.permute(2, 0, 1).unsqueeze(0).to(_TORCH.float32)

                if focus_blur and float(focus_blur) > 0.05:
                    fk = max(3, min(121, int(round(float(focus_blur) * 2.0)) | 1))
                    chw = _fast_blur_chw(chw, fk)
                # 顺序对齐 WebGAL：color -> bevel -> bloom -> tail
                # CPU _fx_chain 把 float rgb 用 astype(uint8)（截断=floor）包装进
                # _fx_bevel，bevel 尾部用 cv2.multiply（四舍五入）写回，这里对齐
                chw = _apply_color_chw(chw, p).floor()
                if any(k.startswith("bevel") for k in p):
                    chw = _apply_bevel_chw(chw, None, p).round()
                chw = _apply_bloom_chw(chw, p)
                chw = _apply_common_tail_chw(chw, p, ctx)
                out = chw.squeeze(0).permute(1, 2, 0).round().clamp_(0, 255).to(_TORCH.uint8)
                st.synchronize()
                return out.cpu().numpy()
    except Exception:
        return None


def gpu_gaussian_blur(arr, k):
    """大图（>= 1080p 像素级）大核高斯模糊走 GPU，小图回退 None。"""
    if not available() or arr is None or k < 9:
        return None
    h, w = arr.shape[:2]
    if h * w < 500000:        # 仅大画布（如背景）值得上传 GPU
        return None
    try:
        st = _stream()
        with _TORCH.cuda.stream(st), _TORCH.no_grad():
            arr_c = np.ascontiguousarray(arr)
            t = _TORCH.from_numpy(arr_c).to(_DEV, non_blocking=False)
            if t.ndim == 2:
                chw = t.unsqueeze(0).unsqueeze(0).to(_TORCH.float32)
                out = _fast_blur_chw(chw, k).squeeze(0).squeeze(0)
            else:
                chw = t.permute(2, 0, 1).unsqueeze(0).to(_TORCH.float32)
                out = _fast_blur_chw(chw, k).squeeze(0).permute(1, 2, 0)
            out_u8 = out.round().clamp_(0, 255).to(_TORCH.uint8)
            st.synchronize()
            return out_u8.cpu().numpy()
    except Exception:
        return None
