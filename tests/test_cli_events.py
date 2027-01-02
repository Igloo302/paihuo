"""paihuo events: SSE client and CLI output."""

from __future__ import annotations

import argparse
import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import paihuo_cli
import paihuo_tasks
from tests.test_cli_tasks import TasksCase
from tests.test_cli_tasks_service import ServiceCase


def _sse_bytes(*payloads):
    parts = []
    for item in payloads:
        parts.append(b"event: status\ndata: " + json.dumps(item).encode("utf-8") + b"\n\n")
    return b"".join(parts)


class SseService(ServiceCase):
    """Mock server that answers GET /events with text/event-stream."""

    def sse_program(self, body: bytes, status=200):
        program = self
        auth_required = status != 200 or True

        class Handler(BaseHTTPRequestHandler):
            server_version, sys_version = "paihuo/0.1.0-test", ""

            def log_message(self, *_args):
                pass

            def do_GET(self):
                path = self.path.split("?")[0]
                key = self.headers.get("Authorization")
                if path == "/mcp" and not key:
                    self._json(401, b'{"error":"unauthorized"}')
                    return
                if path == "/events":
                    if not key:
                        self._json(401, b'{"error":"unauthorized"}')
                        return
                    program.last_events_path = self.path
                    if status != 200:
                        self._json(status, b'{"error":"forbidden"}')
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self._json(404, b'{"error":"not found"}')

            def _json(self, code, body):
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.last_events_path = ""
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)
        threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
        self.env["PAIHUO_PORT"] = str(httpd.server_address[1])
        return httpd


class ParserTest(unittest.TestCase):
    def test_sse_blocks_and_keepalives(self):
        stream = io.BytesIO(
            b": keepalive\n\n"
            + _sse_bytes({"seq": 1, "reason": "snapshot", "paused": False, "running": 0})
            + b": keepalive\n\n"
            + _sse_bytes({"seq": 2, "reason": "state", "paused": False, "running": 1})
        )
        rows = list(paihuo_tasks._iter_sse_status_payloads(stream))
        self.assertEqual([row["seq"] for row in rows], [1, 2])


class EventsCliTest(SseService):
    SNAP = {
        "seq": 7,
        "reason": "snapshot",
        "paused": False,
        "running": 2,
        "attention": 1,
        "failed": 0,
        "ts": "2026-01-01T00:00:00Z",
    }

    def test_once_jsonl(self):
        self.sse_program(_sse_bytes(self.SNAP))
        out, err = self.paihuo("events", "--once", "--json")
        self.assertEqual(err, "")
        lines = [line for line in out.splitlines() if line]
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["seq"], 7)

    def test_once_human_line(self):
        self.sse_program(_sse_bytes(self.SNAP))
        out, err = self.paihuo("events", "--once")
        self.assertEqual(err, "")
        self.assertIn("status seq=7", out)
        self.assertIn("running=2", out)

    def test_once_query_string(self):
        self.sse_program(_sse_bytes(self.SNAP))
        self.paihuo("events", "--once", "--json")
        self.assertIn("once=1", self.last_events_path)

    def test_invalid_args(self):
        self.sse_program(_sse_bytes(self.SNAP))
        self.paihuo("events", "--nope", code=2)

    def test_service_refused(self):
        self.sse_program(b"", status=403)
        self.out_of_reach("refused", "GET /events 失败：forbidden", "paihuo status", "events", "--once")

    def test_keyboard_interrupt_returns_130(self):
        service = mock.Mock()

        def stream(once=False):
            yield dict(self.SNAP)
            raise KeyboardInterrupt()

        service.iter_event_status = stream
        with mock.patch.object(paihuo_tasks, "Service", return_value=service):
            args = argparse.Namespace(once=False)
            code = paihuo_tasks.cmd_events(args)
        self.assertEqual(code, paihuo_cli.EXIT_CANCELLED)


class EventsLiveTest(TasksCase):
    def test_once_against_real_server(self):
        out, err = self.paihuo("events", "--once", "--json")
        self.assertEqual(err, "")
        line = json.loads(out.strip())
        for key in ("seq", "reason", "paused", "running", "attention", "failed", "ts"):
            self.assertIn(key, line)
        self.assertEqual(line["reason"], "snapshot")


if __name__ == "__main__":
    unittest.main()