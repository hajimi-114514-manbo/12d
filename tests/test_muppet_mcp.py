# -*- coding: utf-8 -*-
"""muppet_mcp.py 的协议层回归测试（unittest）。

覆盖 MCP JSON-RPC 2.0 的 initialize / tools/list / tools/call /
notifications/initialized / ping 以及非法请求与未知方法/工具的错误码。
所有 tools/call 均使用 fake dispatch，不启动 HTTP 服务、不触碰真实工程。
"""
import json
import os
import socket
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# remote_control 在导入时读取 MUPPET_REMOTE_PORT；给一个空闲端口，避免与
# 用户正在运行的木偶制作实例串台。
def _free_port():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


os.environ.setdefault("MUPPET_REMOTE_PORT", str(_free_port()))

import muppet_mcp as MCP
import remote_control as RC


def _req(method, rid=1, params=None):
    req = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        req["params"] = params
    return req


class MuppetMcpTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def fake_dispatch(self, ok=True, msg="", data=None, exc=None):
        def _dispatch(cmd, args):
            self.calls.append((cmd, args))
            if exc is not None:
                raise exc
            return (ok, msg, data)
        return _dispatch

    def test_initialize(self):
        resp = MCP.handle_request(
            _req("initialize", params={"protocolVersion": "2024-11-05"}),
            self.fake_dispatch())
        self.assertEqual(resp["jsonrpc"], "2.0")
        self.assertEqual(resp["id"], 1)
        result = resp["result"]
        self.assertEqual(result["protocolVersion"], "2024-11-05")
        self.assertEqual(result["capabilities"],
                         {"tools": {"listChanged": False}})
        self.assertEqual(result["serverInfo"],
                         {"name": MCP.SERVER_NAME, "version": MCP.SERVER_VERSION})
        self.assertIn("instructions", result)
        self.assertEqual(self.calls, [])

        # 客户端未声明 protocolVersion 时回落到服务端版本
        resp2 = MCP.handle_request(_req("initialize", params={}),
                                   self.fake_dispatch())
        self.assertEqual(resp2["result"]["protocolVersion"],
                         MCP.PROTOCOL_VERSION)

    def test_tools_list_matches_handlers(self):
        resp = MCP.handle_request(_req("tools/list"), self.fake_dispatch())
        self.assertNotIn("error", resp)
        tools = resp["result"]["tools"]
        # 工具清单必须与命令表严格一致（新增 project.list 后为 133 条；
        # 早期文档里的 132 已过期，断言跟随源码不写死）。
        self.assertGreaterEqual(len(tools), 132)
        self.assertEqual(len(tools), len(RC._HANDLERS))
        self.assertEqual([t["name"] for t in tools], sorted(RC._HANDLERS))
        for tool in tools:
            self.assertTrue(tool["description"])
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertIs(tool["inputSchema"]["additionalProperties"], True)

    def test_tools_call_ok_serialization(self):
        name = sorted(RC._HANDLERS)[0]
        args = {"path": "demo", "中文": "值"}
        data = {"count": 2, "中文": "结果", "items": [1, None]}
        resp = MCP.handle_request(
            _req("tools/call", params={"name": name, "arguments": args}),
            self.fake_dispatch(True, "执行成功", data))

        self.assertEqual(self.calls, [(name, args)])
        self.assertEqual(resp["id"], 1)
        self.assertNotIn("error", resp)
        result = resp["result"]
        self.assertIs(result["isError"], False)
        self.assertEqual(len(result["content"]), 1)
        self.assertEqual(result["content"][0]["type"], "text")
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload, {"ok": True, "msg": "执行成功", "data": data})
        self.assertIn("中文", result["content"][0]["text"])  # ensure_ascii=False

    def test_tools_call_failure_sets_is_error(self):
        name = sorted(RC._HANDLERS)[0]
        resp = MCP.handle_request(
            _req("tools/call", params={"name": name, "arguments": {}}),
            self.fake_dispatch(False, "命令失败", None))
        result = resp["result"]
        self.assertIs(result["isError"], True)
        self.assertEqual(json.loads(result["content"][0]["text"]),
                         {"ok": False, "msg": "命令失败", "data": None})

    def test_tools_call_dispatch_exception(self):
        name = sorted(RC._HANDLERS)[0]
        resp = MCP.handle_request(
            _req("tools/call", params={"name": name, "arguments": {}}),
            self.fake_dispatch(exc=RuntimeError("boom")))
        result = resp["result"]
        self.assertIs(result["isError"], True)
        self.assertIn("工具执行异常", result["content"][0]["text"])
        self.assertIn("boom", result["content"][0]["text"])

    def test_tools_call_unknown_tool(self):
        resp = MCP.handle_request(
            _req("tools/call", rid=9,
                 params={"name": "no.such.tool", "arguments": {}}),
            self.fake_dispatch())
        self.assertEqual(resp["id"], 9)
        self.assertEqual(resp["error"]["code"], MCP.ERR_METHOD_NOT_FOUND)
        self.assertEqual(resp["error"]["code"], -32601)
        self.assertIn("未知工具", resp["error"]["message"])
        self.assertEqual(self.calls, [])

    def test_unknown_method(self):
        resp = MCP.handle_request(
            _req("does/not/exist", rid=5), self.fake_dispatch())
        self.assertEqual(resp["id"], 5)
        self.assertEqual(resp["error"]["code"], -32601)
        self.assertIn("未知方法", resp["error"]["message"])
        self.assertEqual(self.calls, [])

    def test_notifications_initialized_returns_none(self):
        resp = MCP.handle_request(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            self.fake_dispatch())
        self.assertIsNone(resp)
        self.assertEqual(self.calls, [])

    def test_invalid_jsonrpc_request(self):
        for bad in (None, "ping", [], {}, {"jsonrpc": "1.0", "id": 3,
                                           "method": "ping"},
                    {"id": 3, "method": "ping"}):
            with self.subTest(bad=bad):
                resp = MCP.handle_request(bad, self.fake_dispatch())
                self.assertEqual(resp["error"]["code"], -32600)
                self.assertIsNone(resp["id"])
        self.assertEqual(self.calls, [])

    def test_ping(self):
        resp = MCP.handle_request(_req("ping", rid=7), self.fake_dispatch())
        self.assertEqual(resp, {"jsonrpc": "2.0", "id": 7, "result": {}})
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
