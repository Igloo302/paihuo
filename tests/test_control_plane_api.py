from __future__ import annotations

"""Tests for local control-plane dispatch gate (/pause, /unpause) and SSE (/events)."""

import http.client
import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

from tests.harness import ServerCase, http_json


def _parse_sse_frame(lines: list[str]) -> tuple[str | None, dict | None]:
    event_name: str | None = None
    data_lines: list[str] = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line or line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())
    if not data_lines:
        return event_name, None
    return event_name, json.loads("\n".join(data_lines))


class ControlPlaneApiTest(ServerCase):
    def setUp(self) -> None:
        os.environ["PAIHUO_SSE_KEEPALIVE_SEC"] = "0.2"
        self.addCleanup(os.environ.pop, "PAIHUO_SSE_KEEPALIVE_SEC", None)
        super().setUp()
        self.addCleanup(self.mod.DISPATCH_PAUSED.clear)

    def _add_cli(self, name: str, code: str) -> None:
        path = os.path.join(self.dir, "cli-targets.json")
        with open(path, encoding="utf-8") as fh:
            entries = json.load(fh)
        entries = [e for e in entries if e["name"] != name]
        entries.append(
            {
                "name": name,
                "cmd": sys.executable,
                "args": ["-c", code, "{prompt}"],
                "extract": "last-line",
            }
        )
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(entries, fh)

    def _a2a_post(self, path: str, payload: dict) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request(
                "POST",
                path,
                body=json.dumps(payload).encode("utf-8"),
                headers={
                    "Authorization": "Bearer " + self.mod.API_KEY,
                    "Content-Type": "application/json",
                },
            )
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def _mcp_tool(self, name: str, arguments: dict) -> tuple[int, dict]:
        return http_json(
            self.port,
            "POST",
            "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            key=self.mod.API_KEY,
        )

    def test_auth_and_origin_checks(self) -> None:
        status, _ = http_json(self.port, "POST", "/pause", {}, key="wrong-key")
        self.assertEqual(status, 401)
        status, _ = http_json(self.port, "POST", "/unpause", {}, key="wrong-key")
        self.assertEqual(status, 401)

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/events?once=1")
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 401)
        finally:
            conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(
                "GET",
                "/events?once=1",
                headers={
                    "Authorization": "Bearer " + self.mod.API_KEY,
                    "Origin": "https://evil.example",
                },
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 403)
            self.assertIn("Origin", body.get("error", ""))
        finally:
            conn.close()

    def test_pause_gate_blocks_new_starts_without_stopping_active_turns(self) -> None:
        status, health = http_json(self.port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertIs(health.get("paused"), False)

        # Invalid type -> 400
        status, err = http_json(self.port, "POST", "/pause", {"paused": "yes"}, key=self.mod.API_KEY)
        self.assertEqual(status, 400)
        self.assertIn("boolean", err.get("error", ""))

        # Start a running task before pausing
        status, started = http_json(
            self.port,
            "POST",
            "/start",
            {"target": "cli:sleep", "text": "hold"},
            key=self.mod.API_KEY,
        )
        self.assertEqual(status, 200)
        sid = started["sid"]

        # Pause dispatch gate (default empty body -> paused: true)
        status, paused = http_json(self.port, "POST", "/pause", {}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(paused, {"paused": True})

        status, health = http_json(self.port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertIs(health.get("paused"), True)

        # Single /start rejected with 503 dispatch_paused
        status, blocked = http_json(
            self.port,
            "POST",
            "/start",
            {"target": "cli:echo", "text": "blocked"},
            key=self.mod.API_KEY,
        )
        self.assertEqual(status, 503)
        self.assertEqual(blocked.get("code"), "dispatch_paused")

        # Batch fan-out /start rejected with 503 dispatch_paused
        status, blocked_batch = http_json(
            self.port,
            "POST",
            "/start",
            {"tasks": [{"target": "cli:echo", "text": "blocked-batch"}]},
            key=self.mod.API_KEY,
        )
        self.assertEqual(status, 503)
        self.assertEqual(blocked_batch.get("code"), "dispatch_paused")

        # Read routes and /stop on the active task still work while paused
        status, sessions = http_json(self.port, "GET", "/sessions", key=self.mod.API_KEY)
        self.assertEqual(status, 200)
        parsed = json.loads(sessions["stdout"])
        self.assertTrue(any(row.get("sid") == sid for row in parsed.get("sessions", [])))

        status, _ = http_json(self.port, "POST", "/stop", {"sid": sid}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)

        # Unpause via /unpause and /pause {paused: false}
        status, unpaused = http_json(self.port, "POST", "/unpause", {}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(unpaused, {"paused": False})

        status, ok_start = http_json(
            self.port,
            "POST",
            "/start",
            {"target": "cli:echo", "text": "after-unpause"},
            key=self.mod.API_KEY,
        )
        self.assertEqual(status, 200)
        self.assertIn("sid", ok_start)

        # Toggle via /pause {paused: true} -> {paused: false}
        status, paused_again = http_json(
            self.port, "POST", "/pause", {"paused": True}, key=self.mod.API_KEY
        )
        self.assertEqual(status, 200)
        self.assertIs(paused_again["paused"], True)
        status, resumed = http_json(
            self.port, "POST", "/pause", {"paused": False}, key=self.mod.API_KEY
        )
        self.assertEqual(status, 200)
        self.assertIs(resumed["paused"], False)

    def test_events_once_and_live_stream_updates(self) -> None:
        # Once mode returns snapshot frame immediately and closes
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(
                "GET",
                "/events?once=1",
                headers={"Authorization": "Bearer " + self.mod.API_KEY},
            )
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.getheader("Content-Type", ""))
            raw = resp.read().decode("utf-8")
            event_name, data = _parse_sse_frame(raw.splitlines())
            self.assertEqual(event_name, "status")
            assert data is not None
            self.assertEqual(data["reason"], "snapshot")
            self.assertIs(data["paused"], False)
            self.assertEqual(
                set(data.keys()),
                {"seq", "reason", "paused", "running", "attention", "failed", "ts"},
            )
        finally:
            conn.close()

        # Streaming mode pushes pause and state transitions
        received: list[dict] = []
        cond = threading.Condition()
        stop_reader = threading.Event()
        errors: list[BaseException] = []

        def wait_for(predicate, msg: str, timeout: float = 3.0) -> None:
            deadline = time.monotonic() + timeout
            with cond:
                while not predicate():
                    if errors:
                        self.fail(f"SSE reader error while waiting ({msg}): {errors!r}")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.fail(f"{msg} (received={received}, errors={errors})")
                    cond.wait(timeout=remaining)

        def read_stream() -> None:
            client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                client.request(
                    "GET",
                    "/events",
                    headers={"Authorization": "Bearer " + self.mod.API_KEY},
                )
                resp = client.getresponse()
                if resp.status != 200:
                    raise AssertionError(f"unexpected status {resp.status}")
                buf: list[str] = []
                while not stop_reader.is_set():
                    line_bytes = resp.readline()
                    if not line_bytes:
                        break
                    line = line_bytes.decode("utf-8")
                    if line in ("\n", "\r\n"):
                        ev_name, payload = _parse_sse_frame(buf)
                        buf = []
                        if ev_name == "status" and payload is not None:
                            with cond:
                                received.append(payload)
                                cond.notify_all()
                    else:
                        buf.append(line)
            except BaseException as exc:  # pragma: no cover - surfaced in main thread
                if not stop_reader.is_set():
                    with cond:
                        errors.append(exc)
                        cond.notify_all()
            finally:
                client.close()

        reader = threading.Thread(target=read_stream, daemon=True)
        reader.start()
        try:
            wait_for(lambda: bool(received), "did not receive initial SSE snapshot")

            status, _ = http_json(self.port, "POST", "/pause", {"paused": True}, key=self.mod.API_KEY)
            self.assertEqual(status, 200)
            wait_for(
                lambda: any(e.get("paused") is True and e.get("reason") == "pause" for e in received),
                "did not receive SSE pause=True event",
            )
            with cond:
                paused_seq = max(
                    e["seq"] for e in received if e.get("paused") is True and e.get("reason") == "pause"
                )

            status, _ = http_json(self.port, "POST", "/unpause", {}, key=self.mod.API_KEY)
            self.assertEqual(status, 200)
            wait_for(
                lambda: any(
                    e.get("seq", -1) > paused_seq and e.get("paused") is False and e.get("reason") == "pause"
                    for e in received
                ),
                "did not receive SSE pause=False event",
            )

            status, started = http_json(
                self.port,
                "POST",
                "/start",
                {"target": "cli:echo", "text": "sse-test"},
                key=self.mod.API_KEY,
            )
            self.assertEqual(status, 200)
            sid = started["sid"]
            http_json(self.port, "GET", f"/wait?sid={sid}&timeout=5", key=self.mod.API_KEY)

            wait_for(
                lambda: any(e.get("reason") == "state" for e in received),
                "did not receive SSE state event",
            )
        finally:
            stop_reader.set()
            reader.join(timeout=2)

        self.assertEqual(errors, [])
        self.assertEqual(received[0]["reason"], "snapshot")
        self.assertTrue(any(e.get("paused") is True and e.get("reason") == "pause" for e in received))
        self.assertTrue(any(e.get("reason") == "state" for e in received))

    def test_accepted_batch_waits_while_paused_without_burning_slot_budget(self) -> None:
        orig_slot_wait = self.mod.FANOUT_SLOT_WAIT_SEC
        self.mod.FANOUT_SLOT_WAIT_SEC = 0.4
        self.addCleanup(setattr, self.mod, "FANOUT_SLOT_WAIT_SEC", orig_slot_wait)
        self._add_cli("pause-hold", "import time; time.sleep(0.25); print('RESULT: held')")

        status, started = http_json(
            self.port,
            "POST",
            "/start",
            {
                "max_concurrent": 1,
                "wait": False,
                "tasks": [
                    {"id": "t1", "target": "cli:pause-hold", "text": "first"},
                    {"id": "t2", "target": "cli:echo", "text": "second"},
                    {"id": "t3", "target": "cli:echo", "text": "third"},
                ],
            },
            key=self.mod.API_KEY,
        )
        self.assertEqual(status, 200, started)
        run = started["run"]
        batch = self.mod.get_batch_run(run)
        self.assertIsNotNone(batch)

        status, paused = http_json(self.port, "POST", "/pause", {}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(paused, {"paused": True})

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            rows = batch.snapshot(summary=False)["sessions"]
            if rows[0]["activity"] == "done":
                break
            time.sleep(0.05)

        rows = batch.snapshot(summary=False)["sessions"]
        self.assertEqual(rows[0]["status"], "ok", rows)
        self.assertEqual(rows[1]["status"], "queued", rows)
        self.assertEqual(rows[2]["status"], "queued", rows)

        # Stay paused longer than FANOUT_SLOT_WAIT_SEC (0.4s); queued tasks must keep waiting.
        time.sleep(0.6)
        rows = batch.snapshot(summary=False)["sessions"]
        self.assertEqual(rows[1]["status"], "queued", rows)
        self.assertEqual(rows[2]["status"], "queued", rows)

        status, _ = http_json(self.port, "POST", "/unpause", {}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)

        status, waited = http_json(
            self.port, "GET", f"/wait?run={run}&timeout=10", key=self.mod.API_KEY
        )
        self.assertEqual(status, 200, waited)
        self.assertIs(waited["timed_out"], False, waited)
        self.assertEqual(
            [row["status"] for row in waited["sessions"]],
            ["ok", "ok", "ok"],
            waited,
        )

        # Cancelling a paused batch wakes _wait_while_paused immediately.
        status, started2 = http_json(
            self.port,
            "POST",
            "/start",
            {
                "max_concurrent": 1,
                "wait": False,
                "tasks": [
                    {"id": "c1", "target": "cli:sleep", "text": "hold"},
                    {"id": "c2", "target": "cli:echo", "text": "queued-cancel"},
                ],
            },
            key=self.mod.API_KEY,
        )
        self.assertEqual(status, 200, started2)
        batch2 = self.mod.get_batch_run(started2["run"])
        self.assertIsNotNone(batch2)

        sid_deadline = time.monotonic() + 5.0
        c1_sid = None
        while time.monotonic() < sid_deadline:
            c1_sid = batch2.snapshot(summary=False)["sessions"][0]["sid"]
            if c1_sid:
                break
            time.sleep(0.05)
        self.assertIsNotNone(c1_sid)

        status, _ = http_json(self.port, "POST", "/pause", {}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)
        status, _ = http_json(self.port, "POST", "/stop", {"sid": c1_sid}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)

        done_deadline = time.monotonic() + 5.0
        while time.monotonic() < done_deadline:
            if batch2.snapshot(summary=False)["sessions"][0]["activity"] == "done":
                break
            time.sleep(0.05)
        self.assertEqual(batch2.snapshot(summary=False)["sessions"][1]["status"], "queued")

        batch2.cancel("test cancel")
        self.assertTrue(batch2.done.wait(2.0), "paused batch did not wake on cancel")
        rows2 = batch2.snapshot(summary=False)["sessions"]
        self.assertEqual(rows2[1]["status"], "failed", rows2)
        self.assertIn("test cancel", rows2[1]["error"])

    def test_a2a_blocks_new_tasks_when_paused_but_allows_existing_context(self) -> None:
        status, first = self._a2a_post(
            "/a2a/acp:ok/",
            {
                "jsonrpc": "2.0",
                "id": "init-1",
                "method": "SendMessage",
                "params": {
                    "message": {
                        "messageId": "msg-init-1",
                        "contextId": "ctx-paused-continue",
                        "role": "ROLE_USER",
                        "parts": [{"text": "turn one"}],
                    },
                    "configuration": {"returnImmediately": False},
                },
            },
        )
        self.assertEqual(status, 200, first)
        self.assertNotIn("error", first, first)
        self.assertEqual(
            first["result"]["task"]["status"]["state"],
            "TASK_STATE_COMPLETED",
            first,
        )

        status, _ = http_json(self.port, "POST", "/pause", {}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)

        # A2A 0.3 message/send creating a new CLI session is blocked.
        status, blocked_cli = self._a2a_post(
            "/a2a/cli:echo/",
            {
                "jsonrpc": "2.0",
                "id": "cli-1",
                "method": "message/send",
                "params": {
                    "message": {
                        "kind": "message",
                        "messageId": "msg-cli-1",
                        "role": "user",
                        "parts": [{"kind": "text", "text": "blocked"}],
                    },
                    "configuration": {"blocking": True},
                },
            },
        )
        self.assertEqual(status, 200, blocked_cli)
        self.assertEqual(blocked_cli["error"]["code"], -32603, blocked_cli)
        self.assertIn("dispatch paused", blocked_cli["error"]["message"])

        # A2A 1.0 SendMessage with a brand-new context is blocked.
        status, blocked_acp = self._a2a_post(
            "/a2a/acp:ok/",
            {
                "jsonrpc": "2.0",
                "id": "new-ctx-1",
                "method": "SendMessage",
                "params": {
                    "message": {
                        "messageId": "msg-new-ctx-1",
                        "contextId": "ctx-paused-new",
                        "role": "ROLE_USER",
                        "parts": [{"text": "blocked"}],
                    },
                    "configuration": {"returnImmediately": False},
                },
            },
        )
        self.assertEqual(status, 200, blocked_acp)
        self.assertEqual(blocked_acp["error"]["code"], -32603, blocked_acp)
        self.assertIn("dispatch paused", blocked_acp["error"]["message"])

        # Confirm neither blocked A2A request created a session.
        status, sessions = http_json(self.port, "GET", "/sessions", key=self.mod.API_KEY)
        self.assertEqual(status, 200)
        session_rows = json.loads(sessions["stdout"])["sessions"]
        self.assertEqual(len(session_rows), 1, session_rows)
        self.assertEqual(session_rows[0]["target"], "acp:ok")

        # Follow-up message on the existing continuable context still succeeds while paused.
        status, continued = self._a2a_post(
            "/a2a/acp:ok/",
            {
                "jsonrpc": "2.0",
                "id": "cont-2",
                "method": "SendMessage",
                "params": {
                    "message": {
                        "messageId": "msg-cont-2",
                        "contextId": "ctx-paused-continue",
                        "role": "ROLE_USER",
                        "parts": [{"text": "turn two"}],
                    },
                    "configuration": {"returnImmediately": False},
                },
            },
        )
        self.assertEqual(status, 200, continued)
        self.assertNotIn("error", continued, continued)
        self.assertTrue(continued["result"]["task"]["id"].endswith(".2"), continued)
        self.assertEqual(
            continued["result"]["task"]["status"]["state"],
            "TASK_STATE_COMPLETED",
            continued,
        )

        # Unpausing allows new A2A sessions again.
        status, _ = http_json(self.port, "POST", "/unpause", {}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)
        status, ok_cli = self._a2a_post(
            "/a2a/cli:echo/",
            {
                "jsonrpc": "2.0",
                "id": "cli-2",
                "method": "message/send",
                "params": {
                    "message": {
                        "kind": "message",
                        "messageId": "msg-cli-2",
                        "role": "user",
                        "parts": [{"kind": "text", "text": "allowed"}],
                    },
                    "configuration": {"blocking": True},
                },
            },
        )
        self.assertEqual(status, 200, ok_cli)
        self.assertNotIn("error", ok_cli, ok_cli)

    def test_mcp_start_blocked_and_send_allowed_while_paused(self) -> None:
        status, started = http_json(
            self.port,
            "POST",
            "/start",
            {"target": "acp:ok", "text": "turn one"},
            key=self.mod.API_KEY,
        )
        self.assertEqual(status, 200, started)
        sid = started["sid"]
        status, waited = http_json(
            self.port, "GET", f"/wait?sid={sid}&timeout=10", key=self.mod.API_KEY
        )
        self.assertEqual(status, 200, waited)
        self.assertIs(waited["timed_out"], False, waited)

        status, _ = http_json(self.port, "POST", "/pause", {}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)

        status, mcp_resp = self._mcp_tool(
            "start", {"target": "cli:echo", "text": "blocked-mcp"}
        )
        self.assertEqual(status, 200, mcp_resp)
        self.assertIs(mcp_resp["result"]["isError"], True, mcp_resp)
        self.assertIn("dispatch paused", mcp_resp["result"]["content"][0]["text"])

        status, sent = http_json(
            self.port,
            "POST",
            "/send",
            {"sid": sid, "text": "turn two while paused"},
            key=self.mod.API_KEY,
        )
        self.assertEqual(status, 200, sent)
        status, waited2 = http_json(
            self.port, "GET", f"/wait?sid={sid}&timeout=10", key=self.mod.API_KEY
        )
        self.assertEqual(status, 200, waited2)
        self.assertIs(waited2["timed_out"], False, waited2)

        status, _ = http_json(self.port, "POST", "/unpause", {}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)

    def test_pause_gate_still_returns_400_for_invalid_start_payloads(self) -> None:
        status, _ = http_json(self.port, "POST", "/pause", {}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)

        for payload in (
            {},
            {"target": "cli:echo"},
            {"target": "cli:echo", "text": "x", "model": 123},
            {"tasks": []},
        ):
            with self.subTest(payload=payload):
                status, body = http_json(
                    self.port, "POST", "/start", payload, key=self.mod.API_KEY
                )
                self.assertEqual(status, 400, body)

        for payload in (
            {"target": "cli:echo", "text": "ok"},
            {"tasks": [{"target": "cli:echo", "text": "ok"}]},
        ):
            with self.subTest(payload=payload):
                status, body = http_json(
                    self.port, "POST", "/start", payload, key=self.mod.API_KEY
                )
                self.assertEqual(status, 503, body)
                self.assertEqual(body.get("code"), "dispatch_paused", body)

    def test_start_rechecks_pause_after_validation(self) -> None:
        original = self.mod.task_options

        def late_pause(body):
            self.mod.DISPATCH_PAUSED.set()
            return original(body)

        self.mod.DISPATCH_PAUSED.clear()
        with mock.patch.object(self.mod, "task_options", late_pause):
            status, body = self.mod.exec_start({"target": "cli:echo", "text": "ok"})
        self.assertEqual(status, 503, body)
        self.assertEqual(body.get("code"), "dispatch_paused")

    def test_start_allows_when_unpaused_before_dispatch(self) -> None:
        original = self.mod.task_options

        def late_unpause(body):
            self.mod.DISPATCH_PAUSED.clear()
            return original(body)

        self.mod.DISPATCH_PAUSED.set()
        with mock.patch.object(self.mod, "task_options", late_unpause):
            status, body = self.mod.exec_start({"target": "cli:echo", "text": "ok"})
        self.assertEqual(status, 200, body)
        self.assertIn("sid", body)

    def _fake_node_route(self):
        return (
            {"name": "tokyo", "url": "http://127.0.0.1:1", "token_env": "NOPE"},
            "cli:echo",
        )

    def test_node_start_validates_locally_before_pause(self) -> None:
        route = self._fake_node_route()

        self.mod.DISPATCH_PAUSED.set()
        with mock.patch.object(self.mod, "find_route", return_value=route):
            with mock.patch.object(self.mod, "start_on_node") as remote:
                status, body = self.mod.exec_start(
                    {"target": "tokyo/cli:echo", "text": "ok", "model": 123}
                )
        self.assertEqual(status, 400, body)
        self.assertEqual(body.get("error"), "model must be a string")
        remote.assert_not_called()

        with mock.patch.object(self.mod, "find_route", return_value=route):
            with mock.patch.object(self.mod, "start_on_node") as remote:
                status, body = self.mod.exec_start({"target": "tokyo/cli:echo"})
        self.assertEqual(status, 400, body)
        self.assertEqual(body.get("error"), "text required")
        remote.assert_not_called()

        self.mod.DISPATCH_PAUSED.clear()
        with mock.patch.object(self.mod, "find_route", return_value=route):
            with mock.patch.object(self.mod, "start_on_node", return_value=(200, {"sid": "x"})) as remote:
                status, body = self.mod.exec_start(
                    {"target": "tokyo/cli:echo", "model": 123, "text": "x"}
                )
        self.assertEqual(status, 200, body)
        remote.assert_called_once()

    def test_node_start_invalid_when_pause_flips_before_forward(self) -> None:
        route = self._fake_node_route()
        self.mod.DISPATCH_PAUSED.clear()
        with mock.patch.object(self.mod.DISPATCH_PAUSED, "is_set", side_effect=[False, True]):
            with mock.patch.object(self.mod, "find_route", return_value=route):
                with mock.patch.object(self.mod, "start_on_node") as remote:
                    status, body = self.mod.exec_start(
                        {"target": "tokyo/cli:echo", "text": "ok", "model": 123}
                    )
        self.assertEqual(status, 400, body)
        self.assertEqual(body.get("error"), "model must be a string")
        remote.assert_not_called()

    def test_node_start_pause_flip_during_validation(self) -> None:
        route = self._fake_node_route()
        original = self.mod.task_options

        def late_pause(body):
            self.mod.DISPATCH_PAUSED.set()
            return original(body)

        self.mod.DISPATCH_PAUSED.set()
        with mock.patch.object(self.mod, "find_route", return_value=route):
            with mock.patch.object(self.mod, "task_options", late_pause):
                with mock.patch.object(self.mod, "start_on_node") as remote:
                    status, body = self.mod.exec_start(
                        {"target": "tokyo/cli:echo", "text": "ok"}
                    )
        self.assertEqual(status, 503, body)
        self.assertEqual(body.get("code"), "dispatch_paused")
        remote.assert_not_called()

    def test_batch_rechecks_pause_after_validation(self) -> None:
        tasks = [{"target": "cli:echo", "text": "ok"}]
        parsed = {
            "run": None,
            "specs": [
                {
                    "id": "t1",
                    "target": "cli:echo",
                    "body": {"target": "cli:echo", "text": "ok"},
                    "timeout": None,
                }
            ],
            "max_concurrent": 4,
            "wait": False,
            "timeout": None,
        }
        self.mod.DISPATCH_PAUSED.clear()

        def validate_then_pause(body, wait_default):
            self.mod.DISPATCH_PAUSED.set()
            return parsed, None

        with mock.patch.object(self.mod, "_validate_batch_spec", validate_then_pause):
            status, body = self.mod.exec_start_batch({"tasks": tasks})
        self.assertEqual(status, 503, body)
        self.assertEqual(body.get("code"), "dispatch_paused")
        self.assertEqual(self.mod.BATCH_RUNS, {})


if __name__ == "__main__":
    unittest.main()
