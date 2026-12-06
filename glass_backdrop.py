# -*- coding: utf-8 -*-
r"""GlassBackdrop：窗口内的真磨砂壁纸背景（控件 + 壁纸构建）。

设计来源：D:\Tools\bonsai-agent\docs\translucent-backdrop.md（第一节 + 第二节）
但**针对木偶做了关键调整** —— 实测结论与 Bonsai 不同：

  Bonsai 的做法                      木偶实测
  ─────────────────────────────────────────────────────────
  让窗口本身透出桌面                  不可行（见下）
  窗口内绘制模糊壁纸                  可行 ✓（本控件）

为什么不能让窗口透出桌面（实测四条路线，全部失败）：
  · WA_TranslucentBackground   -> 窗口透出的是系统合成色（灰），不是壁纸
  · Mica / Acrylic(38)         -> 被 FluentWindow 自画不透明底盖住，像素无变化
  · SetWindowCompositionAttr   -> 同上，API 返回成功但无视觉变化
  · WS_EX_LAYERED + LWA_ALPHA  -> 能用，但会让 DWM 深色标题栏失效

为什么用 paintEvent 而不是 QPalette/QSS（实测）：
  · QPalette.Window = QBrush(pixmap) + autoFillBackground -> **无效**（被盖住）
  · QSS background-image + WA_StyledBackground           -> 可用，但受就近覆盖影响
  · 自定义 paintEvent drawPixmap                          -> **可用且最可控** ✓

"按窗口位置裁剪"（Bonsai 第一节的关键点）：
  壁纸是固定的一张图，窗口只显示它覆盖的那一部分 —— 拖动窗口时背景跟着
  移动，视觉上像"透过窗口看到桌面"。这需要知道窗口在屏幕上的位置。
"""
import os
import sys

from PySide6.QtCore import Qt, QTimer, QPoint
from PySide6.QtGui import QPainter, QPixmap, QColor
from PySide6.QtWidgets import QWidget, QVBoxLayout


# ======================================================================
# 壁纸读取 + 模糊 + 缓存
# ======================================================================
# ---- 可调参数（Bonsai 第二节，按木偶窗口尺寸微调）----
SIGMA = 14.0                       # 高斯模糊半径
TINT = (16, 18, 24)                # 叠加的深色
TINT_ALPHA = 120                   # tint 强度，越小背景越亮
CAPTURE_SCALE = 2                  # 降采样倍数（唯一缩放因子）
TARGET_W, TARGET_H = 1920, 1080    # 1.5 倍 1280x720，够 1080p 窗口用

#: 拖动中窗口的不透明度（用户 2026-12-05 指定 0.5，0.2 太不明显）
DRAG_OPACITY = 0.5


def _cache_dir():
    """缓存放用户数据目录（程序可能装在 Program Files 里只读）。"""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "MuppetStudio", "cache")
    try:
        os.makedirs(d, exist_ok=True)
        return d
    except OSError:
        pass
    d = os.path.join(os.path.expanduser("~"), ".muppet_cache")
    try:
        os.makedirs(d, exist_ok=True)
        return d
    except OSError:
        return ""


def wallpaper_path():
    """读桌面壁纸路径。三级兜底，拿不到返回 ""。

    优先级：
      ① 用户在「设置 → 外观」里手选的图片/目录
      ② SystemParametersInfoW(SPI_GETDESKWALLPAPER) —— 系统当前壁纸
      ③ 注册表 Control Panel 里的 WallPaper 键
      ④ Spotlight 缓存里找最新一张（Win11 默认轮换壁纸）
    """
    # ① 用户自选（图片文件，或目录里挑一张）
    pref = get_pref_path()
    if pref:
        p = _pick_from_pref(pref)
        if p:
            return p
    # ② 系统当前壁纸
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            0x0073, 1024, buf, 0)
        if ok and buf.value and os.path.isfile(buf.value):
            return buf.value
    except Exception:
        pass
    # ③ 注册表兜底
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop")
        v, _ = winreg.QueryValueEx(k, "WallPaper")
        winreg.CloseKey(k)
        if v and os.path.isfile(v):
            return v
    except Exception:
        pass
    # ④ Spotlight 缓存里找最新一张
    try:
        base = os.path.join(
            os.environ.get("LOCALAPPDATA", ""),
            r"Packages\MicrosoftWindows.Client.CBS_cw5n1h2txyewy"
            r"\LocalCache\Microsoft\IrisService")
        if os.path.isdir(base):
            best, best_t = "", 0.0
            for dp, _dn, fns in os.walk(base):
                for fn in fns:
                    if fn.lower().endswith((".jpg", ".jpeg", ".png",
                                            ".bmp", ".webp")):
                        p = os.path.join(dp, fn)
                        try:
                            t = os.path.getmtime(p)
                        except OSError:
                            continue
                        if t > best_t:
                            best, best_t = p, t
            if best:
                return best
    except Exception:
        pass
    return ""


# ======================================================================
# 壁纸来源偏好（用户可在「设置 → 外观」里选目录/图片）
# ======================================================================
IMG_EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".webp")


def _pref_file():
    """偏好文件路径（与 ui_theme.json 同目录，都是用户级配置）。"""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "MuppetStudio")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        return ""
    return os.path.join(d, "glass_backdrop.json")


def load_prefs():
    """读偏好。返回 dict：{"path": 用户选的图片或目录, "enabled": bool}。"""
    p = _pref_file()
    if not p or not os.path.isfile(p):
        return {}
    import json
    for enc in ("utf-8-sig", "utf-8"):
        try:
            with open(p, encoding=enc) as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            continue
    return {}


def save_prefs(**kw):
    """合并保存偏好（不覆盖未传的键）。"""
    p = _pref_file()
    if not p:
        return False
    import json
    cur = load_prefs()
    cur.update({k: v for k, v in kw.items()})
    try:
        with open(p, "w", encoding="utf-8", newline="") as f:
            json.dump(cur, f, ensure_ascii=False, indent=1)
        return True
    except OSError:
        return False


def get_pref_path():
    """用户选的背景图片/目录；没设过返回 ""。"""
    return str(load_prefs().get("path") or "").strip()


def is_custom_background():
    """当前用的是**自定义背景**（而不是桌面壁纸）。

    v3.8.4（用户要求）：自定义背景**不走高斯模糊**，其余表现与桌面壁纸一致。

    判定方式：用户在设置里显式选了图片/目录 -> 自定义；没选 -> 桌面壁纸。
    这样不需要额外开关 —— 选图这个动作本身就是"我要用自定义背景"的表达。
    """
    return bool(get_pref_path())


def use_blur():
    """当前是否该走高斯模糊。

    v3.8.4 规则（三条优先级）：
      ① 没选自定义图       -> 用桌面壁纸 -> **模糊**（原行为）
      ② 选了自定义图 + 勾「不使用高斯模糊」 -> **不模糊**（用户要的清晰效果）
      ③ 选了自定义图 + 没勾             -> 模糊（用户想要"自定义图也走磨砂"）

    偏好里的 noblur 默认 True —— 选了自定义背景就是想要清晰，这是主用途。
    """
    if not is_custom_background():
        return True
    prefs = load_prefs()
    return not bool(prefs.get("noblur", True))


def set_pref_path(p):
    """设置背景来源并让缓存失效（下次 build 会重建）。

    传空串 = 清除自定义背景，回到桌面壁纸模式。
    """
    p = str(p or "").strip()
    save_prefs(path=p)
    # 删掉旧缓存，避免用到上一张的图
    cd = _cache_dir()
    if cd:
        for fn in os.listdir(cd):
            if fn.startswith("backdrop-"):
                try:
                    os.remove(os.path.join(cd, fn))
                except OSError:
                    pass
    return True


def default_wallpaper_dir():
    """默认给的壁纸目录：优先系统当前壁纸所在目录，否则用户图片目录。"""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        ok = ctypes.windll.user32.SystemParametersInfoW(0x0073, 1024, buf, 0)
        if ok and buf.value and os.path.isfile(buf.value):
            return os.path.dirname(buf.value)
    except Exception:
        pass
    for sub in ("Pictures", "图片", "Pictures\\Wallpapers",
                "Pictures\\壁纸", "Downloads", "下载"):
        d = os.path.join(os.path.expanduser("~"), sub)
        if os.path.isdir(d):
            return d
    return os.path.expanduser("~")


def _pick_from_pref(pref):
    """从偏好（可能是图片文件，可能是目录）解析出一张真实图片路径。

    目录的情况下按**文件名排序取第一张** —— 稳定可复现（随机取会导致
    每次启动壁纸都不一样，用户会困惑）。
    """
    if not pref:
        return ""
    if os.path.isfile(pref):
        return pref if pref.lower().endswith(IMG_EXTS) else ""
    if not os.path.isdir(pref):
        return ""
    try:
        names = sorted(
            n for n in os.listdir(pref)
            if n.lower().endswith(IMG_EXTS)
            and os.path.isfile(os.path.join(pref, n)))
    except OSError:
        return ""
    return os.path.join(pref, names[0]) if names else ""


def list_images(directory):
    """列目录里的图片（排序，供 UI 展示/计数）。"""
    if not directory or not os.path.isdir(directory):
        return []
    try:
        return sorted(
            os.path.join(directory, n) for n in os.listdir(directory)
            if n.lower().endswith(IMG_EXTS)
            and os.path.isfile(os.path.join(directory, n)))
    except OSError:
        return []


def _sig(wp, blur=True):
    """缓存签名。**必须含日期** —— Spotlight 复用同一路径换内容（Bonsai 第六节）。

    v3.8.4：加了 `blur` 字段。**必须加** —— 否则同一张图在「桌面壁纸（模糊）」
    和「自定义背景（不模糊）」两个模式下会互相命中共用同一份缓存，
    切换后看到的还是旧效果。
    """
    import time
    try:
        st = os.stat(wp)
        mt, size = int(st.st_mtime), int(st.st_size)
    except OSError:
        mt, size = 0, 0
    return {
        "path": wp, "mtime": mt, "size": size,
        "date": time.strftime("%Y-%m-%d"),
        "w": TARGET_W, "h": TARGET_H, "sigma": SIGMA,
        "tint": list(TINT), "alpha": TINT_ALPHA, "scale": CAPTURE_SCALE,
        "blur": bool(blur),
    }


def _sig_key(sig):
    import hashlib
    import json
    raw = json.dumps(sig, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf8")).hexdigest()[:16]


def _render(wp, blur=True):
    """壁纸 -> cover-fit -> [模糊] -> 烘 tint。返回 BGR uint8 数组或 None。

    v3.8.4（用户：「外观设置里可以再给个自定义背景设置，这个自定义背景就不走
    高斯模糊了，具体表现的话还是和走桌面背景的效果一样」）：

    `blur=False` = 自定义背景模式 —— **跳过高斯模糊**，其余完全一致：
      · 同样 cover-fit 到 1920x1080
      · 同样烘 tint（否则亮色图片会盖住界面文字）
      · 同样按窗口坐标裁剪（GlassBackdrop._source_rect）
      · 同样走缓存、同样跟随窗口拖动

    所以用户看到的差别只有「清不清楚」——这正是他要的。
    """
    import cv2
    import numpy as np
    from PIL import Image

    # 读（Windows 中文路径：cv2.imread 会失败，用 fromfile+imdecode）
    img = None
    try:
        raw = np.fromfile(wp, dtype=np.uint8)
        img = cv2.imdecode(raw, cv2.IMREAD_COLOR)
    except Exception:
        img = None
    if img is None:
        try:
            img = np.array(Image.open(wp).convert("RGB"))
            img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
        except Exception:
            return None
    if img is None or img.size == 0:
        return None

    # cover-fit（保持比例，裁溢出）
    h, w = img.shape[:2]
    if h <= 0 or w <= 0:
        return None
    s = max(TARGET_W / float(w), TARGET_H / float(h))
    nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
    interp = cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR
    img = cv2.resize(img, (nw, nh), interpolation=interp)
    ox, oy = (nw - TARGET_W) // 2, (nh - TARGET_H) // 2
    img = img[oy:oy + TARGET_H, ox:ox + TARGET_W]
    if img.shape[0] != TARGET_H or img.shape[1] != TARGET_W:
        img = cv2.resize(img, (TARGET_W, TARGET_H), interpolation=interp)

    if blur:
        # 先降采样再模糊（sigma 大时省很多时间，视觉等价）
        small = cv2.resize(img, (max(1, TARGET_W // CAPTURE_SCALE),
                                 max(1, TARGET_H // CAPTURE_SCALE)),
                           interpolation=cv2.INTER_AREA)
        small = cv2.GaussianBlur(small, (0, 0), SIGMA / CAPTURE_SCALE)
    else:
        # 自定义背景：保持全分辨率（清晰），不降采样
        small = img

    # 烘 tint（两种模式都要 —— 否则亮色图片会盖住界面文字）
    a = TINT_ALPHA / 255.0
    tint = np.array(TINT[::-1], np.float32)      # RGB -> BGR
    out = (small.astype(np.float32) * (1 - a) + tint * a).clip(0, 255)
    return out.astype(np.uint8)


def build(force=False, blur=None):
    """构建/复用背景图。返回 (png_path, ok, msg)。

    v3.8.4（用户：「外观里给个自定义背景设置，这个自定义背景就不走高斯模糊，
    具体表现还是和走桌面背景的效果一样」）：

    `blur=None`  -> 按用户偏好决定（自定义背景 = False，桌面壁纸 = True）
    `blur=True`  -> 强制模糊（桌面壁纸模式）
    `blur=False` -> 强制不模糊（自定义背景模式）

    两种模式除了「清不清楚」以外**完全一致**：cover-fit 到 1920x1080、
    烘同样的 tint、按窗口坐标裁剪、同样的缓存与拖动跟随。
    """
    cd = _cache_dir()
    if not cd:
        return "", False, "拿不到缓存目录"

    wp = wallpaper_path()
    if not wp:
        return "", False, "拿不到背景图（无桌面壁纸且未设自定义背景）"

    if blur is None:
        blur = use_blur()
    sig = _sig(wp, blur)
    key = _sig_key(sig)
    png = os.path.join(cd, "backdrop-%s.png" % key)
    meta = os.path.join(cd, "backdrop-%s.json" % key)

    if not force and os.path.isfile(png) and os.path.isfile(meta):
        return png, True, "缓存命中"

    arr = _render(wp, blur=blur)
    if arr is None:
        return "", False, "背景图解码失败: %s" % wp

    import cv2
    import json
    ok, buf = cv2.imencode(".png", arr)
    if not ok:
        return "", False, "PNG 编码失败"
    tmp = png + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(buf.tobytes())
        os.replace(tmp, png)
        with open(meta, "w", encoding="utf8") as f:
            json.dump(sig, f, ensure_ascii=False, indent=1)
    except OSError as e:
        return "", False, "写缓存失败: %r" % (e,)

    # 只留最新一份（Bonsai 第六节：缓存目录不要累积）
    for fn in os.listdir(cd):
        p = os.path.join(cd, fn)
        if fn.startswith("backdrop-") and p not in (png, meta):
            try:
                os.remove(p)
            except OSError:
                pass
    return png, True, "已构建 %s" % os.path.basename(png)


class GlassBackdrop(QWidget):
    """铺满父窗口的磨砂壁纸层。

    用法（在窗口 __init__ 里）：
        self._backdrop = GlassBackdrop(self)
        self._backdrop.lower()            # 压在 children 下面
        # 窗口 resizeEvent 里 self._backdrop.setGeometry(self.rect())
        # 需要在窗口上设 WA_StyledBackground=False + 自己的 QSS 别盖住它

    设计要点：
      · 只画背景，不接收鼠标（WA_TransparentForMouseEvents）——
        否则会挡住工作台的拖拽/点击
      · 壁纸在**主线程外**构建（首次 ~170ms，含模糊）时用占位色，
        避免启动卡顿；构建完再刷新
      · 按窗口屏幕坐标裁剪壁纸（Bonsai 第一节），拖动时背景跟着动
    """

    #: 拖动中窗口的不透明度（用户 2026-12-05 指定 0.5，0.2 太不明显）
    DRAG_OPACITY = 0.5

    def __init__(self, parent=None, enabled=True):
        super().__init__(parent)
        self._pm = None               # 壁纸 QPixmap
        self._outline = False         # 拖动轮廓模式（只画纯色，不画壁纸）
        self._placeholder = None      # 未就绪时的兜底色
        self._enabled = bool(enabled)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)
        self.setAutoFillBackground(False)
        if enabled:
            self._load_async()

    # ---------------- 壁纸加载 ----------------
    def _load_async(self):
        """先同步读缓存（快），没有就延后构建（首次要模糊，别卡启动）。"""
        try:
            png, ok, _msg = build()      # 命中缓存时 ~8ms，可接受
            if ok and png and os.path.isfile(png):
                pm = QPixmap(png)
                if not pm.isNull():
                    self._pm = pm
                    self.update()
                    return
        except Exception:
            pass
        # 缓存未命中：延后到事件循环空闲时再构建（避免启动卡 170ms）
        QTimer.singleShot(1200, self._build_later)

    def _build_later(self):
        try:
            png, ok, _msg = build()
            if ok and png and os.path.isfile(png):
                pm = QPixmap(png)
                if not pm.isNull():
                    self._pm = pm
                    self.update()
        except Exception:
            pass

    def rebuild(self, force=True):
        """强制重建（壁纸换了 / 用户切换主题时调）。"""
        self._pm = None
        try:
            png, ok, _msg = build(force=force)
            if ok and png:
                pm = QPixmap(png)
                if not pm.isNull():
                    self._pm = pm
                    self.update()
                    return True
        except Exception:
            pass
        return False

    # ---------------- 绘制 ----------------
    def set_outline(self, on, animate=True):
        """切换「轮廓模式」：拖动时**只画纯色**，不画壁纸。

        Bonsai 的 `_begin_outline_drag` 里调的就是这个（bd.set_outline(False)
        的反向操作）。理由（Bonsai 注释 + 实测）：

          · 拖动时 backdrop 要按窗口新位置重新裁剪壁纸再合成 ——
            每个 move 事件 4.2ms；纯色填充只要 0.6ms。
          · 更要紧的一点：如果继续画壁纸，窗口移动时壁纸内容会跟着窗口
            一起滑动（看起来像"壁纸在拖影"），比纯色难看得多。
            用户的反馈正是这个：「拖动时应该纯色」。

        轮廓模式下窗口整体已经淡到 DRAG_OPACITY，所以这里画的是
        「一层很淡的纯色」——桌面能从底下透出来当位置参照。
        """
        self._outline = bool(on)
        if animate:
            self.update()
        else:
            self.update()

    def is_outline(self):
        return bool(getattr(self, "_outline", False))

    def paintEvent(self, ev):
        p = QPainter(self)
        try:
            if not self._enabled:
                return
            rect = self.rect()
            # v3.8.2 拖动：轮廓模式只画纯色（见 set_outline 的说明）
            if getattr(self, "_outline", False):
                p.fillRect(rect, self._placeholder_color())
                return
            if self._pm is None or self._pm.isNull():
                # 未就绪：画兜底深色，避免白底闪一下
                p.fillRect(rect, self._placeholder_color())
                return
            # 按窗口在屏幕上的位置裁剪壁纸（Bonsai 第一节的核心）
            src = self._source_rect()
            p.drawPixmap(rect, self._pm, src)
        finally:
            p.end()

    def _source_rect(self):
        """算出壁纸里"对上窗口所在位置"的那一块。

        窗口比壁纸大 / 壁纸加载失败时退回整张（drawPixmap 会自动缩放）。
        """
        from PySide6.QtCore import QRect
        pm = self._pm
        if pm is None or pm.isNull():
            return QRect(0, 0, 1, 1)
        # 窗口左上角在屏幕上的坐标（多屏时用全局坐标）
        try:
            g = self.mapToGlobal(QPoint(0, 0))
            gx, gy = int(g.x()), int(g.y())
        except Exception:
            gx, gy = 0, 0
        scr = self.screen()
        if scr is not None:
            sg = scr.geometry()
            sw, sh = max(1, sg.width()), max(1, sg.height())
            gx -= sg.x()
            gy -= sg.y()
        else:
            sw = sh = 1
        # 壁纸是按"虚拟屏幕"cover-fit 出来的，这里把窗口位置等比映射过去
        x = int(round(gx / float(max(1, sw)) * pm.width()))
        y = int(round(gy / float(max(1, sh)) * pm.height()))
        w = int(round(self.width() / float(max(1, sw)) * pm.width()))
        h = int(round(self.height() / float(max(1, sh)) * pm.height()))
        # 夹到壁纸范围内；窗口比壁纸大时退回整张
        w = max(1, min(w, pm.width()))
        h = max(1, min(h, pm.height()))
        x = max(0, min(x, pm.width() - w))
        y = max(0, min(y, pm.height() - h))
        return QRect(x, y, w, h)

    def _placeholder_color(self):
        if self._placeholder is None:
            try:
                import ui_theme as TH
                self._placeholder = QColor(TH.t("window_flat"))
            except Exception:
                self._placeholder = QColor("#1b1f27")
        return self._placeholder

    # ---------------- 对外 ----------------
    def set_enabled(self, on):
        self._enabled = bool(on)
        if self._enabled and self._pm is None:
            self._load_async()
        # 通知主题层：面板/时间轴要不要半透明
        with __import__("contextlib").suppress(Exception):
            import ui_theme as _TH
            _TH.set_glass_backdrop(self._enabled)
        self.update()

    def is_ready(self):
        return self._pm is not None and not self._pm.isNull()


def attach(window, enabled=True):
    """给任意窗口挂一个 backdrop 层（自动处理层级与 resize）。

    返回 GlassBackdrop 实例（调用方保存引用，否则会被 GC）。
    """
    bd = GlassBackdrop(window, enabled=enabled)
    bd.setGeometry(window.rect())
    bd.lower()                    # 压在内容下面
    bd.show()
    install_resize_hook(window, bd)
    if enabled:
        # 拖动淡出：把 bd 交给拖动逻辑（拖动时要跳过它，免得把自己也藏了）
        with __import__("contextlib").suppress(Exception):
            window._glass_bd_ref = bd
        # 告诉主题层「壁纸开了」-> 左右面板/时间轴底色自动变半透明
        # （用户：「这些可以做半透明」）
        with __import__("contextlib").suppress(Exception):
            import ui_theme as _TH
            _TH.set_glass_backdrop(True)
        # 立刻做一次（能让首帧就透），再延迟做一次 —— Workbench 的子控件
        # 在 __init__ 阶段可能还没全部建完，只做一次实测无效
        clear_covering_layers(window)
        QTimer.singleShot(0, lambda: clear_covering_layers(window))
        QTimer.singleShot(400, lambda: clear_covering_layers(window))
        QTimer.singleShot(1500, lambda: clear_covering_layers(window))
    return bd


def clear_covering_layers(window):
    """把盖在 backdrop 之上的层变透明（qfluentwidgets 的白色 StackedWidget 等）。

    实测（diag_stacked_white / diag_glass_exhaustive / diag_glass_extreme）：
      壁纸被压到几乎看不见，是一串层叠的结果：
        ① qfluentwidgets 自带 QSS 写死
             StackedWidget { background-color: rgba(255,255,255,0.5); }
           库自带的 `StackedWidget[isTransparent=true]` 开关**实测无效**
           （setProperty + unpolish/polish 后像素不变）。
        ② Workbench.paintEvent 自己画渐变 + 噪点（已单独改成半透明，见
           l2d_rig_qt.py 里那段注释）。
        ③ **Workbench 内部几十个 QWidget 容器各自 autoFillBackground**
           —— 这是最后一层，清掉之后壁纸的空间纹理才真正透出来
           （实测：空间 std 6.40 -> 10.85，接近壁纸本身的 12.10）。

    这里只做「不填充背景」，不设 stylesheet、不改调色板 —— 后者会影响
    子控件的正常配色（实测会让文字/输入框发白）。
    """
    from PySide6.QtWidgets import QWidget
    with __import__("contextlib").suppress(Exception):
        sw = getattr(window, "stackedWidget", None)
        if sw is not None:
            sw.setAttribute(Qt.WA_StyledBackground, False)
            sw.setStyleSheet(
                "StackedWidget{background-color:transparent;border:none;}")
            sw.setAutoFillBackground(False)
    # 关键一步：内容**容器**的 WA_StyledBackground 关掉。
    # 实测区分（diag_glass_extreme）：
    #   · autoFillBackground 本来就是 False（全窗口 0 个 True），不是它
    #   · 真正起作用的是 WA_StyledBackground=False —— 它让 QSS 里的
    #     background-color 不再绘制，容器的实色底才真正透开
    #   只关这一个属性时：空间 std 6.40 -> 10.85（壁纸 12.10），壁纸可见
    #
    # **只关"纯容器"**：有子控件的 QWidget 才当容器；叶子控件（按钮/输入框/
    # 标签）保留底色，否则它们会变成透明字贴壁纸、可读性崩掉。
    #
    # v3.8.2 修正：视频窗口的内容根是 `window._wb`（VideoWorkbench），
    # 不是 `window.wb`（那是骨骼编辑器的 Workbench）。原来只查 wb，
    # 视频窗口整棵内容树都没被处理到 —— 实测三块面板开磨砂后只变 2.28。
    roots = []
    for attr in ("wb", "_wb"):
        r = getattr(window, attr, None)
        if r is not None:
            roots.append(r)
    for root in roots:
        with __import__("contextlib").suppress(Exception):
            for wd in root.findChildren(QWidget):
                with __import__("contextlib").suppress(Exception):
                    # 有子 QWidget = 容器；没有 = 叶子，跳过
                    kids = wd.findChildren(QWidget,
                                           options=Qt.FindDirectChildrenOnly)
                    if kids:
                        wd.setAttribute(Qt.WA_StyledBackground, False)
    with __import__("contextlib").suppress(Exception):
        for wd in window.findChildren(QWidget):
            tn = type(wd).__name__
            if tn in ("StackedWidget", "PopUpAniStackedWidget",
                      "QSplitter", "QFrame"):
                wd.setAttribute(Qt.WA_StyledBackground, False)


def install_resize_hook(window, bd):
    """让 backdrop 跟随窗口尺寸（不侵入窗口自己的 resizeEvent）。"""
    orig = getattr(window, "resizeEvent", None)

    def _resizeEvent(ev):
        try:
            bd.setGeometry(window.rect())
            bd.lower()
            bd.update()
        except Exception:
            pass
        if callable(orig):
            orig(ev)

    try:
        window.resizeEvent = _resizeEvent
    except Exception:
        pass


def attach_drag_opacity(window, opacity=None):
    """拖动窗口时整体淡到 opacity，松手渐显。

    用户 2026-12-05：「拖动隐藏也做一下，参考 bonsai」——
    DRAG_OPACITY = 0.5（Bonsai 用的是 0.50，和用户要求一致）。

    实现照 Bonsai 的 outline-drag（src/ui/app.py:1617-1759）：

      用 nativeEvent 拦 **WM_ENTERSIZEMOVE(0x0231)** /
      **WM_EXITSIZEMOVE(0x0232)** 这对 Windows 原生消息。

      为什么不用鼠标事件：窗口拖动是**系统模态循环**，Qt 的
      mouseMoveEvent 在那期间收不到（系统接管了消息泵）。而且拖动可能来自
      系统标题栏、也可能来自 startSystemMove()，只有这对消息能精确包住
      整段拖动，与来源无关。

    拖动期间做三件事：
      ① 窗口整体淡到 0.5（setWindowOpacity，三次缓出 120ms）
      ② **隐藏内容子控件** —— Bonsai 实测：裁剪背景每个 move 事件 4.2ms，
         而只画纯色 + 轮廓 0.6ms。隐藏后没有昂贵合成，拖动跟手。
      ③ 松手时**先恢复内容、再淡入** —— 顺序反了会看到「空白矩形亮起来，
         面板随后才出现」（Bonsai 踩过，注释里专门写了）。

    返回实际 opacity 值。
    """
    op = GlassBackdrop.DRAG_OPACITY if opacity is None else float(opacity)
    st = {
        "active": False,
        "hidden": [],
        "fade_from": 1.0,
        "fade_to": 1.0,
        "fade_t0": 0.0,
        "fade_ms": 120,
    }

    # 16ms 的淡入淡出定时器（Bonsai 同款间隔）
    timer = QTimer(window)
    timer.setInterval(16)

    def _step_fade():
        import time as _t
        el = (_t.monotonic() - st["fade_t0"]) * 1000.0
        t = min(1.0, el / max(1, st["fade_ms"]))
        eased = 1.0 - pow(1.0 - t, 3)          # 三次缓出（Bonsai 同款）
        v = st["fade_from"] + (st["fade_to"] - st["fade_from"]) * eased
        with __import__("contextlib").suppress(Exception):
            window.setWindowOpacity(max(0.0, min(1.0, v)))
        if t >= 1.0:
            timer.stop()
            with __import__("contextlib").suppress(Exception):
                window.setWindowOpacity(st["fade_to"])

    timer.timeout.connect(_step_fade)

    def _fade(to_alpha, ms=160):
        import time as _t
        timer.stop()
        try:
            st["fade_from"] = float(window.windowOpacity())
        except Exception:
            st["fade_from"] = 1.0
        st["fade_to"] = float(to_alpha)
        st["fade_t0"] = _t.monotonic()
        st["fade_ms"] = max(1, int(ms))
        timer.start()

    def _begin():
        if st["active"]:
            return
        st["active"] = True
        # ① 整体淡到 0.5
        _fade(op, ms=120)
        # ② backdrop 切到轮廓模式：**只画纯色，不画壁纸**
        #    （用户实测反馈：继续画壁纸会让壁纸内容跟着窗口滑动，
        #     看起来像拖影；Bonsai 的 _begin_outline_drag 也是这么做的）
        bd = st.get("bd") or getattr(window, "_glass_bd_ref", None)
        if bd is not None:
            with __import__("contextlib").suppress(Exception):
                bd.set_outline(True)
        # ③ 藏内容控件（backdrop 自己留着，它现在只画纯色，很便宜）
        st["hidden"] = []
        with __import__("contextlib").suppress(Exception):
            from PySide6.QtWidgets import QWidget as _QW
            # 从窗口的直接子控件里找，避免把弹出菜单/工具提示也算进来
            for ch in window.findChildren(_QW):
                if ch is bd or ch is window:
                    continue
                if not ch.isVisible():
                    continue
                # 只藏"顶层内容容器"：跳过无几何意义的内部小控件
                with __import__("contextlib").suppress(Exception):
                    if ch.width() < 80 or ch.height() < 60:
                        continue
                st["hidden"].append(ch)
                ch.hide()

    def _end():
        if not st["active"]:
            return
        st["active"] = False
        # 先退出轮廓模式（恢复画壁纸），再恢复内容
        bd = st.get("bd") or getattr(window, "_glass_bd_ref", None)
        if bd is not None:
            with __import__("contextlib").suppress(Exception):
                bd.set_outline(False)
        # 先恢复内容
        for ch in st["hidden"]:
            with __import__("contextlib").suppress(Exception):
                ch.show()
        st["hidden"] = []
        # 让 Qt 在低透明度下先排好版，否则第一帧还是空的（Bonsai 注释）
        with __import__("contextlib").suppress(Exception):
            window.update()
            QApplication.processEvents()
        # 再淡入
        _fade(1.0, ms=200)

    # ---- 拦原生消息 ----
    orig_native = getattr(window, "nativeEvent", None)

    def _nativeEvent(eventType, message):
        with __import__("contextlib").suppress(Exception):
            from ctypes import wintypes as _wt
            # message 可能是 int、c_void_p 或 capsule —— 统一换成 int
            addr = message
            if not isinstance(addr, int):
                addr = int(getattr(message, "value", 0)
                           or getattr(message, "__int__", lambda: 0)()
                           or 0)
            msg = _wt.MSG.from_address(int(addr))
            if msg.message == 0x0231:            # WM_ENTERSIZEMOVE
                _begin()
            elif msg.message == 0x0232:          # WM_EXITSIZEMOVE
                _end()
        if callable(orig_native):
            return orig_native(eventType, message)
        return False

    with __import__("contextlib").suppress(Exception):
        window.nativeEvent = _nativeEvent
    return op


def bind_drag_backdrop(window, bd):
    """把 backdrop 实例交给拖动逻辑（拖动时要跳过它，免得藏了自己）。

    在 `attach()` 里已经自动调过；单独调用用于换过实例的场景。
    """
    with __import__("contextlib").suppress(Exception):
        window._glass_drag_state_bd = bd
    return bd
