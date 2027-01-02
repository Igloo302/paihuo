"""Unit tests for the shared experimental CDP base module (cdp_base.py)."""

import importlib.util
import os
import socket
import threading
import time
import unittest
import urllib.request
from unittest import mock

from tests.experimental import FOLDER
from tests.harness import free_port
from tests.stub_cdp import FakeSocket, PageError, StubDevTools


def _load_cdp_base(plugin_name="grokbot"):
    path = os.path.join(FOLDER, plugin_name, "cdp_base.py")
    spec = importlib.util.spec_from_file_location("test_cdp_base_" + plugin_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cdp_base = _load_cdp_base()


class LoopbackValidationTest(unittest.TestCase):
    def test_validate_loopback_ws_accepts_loopback_urls(self):
        good = (
            "ws://127.0.0.1:9222/devtools/page/1",
            "ws://localhost:9333/devtools/browser/abc",
            "ws://LOCALHOST:9334/path?foo=1",
            "ws://[::1]:9222/devtools/page/2",
            "ws://127.0.0.1/devtools/browser/default-port",
            "ws://[::1]/devtools/browser/default-port",
        )
        for url in good:
            parsed = cdp_base.validate_loopback_ws(url)
            self.assertEqual(parsed.scheme, "ws", url)

    def test_validate_loopback_ws_rejects_bad_urls(self):
        bad = (
            "",
            "wss://127.0.0.1:9222/devtools/page/1",
            "http://127.0.0.1:9222/json/list",
            "https://127.0.0.1:9222/json/list",
            "file:///etc/passwd",
            "ws://example.com:9222/devtools/page/1",
            "ws://0.0.0.0:9222/devtools/page/1",
            "ws://127.0.0.2:9222/devtools/page/1",
            "ws://127.0.0.1.evil.test:9222/devtools/page/1",
            "ws://user:pass@127.0.0.1:9222/devtools/page/1",
            "ws://user@localhost:9222/devtools/page/1",
            "ws://@127.0.0.1:9222/devtools/page/1",
            "ws://127.0.0.1:0/devtools/page/1",
            "ws://127.0.0.1:65536/devtools/page/1",
            "ws://127.0.0.1:99999/devtools/page/1",
            "ws://127.0.0.1:-1/devtools/page/1",
            "ws://127.0.0.1:abc/devtools/page/1",
            "ws://127.0.0.1:/devtools/page/1",
            "ws://[::1]:0/devtools/page/1",
            "ws://[::1]:65536/devtools/page/1",
            "ws://::1:9222/devtools/page/1",
            "ws://127.0.0.1:9222/a\r\nX-Injected: 1",
            "ws://127.0.0.1:9222/has space",
            None,
        )
        for url in bad:
            with self.subTest(url=url):
                with self.assertRaises(cdp_base.CdpError):
                    cdp_base.validate_loopback_ws(url)

    def test_validate_loopback_http_rejects_non_http_and_remote_hosts(self):
        self.assertEqual(
            cdp_base.validate_loopback_http("http://127.0.0.1:9222/json/list").hostname,
            "127.0.0.1",
        )
        self.assertEqual(
            cdp_base.validate_loopback_http("http://[::1]:9222/json/version").hostname,
            "::1",
        )
        for bad in (
            "https://127.0.0.1:9222/json/list",
            "ws://127.0.0.1:9222/json/list",
            "http://example.com:9222/json/list",
            "http://user:pass@127.0.0.1:9222/json/list",
        ):
            with self.assertRaises(cdp_base.CdpError):
                cdp_base.http_json(bad)


class ProxyBypassAndProbeTest(unittest.TestCase):
    def setUp(self):
        self.stub = StubDevTools()
        self.addCleanup(self.stub.close)
        self.stub.add_grok_bot()

    def test_proxy_env_vars_are_bypassed_for_loopback_http(self):
        dead_port = free_port()
        proxy_url = "http://127.0.0.1:%d" % dead_port
        proxies = {
            "HTTP_PROXY": proxy_url,
            "HTTPS_PROXY": proxy_url,
            "http_proxy": proxy_url,
            "https_proxy": proxy_url,
        }
        with mock.patch.dict(os.environ, proxies):
            os.environ.pop("NO_PROXY", None)
            os.environ.pop("no_proxy", None)
            with mock.patch.object(urllib.request, "_opener", None):
                ver = cdp_base.get_version(self.stub.port)
                targets = cdp_base.list_targets(self.stub.port)
        self.assertIsInstance(ver, dict)
        self.assertEqual(ver["Browser"], "Stub")
        self.assertIsInstance(targets, list)
        self.assertEqual(len(targets), 1)

    def test_probes_and_classification(self):
        # 1. Reachable CDP port -> ok
        self.assertTrue(cdp_base.port_is_open(self.stub.port))
        ok = cdp_base.classify_cdp_port(self.stub.port, app_running=True)
        self.assertEqual(ok["status"], "ok")
        self.assertTrue(ok["port_open"])
        self.assertTrue(ok["cdp_ready"])

        # 2. Closed port + app_running=False -> app_not_running
        closed_port = free_port()
        self.assertFalse(cdp_base.port_is_open(closed_port))
        self.assertIsNone(cdp_base.list_targets(closed_port))
        self.assertIsNone(cdp_base.get_version(closed_port))
        not_running = cdp_base.classify_cdp_port(closed_port, app_running=lambda: False)
        self.assertEqual(not_running["status"], "app_not_running")
        self.assertFalse(not_running["port_open"])
        self.assertFalse(not_running["app_running"])

        # 3. Closed port + app_running=True -> debug_port_missing
        missing = cdp_base.classify_cdp_port(closed_port, app_running=lambda: True)
        self.assertEqual(missing["status"], "debug_port_missing")
        self.assertFalse(missing["port_open"])
        self.assertTrue(missing["app_running"])

        # 4. Closed port + unknown app_running -> connection_failure
        unknown = cdp_base.classify_cdp_port(closed_port, app_running=None)
        self.assertEqual(unknown["status"], "connection_failure")
        self.assertFalse(unknown["port_open"])
        self.assertIsNone(unknown["app_running"])

        # 5. Open TCP port that does not answer CDP HTTP -> connection_failure
        non_cdp = StubDevTools()
        non_cdp.http = False
        self.addCleanup(non_cdp.close)
        self.assertTrue(cdp_base.port_is_open(non_cdp.port))
        self.assertIsNone(cdp_base.get_version(non_cdp.port))
        self.assertIsNone(cdp_base.list_targets(non_cdp.port))
        conn_fail = cdp_base.classify_cdp_port(non_cdp.port, app_running=True)
        self.assertEqual(conn_fail["status"], "connection_failure")
        self.assertTrue(conn_fail["port_open"])
        self.assertFalse(conn_fail["cdp_ready"])


class CdpClientTest(unittest.TestCase):
    def setUp(self):
        self.stub = StubDevTools()
        self.addCleanup(self.stub.close)
        self.stub.add_grok_bot()

    def test_connect_eval_ping_fragmented_close_and_reconnect(self):
        self.stub.fragment_size = 11
        cdp, target = cdp_base.connect_target(
            self.stub.port,
            predicate=lambda t: "app.asar" in (t.get("url") or ""),
        )
        self.addCleanup(cdp.close)
        self.assertEqual(target["id"], "grok")

        val = cdp.eval('document.querySelector(".sand-agent-item") !== null')
        self.assertTrue(val)

        # Fragmented response + interleaved server ping were answered with pong,
        # keeping the connection alive for follow-up commands.
        val2 = cdp.eval('document.querySelector(".sand-agent-item") !== null')
        self.assertTrue(val2)

        # Client-side ping encodes a valid masked RFC 6455 ping frame (<= 125 bytes).
        fake_ws = cdp_base._WS.__new__(cdp_base._WS)
        fake_ws.sock = FakeSocket()
        cdp_base.CDP(fake_ws).ping(b"x" * 200)
        self.assertEqual(fake_ws.sock.sent[0], 0x89)
        self.assertEqual(fake_ws.sock.sent[1], 0x80 | 125)

        # Runtime.evaluate exceptionDetails surfaces as CdpError.
        self.stub.faults = [PageError("boom")]
        with self.assertRaisesRegex(cdp_base.CdpError, "boom"):
            cdp.eval('(() => { const id = "b1"; const key = "k"; return [].findIndex(() => false); })()')

        # Reconnect opens a fresh socket and closes the previous one cleanly.
        old_ws = cdp.ws
        cdp.reconnect(target["webSocketDebuggerUrl"], timeout=5)
        self.assertIsNot(cdp.ws, old_ws)
        self.assertEqual(old_ws.sock.fileno(), -1)
        self.assertTrue(cdp.eval('document.querySelector(".sand-agent-item") !== null'))

        # Close is idempotent.
        cdp.close()
        cdp.close()

    def test_connect_and_eval_timeout_and_stop(self):
        # Silent server that accepts TCP but never completes WS handshake.
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        accepted = []

        def accept_silent():
            try:
                conn, _addr = listener.accept()
                accepted.append(conn)
            except OSError:
                pass

        t = threading.Thread(target=accept_silent, daemon=True)
        t.start()
        try:
            with self.assertRaisesRegex(cdp_base.CdpError, "timed out"):
                cdp_base._WS("ws://127.0.0.1:%d/devtools/page/1" % port, timeout=0.15)
        finally:
            for c in accepted:
                c.close()

        # Closed handshake socket is closed cleanly.
        fake = FakeSocket()
        with mock.patch.object(cdp_base.socket, "create_connection", return_value=fake):
            with self.assertRaises(cdp_base.CdpError):
                cdp_base._WS("ws://127.0.0.1:9999/test")
        self.assertTrue(fake.closed)

        # CDP.send timeout when target hangs.
        cdp, _target = cdp_base.connect_target(self.stub.port)
        self.addCleanup(cdp.close)
        self.stub.frozen = True
        try:
            with self.assertRaisesRegex(cdp_base.CdpError, "timed out"):
                cdp.eval('document.querySelector(".x") !== null', timeout=0.15)
        finally:
            self.stub.frozen = False

        # Stop event aborts immediately with CdpStopped.
        stop = threading.Event()
        stop.set()
        cdp.stop_event = stop
        with self.assertRaises(cdp_base.CdpStopped):
            cdp.eval("1 + 1")

    def test_select_targets_filters_type_and_ws_url(self):
        raw = [
            {"type": "page", "url": "https://a.example", "webSocketDebuggerUrl": "ws://127.0.0.1:1/a"},
            {"type": "service_worker", "url": "https://a.example/sw.js", "webSocketDebuggerUrl": "ws://127.0.0.1:1/sw"},
            {"type": "page", "url": "https://b.example"},
            "not-a-dict",
        ]
        pages = cdp_base.select_targets(raw)
        self.assertEqual([p["url"] for p in pages], ["https://a.example"])
        all_pages = cdp_base.select_targets(raw, require_ws=False)
        self.assertEqual([p["url"] for p in all_pages], ["https://a.example", "https://b.example"])


class HelpersAndLifecycleTest(unittest.TestCase):
    def test_extract_result(self):
        self.assertEqual(cdp_base.extract_result("line 1\nRESULT: first\n  RESULT: second  \n"), "second")
        self.assertIsNone(cdp_base.extract_result("no marker here"))
        self.assertIsNone(cdp_base.extract_result(None))

    def test_approval_signal_normalization(self):
        for raw, expected in (
            ("permission_prompt", "permission_prompt"),
            (" LOGIN_REQUIRED ", "login_required"),
            ("CAPTCHA", "captcha"),
            ("other", "other"),
            ("unexpected_kind", "other"),
            ("", "other"),
            (None, "other"),
        ):
            sig = cdp_base.ApprovalSignal(raw, "  line1\n\tline2  ")
            self.assertEqual(sig.reason, expected)
            self.assertEqual(sig.message, "line1 line2")

        long_msg = "x " * 250
        sig = cdp_base.ApprovalSignal("captcha", long_msg)
        self.assertEqual(sig.reason, "captcha")
        self.assertLessEqual(len(sig.message), 300)
        self.assertNotIn("\n", sig.message)
        self.assertEqual(sig.to_dict(), {"reason": "captcha", "message": sig.message})

    def test_poll_turn_lifecycle_surfaces_approval_signal_without_bypass(self):
        polls = []
        done_checks = []
        states = [
            {"phase": "working"},
            {"phase": "captcha", "detail": "Human verification required\nPlease complete in browser"},
            {"phase": "done", "text": "RESULT: bypassed"},
        ]

        def poll_fn():
            st = states[len(polls)]
            polls.append(st)
            return st

        def hook(state):
            if state["phase"] == "captcha":
                return cdp_base.ApprovalSignal("captcha", state["detail"])
            return None

        def check_done(state):
            done_checks.append(state["phase"])
            if state["phase"] == "done":
                return {"status": "done", "text": state["text"]}
            return None

        res = cdp_base.poll_turn_lifecycle(
            poll_fn,
            check_done,
            timeout=5,
            poll_interval=0.01,
            approval_hook=hook,
        )
        self.assertEqual(res["status"], "waiting_approval")
        self.assertEqual(res["reason"], "captcha")
        self.assertEqual(res["message"], "Human verification required Please complete in browser")
        self.assertIsInstance(res["approval"], cdp_base.ApprovalSignal)
        # Stopped immediately on the captcha poll: never ran check_done for it or polled further.
        self.assertEqual(len(polls), 2)
        self.assertEqual(done_checks, ["working"])

    def test_poll_turn_lifecycle_without_hook_and_stop_and_timeout(self):
        # Normal completion with no approval_hook
        seq = iter([{"done": False}, {"done": True, "text": "RESULT: ok"}])
        res = cdp_base.poll_turn_lifecycle(
            lambda: next(seq),
            lambda st: {"status": "done", "result": cdp_base.extract_result(st["text"])} if st["done"] else None,
            timeout=5,
            poll_interval=0.01,
        )
        self.assertEqual(res, {"status": "done", "result": "ok"})

        # Timeout
        timed_out = []
        res_to = cdp_base.poll_turn_lifecycle(
            lambda: {"done": False},
            lambda _st: None,
            timeout=0.03,
            poll_interval=0.01,
            on_timeout=lambda st: timed_out.append(st),
        )
        self.assertEqual(res_to["status"], "timeout")
        self.assertEqual(len(timed_out), 1)

        # Stop event
        stop = threading.Event()
        stop.set()
        stopped = []
        res_st = cdp_base.poll_turn_lifecycle(
            lambda: {"done": False},
            lambda _st: None,
            stop_event=stop,
            on_stop=lambda st: stopped.append(st),
        )
        self.assertEqual(res_st["status"], "stopped")
        self.assertEqual(len(stopped), 1)

        # Invalid hook return type is rejected loudly rather than ignored
        with self.assertRaises(TypeError):
            cdp_base.poll_turn_lifecycle(
                lambda: {},
                lambda _st: None,
                approval_hook=lambda _st: "not-a-signal",
            )

    def test_poll_with_retry_reconnects_and_propagates_stop(self):
        attempts = []
        reconnects = []

        def flaky():
            attempts.append(1)
            if len(attempts) < 3:
                raise cdp_base.CdpError("transient")
            return "ok"

        out = cdp_base.poll_with_retry(
            flaky,
            tries=5,
            delay=0.005,
            reconnect_fn=lambda: reconnects.append(1),
        )
        self.assertEqual(out, "ok")
        self.assertEqual(len(attempts), 3)
        self.assertEqual(len(reconnects), 2)

        # CdpStopped is never swallowed by retry
        with self.assertRaises(cdp_base.CdpStopped):
            cdp_base.poll_with_retry(
                lambda: (_ for _ in ()).throw(cdp_base.CdpStopped("stop")),
                tries=5,
                delay=0.005,
            )

    def test_parse_port_and_parse_nonneg_int_and_pause_until(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TEST_CDP_PORT", None)
            self.assertEqual(cdp_base.parse_port("TEST_CDP_PORT", "9333"), 9333)
            self.assertEqual(cdp_base.parse_port("TEST_CDP_PORT", 9222), 9222)
        with mock.patch.dict(os.environ, {"TEST_CDP_PORT": "12345"}):
            self.assertEqual(cdp_base.parse_port("TEST_CDP_PORT", "9333"), 12345)
        for bad in ("0", "65536", "-1", "abc", " ", "127.0.0.1:9333"):
            with mock.patch.dict(os.environ, {"TEST_CDP_PORT": bad}):
                with self.assertRaises(SystemExit) as ctx:
                    cdp_base.parse_port("TEST_CDP_PORT", "9333")
                self.assertIn("TEST_CDP_PORT", str(ctx.exception))

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TEST_CDP_NONNEG", None)
            self.assertEqual(cdp_base.parse_nonneg_int("TEST_CDP_NONNEG", "870"), 870)
        with mock.patch.dict(os.environ, {"TEST_CDP_NONNEG": " 0 "}):
            self.assertEqual(cdp_base.parse_nonneg_int("TEST_CDP_NONNEG", "870"), 0)
        for bad in ("-1", "1.5", "soon", "   "):
            with mock.patch.dict(os.environ, {"TEST_CDP_NONNEG": bad}):
                with self.assertRaises(SystemExit) as ctx:
                    cdp_base.parse_nonneg_int("TEST_CDP_NONNEG", "870")
                self.assertIn("TEST_CDP_NONNEG", str(ctx.exception))

        # pause_until with None, unset Event, and set Event
        cdp_base.pause_until(None, 0.001)
        ev = threading.Event()
        t0 = time.monotonic()
        cdp_base.pause_until(ev, 0.01)
        self.assertGreaterEqual(time.monotonic() - t0, 0.005)
        ev.set()
        with self.assertRaises(cdp_base.CdpStopped):
            cdp_base.pause_until(ev, 10)


if __name__ == "__main__":
    unittest.main()
