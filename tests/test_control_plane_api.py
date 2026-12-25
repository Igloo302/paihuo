from __future__ import annotations

"""Tests for local control-plane dispatch gate (/pause, /unpause) and SSE (/events)."""

import http.client
import json
import os
import threading
import time
import unittest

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
            for key in ("seq", "paused", "running", "attention", "failed", "ts"):
                self.assertIn(key, data)
        finally:
            conn.close()

        # Streaming mode pushes pause and state transitions
        received: list[dict] = []
        ready = threading.Event()
        stop_reader = threading.Event()
        errors: list[BaseException] = []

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
                            received.append(payload)
                            ready.set()
                            if len(received) >= 4:
                                break
                    else:
                        buf.append(line)
            except BaseException as exc:  # pragma: no cover - surfaced in main thread
                if not stop_reader.is_set():
                    errors.append(exc)
            finally:
                client.close()

        reader = threading.Thread(target=read_stream, daemon=True)
        reader.start()
        self.assertTrue(ready.wait(timeout=3), "did not receive initial SSE snapshot")

        status, _ = http_json(self.port, "POST", "/pause", {"paused": True}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)
        status, _ = http_json(self.port, "POST", "/unpause", {}, key=self.mod.API_KEY)
        self.assertEqual(status, 200)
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

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not any(e.get("paused") is True for e in received):
            time.sleep(0.05)
        while time.monotonic() < deadline and not any(e.get("reason") == "state" for e in received):
            time.sleep(0.05)

        stop_reader.set()
        reader.join(timeout=2)
        self.assertEqual(errors, [])
        self.assertEqual(received[0]["reason"], "snapshot")
        self.assertTrue(any(e.get("paused") is True and e.get("reason") == "pause" for e in received))
        self.assertTrue(any(e.get("reason") == "state" for e in received))


if __name__ == "__main__":
    unittest.main()
