# -*- coding: utf-8 -*-
"""验证 voice.* 的 HTTP 分发修复（v3.11.21）。

这是剧本创作报的那个 bug 的回归测试：
原来 `if cmd.startswith("voice.")` 无条件拦截，导致新加的
voice.map / voice.synth / voice.batch 永远走不到命令表。

**必须走真实 HTTP** —— 之前的测试直接调 RC.run_command()，
绕过了分发层，所以没抓到。
"""
import json
import os
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")



def _free_port():
    """挑一个空闲端口。"""
    import socket
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


# 必须用独立端口，且必须在 import remote_control 之前设。
#
# 默认 8765 很可能被用户正在运行的木偶工作室占着。测试若去抢：
#   1. 抢不到 -> PortInUseByMuppet 直接崩
#   2. 对方已退出但服务还在听 -> 请求打到那个进程，拿到它的环境
#
# 实测症状（2026-12-15 真实踩到）：voice.status 返回 ok=False
# "语音引擎未就绪"，而同一台机器直接调 voice_commands 明明是"就绪"
# —— 因为请求打到了用户的实例。这类"环境串台"比崩溃更难查。
#
# remote_control._port() 只在 import 时读一次 MUPPET_REMOTE_PORT，
# 所以必须在这里设（test_voice_commands.py 早就这么做了，我漏了）。
os.environ["MUPPET_REMOTE_PORT"] = str(_free_port())

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        FAILS.append(name)


def post(port, cmd, args=None, timeout=240):
    out = {}

    def _work():
        try:
            body = json.dumps({"cmd": cmd, "args": args or {}},
                              ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                "http://127.0.0.1:%d/cmd" % port, data=body, method="POST",
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out["v"] = json.loads(r.read().decode("utf-8"))
        except Exception as e:
            out["e"] = e

    th = threading.Thread(target=_work, daemon=True)
    th.start()
    from PySide6.QtWidgets import QApplication
    t0 = time.time()
    while th.is_alive() and time.time() - t0 < timeout + 5:
        QApplication.processEvents()
        time.sleep(0.01)
    th.join(timeout=2)
    if "e" in out:
        raise out["e"]
    return out.get("v") or {}


def main():
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(sys.argv)
    import ui_theme as TH
    TH.apply(app)
    import video_workbench as VW
    import video_model as V
    # ★★ 必须用**独立端口** ★★
    #
    # 默认 8765 很可能被**用户正在运行的木偶工作室**占着。测试若去抢，
    # 有两条路都错：
    #   ① 抢不到 -> PortInUseByMuppet 直接崩
    #   ② 抢到了（对方已退出）-> 但如果对方的 DSH 服务还在听，请求会打到
    #      **那个进程**上，拿到它的环境而不是本测试的。
    #
    # 实测症状：voice.status 返回 ok=False「语音引擎未就绪」，
    # 而同一台机器上直接调 voice_commands 明明是「就绪」——
    # 因为请求打到了用户的实例。这类环境串台比崩溃更难查。
    #
    # test_voice_commands.py 早就有这个防护（MUPPET_REMOTE_PORT +
    # _free_port），我新写测试时漏了。
    import remote_control as RC
    import voice_commands as VC

    host = QWidget()
    host.resize(900, 700)
    app.processEvents()
    wb = VW.VideoWorkbench(host)
    app.processEvents()

    tmp = os.path.join(os.environ.get("TEMP", "."), "_vdispatch")
    os.makedirs(tmp, exist_ok=True)
    wb.proj = V.new_project(640, 360, 30.0)
    wb.proj["tracks"] = [
        {"id": "v1", "kind": "video", "name": "BG", "hidden": False,
         "locked": False, "clips": []},
        {"id": "a1", "kind": "audio", "name": "音频轨 1",
         "hidden": False, "locked": False, "clips": []},
    ]
    wb.proj["dialogue"] = [
        {"t": 0.0, "dur": 2.0, "who": "爱音", "text": "テスト一"},
        {"t": 2.5, "dur": 2.0, "who": "灯", "text": "テスト二"},
    ]
    wb.proj_dir = tmp
    wb._cur_aid = None
    app.processEvents()

    RC.attach(wb)
    # ★ start() 直接**返回端口号**（不是 bool）；port() 函数不存在，
    # 只有 _port()。第一版写成 RC.port() 拿到 0，测试全挂在
    # 「WinError 10049 地址无效」—— 看起来像服务起不来，其实是端口读错。
    port = RC.start(wb)
    print("  服务端口 %r" % (port,))
    check("服务启动", isinstance(port, int) and port > 0)
    app.processEvents()
    time.sleep(0.4)

    try:
        print()
        print("=" * 74)
        print("① ★ 新加的 3 条 voice 命令必须能通过 HTTP 调到")
        print("=" * 74)
        # voice.map（dry_run）
        d = post(port, "voice.map", {"dry_run": True}, timeout=240)
        print("  voice.map -> ok=%r msg=%s" % (d.get("ok"),
                                              str(d.get("msg"))[:60]))
        check("voice.map 不再报「未知语音命令」",
              "未知语音命令" not in str(d.get("msg")), str(d.get("msg"))[:60])
        check("voice.map 成功", d.get("ok") is True)
        md = d.get("data") or {}
        check("返回 mapped/skipped",
              "mapped" in md or "skipped" in md,
              "%r" % (sorted(md.keys())[:6],))

        # voice.synth（本机服务可能不通，只验不是「未知命令」）
        d = post(port, "voice.synth", {"index": 0})
        print("  voice.synth -> ok=%r msg=%s" % (d.get("ok"),
                                                str(d.get("msg"))[:70]))
        check("voice.synth 不再报「未知语音命令」",
              "未知语音命令" not in str(d.get("msg")), str(d.get("msg"))[:60])
        # 它可能因服务不通而失败，但错误信息应来自合成逻辑
        check("错误信息来自合成逻辑（不是分发层）",
              "语音服务" in str(d.get("msg"))
              or d.get("ok") is True,
              str(d.get("msg"))[:60])

        # voice.batch（dry_run）
        d = post(port, "voice.batch", {"dry_run": True, "limit": 2})
        print("  voice.batch -> ok=%r msg=%s" % (d.get("ok"),
                                                str(d.get("msg"))[:60]))
        check("voice.batch 不再报「未知语音命令」",
              "未知语音命令" not in str(d.get("msg")), str(d.get("msg"))[:60])
        check("voice.batch 成功", d.get("ok") is True)
        bd = d.get("data") or {}
        check("返回 planned", "planned" in bd, "%r" % (sorted(bd.keys())[:6],))
        print("  planned=%r total=%r" % (bd.get("planned"), bd.get("total")))

        print()
        print("=" * 74)
        print("② 原有 13 条 voice 命令仍然走 voice_commands（不能坏）")
        print("=" * 74)
        for c in ("voice.status", "voice.list"):
            d = post(port, c, {})
            print("  %-16s ok=%r msg=%s" % (c, d.get("ok"),
                                            str(d.get("msg"))[:44]))
            # ⚠ 不断言 ok=True —— voice.status 的 ok 取决于**语音引擎是否
            # 就绪**（这是环境状态，不是分发问题）。本机引擎没起时会返回
            # ok=False "语音引擎未就绪"，那是**正确行为**。
            # 本测试只验一件事：这 13 条走到了 voice_commands，而不是被
            # 当成未知命令。
            check("%s 分发正常（未被当未知命令）" % c,
                  "未知语音命令" not in str(d.get("msg")))

        print()
        print("=" * 74)
        print("③ 分发路由正确性（静态检查）")
        print("=" * 74)
        # 确认三条新命令不在 voice_commands.HANDLERS 里
        for c in ("voice.map", "voice.synth", "voice.batch"):
            check("%s 不在 VC.HANDLERS（该走命令表）" % c,
                  c not in VC.HANDLERS)
            check("%s 在 RC._HANDLERS" % c, c in RC._HANDLERS)
        # 原有 13 条都在两边
        for c in VC.HANDLERS:
            if c not in RC._HANDLERS:
                check("%s 在 RC._HANDLERS" % c, False)

        print()
        print("=" * 74)
        print("④ 未知 voice 命令仍有合理提示")
        print("=" * 74)
        d = post(port, "voice.__nope__", {})
        print("  voice.__nope__ -> ok=%r msg=%s" % (d.get("ok"),
                                                   str(d.get("msg"))[:60]))
        check("未知命令 ok=False", d.get("ok") is False)

    finally:
        try:
            RC.stop()
        except Exception:
            pass

    print()
    if FAILS:
        print("失败 %d 项: %s" % (len(FAILS), FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
