"""Shared loopback-only CDP client and lifecycle helpers for experimental plugins.

Each Python experimental plugin keeps an identical copy of this module so that any
plugin folder can be copied standalone with zero third-party dependencies.
Never reads browser cookies or credential vaults, and never bypasses CAPTCHA, login,
or permission prompts.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import socket
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
HTTP_MAX_BYTES = 16 * 1024 * 1024  # upper bound for a single CDP HTTP JSON body
WS_HANDSHAKE_MAX_BYTES = 64 * 1024  # upper bound for a WebSocket upgrade response header
WS_MAX_BYTES = 100 * 1024 * 1024  # upper bound for a single CDP WebSocket message
APPROVAL_REASONS = ("permission_prompt", "login_required", "captcha", "other")
APPROVAL_MESSAGE_MAX_CHARS = 300


class CdpError(Exception):
    """Base error for local CDP transport and protocol failures."""


class CdpStopped(CdpError):
    """Raised when the stop_event of a turn is set."""


class _RedirectRejected(CdpError):
    """Internal error raised when a loopback CDP HTTP endpoint attempts to redirect."""


class _NoRedirectHandler(urllib.request.BaseHandler):
    """Reject all HTTP redirects rather than following them to another host or port."""

    def http_error_302(self, req, fp, code, msg, headers):
        if fp is not None:
            try:
                fp.close()
            except OSError:
                pass
        raise _RedirectRejected("CDP HTTP redirects are not allowed (status %s)" % code)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _build_loopback_opener() -> urllib.request.OpenerDirector:
    """Build an HTTP-only, proxy-bypassing, no-redirect opener (no HTTPS/FTP/File/Data)."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPHandler(),
        _NoRedirectHandler(),
        urllib.request.HTTPErrorProcessor(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.UnknownHandler(),
    ):
        opener.add_handler(handler)
    return opener


# A proxy from the environment is of no use for a loopback port of this computer.
OPENER = _build_loopback_opener()

_HTTP_PROBE_ERRORS = (
    CdpError,
    urllib.error.URLError,
    http.client.HTTPException,
    TimeoutError,
    ValueError,
    json.JSONDecodeError,
    OSError,
)


class ApprovalSignal:
    """Non-bypassing signal surfaced when human action is required on the page.

    Normalized to a known reason and a single-line message (<= 300 chars).
    """

    def __init__(self, reason: str = "other", message: str = "") -> None:
        norm_reason = str(reason or "").strip().lower()
        self.reason = norm_reason if norm_reason in APPROVAL_REASONS else "other"
        one_line = " ".join(str(message or "").split())
        if len(one_line) > APPROVAL_MESSAGE_MAX_CHARS:
            one_line = one_line[:APPROVAL_MESSAGE_MAX_CHARS]
        self.message = one_line

    def to_dict(self) -> dict[str, str]:
        return {"reason": self.reason, "message": self.message}

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ApprovalSignal):
            return NotImplemented
        return self.reason == other.reason and self.message == other.message

    def __repr__(self) -> str:
        return "ApprovalSignal(reason=%r, message=%r)" % (self.reason, self.message)


def pause_until(
    stop_event,
    seconds: float = 0,
    stopped_cls: type[Exception] = CdpStopped,
) -> None:
    """Sleep, but raise stopped_cls as soon as stop_event is set."""
    if stop_event is None:
        time.sleep(seconds)
    elif stop_event.wait(seconds):
        raise stopped_cls("stopped")


def parse_port(env_name: str, default: str | int) -> int:
    """Parse a TCP port (1..65535) from env_name, falling back to default."""
    raw = os.environ.get(env_name)
    raw = str(default) if raw is None or raw == "" else raw
    if not re.fullmatch("[0-9]{1,5}", raw) or not 1 <= int(raw) <= 65535:
        raise SystemExit("%s must be a number from 1 to 65535, not %.40r" % (env_name, raw))
    return int(raw)


def parse_nonneg_int(env_name: str, default: str | int) -> int:
    """Parse a non-negative integer from env_name, falling back to default."""
    raw = os.environ.get(env_name)
    raw = str(default) if raw is None or raw == "" else raw.strip()
    if not re.fullmatch("[0-9]{1,9}", raw):
        raise SystemExit("%s must be a non-negative integer, not %.40r" % (env_name, raw))
    return int(raw)


def extract_result(text: object) -> str | None:
    """Return the last RESULT: conclusion line from text, or None if absent."""
    found = None
    if not isinstance(text, str):
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("RESULT:"):
            found = stripped[7:].strip()
    return found


def _validate_loopback_url(
    url: str,
    allowed_schemes: tuple[str, ...],
    label: str,
    error_cls: type[Exception] = CdpError,
):
    if not isinstance(url, str) or not url or any(ord(c) <= 32 or ord(c) >= 127 for c in url):
        raise error_cls("%s URL is invalid" % label)
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise error_cls("%s URL is invalid" % label) from exc
    if parsed.scheme not in allowed_schemes:
        expected = "/".join("%s://" % s for s in allowed_schemes)
        raise error_cls("%s URL must use %s scheme" % (label, expected))
    if parsed.username is not None or parsed.password is not None or "@" in (parsed.netloc or ""):
        raise error_cls("%s URL must not include credentials" % label)
    host = (parsed.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise error_cls("%s URL must target loopback host" % label)
    netloc = parsed.netloc
    if host == "::1":
        if not netloc.startswith("[::1]"):
            raise error_cls("%s URL has invalid IPv6 host" % label)
        rest = netloc[len("[::1]") :]
    else:
        if not netloc.lower().startswith(host):
            raise error_cls("%s URL has invalid host" % label)
        rest = netloc[len(host) :]
    if rest:
        if not rest.startswith(":") or not re.fullmatch("[0-9]{1,5}", rest[1:]):
            raise error_cls("%s URL has invalid port" % label)
    try:
        port = parsed.port
    except ValueError as exc:
        raise error_cls("%s URL has invalid port" % label) from exc
    if port is not None and not (1 <= port <= 65535):
        raise error_cls("%s URL port must be between 1 and 65535" % label)
    return parsed


def validate_loopback_http(url: str, error_cls: type[Exception] = CdpError):
    """Ensure url uses http:// on a loopback host with no credentials."""
    return _validate_loopback_url(url, ("http",), "CDP HTTP", error_cls=error_cls)


def validate_loopback_ws(url: str, error_cls: type[Exception] = CdpError):
    """Ensure url uses ws:// on a loopback host with no credentials."""
    return _validate_loopback_url(url, ("ws",), "CDP WebSocket", error_cls=error_cls)


def http_json(
    url: str,
    method: str = "GET",
    timeout: float = 2,
    error_cls: type[Exception] = CdpError,
    max_bytes: int | None = None,
):
    """Fetch JSON from a loopback HTTP endpoint, bypassing any environment proxy."""
    validate_loopback_http(url, error_cls=error_cls)
    limit = HTTP_MAX_BYTES if max_bytes is None else max_bytes
    req = urllib.request.Request(url, method=method)
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            raw_bytes = resp.read(limit + 1)
    except _RedirectRejected as exc:
        raise error_cls(str(exc)) from exc
    if len(raw_bytes) > limit:
        raise error_cls("CDP HTTP response exceeds %d byte limit" % limit)
    raw = raw_bytes.decode("utf-8", "replace")
    return json.loads(raw) if raw.strip() else None


def list_targets(port: int, timeout: float = 2) -> list[dict] | None:
    """Return /json/list entries from a local CDP port, or None if unreachable."""
    try:
        data = http_json("http://127.0.0.1:%s/json/list" % port, timeout=timeout)
    except _HTTP_PROBE_ERRORS:
        return None
    return data if isinstance(data, list) else None


def get_version(port: int, timeout: float = 2) -> dict | None:
    """Return /json/version metadata from a local CDP port, or None if unreachable."""
    try:
        data = http_json("http://127.0.0.1:%s/json/version" % port, timeout=timeout)
    except _HTTP_PROBE_ERRORS:
        return None
    return data if isinstance(data, dict) else None


def port_is_open(port: int, timeout: float = 1) -> bool:
    """Return whether something is listening on 127.0.0.1:<port>."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=timeout).close()
    except (OSError, OverflowError, TypeError, ValueError):
        return False
    return True


def _eval_app_running(app_running) -> bool | None:
    if callable(app_running):
        return bool(app_running())
    return None if app_running is None else bool(app_running)


def classify_cdp_port(
    port: int,
    *,
    app_running=None,
    timeout: float = 1.0,
) -> dict[str, object]:
    """Classify local CDP reachability.

    Returns a dict with ``status`` in:
    - ``"ok"``: CDP HTTP responded on 127.0.0.1:<port>
    - ``"app_not_running"``: port is closed and app_running is False
    - ``"debug_port_missing"``: port is closed while app_running is True
    - ``"connection_failure"``: port is open without CDP HTTP, or closed with unknown app state
    """
    if (
        get_version(port, timeout=timeout) is not None
        or list_targets(port, timeout=timeout) is not None
    ):
        return {
            "status": "ok",
            "port": port,
            "port_open": True,
            "cdp_ready": True,
            "app_running": _eval_app_running(app_running),
            "detail": "CDP reachable on 127.0.0.1:%s" % port,
        }
    if port_is_open(port, timeout=timeout):
        return {
            "status": "connection_failure",
            "port": port,
            "port_open": True,
            "cdp_ready": False,
            "app_running": _eval_app_running(app_running),
            "detail": "port %s is open on 127.0.0.1 but did not answer CDP HTTP" % port,
        }
    running = _eval_app_running(app_running)
    if running is True:
        return {
            "status": "debug_port_missing",
            "port": port,
            "port_open": False,
            "cdp_ready": False,
            "app_running": True,
            "detail": "app is running without debug port %s" % port,
        }
    if running is False:
        return {
            "status": "app_not_running",
            "port": port,
            "port_open": False,
            "cdp_ready": False,
            "app_running": False,
            "detail": "app is not running and debug port %s is closed" % port,
        }
    return {
        "status": "connection_failure",
        "port": port,
        "port_open": False,
        "cdp_ready": False,
        "app_running": None,
        "detail": "debug port %s is not reachable on 127.0.0.1" % port,
    }


class _WS:
    """Minimal RFC 6455 WebSocket client restricted to loopback ws:// endpoints."""

    error_cls: type[Exception] = CdpError
    stopped_cls: type[Exception] = CdpStopped
    max_bytes: int = WS_MAX_BYTES

    def __init__(self, url: str, timeout: float = 8, stop_event=None) -> None:
        parsed = validate_loopback_ws(url, error_cls=self.error_cls)
        pause_until(stop_event, stopped_cls=self.stopped_cls)
        host = parsed.hostname
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        try:
            self.sock = socket.create_connection((host, port), timeout=timeout)
        except socket.timeout as exc:
            raise self.error_cls("CDP websocket connect timed out") from exc
        except OSError as exc:
            raise self.error_cls("CDP websocket connect failed: %s" % exc) from exc
        try:
            self.sock.settimeout(timeout)
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            host_hdr = "[%s]" % host if ":" in host else host
            req = (
                "GET %s HTTP/1.1\r\n"
                "Host: %s:%s\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "\r\n" % (path, host_hdr, port, key)
            )
            self.sock.sendall(req.encode("ascii"))
            deadline = time.monotonic() + timeout
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                pause_until(stop_event, stopped_cls=self.stopped_cls)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self.error_cls("CDP websocket handshake timed out")
                self._rx = bytearray()
                if self.wait(min(0.2, remaining)):
                    buf.extend(self._rx)
                    if len(buf) > WS_HANDSHAKE_MAX_BYTES and b"\r\n\r\n" not in buf:
                        raise self.error_cls("CDP websocket handshake exceeds size limit")
            header_end = buf.index(b"\r\n\r\n")
            if header_end > WS_HANDSHAKE_MAX_BYTES:
                raise self.error_cls("CDP websocket handshake exceeds size limit")
            header = bytes(buf[:header_end])
            rest = bytes(buf[header_end + 4 :])
            if b"101" not in header.split(b"\r\n", 1)[0]:
                raise self.error_cls("CDP websocket handshake failed")
            accept = base64.b64encode(
                hashlib.sha1(
                    (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                ).digest()
            )
            if accept not in header:
                raise self.error_cls("CDP websocket accept mismatch")
            self._rx = bytearray(rest)
        except BaseException:
            self.close()
            raise

    def _max_bytes(self) -> int:
        return self.max_bytes

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> bool:
        self.close()
        return False

    def _send_frame(self, first_byte: int, payload: bytes, timeout: float = 30) -> None:
        self.sock.settimeout(timeout)
        header = bytearray([first_byte])
        n = len(payload)
        mask_bit = 0x80
        if n < 126:
            header.append(mask_bit | n)
        elif n < 65536:
            header.append(mask_bit | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(mask_bit | 127)
            header.extend(struct.pack("!Q", n))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def send_text(self, text: str, timeout: float = 30) -> None:
        self._send_frame(0x81, text.encode("utf-8"), timeout=timeout)

    def send_ping(self, payload: bytes = b"", timeout: float = 5) -> None:
        self._send_frame(0x89, bytes(payload)[:125], timeout=timeout)

    def _read_exact(
        self,
        n: int,
        deadline: float | None = None,
        stop_event=None,
    ) -> bytes:
        while len(self._rx) < n:
            pause_until(stop_event, stopped_cls=self.stopped_cls)
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self.error_cls("CDP websocket timed out")
                self.sock.settimeout(min(0.2, remaining))
            elif stop_event is not None:
                self.sock.settimeout(0.2)
            try:
                chunk = self.sock.recv(min(65536, max(4096, n - len(self._rx))))
            except socket.timeout as exc:
                if deadline is not None and time.monotonic() >= deadline:
                    raise self.error_cls("CDP websocket timed out") from exc
                if deadline is None and stop_event is None:
                    raise self.error_cls("CDP websocket timed out") from exc
                continue
            if not chunk:
                raise self.error_cls("CDP websocket closed")
            self._rx.extend(chunk)
        out = bytes(self._rx[:n])
        del self._rx[:n]
        return out

    def wait(self, timeout: float) -> bool:
        """Return whether data has arrived within timeout seconds."""
        if not self._rx:
            self.sock.settimeout(timeout)
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                return False
            if not chunk:
                raise self.error_cls("CDP websocket closed")
            self._rx.extend(chunk)
        return True

    def recv_text(self, timeout: float | None = None, stop_event=None) -> str:
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        max_bytes = self._max_bytes()
        fragments = None
        frag_size = 0
        while True:
            pause_until(stop_event, stopped_cls=self.stopped_cls)
            if deadline is not None and not self._rx and time.monotonic() >= deadline:
                raise self.error_cls("CDP websocket timed out")
            hdr = self._read_exact(2, deadline=deadline, stop_event=stop_event)
            fin = bool(hdr[0] & 0x80)
            opcode = hdr[0] & 0x0F
            masked = hdr[1] & 0x80
            n = hdr[1] & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read_exact(2, deadline=deadline, stop_event=stop_event))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read_exact(8, deadline=deadline, stop_event=stop_event))[0]
            if opcode >= 0x8:
                if not fin or n > 125:
                    raise self.error_cls("CDP websocket invalid control frame")
            elif opcode == 0x0 and fragments is not None:
                if frag_size + n > max_bytes:
                    raise self.error_cls("CDP websocket message exceeds size limit")
            elif n > max_bytes:
                raise self.error_cls("CDP websocket message exceeds size limit")
            mask = self._read_exact(4, deadline=deadline, stop_event=stop_event) if masked else b""
            payload = self._read_exact(n, deadline=deadline, stop_event=stop_event)
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise self.error_cls("CDP websocket closed")
            if opcode == 0x9:
                if deadline is not None:
                    self.sock.settimeout(min(5.0, max(0.05, deadline - time.monotonic())))
                self._send_pong(payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2):
                if fin:
                    return payload.decode("utf-8", "replace")
                fragments = [payload]
                frag_size = len(payload)
            elif opcode == 0x0 and fragments is not None:
                frag_size += len(payload)
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", "replace")

    def _send_pong(self, payload: bytes) -> None:
        payload = payload[:125]
        header = bytearray([0x8A])
        n = len(payload)
        header.append(0x80 | n)
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def close(self) -> None:
        sock = getattr(self, "sock", None)
        if sock is None:
            return
        try:
            sock.close()
        except OSError:
            pass


class CDP:
    """Every call raises stopped_cls as soon as stop_event is set."""

    error_cls: type[Exception] = CdpError
    stopped_cls: type[Exception] = CdpStopped
    ws_cls: type[_WS] = _WS

    def __init__(self, ws, session_id: str | None = None, stop_event=None) -> None:
        self.ws = ws
        self.session_id = session_id
        self.stop_event = stop_event
        self.next_id = 0
        self.opened = False

    @classmethod
    def connect(
        cls,
        ws_url: str,
        timeout: float = 8,
        session_id: str | None = None,
        stop_event=None,
    ):
        ws = cls.ws_cls(ws_url, timeout=timeout, stop_event=stop_event)
        try:
            return cls(ws, session_id=session_id, stop_event=stop_event)
        except BaseException:
            ws.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> bool:
        self.close()
        return False

    def ping(self, payload: bytes = b"", timeout: float = 5) -> None:
        pause_until(self.stop_event, stopped_cls=self.stopped_cls)
        self.ws.send_ping(payload=payload, timeout=timeout)

    def adopt(self, fresh) -> None:
        """Swap in another CDP instance's WebSocket/session and close the old one."""
        old_ws = self.ws
        self.ws = fresh.ws
        self.session_id = fresh.session_id
        fresh.ws = None
        if old_ws is not None and old_ws is not self.ws:
            old_ws.close()

    def reconnect(
        self,
        ws_url: str,
        timeout: float = 8,
        session_id: str | None = None,
    ) -> None:
        """Connect to ws_url and close the previous WebSocket cleanly."""
        fresh_ws = self.ws_cls(ws_url, timeout=timeout, stop_event=self.stop_event)
        old_ws = self.ws
        self.ws = fresh_ws
        self.session_id = session_id
        if old_ws is not None:
            old_ws.close()

    def send(
        self,
        method: str,
        params=None,
        timeout: float = 30,
        session_id: str | None = None,
    ):
        pause_until(self.stop_event, stopped_cls=self.stopped_cls)
        self.next_id += 1
        msg_id = self.next_id
        payload = {"id": msg_id, "method": method, "params": params or {}}
        use_sid = self.session_id if session_id is None else session_id
        if use_sid:
            payload["sessionId"] = use_sid
        self.ws.send_text(json.dumps(payload), timeout)
        deadline = time.monotonic() + timeout
        while True:
            pause_until(self.stop_event, stopped_cls=self.stopped_cls)
            remaining = deadline - time.monotonic()
            has_buffered = bool(getattr(self.ws, "_rx", None))
            if remaining <= 0 and not has_buffered:
                raise self.error_cls("%s timed out" % method)
            if not has_buffered and not self.ws.wait(min(remaining, 0.2)):
                continue
            raw = self.ws.recv_text(
                timeout=max(0.0, deadline - time.monotonic()),
                stop_event=self.stop_event,
            )
            try:
                msg = json.loads(raw)
            except (ValueError, json.JSONDecodeError):
                continue
            if not isinstance(msg, dict) or msg.get("id") != msg_id:
                continue
            if "error" in msg:
                err = msg.get("error")
                if isinstance(err, dict):
                    raise self.error_cls(err.get("message") or str(err))
                raise self.error_cls(str(err))
            return msg.get("result")

    def eval(self, expression: str, timeout: float = 30):
        result = self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": True,
                "returnByValue": True,
            },
            timeout=timeout,
        )
        if not isinstance(result, dict):
            raise self.error_cls("Runtime.evaluate returned no result")
        details = result.get("exceptionDetails")
        if details:
            exc = details.get("exception") or {}
            raise self.error_cls(
                exc.get("description") or details.get("text") or "eval failed"
            )
        inner = result.get("result") or {}
        return inner.get("value")

    def close(self) -> None:
        ws = getattr(self, "ws", None)
        if ws is not None:
            ws.close()


def select_targets(
    targets,
    *,
    target_type: str | None = "page",
    predicate=None,
    require_ws: bool = True,
) -> list[dict]:
    """Filter CDP target dicts by type, optional predicate, and WebSocket URL."""
    if not isinstance(targets, list):
        return []
    selected = []
    for item in targets:
        if not isinstance(item, dict):
            continue
        if target_type is not None and item.get("type") != target_type:
            continue
        if require_ws and not isinstance(item.get("webSocketDebuggerUrl"), str):
            continue
        if predicate is not None and not predicate(item):
            continue
        selected.append(item)
    return selected


def connect_target(
    port: int,
    *,
    predicate=None,
    target_type: str | None = "page",
    timeout: float = 8,
    http_timeout: float = 2,
    stop_event=None,
    cdp_cls: type[CDP] = CDP,
    error_cls: type[Exception] | None = None,
):
    """Connect to the first matching target on a local CDP port."""
    err_cls = cdp_cls.error_cls if error_cls is None else error_cls
    pause_until(stop_event, stopped_cls=cdp_cls.stopped_cls)
    targets = list_targets(port, timeout=http_timeout)
    if targets is None:
        raise err_cls("CDP port %s is not reachable" % port)
    pages = select_targets(
        targets, target_type=target_type, predicate=predicate, require_ws=True
    )
    deadline = time.monotonic() + timeout
    last_exc = None
    for page in pages:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        try:
            cdp = cdp_cls.connect(
                page["webSocketDebuggerUrl"],
                timeout=min(8.0, left),
                stop_event=stop_event,
            )
            return cdp, page
        except cdp_cls.stopped_cls:
            raise
        except Exception as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        raise err_cls(
            "failed to connect to CDP target on port %s: %s" % (port, last_exc)
        ) from last_exc
    raise err_cls("no matching CDP target found on port %s" % port)


def poll_with_retry(
    poll_fn,
    *,
    tries: int = 5,
    delay: float = 1.0,
    stop_event=None,
    reconnect_fn=None,
    stopped_cls: type[Exception] = CdpStopped,
):
    """Run poll_fn with up to ``tries`` attempts, optionally reconnecting after failures."""
    attempts = max(1, int(tries))
    failed = 0
    while True:
        try:
            if failed and reconnect_fn is not None:
                reconnect_fn()
            return poll_fn()
        except stopped_cls:
            raise
        except Exception:
            failed += 1
            if failed >= attempts:
                raise
        pause_until(stop_event, delay, stopped_cls=stopped_cls)


def poll_turn_lifecycle(
    poll_fn,
    check_done,
    *,
    timeout: float = 600.0,
    poll_interval: float = 1.0,
    stop_event=None,
    approval_hook=None,
    on_timeout=None,
    on_stop=None,
    stopped_cls: type[Exception] = CdpStopped,
) -> dict[str, object]:
    """Lightweight poll loop with optional non-bypassing waiting_approval hook.

    When ``approval_hook`` returns an ``ApprovalSignal``, the loop exits immediately
    with ``status == "waiting_approval"`` instead of attempting to bypass the prompt.
    """
    started = time.monotonic()
    last_state = None
    try:
        while True:
            pause_until(stop_event, 0, stopped_cls=stopped_cls)
            state = poll_fn()
            last_state = state
            if approval_hook is not None:
                signal = approval_hook(state)
                if signal is not None:
                    if not isinstance(signal, ApprovalSignal):
                        raise TypeError("approval_hook must return ApprovalSignal or None")
                    return {
                        "status": "waiting_approval",
                        "approval": signal,
                        "reason": signal.reason,
                        "message": signal.message,
                        "state": state,
                    }
            decision = check_done(state)
            if decision is not None:
                if isinstance(decision, dict):
                    return decision
                return {"status": "done", "result": decision, "state": state}
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                if on_timeout is not None:
                    on_timeout(state)
                return {"status": "timeout", "state": state}
            pause_until(
                stop_event,
                min(poll_interval, max(0.0, remaining)),
                stopped_cls=stopped_cls,
            )
    except stopped_cls:
        if on_stop is not None:
            on_stop(last_state)
        return {"status": "stopped", "state": last_state}
