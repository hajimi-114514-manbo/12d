# -*- coding: utf-8 -*-
"""muppet_mcp.py —— Muppet 桥接的 MCP 协议层（v4.0.0）。

## 为什么有这个模块

原来「Muppet 桥接」只有 HTTP 契约（`127.0.0.1:8765` 的 `POST /cmd`），
全部命令（v4.0.0 为 133 条）散在 `remote_control._HANDLERS`。
MCP 客户端无法直接对接。

本模块把同一套命令暴露为**标准 MCP 协议**（JSON-RPC 2.0 + tools），
零第三方依赖（runtime.zip 里没有 `mcp` 包，不新增打包依赖）：

    initialize            -> serverInfo / capabilities
    notifications/initialized -> 无响应
    ping                  -> {}
    tools/list            -> 132 个工具（name/description/inputSchema）
    tools/call            -> 执行对应 /cmd 命令，返回 MCP content

## 两种传输，共用一套协议逻辑

1. **HTTP**：`remote_control._Handler` 新增 `POST /mcp` 路由。
   `tools/call` 转成本地 loopback 调 `/cmd` —— 完全复用主线程调度、
   超时、错误处理，不打断 C++ 前端和 D:\\scripts 下上百个既有脚本。
2. **stdio**：`python muppet_mcp.py --stdio [--port 8765]`。
   供 MCP 客户端作为子进程拉起（每行一个 JSON 消息）。

## 协议版本

返回 `2025-06-18`（当前主流 MCP 版本），同时兼容只发 `initialize`
不发明示版本的客户端。工具名直接沿用命令名（如 `project.summary`），
点号在 MCP 工具名规范 `[a-zA-Z0-9_.-]` 内合法。
"""
import json
import os
import sys

PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "muppet"
SERVER_VERSION = "4.0.0"

# JSON-RPC 2.0 标准错误码
ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603


def _tool_defs():
    """从 remote_control._HANDLERS 自动生成 MCP 工具清单。"""
    import remote_control as RC
    out = []
    for name, fn in sorted(RC._HANDLERS.items()):
        doc = (fn.__doc__ or "").strip()
        desc = doc.split("\n")[0] if doc else ("Muppet 命令: %s" % name)
        out.append({
            "name": name,
            "description": desc[:300],
            # 各命令参数形态自由（dict），不做过度约束，避免拒绝合法调用
            "inputSchema": {
                "type": "object",
                "additionalProperties": True,
            },
        })
    return out


def _ok(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _err(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid,
            "error": {"code": code, "message": str(message)}}


def handle_request(req, dispatch):
    """处理一条 MCP JSON-RPC 请求，返回响应 dict（通知返回 None）。

    dispatch(cmd, args) -> (ok: bool, msg: str, data: dict|None)
    """
    if not isinstance(req, dict) or req.get("jsonrpc") != "2.0":
        return _err(None, ERR_INVALID_REQUEST, "不是合法的 JSON-RPC 2.0 请求")
    rid = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}
    if not isinstance(method, str):
        return _err(rid, ERR_INVALID_PARAMS, "缺少 method")

    # ---- initialize ----
    if method == "initialize":
        client_proto = ""
        if isinstance(params, dict):
            client_proto = str(params.get("protocolVersion") or "")
        return _ok(rid, {
            "protocolVersion": client_proto or PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": ("Muppet 木偶制作工具集。调用 tools/list 查看全部命令，"
                             "tools/call 的 arguments 即对应命令的参数对象。"),
        })

    # ---- notifications（无 id，不回响应）----
    if method.startswith("notifications/"):
        return None

    # ---- ping ----
    if method == "ping":
        return _ok(rid, {})

    # ---- tools/list ----
    if method == "tools/list":
        return _ok(rid, {"tools": _tool_defs()})

    # ---- tools/call ----
    if method == "tools/call":
        if not isinstance(params, dict):
            return _err(rid, ERR_INVALID_PARAMS, "params 必须是对象")
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _err(rid, ERR_INVALID_PARAMS, "arguments 必须是对象")
        if not name:
            return _err(rid, ERR_INVALID_PARAMS, "缺少工具名 name")
        try:
            import remote_control as RC
            if name not in RC._HANDLERS:
                return _err(rid, ERR_METHOD_NOT_FOUND,
                            "未知工具: %s（tools/list 可查全部）" % name)
            ok, msg, data = dispatch(name, args)
        except Exception as e:
            return _ok(rid, {
                "content": [{"type": "text",
                             "text": "工具执行异常: %r" % (e,)}],
                "isError": True,
            })
        payload = {"ok": bool(ok), "msg": str(msg or ""), "data": data}
        return _ok(rid, {
            "content": [{"type": "text",
                         "text": json.dumps(payload, ensure_ascii=False,
                                            default=str)}],
            "isError": not bool(ok),
        })

    return _err(rid, ERR_METHOD_NOT_FOUND, "未知方法: %s" % method)


def make_http_dispatch(port):
    """返回一个通过本地 `/cmd` 执行工具的 dispatch（复用现有主线程调度）。"""
    import urllib.request

    def dispatch(cmd, args):
        body = json.dumps({"cmd": cmd, "args": args},
                          ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:%d/cmd" % int(port),
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=600) as resp:
            out = json.loads(resp.read().decode("utf-8"))
        return (bool(out.get("ok")), str(out.get("msg") or ""),
                out.get("data"))

    return dispatch


def serve_stdio(port=8765):
    """stdio 传输：每行一个 JSON-RPC 消息。"""
    # ★ stdio 下 stdout 是**纯 JSON-RPC 通道**，不能有任何其它输出。
    #
    # import remote_control 会连带 import qfluentwidgets，它在首次导入时
    # 往 stdout 打一行 "QFluentWidgets Pro is now released" ANSI 提示 ——
    # 严格 MCP 客户端读到这行非 JSON 会直接解析失败。
    # 所以构造 dispatch（触发 import）期间把 stdout 临时指到 stderr。
    old_stdout = sys.stdout
    try:
        sys.stdout = sys.stderr
        import remote_control as _RC     # noqa: F401  预导入，吃掉 qfluentwidgets 的提示
        dispatch = make_http_dispatch(port)
    finally:
        sys.stdout = old_stdout
    sys.stderr.write("[mcp] stdio server ready, port=%d\n" % port)
    sys.stderr.flush()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as e:
            resp = _err(None, ERR_PARSE, "JSON 解析失败: %s" % e)
        else:
            resp = handle_request(req, dispatch)   # 通知返回 None
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Muppet MCP server")
    ap.add_argument("--stdio", action="store_true", help="stdio 传输")
    ap.add_argument("--port", type=int, default=8765,
                    help="Python 内核 HTTP 端口")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    if args.stdio:
        serve_stdio(args.port)
        return 0
    # 不带 --stdio 时打印一个最小自测（tools/list 数量）
    tools = _tool_defs()
    print("Muppet MCP tools: %d" % len(tools))
    print("initialize:", json.dumps(
        handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {}}, lambda c, a: (True, "", {})),
        ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
