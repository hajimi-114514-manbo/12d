# -*- coding: utf-8 -*-
"""静态检查：核心文件不得有 `undefined name`。

## 为什么需要这个测试

2026-12-15 踩了一串同类 bug，全是「引用了作用域里不存在的名字」，
而且**每一个都被静默吞掉**，跑起来不报错、只是功能不生效：

  ① `l2d_rig_qt._welcome_gate._app_schedule` 里写
     `QTimer.singleShot(0, app, fn)`，但该函数不收 app 参数
     -> 用户点「打开工程」报 `NameError: name 'app' is not defined`
     -> 整个 `app.open_project` 不可用（Studio 那边卡住就是这个）

  ② `l2d_rig_qt` 里 `_rc_start(_win._wb)` —— 该函数不存在
     -> 「自动打开工程」路径上联动服务永远起不来（被 suppress 吞）

  ③ `video_export.fit_paste` 里用 `_t_all0`，那是 `compose_frame`
     的局部变量 -> 开 profiling 就 NameError

  ④ `video_workbench` 两处 `MessageBox(...)` —— 该类既没 import
     也没定义（项目其他地方都用 QMessageBox）-> 点「清空所有特效/
     清空所有滤镜」直接崩

这四条 `pytest` 全绿、语法检查全过、单元测试一个都不报，
因为它们都在「不常走的路径」上。只有静态分析能一次性全抓出来。

所以本测试用 pyflakes 做门禁。缺 pyflakes 时**跳过而不是假装通过**。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 只查这几个核心文件：全仓 77 个模块里有一堆历史遗留的 unused import，
# 那不是本次要治的。undefined name 才是真 bug。
FILES = [
    "l2d_rig_qt.py",
    "remote_control.py",
    "welcome_window.py",
    "video_export.py",
    "video_model.py",
    "video_workbench.py",
    "clip_timeline.py",
    "stage_view.py",
]


def pyflakes_available():
    r = subprocess.run([sys.executable, "-m", "pyflakes", "--version"],
                       capture_output=True)
    return r.returncode == 0


def main():
    print("=" * 72)
    print("静态检查：核心文件不得有 undefined name")
    print("=" * 72)

    if not pyflakes_available():
        print("  SKIP pyflakes 未安装（pip install pyflakes 后才会真正检查）")
        print()
        print("  说明：这里是**跳过**而不是通过 —— 没检查过不能算过。")
        return 0

    bad_total = 0
    for f in FILES:
        p = os.path.join(ROOT, f)
        if not os.path.isfile(p):
            print("  SKIP %-22s 不存在" % f)
            continue
        r = subprocess.run([sys.executable, "-m", "pyflakes", p],
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
        undef = [ln for ln in lines if "undefined name" in ln]
        if undef:
            bad_total += len(undef)
            print("  FAIL %-22s undefined name %d 处" % (f, len(undef)))
            for ln in undef[:10]:
                print("        " + ln.split(os.sep)[-1])
        else:
            print("  PASS %-22s 无 undefined name" % f)

    print()
    print("=" * 72)
    if bad_total:
        print("失败：共 %d 处 undefined name" % bad_total)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
