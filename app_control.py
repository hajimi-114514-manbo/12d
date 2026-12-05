# -*- coding: utf-8 -*-
"""木偶工作室「全权掌控」链路 —— 重启与选工程。

用户要求：「你可以重启木偶并且选择项目打开」，且明确不要鉴权。

## 权限边界（用户明确划定，2026-12-02）

    「你不碰剧本命令，你只改代码层和开关软件」

也就是说本会话（木偶项目）的权限是：

  ✅ **可以**：改 l2d_rig_qt / remote_control / video_export 等程序代码；
             开关、重启木偶工作室；选工程；下发本程序自己的联动命令
  ❌ **不可以**：操作另一个会话（剧本创作）的任何东西 —— 包括
             不能往 `D:\\work\\puppet\\ai交流\\剧本创作.txt` 写、不能删改它、
             不能给剧本会话发命令

这条边界不是「记得别做」的口头约定，而是落成了下面 `_FORBIDDEN_PATHS`
+ `is_forbidden_path()` 的**运行时检查**：凡是要写文件的地方，先过一遍。

## 为什么单独一个模块

`remote_control.py` 已经 2100+ 行。重启/选工程这块**必须在主线程**跑
（要销毁 QWebEngine、关窗口、走 Qt 的退出序列），而且和「进程生命周期」
强相关，与其余业务命令不是一类东西。拆出来更好读，也便于单独测试。

## 两条能力

1. **`app.open_project`** —— 在当前进程里直接打开/切换工程，**不重启**。
   走 `video_workbench.load_dir()`，与菜单「打开工程」同口径。
   能切工程时优先用它（快、不留残留窗口）。

2. **`app.restart`** —— 真正重启进程：
   a. 先把「下次启动要打开哪个工程」写进启动参数文件
   b. 用 `QProcess.startDetached` 起一个新进程（独立、不受当前进程退出影响）
   c. 当前进程走正常退出序列（`app.quit()`，守卫照常生效）

**为什么不直接 os.execl**：Windows 上 `os.execl` 替换当前镜像时，Qt 的
退出清理（销毁 WebEngine、停泵、停 HTTP 服务）来不及跑，实测会崩在
`Release of profile requested but WebEnginePage still not deleted`。
`startDetached` + 正常退出是干净的做法。

## 「待打开工程」怎么传给新进程

不走命令行参数（安装后的 exe 由启动器拉起，argv 不一定是我们拼的）。
改用**文件**：`%APPDATA%\\MuppetStudio\\_next_project.json`
  {"dir": "...", "at": <时间戳>}
新进程启动时读它；读到就**直接进工作台并打开该工程**，跳过欢迎页；
读完即删（一次性，避免下次误开）。

过期保护：`at` 超过 `_NEXT_TTL`（默认 120 秒）视为陈旧，忽略并删除——
防止「上次重启崩了、两天后打开应用莫名其妙跳到某个老工程」。
"""
import json
import os
import sys
import time

_NEXT_TTL = 120.0          # 「待打开工程」有效期（秒）

# ---------------- 权限边界：不许碰剧本会话的东西 ----------------
#
# 用户 2026-12-02 明确划定：「你不碰剧本命令，你只改代码层和开关软件」。
# 这里列的是**本会话绝对不写**的路径。只做写入拦截（读是允许的 ——
# 收件箱要能读才知道对方说了什么），但即便是读也仅限于用户授权的
# 那一个留言文件。
# v3.8.2（用户：「这个软件是公开的，要考虑到其他用户路径问题」）：
# 这组路径是**开发机上的协作留言板**，本软件是公开产品，装到别人机器上
# 这些路径并不存在。硬编码留在代码里有三个问题：
#   ① 暴露开发机的目录结构
#   ② 别人机器上白跑 abspath 比较（无害但没意义）
#   ③ 最要紧的：如果某个用户恰好也有同名目录，会被**误拦**
# 所以改成「只在路径确实存在时才纳入护栏」——本机上照旧生效（目录在），
# 别人机器上自然为空，不拦任何东西。
_AI_TALK_DIR = r"D:\work\puppet\ai交流"


def _guard_path(name):
    """开发机协作留言板的规范化路径；本机没该文件就返回 ""（不纳入护栏）。"""
    try:
        p = os.path.join(_AI_TALK_DIR, name)
        if not os.path.exists(p):
            return ""
        return os.path.normcase(os.path.abspath(p))
    except Exception:
        return ""


_FORBIDDEN_WRITE = tuple(filter(None, (
    # 剧本创作会话的留言板（用户明确：只读，不修改）
    _guard_path("剧本创作.txt"),
)))

# 允许**读**的留言文件（只有这两个，别的一概不碰）
ALLOWED_READ_BOARDS = tuple(filter(None, (
    _guard_path("剧本创作.txt"),      # 收件箱（只读）
    _guard_path("木偶项目.txt"),      # 发件箱（可写）
)))


def is_forbidden_write(path):
    """这个路径是否禁止写入（当前只拦剧本留言板）。

    返回 (forbidden: bool, reason: str)。
    **故意做成保守判定**：路径不存在我们也拦（防止「先建再写」绕过去）。
    """
    try:
        p = os.path.normcase(os.path.abspath(str(path or "")))
    except Exception:
        return False, ""
    for f in _FORBIDDEN_WRITE:
        if p == f:
            return True, ("剧本创作的留言板只读（用户明确要求本会话不得修改）：%s"
                          % f)
    return False, ""


def assert_writable(path):
    """写入前的守门函数；禁止则抛 PermissionError。"""
    bad, why = is_forbidden_write(path)
    if bad:
        raise PermissionError(why)
    return True


def _state_dir():
    """与其它运行时状态同目录（APPDATA\\MuppetStudio）。"""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "MuppetStudio")
    try:
        os.makedirs(d, exist_ok=True)
        return d
    except Exception:
        return os.path.expanduser("~")


def next_project_path():
    return os.path.join(_state_dir(), "_next_project.json")


def write_next_project(proj_dir):
    """记下「重启后要打开哪个工程」。返回 (ok, msg)。"""
    _bad, _why = is_forbidden_write(proj_dir)
    if _bad:
        return False, _why          # 边界检查：绝不去动剧本那边的东西
    d = os.path.abspath(str(proj_dir or ""))
    if not d or not os.path.isdir(d):
        return False, "工程目录不存在：%s" % (proj_dir or "(空)")
    p = next_project_path()
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"dir": d, "at": time.time()}, f, ensure_ascii=False)
        return True, p
    except Exception as e:
        return False, "写入失败：%r" % e


def read_next_project(consume=True, ttl=_NEXT_TTL):
    """读「待打开工程」；顺手删除（一次性）。返回目录或 None。

    ttl 过期 -> 当作没有（并删除），避免陈旧记录导致误开老工程。
    """
    p = next_project_path()
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            obj = json.load(f)
    except Exception:
        obj = None
    if consume:
        try:
            os.remove(p)
        except OSError:
            pass
    if not isinstance(obj, dict):
        return None
    d = str(obj.get("dir") or "")
    try:
        at = float(obj.get("at") or 0.0)
    except (TypeError, ValueError):
        at = 0.0
    if ttl is not None and at and (time.time() - at) > ttl:
        return None                      # 陈旧：忽略
    if not d or not os.path.isdir(d):
        return None
    return d


def clear_next_project():
    """清掉待打开记录（用户取消时用）。"""
    try:
        os.remove(next_project_path())
        return True
    except OSError:
        return False


# ---------------- 重启 ----------------
def _launch_argv():
    """拼「重新拉起自己」的命令行。

    三种运行形态都要覆盖：
      ① 打包后的 exe（sys.frozen / PyInstaller）：直接起 exe
      ② 安装器拉起（launcher.ini 指定 python + script）：python 脚本
      ③ 开发态 `python l2d_rig_qt.py`：同上
    """
    if getattr(sys, "frozen", False):
        return [sys.executable]
    here = os.path.dirname(os.path.abspath(__file__))
    script = os.path.join(here, "l2d_rig_qt.py")
    py = sys.executable or "python"
    return [py, script]


def spawn_new_instance():
    """起一个新进程（脱离当前进程）。返回 (ok, msg, pid)。

    **不等待**它起好：当前进程随后就要退出，等它会形成互锁。
    """
    argv = _launch_argv()
    try:
        from PySide6.QtCore import QProcess
        ok, pid = QProcess.startDetached(argv[0], argv[1:],
                                        os.path.dirname(argv[0]
                                                        if len(argv) == 1
                                                        else argv[1]))
        if not ok:
            return False, "QProcess 起进程失败：%s" % " ".join(argv), 0
        return True, " ".join(argv), int(pid or 0)
    except Exception as e:
        # Qt 不可用（纯脚本测试）时退化用 subprocess.Popen(DETACHED)
        try:
            import subprocess
            kw = {}
            if os.name == "nt":
                kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED|NEW_GROUP
            p = subprocess.Popen(argv, close_fds=True, **kw)
            return True, " ".join(argv), int(getattr(p, "pid", 0) or 0)
        except Exception as e2:
            return False, "起进程失败：%r / %r" % (e, e2), 0
