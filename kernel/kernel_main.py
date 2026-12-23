# -*- coding: utf-8 -*-
"""kernel_main.py —— C++ 前端使用的 Python 内核进程入口。

## 为什么需要这个文件

C++ 版 `muppet_studio_cpp` 只做 UI，业务内核（L2D 渲染、视频合成、
语音、剧本、工程文件读写）仍在 Python 侧。两边通过 `remote_control.py`
的 HTTP 契约通信（127.0.0.1:8765，POST /cmd）。

但 Python 端原本**没有独立的内核进程**：
`remote_control.start(wb)` 绑定的是一个**已经存在的工作台对象**，
而工作台是 `l2d_rig_qt.py` 的欢迎页流程里造出来的。也就是说
「服务」和「UI」长在一起，没法单独起一个只跑内核的进程。

本文件补上这个缺口：起一个**无窗口**的 Qt 应用，造一个
`VideoWorkbench`（不显示），把联动服务挂上去，然后跑事件循环。

## 为什么内核也必须跑 Qt 事件循环（而不是纯 headless）

L2D 渲染有**主线程硬约束**：
- Node 后端：起的是子进程，纯阻塞 IO，理论上 headless 也行；
- TWE 后端（QtWebEngine）：**必须在 QApplication 主线程**跑。

渲染泵 `l2d_pump` 靠 `QTimer` 在主线程上被驱动；导出时的逐帧动画
完全依赖它。所以内核进程必须有 Qt 事件循环，否则：
- `preview.frame` 拿不到真立绘（退回剪影占位卡）
- `export.run` 导出的立绘是定格图/剪影，不是动画

因此这里用 `QApplication` + `exec()`，但**不显示任何窗口**。

## 用法

    python kernel_main.py --port 8765 [--project <工程目录>]

启动后：
- `GET  /ping` -> {"ok":true, ...}
- `POST /cmd`  -> {"ok":bool, "msg":str, "data":{...}}
"""
import argparse
import os
import sys


def _app_dir():
    """内核所在目录（app/ 或本文件的上级）。"""
    return os.path.dirname(os.path.abspath(__file__))


def _ensure_import_path():
    """把 Python 工程根加进 sys.path。

    打包布局有两种：
    · 开发态：kernel_main.py 就在 muppet_studio 根下（或其 kernel/ 子目录）
    · 打包态：kernel/ 与 python/ 平级，工程源码在 kernel/ 里
    """
    here = _app_dir()
    for cand in (here, os.path.dirname(here)):
        if os.path.isfile(os.path.join(cand, "remote_control.py")):
            if cand not in sys.path:
                sys.path.insert(0, cand)
            return cand
    # 找不到就退回父目录（打包态 kernel/ 内部自洽）
    return here


def main():
    ap = argparse.ArgumentParser(description="木偶工作室 Python 内核")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--project", default="", help="启动时打开的工程目录")
    ap.add_argument("--headless", action="store_true",
                    help="不建工作台，只起服务（命令会返回 503）")
    args = ap.parse_args()

    root = _ensure_import_path()
    if root not in sys.path:
        sys.path.insert(0, root)
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
    # 无窗口内核：不需要系统托盘/桌面集成
    os.environ.setdefault("QT_QPA_PLATFORM", "windows")

    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("MuppetStudioKernel")

    # ★ 端口必须在 import remote_control **之前**定好。
    #
    # remote_control._port() 只认环境变量 MUPPET_REMOTE_PORT，
    # start(wb) 没有端口参数 —— 直接改 _PORT 也没用（start 会重算）。
    # 所以这里设环境变量，且要早于 import（模块级就会算一次 _PORT）。
    if args.port:
        os.environ["MUPPET_REMOTE_PORT"] = str(int(args.port))

    import remote_control as RC

    wb = None
    if not args.headless:
        try:
            import ui_theme as TH
            with_ = TH.apply(app)
            del with_
            import video_workbench as VW
            wb = VW.VideoWorkbench(None)   # 不显示（父为 None 且不 show）
            if args.project:
                wb.load_dir(args.project)
        except Exception as e:
            sys.stderr.write("[kernel] 建工作台失败: %r\n" % (e,))
            wb = None

    try:
        port = RC.start(wb)
    except Exception as e:
        sys.stderr.write("[kernel] 联动服务启动失败: %r\n" % (e,))
        return 2

    sys.stderr.write("[kernel] ready port=%d wb=%s\n"
                     % (port, "yes" if wb is not None else "no"))
    sys.stderr.flush()

    try:
        rc = app.exec()
    finally:
        with_ = None
        try:
            RC.stop()
        except Exception:
            pass
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass
    return rc


if __name__ == "__main__":
    sys.exit(main())
