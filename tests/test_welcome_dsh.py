# -*- coding: utf-8 -*-
"""验证「欢迎页默认开启联动 + app.open_project 打开工程」。

分两段：
  ① 纯模块测试：不启 Qt，直接验 remote_control 的欢迎页模式
     （start(None) / app.state / app.ping / app.open_project 缺回调时的报错）
  ② 若 Qt 可用，起一个最小 QApplication 验 _schedule_app 能回主线程
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    import remote_control as RC

    # 起一个最小 QApplication：`app.open_project` / `app.welcome` 会切窗，
    # 必须回主线程执行（`_schedule_app` 依赖 QApplication 存在）。
    # 纯查询类命令（app.ping / app.state）不需要它 —— 那是刻意的设计，
    # 见 remote_control._handle 里的 _NEEDS_MAIN 分类。
    from PySide6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)

    print("=" * 74)
    print("① 欢迎页模式：start(None) 能起，且 is_bound() = False")
    print("=" * 74)
    # 换 port 避免和正在跑的 Muppet（8765）冲突
    os.environ["MUPPET_REMOTE_PORT"] = "8899"
    import importlib
    importlib.reload(RC)

    try:
        port = RC.start(None)
        check("start(None) 成功", True, "port=%d" % port)
    except Exception as e:
        check("start(None) 成功", False, repr(e))
        return 1

    check("is_running() = True", RC.is_running() is True)
    check("is_bound() = False（欢迎页）", RC.is_bound() is False)
    check("bound_wb() = None", RC.bound_wb() is None)

    print()
    print("=" * 74)
    print("② 欢迎页模式下的命令（走 HTTP 真实链路）")
    print("=" * 74)
    import json
    import threading
    import time
    import urllib.request

    def call(cmd, args=None):
        """发命令；**同时在另一个线程里跑 Qt 事件循环**。

        为什么需要：`app.open_project` 会通过 `_schedule_app` 用
        QTimer.singleShot 排队到主线程，而主线程就是本测试线程 ——
        若本线程阻塞在 urllib 等待回包，事件循环永远不转，命令必然超时。
        真实运行时主线程本来就是 app.exec() 在转，所以这是测试写法问题。
        """
        result = {}

        def _worker():
            body = json.dumps({"cmd": cmd, "args": args or {}}).encode()
            req = urllib.request.Request(
                "http://127.0.0.1:8899/cmd", data=body, method="POST",
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    result["st"] = r.status
                    result["d"] = json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                result["st"] = e.code
                result["d"] = json.loads(e.read().decode())
            except Exception as e:
                result["st"] = None
                result["d"] = {"err": repr(e)}

        th = threading.Thread(target=_worker, daemon=True)
        th.start()
        t0 = time.time()
        while th.is_alive() and time.time() - t0 < 22:
            _app.processEvents()
            time.sleep(0.01)
        th.join(timeout=2)
        return result.get("st"), result.get("d", {"err": "no reply"})

    st, d = call("app.ping")
    check("app.ping 可用", st == 200 and d.get("ok"), "%s %s" % (st, d))
    st, d = call("app.state")
    dd = d.get("data") or {}
    check("app.state 报欢迎页", st == 200 and dd.get("welcome") is True,
          "%r" % (dd,))

    # 未注入 open_project 回调时应明确报错，而不是假装成功
    st, d = call("app.open_project", {"dir": os.getcwd()})
    check("欢迎页 open_project 缺回调时明确报错",
          d.get("ok") is False and "未注入" in str(d.get("msg")),
          str(d.get("msg"))[:100])

    # 目录不存在 -> 明确报错
    st, d = call("app.open_project", {"dir": "D:/__not_exist_xyz__"})
    check("目录不存在时报错",
          d.get("ok") is False and "不存在" in str(d.get("msg")),
          str(d.get("msg"))[:80])

    # 工作台类命令应回 503 且带提示
    st, d = call("track.list")
    check("工作台命令在欢迎页回 503", st == 503, "实际 %s" % st)
    check("503 消息含可用命令",
          "app.open_project" in str(d.get("msg")), str(d.get("msg"))[:100])

    print()
    print("=" * 74)
    print("③ 注入回调后 app.open_project / app.new_project 能干活")
    print("=" * 74)
    got = {}
    got_new = {}

    def fake_open(d):
        got["dir"] = d
        return True, "已打开(测试桩): %s" % os.path.basename(d), {"dir": d}

    def fake_new(w, h, fps, name):
        got_new.update({"w": w, "h": h, "fps": fps, "name": name})
        return True, "已新建(测试桩) %dx%d" % (w, h), {
            "width": w, "height": h, "fps": fps}

    RC.set_app_hook(open_project=fake_open, new_project=fake_new)
    st, d = call("app.open_project", {"dir": os.getcwd()})
    check("调用到注入的回调", got.get("dir") == os.getcwd(),
          "%r" % (got.get("dir"),))
    check("回包 ok", d.get("ok") is True, str(d.get("msg"))[:80])

    # 新建工程：默认值
    st, d = call("app.new_project", {})
    check("app.new_project 可用", d.get("ok") is True, str(d.get("msg"))[:80])
    check("默认 1920x1080@30",
          (got_new.get("w"), got_new.get("h"), got_new.get("fps"))
          == (1920, 1080, 30.0), "%r" % (got_new,))

    # 新建工程：指定参数
    st, d = call("app.new_project", {"width": 1280, "height": 720, "fps": 24,
                                     "name": "测试话"})
    check("自定义参数生效",
          (got_new.get("w"), got_new.get("h"), got_new.get("fps"),
           got_new.get("name")) == (1280, 720, 24.0, "测试话"),
          "%r" % (got_new,))

    # 非法参数应明确报错，不能悄悄用默认值
    before = dict(got_new)
    st, d = call("app.new_project", {"width": 99999})
    check("宽度超范围被拒", d.get("ok") is False,
          str(d.get("msg"))[:80])
    check("非法参数没调回调", got_new == before)
    st, d = call("app.new_project", {"fps": 0})
    check("fps=0 被拒", d.get("ok") is False, str(d.get("msg"))[:80])
    st, d = call("app.new_project", {"width": "abc"})
    check("非数字被拒", d.get("ok") is False, str(d.get("msg"))[:80])

    # 未注入回调时应明确报错
    RC.set_app_hook()       # 清空回调
    st, d = call("app.new_project", {})
    check("未注入 new_project 回调时明确报错",
          d.get("ok") is False and "未注入" in str(d.get("msg")),
          str(d.get("msg"))[:80])
    RC.set_app_hook(open_project=fake_open, new_project=fake_new)

    print()
    print("=" * 74)
    print("④ attach 换绑 / 解绑")
    print("=" * 74)

    class FakeWB:
        pass

    wb = FakeWB()
    ok, msg = RC.attach(wb)
    check("attach(wb) 成功", ok and RC.is_bound() is True, msg)
    check("bound_wb 是同一个对象", RC.bound_wb() is wb)
    ok, msg = RC.attach(None)
    check("attach(None) 退回欢迎页", ok and RC.is_bound() is False, msg)

    st, d = call("app.state")
    check("解绑后 app.state 又报欢迎页",
          (d.get("data") or {}).get("welcome") is True,
          "%r" % (d.get("data"),))

    RC.stop()
    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
