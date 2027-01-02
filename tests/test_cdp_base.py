"""Unit tests for the shared experimental CDP base module (cdp_base.py)."""

import base64
import hashlib
import importlib.util
import inspect
import json
import os
import socket
import struct
import sys
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from tests.experimental import FOLDER, load_page
from tests.harness import free_port
from tests.stub_cdp import FakeSocket, PageError, StubDevTools, ws_frame


def _load_cdp_base(plugin_name="grokbot"):
    path = os.path.join(FOLDER, plugin_name, "cdp_base.py")
    spec = importlib.util.spec_from_file_location("test_cdp_base_" + plugin_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cdp_base = _load_cdp_base()


def _make_raw_ws_server(on_client):
    """Start a local raw-TCP WebSocket server that completes the handshake then calls on_client(conn)."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    port = listener.getsockname()[1]
    stop = threading.Event()
    conns = []

    def serve():
        listener.settimeout(0.1)
        while not stop.is_set():
            try:
                conn, _addr = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conns.append(conn)
            threading.Thread(target=_handle, args=(conn,), daemon=True).start()

    def _handle(conn):
        try:
            conn.settimeout(5)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            header = buf.split(b"\r\n\r\n", 1)[0].decode("ascii", "replace")
            key = ""
            for line in header.splitlines():
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
            accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
            )
            conn.sendall(
                b"HTTP/1.1 101 Switching Protocols\r\n"
                b"Upgrade: websocket\r\n"
                b"Connection: Upgrade\r\n"
                b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n"
            )
            on_client(conn)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def close():
        stop.set()
        try:
            listener.close()
        except OSError:
            pass
        for c in conns:
            try:
                c.close()
            except OSError:
                pass

    return port, close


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
            "ws://[::1]evil:9222/x",
            "ws://[localhost]:9222/x",
            "ws://[127.0.0.1]:9222/x",
            "ws://127.0.0.1:9222/a\r\nX-Injected: 1",
            "ws://127.0.0.1:9222/has space",
            "ws://127.0.0.1:9222/caf\u00e9",
            "ws://127.0.0.1:9222/\x85",
            "ws://127.0.0.1:9222/\u00a0",
            "ws://2130706433:9222/x",
            "ws://0x7f000001:9222/x",
            "ws://127.1:9222/x",
            "ws://0177.0.0.1:9222/x",
            "ws://[::ffff:127.0.0.1]:9222/x",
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
            "http://[::1]evil:9222/json/list",
            "http://127.0.0.1:9222/caf\u00e9",
        ):
            with self.assertRaises(cdp_base.CdpError):
                cdp_base.http_json(bad)


class ProxyBypassAndProbeTest(unittest.TestCase):
    def setUp(self):
        self.stub = StubDevTools()
        self.addCleanup(self.stub.close)
        self.stub.add_grok_bot()

    def test_opener_has_only_loopback_safe_http_handlers(self):
        forbidden = (
            urllib.request.HTTPSHandler,
            urllib.request.FTPHandler,
            urllib.request.FileHandler,
            urllib.request.DataHandler,
            urllib.request.HTTPRedirectHandler,
        )
        for handler in cdp_base.OPENER.handlers:
            self.assertNotIsInstance(handler, forbidden, type(handler))
        self.assertTrue(
            any(isinstance(h, urllib.request.UnknownHandler) for h in cdp_base.OPENER.handlers)
        )
        for url in (
            "https://example.com/",
            "file:///etc/passwd",
            "ftp://example.com/",
            "data:text/plain,hi",
        ):
            with self.assertRaises(urllib.error.URLError):
                cdp_base.OPENER.open(url, timeout=1)

    def test_http_redirects_are_refused(self):
        target_hits = []

        class TargetHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                target_hits.append(self.path)
                body = b'[{"id": "leaked"}]'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        target_srv = ThreadingHTTPServer(("127.0.0.1", 0), TargetHandler)
        self.addCleanup(target_srv.server_close)
        self.addCleanup(target_srv.shutdown)
        threading.Thread(target=target_srv.serve_forever, args=(0.01,), daemon=True).start()
        target_port = target_srv.server_address[1]

        responses = {
            "/r301": (301, "http://127.0.0.1:%d/r301" % target_port),
            "/json/list": (302, "http://127.0.0.1:%d/secret" % target_port),
            "/json/version": (302, "https://example.com/evil"),
            "/r303": (303, "http://127.0.0.1:%d/r303" % target_port),
            "/r307": (307, "http://127.0.0.1:%d/r307" % target_port),
            "/perm": (308, "http://127.0.0.1:%d/perm" % target_port),
            "/file": (302, "file:///etc/passwd"),
            "/badloc": (302, "http://[::1"),
            "/noloc": (302, None),
        }

        class RedirectHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                code, loc = responses.get(self.path, (302, "https://example.com/"))
                self.send_response(code)
                if loc is not None:
                    self.send_header("Location", loc)
                self.send_header("Content-Length", "0")
                self.end_headers()

        redir_srv = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
        self.addCleanup(redir_srv.server_close)
        self.addCleanup(redir_srv.shutdown)
        threading.Thread(target=redir_srv.serve_forever, args=(0.01,), daemon=True).start()
        redir_port = redir_srv.server_address[1]

        class CustomError(cdp_base.CdpError):
            pass

        for path in responses:
            with self.assertRaisesRegex(CustomError, "redirects are not allowed"):
                cdp_base.http_json(
                    "http://127.0.0.1:%d%s" % (redir_port, path),
                    error_cls=CustomError,
                )
        self.assertIsNone(cdp_base.list_targets(redir_port))
        self.assertIsNone(cdp_base.get_version(redir_port))
        self.assertEqual(target_hits, [])

    def test_http_json_rejects_oversized_response(self):
        class BigHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                body = ('{"pad":"' + "a" * 200 + '"}').encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), BigHandler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
        port = srv.server_address[1]

        with mock.patch.object(cdp_base, "HTTP_MAX_BYTES", 64):
            with self.assertRaisesRegex(cdp_base.CdpError, "exceeds 64 byte limit"):
                cdp_base.http_json("http://127.0.0.1:%d/json/version" % port)
            self.assertIsNone(cdp_base.get_version(port))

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
        # 1. Reachable CDP port -> ok (callable app_running evaluated consistently)
        self.assertTrue(cdp_base.port_is_open(self.stub.port))
        ok = cdp_base.classify_cdp_port(self.stub.port, app_running=lambda: True)
        self.assertEqual(ok["status"], "ok")
        self.assertTrue(ok["port_open"])
        self.assertTrue(ok["cdp_ready"])
        self.assertIs(ok["app_running"], True)
        ok_none = cdp_base.classify_cdp_port(self.stub.port, app_running=None)
        self.assertIsNone(ok_none["app_running"])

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

        # 5. Open TCP port that returns HTTP 404 -> connection_failure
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

    def test_non_http_tcp_listener_returns_connection_failure(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        stop = threading.Event()
        self.addCleanup(stop.set)

        def serve():
            listener.settimeout(0.1)
            while not stop.is_set():
                try:
                    conn, _addr = listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    conn.sendall(b"NOT-HTTP\r\n")
                except OSError:
                    pass
                finally:
                    conn.close()

        threading.Thread(target=serve, daemon=True).start()

        self.assertIsNone(cdp_base.list_targets(port, timeout=1))
        self.assertIsNone(cdp_base.get_version(port, timeout=1))
        result = cdp_base.classify_cdp_port(port, app_running=True, timeout=1)
        self.assertEqual(result["status"], "connection_failure")
        self.assertTrue(result["port_open"])
        self.assertFalse(result["cdp_ready"])


class CdpClientTest(unittest.TestCase):
    def setUp(self):
        self.stub = StubDevTools()
        self.addCleanup(self.stub.close)
        self.stub.add_grok_bot()
        self.stub.add_doubao()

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

    def test_plugin_cdp_subclasses_connect_and_guard_socket_leak(self):
        gb = load_page("grokbot")
        db = load_page("doubao")
        gw = load_page("gemini")

        gb_cdp = gb.CDP.connect(self.stub.ws("page/grok"), timeout=5)
        try:
            self.assertTrue(gb_cdp.eval('document.querySelector(".sand-agent-item") !== null'))
        finally:
            gb_cdp.close()

        db_cdp = db.CDP.connect(self.stub.ws("page/doubao"), timeout=5)
        try:
            st = db_cdp.eval("(() => ({ hasSidebar: true }))()")
            self.assertTrue(st["hasSidebar"])
        finally:
            db_cdp.close()

        # Verify CDP.connect closes the underlying WebSocket if __init__ fails.
        closed = []

        class FailingCDP(cdp_base.CDP):
            def __init__(self, ws, session_id=None, stop_event=None):
                raise RuntimeError("init failed")

        class TrackWS:
            def __init__(self, *_a, **_kw):
                pass

            def close(self):
                closed.append(True)

        FailingCDP.ws_cls = TrackWS
        with self.assertRaisesRegex(RuntimeError, "init failed"):
            FailingCDP.connect("ws://127.0.0.1:1/x")
        self.assertEqual(closed, [True])

        # Verify gemini_web._WS keeps default timeout=10 and respects dynamic WS_MAX_BYTES.
        self.assertEqual(inspect.signature(gw._WS.__init__).parameters["timeout"].default, 10)
        with mock.patch.object(gw, "WS_MAX_BYTES", 8):
            ws = gw._WS.__new__(gw._WS)
            ws.sock = FakeSocket()
            ws._rx = bytearray(ws_frame(0x81, b"123456789"))
            with self.assertRaisesRegex(gw.GeminiWebError, "exceeds size limit"):
                ws.recv_text(timeout=1)

    def test_plugin_import_does_not_mutate_sys_path_or_share_cdp_base(self):
        before_path = list(sys.path)
        sys.modules.pop("cdp_base", None)
        pages = [load_page(name) for name in ("grokbot", "doubao", "gemini")]
        self.assertEqual(sys.path, before_path)
        self.assertNotIn("cdp_base", sys.modules)
        self.assertEqual(len({id(p.cdp_base) for p in pages}), 3)

    def test_pong_then_silence_respects_stop_event_and_total_deadline(self):
        sent_pong = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def on_client(conn):
            conn.sendall(ws_frame(0x8A, b"pong"))
            sent_pong.set()
            release.wait(10)

        port, close_srv = _make_raw_ws_server(on_client)
        self.addCleanup(close_srv)

        stop = threading.Event()
        ws = cdp_base._WS("ws://127.0.0.1:%d/devtools/page/1" % port, timeout=5, stop_event=stop)
        self.addCleanup(ws.close)
        self.assertTrue(sent_pong.wait(5))

        def trigger_stop():
            time.sleep(0.1)
            stop.set()

        threading.Thread(target=trigger_stop, daemon=True).start()
        t0 = time.monotonic()
        with self.assertRaises(cdp_base.CdpStopped):
            ws.recv_text(timeout=10, stop_event=stop)
        self.assertLess(time.monotonic() - t0, 1.5)

        # Periodic PONG frames must not reset the total deadline indefinitely.
        stop_pongs = threading.Event()
        self.addCleanup(stop_pongs.set)

        def flood_pongs(conn):
            while not stop_pongs.is_set():
                try:
                    conn.sendall(ws_frame(0x8A, b"p"))
                except OSError:
                    break
                time.sleep(0.05)

        port2, close_srv2 = _make_raw_ws_server(flood_pongs)
        self.addCleanup(close_srv2)
        ws2 = cdp_base._WS("ws://127.0.0.1:%d/devtools/page/1" % port2, timeout=5)
        self.addCleanup(ws2.close)
        t0 = time.monotonic()
        with self.assertRaisesRegex(cdp_base.CdpError, "timed out"):
            ws2.recv_text(timeout=0.35)
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_ws_bounded_handshake_control_frames_and_max_bytes(self):
        # 1. Oversized WS handshake rejected cleanly.
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]

        def huge_handshake():
            try:
                conn, _addr = listener.accept()
            except OSError:
                return
            try:
                conn.recv(4096)
                conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nX-Pad: " + b"A" * 1024)
            except OSError:
                pass
            finally:
                conn.close()

        threading.Thread(target=huge_handshake, daemon=True).start()
        with mock.patch.object(cdp_base, "WS_HANDSHAKE_MAX_BYTES", 256):
            with self.assertRaisesRegex(cdp_base.CdpError, "handshake exceeds size limit"):
                cdp_base._WS("ws://127.0.0.1:%d/devtools/page/1" % port, timeout=3)

        # 2. Control frame with n > 125 or fin=0 rejected BEFORE reading payload.
        for bad_hdr in (
            struct.pack("!BBH", 0x89, 126, 126),  # PING with len=126, no payload sent
            struct.pack("!BB", 0x09, 2),          # Fragmented PING (fin=0), no payload sent
        ):
            ws = cdp_base._WS.__new__(cdp_base._WS)
            ws.sock = FakeSocket()
            ws._rx = bytearray(bad_hdr)
            with self.assertRaisesRegex(cdp_base.CdpError, "invalid control frame"):
                ws.recv_text(timeout=1)

        # 3. max_bytes exact boundary vs +1 rejection BEFORE reading payload.
        ws_ok = cdp_base._WS.__new__(cdp_base._WS)
        ws_ok.sock = FakeSocket()
        ws_ok.max_bytes = 10
        ws_ok._rx = bytearray(ws_frame(0x81, b"0123456789"))
        self.assertEqual(ws_ok.recv_text(timeout=1), "0123456789")

        # Single frame header claims 11 bytes (> max_bytes=10) with NO payload bytes present:
        # must fail on size limit rather than attempting to read 11 bytes (which would hit closed).
        ws_big = cdp_base._WS.__new__(cdp_base._WS)
        ws_big.sock = FakeSocket()
        ws_big.max_bytes = 10
        ws_big._rx = bytearray(struct.pack("!BB", 0x81, 11))
        with self.assertRaisesRegex(cdp_base.CdpError, "exceeds size limit"):
            ws_big.recv_text(timeout=1)

        # Fragmented frame: 6 + 4 == 10 succeeds; 6 + 5 > 10 fails BEFORE reading 5 bytes.
        ws_frag_ok = cdp_base._WS.__new__(cdp_base._WS)
        ws_frag_ok.sock = FakeSocket()
        ws_frag_ok.max_bytes = 10
        ws_frag_ok._rx = bytearray(ws_frame(0x01, b"123456") + ws_frame(0x80, b"7890"))
        self.assertEqual(ws_frag_ok.recv_text(timeout=1), "1234567890")

        ws_frag_big = cdp_base._WS.__new__(cdp_base._WS)
        ws_frag_big.sock = FakeSocket()
        ws_frag_big.max_bytes = 10
        ws_frag_big._rx = bytearray(ws_frame(0x01, b"123456") + struct.pack("!BB", 0x80, 5))
        with self.assertRaisesRegex(cdp_base.CdpError, "exceeds size limit"):
            ws_frag_big.recv_text(timeout=1)

    def test_cdp_send_guards_non_dict_messages_and_errors(self):
        class FakeWS:
            def __init__(self, replies):
                self.replies = list(replies)
                self.sent = []

            def send_text(self, text, timeout=30):
                self.sent.append(text)

            def wait(self, timeout):
                return bool(self.replies)

            def recv_text(self, timeout=None, stop_event=None):
                return self.replies.pop(0)

            def close(self):
                pass

        ws = FakeWS(["[]", "123", json.dumps({"id": 1, "result": {"ok": True}})])
        self.assertEqual(cdp_base.CDP(ws).send("Test.ok"), {"ok": True})

        ws_err = FakeWS([json.dumps({"id": 1, "error": "plain string error"})])
        with self.assertRaisesRegex(cdp_base.CdpError, "plain string error"):
            cdp_base.CDP(ws_err).send("Test.fail")

    def test_buffered_replies_delivered_at_deadline_and_connect_pre_stop(self):
        def make_buffered_ws(data):
            ws = cdp_base._WS.__new__(cdp_base._WS)
            ws.sock = FakeSocket()
            ws._rx = bytearray(data)
            return ws

        # Complete single frame buffered in _rx is returned even with timeout=0.
        ws = make_buffered_ws(ws_frame(0x81, b"hello"))
        self.assertEqual(ws.recv_text(timeout=0), "hello")

        # Complete two-fragment message buffered in _rx is returned even with timeout=0.
        ws_frag = make_buffered_ws(ws_frame(0x01, b"hel") + ws_frame(0x80, b"lo"))
        self.assertEqual(ws_frag.recv_text(timeout=0), "hello")

        # Empty buffer or incomplete frame still times out at timeout=0.
        with self.assertRaisesRegex(cdp_base.CdpError, "timed out"):
            make_buffered_ws(b"").recv_text(timeout=0)
        with self.assertRaisesRegex(cdp_base.CdpError, "timed out"):
            make_buffered_ws(ws_frame(0x81, b"hello")[:-1]).recv_text(timeout=0)

        # CDP.send returns a buffered reply (after a buffered event) even with timeout=0.
        event_frame = ws_frame(0x81, json.dumps({"method": "Log.entryAdded"}).encode("utf-8"))
        reply_frame = ws_frame(0x81, json.dumps({"id": 1, "result": {"ok": 1}}).encode("utf-8"))
        ws_cdp = make_buffered_ws(event_frame + reply_frame)
        ws_cdp.send_text = lambda _text, _timeout=30: None
        self.assertEqual(cdp_base.CDP(ws_cdp).send("Test.buffered", timeout=0), {"ok": 1})

        # connect_target checks stop_event before calling list_targets.
        pre_stop = threading.Event()
        pre_stop.set()
        with mock.patch.object(cdp_base, "list_targets") as mock_list:
            with self.assertRaises(cdp_base.CdpStopped):
                cdp_base.connect_target(9999, stop_event=pre_stop)
            mock_list.assert_not_called()

    def test_connect_and_eval_timeout_and_stop(self):
        # Stop event set before dialing must not even call socket.create_connection.
        pre_stop = threading.Event()
        pre_stop.set()
        with mock.patch.object(cdp_base.socket, "create_connection") as dial:
            with self.assertRaises(cdp_base.CdpStopped):
                cdp_base._WS("ws://127.0.0.1:9999/test", stop_event=pre_stop)
            dial.assert_not_called()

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

        # Timeout clamps sleep to remaining timeout even when poll_interval is large.
        timed_out = []
        t0 = time.monotonic()
        res_to = cdp_base.poll_turn_lifecycle(
            lambda: {"done": False},
            lambda _st: None,
            timeout=0.05,
            poll_interval=10.0,
            on_timeout=lambda st: timed_out.append(st),
        )
        self.assertEqual(res_to["status"], "timeout")
        self.assertEqual(len(timed_out), 1)
        self.assertLess(time.monotonic() - t0, 1.0)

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
