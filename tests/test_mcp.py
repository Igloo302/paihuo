"""MCP Streamable HTTP endpoint (/mcp)."""

import http.client
import io
import json
import socket
import unittest
from unittest import mock

from tests.harness import ServerCase
from tests.stub_a2a import RemoteCase, a_task

PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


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


class McpCalls:
    """Calls /mcp the way an MCP client does."""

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

    def tool_ok(self, name, arguments=None):
        is_err, payload = self.tool_json(name, arguments)
        self.assertFalse(is_err, payload)
        return payload


class McpTest(McpCalls, ServerCase):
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
        status, _h, payload, _r = self.mcp_post(b" " * 1000001)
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
        self.assertEqual(payload["result"]["protocolVersion"], "2025-11-25")

        status, _h, payload, _r = self.mcp_post({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        self.assertEqual((status, payload["result"]), (200, {}))

        status, _h, payload, _r = self.mcp_post(
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list"}, path="/mcp/"
        )
        tools = payload["result"]["tools"]
        names = "targets start wait show send stop archive open resume restart sessions"
        names += " pending usage earlier find tasks inbox health"
        self.assertEqual([t["name"] for t in tools], names.split())
        show_schema = next(t for t in tools if t["name"] == "show")["inputSchema"]
        self.assertEqual(show_schema["properties"]["limit"]["minimum"], 0)

    def test_tools_call_round_trip(self):
        is_err, targets = self.tool_json("targets")
        self.assertFalse(is_err)
        ids = {t["id"] for t in targets["targets"]}
        for expected in ("acp:mock", "cli:echo", "gemini:web"):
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

    def test_wait_ends_before_the_usual_limit_of_a_client(self):
        asked = []

        def wait(name, timeout_s, _hop):
            asked.append((name, timeout_s))
            return 200, {"timed_out": True}

        self.mod.exec_wait_sid = self.mod.exec_wait_run = wait
        self.tool_ok("wait", {"sid": "acp-x"})
        self.tool_ok("wait", {"run": "batch"})
        self.tool_ok("wait", {"sid": "acp-x", "timeout": 600})
        self.assertEqual(asked, [("acp-x", 45), ("batch", 45), ("acp-x", 600)])
        self.call("GET", "/wait?sid=isl-000001")
        self.assertEqual(asked[-1], ("isl-000001", 120))
        [tool] = [tool for tool in self.mod.MCP_TOOLS if tool["name"] == "wait"]
        self.assertIn("If timed_out is true, call wait again", tool["description"])
        self.assertIn("limit of your client", tool["description"])
        timeout = tool["inputSchema"]["properties"]["timeout"]
        self.assertIn("default 45", timeout["description"])

    def test_targets_are_listed_whatever_island_says(self):
        def listed():
            payload = self.tool_ok("targets")
            self.assertIn("acp:mock", {row["id"] for row in payload["targets"]})
            return payload.get("island"), payload.get("stderr")

        self.assertEqual(listed(), ("missing", None))
        self.fake_island("sys.exit('Vibe Island is not running')\n")
        self.assertEqual(listed(), ("error", "Vibe Island is not running\n"))
        self.fake_island("print('garbage')\n")
        self.assertEqual(listed(), ("error", "unexpected island output: garbage\n"))
        self.fake_island("print(json.dumps({'targets': [{'id': 'claude'}]}))\n")
        self.assertEqual(listed(), (None, None))
        self.mod.run_island = lambda *_args, **_options: (124, "", "slow", True)
        is_err, payload = self.tool_json("targets")
        self.assertEqual((is_err, payload["error"]), (True, "timeout"))

    def test_wait_shows_what_an_island_session_needs(self):
        row = {"sid": "isl-000001", "activity": "done", "attention": "permission"}
        self.fake_island("print(json.dumps({'sessions': [%r]}))\n" % row)
        waited = self.tool_ok("wait", {"sid": "isl-000001"})
        self.assertEqual(waited["attention"], "permission")
        self.assertEqual(self.call("GET", "/wait?sid=isl-000001")[1], waited)

        # Blocked, but Island calls it processing: waiting alone does not help.
        row["activity"] = "processing"
        self.fake_island("print(json.dumps({'sessions': [%r]}))\n" % row)
        waited = self.tool_ok("wait", {"sid": "isl-000001", "timeout": 1})
        self.assertEqual((waited["timed_out"], waited["attention"]), (True, "permission"))
        [tool] = [tool for tool in self.mod.MCP_TOOLS if tool["name"] == "wait"]
        self.assertIn("Any other attention", tool["description"])
        self.assertIn("tell the user", tool["description"])

    def test_show_says_how_a_command_ended(self):
        sid = self.start("cli:fail")
        self.assertEqual(self.wait(sid), "failed")
        native = self.call("GET", "/show?sid=" + sid)[1]
        payload = self.tool_ok("show", {"sid": sid})
        self.assertEqual(payload["process_exit_code"], 4)
        self.assertEqual(payload["duration_sec"], native["duration_sec"])
        self.assertEqual(payload["items"], json.loads(native["stdout"])["items"])
        self.assertNotIn("stderr", payload)
        self.fake_island(
            "print(json.dumps({'items': []}))\nsys.stderr.write('old data')\n"
        )
        payload = self.tool_ok("show", {"sid": "isl-000001"})
        self.assertEqual((payload["items"], payload["stderr"]), ([], "old data"))
        self.fake_island("print(json.dumps({'items': []}))\nsys.exit(1)\n")
        self.assertTrue(self.tool_json("show", {"sid": "isl-000001"})[0])

    def test_send_and_stop_do_what_the_routes_do(self):
        self.fake_island("print(json.dumps(args))\n")
        for name, body in (
            ("send", {}),
            ("send", {"sid": "acp-zzzz"}),
            ("send", {"sid": "acp-zzzz", "text": 1}),
            ("send", {"sid": "acp-zzzz", "text": "x"}),
            ("send", {"sid": " isl-000001 ", "text": "x"}),
            ("send", {"sid": "isl-000001", "text": "x", "steer": True}),
            ("stop", {}),
            ("stop", {"sid": 1}),
            ("stop", {"sid": "acp-zzzz"}),
            ("stop", {"sid": " isl-000001 "}),
        ):
            status, native = self.call("POST", "/" + name, body)
            is_err, payload = self.tool_json(name, body)
            self.assertEqual((is_err, payload), (status >= 400, native), (name, body))

        sid = self.start("acp:echo")
        self.wait(sid)
        self.assertEqual(self.tool_ok("send", {"sid": sid, "text": "more"})["sid"], sid)
        self.tool_ok("wait", {"sid": sid, "timeout": 10})
        self.assertEqual(self.tool_ok("show", {"sid": sid})["markdown"].strip(), "more")
        self.tool_ok("stop", {"sid": sid})
        self.assertEqual(self.wait(sid), "done")
        is_err, payload = self.tool_json("send", {"sid": sid, "text": "again"})
        self.assertEqual((is_err, payload["error"]), (True, "acp session expired"))

    def test_only_a_page_of_this_computer_or_of_the_same_host_may_call(self):
        ours = "box.example.ts.net"
        for origin, host, allowed in (
            (None, "evil.example:8977", True),
            ("http://localhost", None, True),
            ("http://localhost:6274", None, True),
            ("https://LOCALHOST:1", None, True),
            ("http://127.0.0.1:8977", None, True),
            ("http://[::1]:3000", None, True),
            # Tailscale Serve: HTTPS outside, and the Host that the client used.
            ("https://" + ours, ours, True),
            ("https://%s:8443" % ours, ours + ":8443", True),
            ("https://other.example", ours, False),
            ("https://%s:8443" % ours, ours, False),
            # DNS rebinding: the page and the Host agree, but it is plain HTTP.
            ("http://evil.example:8977", "evil.example:8977", False),
            ("http://evil.example", None, False),
            ("http://localhost.evil.example", None, False),
            ("http://localhost@evil.example", None, False),
            ("http://127.0.0.1.evil.example", None, False),
            ("http://evil.example/http://localhost", None, False),
            ("https://", "", False),
            ("null", None, False),
            ("", None, False),
        ):
            headers = {"Origin": origin, "Host": host}
            headers = {k: v for k, v in headers.items() if v is not None}
            status, _h, payload, _r = self.mcp_post(PING, headers=headers)
            case = (origin, host)
            self.assertEqual(status, 200 if allowed else 403, case)
            self.assertEqual("error" in payload, not allowed, case)
        headers = {"Origin": "http://evil.example"}
        for method in ("GET", "DELETE"):
            key = self.mod.API_KEY
            status = http_raw(self.port, method, "/mcp", key=key, headers=headers)[0]
            self.assertEqual(status, 403, method)
        # The answer also reaches a page that sends a lot.
        for _ in range(5):
            status = self.mcp_post(b" " * 900000, headers=headers)[0]
            self.assertEqual(status, 403)

    def test_a_body_may_come_in_chunks(self):
        def chunks(value, size=7):
            raw = json.dumps(value).encode("utf-8")
            return (raw[at : at + size] for at in range(0, len(raw), size))

        status, _h, payload, _r = self.mcp_post(chunks(PING))
        self.assertEqual((status, payload.get("result")), (200, {}))
        for size, status in ((1000000, 400), (1000001, 413)):
            body = iter([b" " * 600000, b" " * (size - 600000)])
            self.assertEqual(self.mcp_post(body)[0], status, size)
        task = {"target": "cli:echo", "text": "in pieces"}
        status, _h, payload, _r = self.mcp_post(chunks(task), path="/start")
        self.assertEqual(status, 200, payload)
        self.wait(payload["sid"])
        self.assertIn("in pieces", self.show(payload["sid"])["markdown"])
        body = iter([b" " * 500000] * 3)
        status, _h, payload, _r = self.mcp_post(body, path="/start")
        self.assertEqual((status, payload), (400, {"error": "invalid json"}))

    def test_deep_nesting_is_a_parse_error(self):
        call = b'{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": %s}'
        for depth in (5000, 100000):
            whole = b"[" * depth + b"]" * depth
            for raw in (b"[" * depth, whole, call % whole):
                status, _h, payload, _r = self.mcp_post(raw)
                self.assertEqual(status, 400, depth)
                self.assertEqual(payload["error"]["code"], -32700, depth)
        self.assertEqual(self.mcp_post(PING)[0], 200)

    def test_an_unexpected_error_keeps_the_other_answers(self):
        def boom(_body, _hop):
            raise RuntimeError("private detail")

        self.mod.exec_start = boom
        broken = {"jsonrpc": "2.0", "id": "b", "method": "tools/call"}
        broken["params"] = {"name": "start", "arguments": {}}
        error = {"code": -32603, "message": "Internal error"}
        failed = {"jsonrpc": "2.0", "id": "b", "error": error}
        fine = {"jsonrpc": "2.0", "id": 1, "result": {}}
        with mock.patch("sys.stderr", io.StringIO()) as log:
            status, _h, payload, _r = self.mcp_post(broken)
            self.assertEqual((status, payload), (200, failed))
            status, _h, payload, _r = self.mcp_post([PING, broken, PING])
            self.assertEqual((status, payload), (200, [fine, failed, fine]))
        self.assertIn("private detail", log.getvalue())

    def test_the_version_header(self):
        for version in (None, "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"):
            headers = {"MCP-Protocol-Version": version} if version else {}
            self.assertEqual(self.mcp_post(PING, headers=headers)[0], 200, version)
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        hello["params"] = {"protocolVersion": "2099-01-01"}
        headers = {"MCP-Protocol-Version": "2099-01-01"}
        for body in (PING, [PING], {"jsonrpc": "2.0", "method": "notifications/x"}):
            status, _h, payload, _r = self.mcp_post(body, headers=headers)
            self.assertEqual((status, payload["error"]["code"]), (400, -32600))
            self.assertIn("2025-11-25", payload["error"]["message"])
        # A newer client learns here which version to use.
        status, _h, payload, _r = self.mcp_post(hello, headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(payload["result"]["protocolVersion"], "2025-11-25")
        for version in ("2025-06-18", "2025-03-26", "2024-11-05"):
            hello["params"] = {"protocolVersion": version}
            payload = self.mcp_post(hello)[2]
            self.assertEqual(payload["result"]["protocolVersion"], version)

    def test_a_response_of_the_client_is_accepted(self):
        good = {"jsonrpc": "2.0", "id": 5, "result": {}}
        bad = {"jsonrpc": "2.0", "id": 5, "error": {"code": -1, "message": "no"}}
        for body in (good, bad, [good, bad]):
            status, _h, _p, raw = self.mcp_post(body)
            self.assertEqual((status, raw), (202, b""), body)
        status, _h, payload, _r = self.mcp_post([good, PING])
        self.assertEqual((status, len(payload)), (200, 1))


class McpQuestionTest(McpCalls, RemoteCase):
    """An a2a: agent asks something, and an MCP client answers."""

    def test_a_question_is_seen_and_answered(self):
        stub = self.agent()
        question = a_task("input-required", note="Which branch?")
        done = a_task("completed", "RESULT: merged")
        stub.script("SendMessage", question, done)
        start = {"target": "a2a:far", "text": "merge it", "run": "batch"}
        sid = self.tool_ok("start", start)["sid"]

        asks = "input-required"
        waited = self.tool_ok("wait", {"sid": sid, "timeout": 10})
        self.assertEqual(waited["activity"], "waiting_for_input")
        self.assertEqual(waited["attention"], asks)
        [row] = self.tool_ok("wait", {"run": "batch", "timeout": 10})["sessions"]
        self.assertEqual(row["attention"], asks)
        found = self.tool_ok("show", {"sid": sid, "extract": "result"})
        self.assertEqual((found["found"], found["attention"]), (False, asks))
        shown = self.tool_ok("show", {"sid": sid})
        self.assertEqual((shown["markdown"], shown["attention"]), ("Which branch?", asks))
        [row] = self.tool_ok("pending")["sessions"]
        self.assertEqual((row["sid"], row["attention"]), (sid, asks))

        self.tool_ok("send", {"sid": sid, "text": "main"})
        waited = self.tool_ok("wait", {"sid": sid, "timeout": 10})
        self.assertNotIn("attention", waited)
        [row] = self.tool_ok("wait", {"run": "batch", "timeout": 10})["sessions"]
        self.assertNotIn("attention", row)
        found = self.tool_ok("show", {"sid": sid, "extract": "result"})
        self.assertEqual(found["result"], "merged")
        self.assertNotIn("attention", found)
        answer = stub.calls("SendMessage")[1]["message"]
        self.assertEqual((answer["taskId"], answer["parts"][0]["text"]), ("task-1", "main"))

    def test_stop_withdraws_a_question(self):
        stub = self.agent()
        stub.script("CancelTask", a_task("canceled"))
        sid = self.dispatch(stub, a_task("input-required", note="Which branch?"))
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.tool_ok("stop", {"sid": sid})
        waited = self.tool_ok("wait", {"sid": sid, "timeout": 10})
        self.assertEqual(waited["activity"], "done")
        self.assertNotIn("attention", waited)
        self.assertEqual(len(stub.calls("CancelTask")), 1)


if __name__ == "__main__":
    unittest.main()
