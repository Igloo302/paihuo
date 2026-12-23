"""MCP Streamable HTTP endpoint (/mcp)."""

import http.client
import json
import socket
import unittest

from tests.harness import ServerCase


def http_raw(port, method, path, body=None, key=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        req_headers = dict(headers or {})
        if key is not None:
            req_headers["Authorization"] = "Bearer " + key
        data = body
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        elif isinstance(body, str):
            data = body.encode("utf-8")
        conn.request(method, path, body=data, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            parsed = raw.decode("utf-8", "replace")
        return resp.status, resp_headers, parsed, raw
    finally:
        conn.close()


class McpTest(ServerCase):
    def mcp_post(self, body, key=None, headers=None, path="/mcp"):
        token = self.mod.API_KEY if key is None else key
        return http_raw(self.port, "POST", path, body=body, key=token, headers=headers)

    def mcp_call(self, name, arguments=None, req_id=1):
        params = {"name": name}
        if arguments is not None:
            params["arguments"] = arguments
        status, _hdrs, payload, _raw = self.mcp_post(
            {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": params}
        )
        self.assertEqual(status, 200, payload)
        return payload

    def tool_json(self, name, arguments=None):
        resp = self.mcp_call(name, arguments)
        result = resp["result"]
        return result["isError"], json.loads(result["content"][0]["text"])

    def test_auth_required_with_www_authenticate(self):
        for path in ("/mcp", "/mcp/"):
            for method in ("GET", "POST", "DELETE"):
                body = {"jsonrpc": "2.0", "id": 1, "method": "ping"} if method == "POST" else None
                status, hdrs, _payload, _raw = http_raw(self.port, method, path, body=body)
                self.assertEqual(status, 401, (method, path))
                self.assertEqual(hdrs.get("www-authenticate"), "Bearer")

    def test_get_returns_405_and_delete_returns_204(self):
        for path in ("/mcp", "/mcp/"):
            status, hdrs, _payload, _raw = http_raw(
                self.port, "GET", path, key=self.mod.API_KEY
            )
            self.assertEqual(status, 405, path)
            self.assertEqual(hdrs.get("allow"), "POST, DELETE")
            status, hdrs, _payload, raw = http_raw(
                self.port, "DELETE", path, key=self.mod.API_KEY
            )
            self.assertEqual((status, raw), (204, b""), path)
            self.assertNotIn("content-length", hdrs, path)

    def test_jsonrpc_and_http_error_handling(self):
        # Empty body
        status, _h, payload, _r = self.mcp_post(b"")
        self.assertEqual((status, payload["error"]["code"]), (400, -32700))
        # Invalid JSON
        status, _h, payload, _r = self.mcp_post(b"{not json")
        self.assertEqual((status, payload["error"]["code"]), (400, -32700))
        # Invalid Content-Length via raw socket
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            req = (
                "POST /mcp HTTP/1.1\r\n"
                "Host: 127.0.0.1\r\n"
                "Authorization: Bearer %s\r\n"
                "Content-Length: abc\r\n"
                "Connection: close\r\n\r\n" % self.mod.API_KEY
            )
            sock.sendall(req.encode("utf-8"))
            resp = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                resp += chunk
        self.assertIn(b"400 ", resp.split(b"\r\n", 1)[0])
        self.assertIn(b"-32700", resp)
        # Body too large (>1MB)
        status, _h, payload, _r = self.mcp_post(
            b"x", headers={"Content-Length": "1000001"}
        )
        self.assertEqual((status, payload["error"]["code"]), (413, -32600))
        # Non-object / empty batch
        for bad in (123, "hi", []):
            status, _h, payload, _r = self.mcp_post(json.dumps(bad))
            self.assertEqual((status, payload["error"]["code"]), (400, -32600), bad)
        # Bad jsonrpc / missing method / unknown method / unknown tool / bad arguments
        status, _h, payload, _r = self.mcp_post({"jsonrpc": "1.0", "id": 1, "method": "ping"})
        self.assertEqual((status, payload["error"]["code"]), (200, -32600))
        status, _h, payload, _r = self.mcp_post({"jsonrpc": "2.0", "id": 1})
        self.assertEqual((status, payload["error"]["code"]), (200, -32600))
        status, _h, payload, _r = self.mcp_post({"jsonrpc": "2.0"})
        self.assertEqual((status, payload["error"]["code"]), (200, -32600))
        status, _h, payload, _r = self.mcp_post({"jsonrpc": "2.0", "id": 1, "method": "nope"})
        self.assertEqual((status, payload["error"]["code"]), (200, -32601))
        payload = self.mcp_call("no_such_tool")
        self.assertEqual(payload["error"]["code"], -32602)
        payload = self.mcp_call("targets", arguments=[])
        self.assertEqual(payload["error"]["code"], -32602)
        status, _h, payload, _r = self.mcp_post(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": []}
        )
        self.assertEqual((status, payload["error"]["code"]), (200, -32602))
        status, _h, payload, _r = self.mcp_post(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {}}
        )
        self.assertEqual((status, payload["error"]["code"]), (200, -32602))

    def test_notifications_and_batches(self):
        status, _h, _p, raw = self.mcp_post(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        self.assertEqual((status, raw), (202, b""))
        status, _h, _p, raw = self.mcp_post(
            [{"jsonrpc": "2.0", "method": "notifications/initialized"}]
        )
        self.assertEqual((status, raw), (202, b""))
        status, _h, payload, _r = self.mcp_post(
            [
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 7, "method": "ping"},
            ]
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload, [{"jsonrpc": "2.0", "id": 7, "result": {}}])

    def test_initialize_ping_and_tools_list(self):
        status, _h, payload, _r = self.mcp_post(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            }
        )
        self.assertEqual(status, 200)
        res = payload["result"]
        self.assertEqual(res["protocolVersion"], "2025-11-25")
        self.assertEqual(res["serverInfo"]["version"], self.mod.VERSION)

        status, _h, payload, _r = self.mcp_post(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {"protocolVersion": "2099-01-01"},
            }
        )
        self.assertEqual(payload["result"]["protocolVersion"], self.mod.MCP_DEFAULT_VERSION)

        status, _h, payload, _r = self.mcp_post({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        self.assertEqual((status, payload["result"]), (200, {}))

        status, _h, payload, _r = self.mcp_post(
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list"}, path="/mcp/"
        )
        tools = payload["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["targets", "start", "wait", "show"])
        show_schema = next(t for t in tools if t["name"] == "show")["inputSchema"]
        self.assertEqual(show_schema["properties"]["limit"]["minimum"], 0)

    def test_tools_call_round_trip(self):
        is_err, targets = self.tool_json("targets")
        self.assertFalse(is_err)
        ids = {t["id"] for t in targets["targets"]}
        for expected in ("acp:mock", "cli:echo", "grokbot:desktop", "gemini:web"):
            self.assertIn(expected, ids)

        is_err, started = self.tool_json(
            "start", {"target": "acp:long", "text": "hello", "run": "mcp-run"}
        )
        self.assertFalse(is_err)
        sid = started["sid"]

        is_err, waited = self.tool_json("wait", {"sid": sid, "timeout": 10})
        self.assertFalse(is_err)
        self.assertEqual(waited["activity"], "waiting_for_input")

        is_err, waited_run = self.tool_json("wait", {"run": "mcp-run", "timeout": 10})
        self.assertFalse(is_err)
        self.assertFalse(waited_run["timed_out"])
        self.assertEqual(waited_run["sessions"][0]["sid"], sid)

        is_err, zero = self.tool_json("show", {"sid": sid, "limit": 0})
        self.assertFalse(is_err)
        self.assertEqual(zero["items"], [])

        is_err, paged = self.tool_json("show", {"sid": sid, "limit": 3, "offset": 1})
        self.assertFalse(is_err)
        self.assertEqual(
            [i["text"][:9] for i in paged["items"]],
            ["line 0397", "line 0398", "line 0399"],
        )

        is_err, result = self.tool_json("show", {"sid": sid, "extract": "result"})
        self.assertFalse(is_err)
        self.assertEqual((result["found"], result["result"]), (True, "long ok"))

    def test_tools_call_validation_and_surrogates(self):
        self.fake_island("print('island was called')\n")
        for tool, args in (
            ("wait", {}),
            ("wait", {"run": "missing-run", "timeout": 1}),
            ("wait", {"sid": "acp-zzzz", "timeout": 1}),
            ("wait", {"sid": "acp-zzzz", "timeout": True}),
            ("wait", {"sid": "acp-zzzz", "timeout": "\u00b2"}),
            ("wait", {"sid": "acp-zzzz", "timeout": 0}),
            ("show", {}),
            ("show", {"sid": "acp-zzzz", "limit": -1}),
            ("show", {"sid": "acp-zzzz", "limit": False}),
            ("show", {"sid": "acp-zzzz", "offset": "\u00b2"}),
            ("show", {"sid": "acp-zzzz", "extract": "other"}),
        ):
            is_err, _payload = self.tool_json(tool, args)
            self.assertTrue(is_err, (tool, args))

        raw = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "start",
                    "arguments": {"target": "acp:mock", "text": "x\ud83d"},
                },
            }
        ).encode("ascii")
        status, _h, payload, _r = self.mcp_post(raw)
        self.assertEqual(status, 200)
        res = payload["result"]
        self.assertFalse(res["isError"])
        sid = json.loads(res["content"][0]["text"])["sid"]
        self.assertEqual(self.wait(sid), "waiting_for_input")


if __name__ == "__main__":
    unittest.main()
