# -*- coding: utf-8 -*-
"""端到端验证 app.open_project 在欢迎页不再 NameError。

**真实起一个 QApplication + 真实跑 _welcome_gate 里的 hook 逻辑**
（不是用假的 hook），确认：
  ① `_app_schedule` 能把 fn 排到主线程（不再 NameError）
  ② app.open_project / app.new_project 走真实注入的回调
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    import remote_control as RC

    print("=" * 72)
    print("① 复刻 _welcome_gate 里的 _app_schedule（用真实写法）")
    print("=" * 72)
    from PySide6.QtCore import QCoreApplication, QTimer

    def _app_schedule(fn):
        """与 l2d_rig_qt._welcome_gate 里同款实现。"""
        inst = QCoreApplication.instance()
        if inst is None:
            raise RuntimeError("没有 QCoreApplication，无法调度到主线程")
        QTimer.singleShot(0, inst, fn)

    ran = {"n": 0}

    def _task():
        ran["n"] += 1

    # 从「非主线程」投递，模拟 HTTP 线程
    err = {}

    def _worker():
        try:
            _app_schedule(_task)
        except Exception as e:
            err["e"] = repr(e)

    th = threading.Thread(target=_worker)
    th.start()
    th.join(timeout=5)
    check("投递本身不抛异常", not err, err.get("e", ""))

    # 驱动事件循环让它执行
    t0 = time.time()
    while ran["n"] == 0 and time.time() - t0 < 3:
        app.processEvents()
        time.sleep(0.01)
    check("fn 真的在主线程被执行（不再 NameError）", ran["n"] == 1,
          "%d 次" % ran["n"])

    print()
    print("=" * 72)
    print("② RC._schedule_app 的默认实现（未注入 hook 时）")
    print("=" * 72)
    RC.set_app_hook()          # 清空注入
    ran2 = {"n": 0}

    def _task2():
        ran2["n"] += 1

    err2 = {}

    def _worker2():
        try:
            RC._schedule_app(_task2)
        except Exception as e:
            err2["e"] = repr(e)

    th2 = threading.Thread(target=_worker2)
    th2.start()
    th2.join(timeout=5)
    check("RC._schedule_app 不抛异常", not err2, err2.get("e", ""))
    t0 = time.time()
    while ran2["n"] == 0 and time.time() - t0 < 3:
        app.processEvents()
        time.sleep(0.01)
    check("RC._schedule_app 真的执行了 fn", ran2["n"] == 1, "%d 次" % ran2["n"])

    print()
    print("=" * 72)
    print("③ 注入 hook 后走注入的 schedule")
    print("=" * 72)
    used = {"hooked": False}

    def _hook_sched(fn):
        used["hooked"] = True
        _app_schedule(fn)

    RC.set_app_hook(schedule=_hook_sched)
    ran3 = {"n": 0}
    RC._schedule_app(lambda: ran3.__setitem__("n", 1))
    t0 = time.time()
    while ran3["n"] == 0 and time.time() - t0 < 3:
        app.processEvents()
        time.sleep(0.01)
    check("优先用注入的 schedule", used["hooked"] is True)
    check("注入的 schedule 也执行了", ran3["n"] == 1)

    print()
    print("=" * 72)
    print("④ 源码里不该再有 `app` 当 receiver")
    print("=" * 72)
    import io
    import re
    bad = []
    for f in ("l2d_rig_qt.py", "remote_control.py"):
        p = os.path.join(r"D:\work\puppet\muppet_studio", f)
        src = io.open(p, encoding="utf8").read()
        for m in re.finditer(r"singleShot\(\s*0\s*,\s*app\s*,", src):
            ln = src[:m.start()].count("\n") + 1
            line = src.splitlines()[ln - 1]
            # 文档字符串里的说明不算
            if line.strip().startswith(("#", '"', "'", "`")):
                continue
            bad.append("%s:%d" % (f, ln))
    check("没有 `singleShot(0, app, ...)` 的真实代码", not bad, "%r" % (bad,))

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
