#!/usr/bin/env python3
"""Minimal Chrome CDP bridge for Gemini Web (gemini.google.com). No login-state access."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _port(name, default):
    raw = os.environ.get(name) or default
    if not re.fullmatch("[0-9]{1,5}", raw) or not 1 <= int(raw) <= 65535:
        raise SystemExit("%s must be a number from 1 to 65535, not %.40r" % (name, raw))
    return int(raw)


def _nonneg_int(name, default):
    raw = os.environ.get(name)
    raw = default if raw is None or raw == "" else raw.strip()
    if not re.fullmatch("[0-9]{1,9}", raw):
        raise SystemExit("%s must be a non-negative integer, not %.40r" % (name, raw))
    return int(raw)


CDP_PORT = _port("GEMINI_CDP_PORT", "9222")
CHROME_BIN = os.environ.get("GEMINI_CHROME_BIN") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CHROME_PROFILE = os.environ.get("GEMINI_CHROME_PROFILE") or os.path.join(
    BASE_DIR, "chrome-profile"
)
GEMINI_URL = os.environ.get("GEMINI_WEB_URL") or "https://gemini.google.com/app"
BRING_TO_FRONT = (os.environ.get("GEMINI_BRING_TO_FRONT") or "").strip().lower() in (
    "1",
    "true",
    "yes",
)
SETTLE_SEC = 5
READY_SETTLE_SEC = 1.0
PASTE_SETTLE_SEC = 0.5
TURN_HARD_SEC = 600
LOAD_TIMEOUT_SEC = 30
HISTORY_SETTLE_SEC = 2
TRANSITIONAL_WAIT_SEC = 45
IMG_DL_BTN_GRACE_SEC = 8
MAX_TRANSIENT_RETRIES = 1
TRANSIENT_RETRY_DELAY_SEC = 2.0
MAX_MANAGED_TABS = _nonneg_int("GEMINI_MAX_TABS", "3")
TAB_IDLE_SEC = _nonneg_int("GEMINI_TAB_IDLE_SEC", "300")
IDLE_CLOSE_BROWSER_SEC = _nonneg_int("GEMINI_IDLE_CLOSE_BROWSER_SEC", "1800")
POLL_SEC = 1
POLL_TRIES = 5  # so many failed polls in a row end the turn
SEND_CHECK_SEC = 8
STOP_TRY_SEC = 4  # less than paihuo waits for the end of a turn
STOP_AGAIN_SEC = 0.3
WS_MAX_BYTES = 100 * 1024 * 1024  # upper bound for a single CDP WebSocket message
DEVTOOLS_ACTIVE_PORT_PATHS = (
    os.path.expanduser("~/Library/Application Support/Google/Chrome/DevToolsActivePort"),
    os.path.expanduser("~/.config/google-chrome/DevToolsActivePort"),
    os.path.join(BASE_DIR, "DevToolsActivePort"),
)
# A proxy from the environment is of no use for a port of this computer.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

GEMINI_MODELS = (
    {"id": "auto", "label": "Auto — Adapts to your needs"},
    {"id": "helium", "label": "Helium — Everyday help"},
    {"id": "neon", "label": "Neon — Deeper analysis"},
    {"id": "carbon", "label": "Carbon — Code & complex work"},
)
GEMINI_EFFORTS = (
    {"id": "low", "label": "Low — Fast and efficient"},
    {"id": "medium", "label": "Medium — Balanced depth"},
    {"id": "high", "label": "High — Extra thorough"},
)
_MODEL_ALIASES = {
    "auto": ("auto", "adapts to your needs", "自动"),
    "helium": ("helium", "everyday help", "日常帮助"),
    "neon": ("neon", "deeper analysis", "深入分析"),
    "carbon": ("carbon", "code & complex work", "code and complex work", "代码与复杂任务"),
}
_EFFORT_ALIASES = {
    "low": ("low", "fast and efficient", "低"),
    "medium": ("medium", "balanced depth", "中"),
    "high": ("high", "extra thorough", "高"),
}

REPORT_SUFFIX = "做完最后一行输出 RESULT: <一句话结论>，失败输出 RESULT: FAIL <原因>。"
_IMAGE_PROMPT_RE = re.compile(
    r"(?:"
    r"生图|出图|画图|配图|绘制"
    r"|(?:画|生成|制作|做|创作|设计)(?:一[张幅个套组份款])?[^。\n]{0,20}(?:图|图片|图像|图标|插画|插图|海报|封面|头像|壁纸|照片|写真|logo|icon)"
    r"|\b(?:generate|create|draw|make|design|render|paint|sketch)\s+(?:an?\s+|some\s+|the\s+)?(?:\w+\s+){0,5}(?:image|images|picture|pictures|photo|photos|icon|icons|logo|logos|illustration|illustrations|poster|artwork|wallpaper|drawing)\b"
    r")",
    re.IGNORECASE,
)

_LIFECYCLE_LOCK = threading.Lock()
_MANAGED_TABS = {}  # target_id -> {"url": url, "last_used": monotonic}
_OWN_CHROME_LAUNCHED = False
_LAST_ACTIVITY = None


class GeminiWebError(Exception):
    pass


class Stopped(GeminiWebError):
    """The stop_event of the turn is set."""


def _pause(stop_event, seconds=0):
    """Sleep, but raise Stopped as soon as the turn is to end."""
    if stop_event is None:
        time.sleep(seconds)
    elif stop_event.wait(seconds):
        raise Stopped("stopped")


def missing():
    """Why this bridge cannot be used on this computer, or an empty string."""
    names = ("GEMINI_CDP_PORT", "GEMINI_CDP_WS_URL")
    if os.path.exists(CHROME_BIN) or any(map(os.environ.get, names)):
        return ""
    return "Chrome not found: %s, and neither %s nor %s is set" % ((CHROME_BIN,) + names)


def _http_json(url, method="GET", timeout=3):
    req = urllib.request.Request(url, method=method)
    with OPENER.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
        return json.loads(raw) if raw.strip() else None


def _read_devtools_active_port_detail():
    denied = ""
    for path in DEVTOOLS_ACTIVE_PORT_PATHS:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                lines = [ln.strip() for ln in fh.read().splitlines() if ln.strip()]
            if len(lines) >= 2 and lines[0].isdigit():
                port = int(lines[0])
                ws_path = lines[1]
                if not ws_path.startswith("/"):
                    ws_path = "/" + ws_path
                return port, "ws://127.0.0.1:%d%s" % (port, ws_path), ""
        except PermissionError:
            if not denied:
                denied = path
            continue
        except OSError:
            continue
    return None, None, denied


def _read_devtools_active_port():
    port, ws_url, _denied = _read_devtools_active_port_detail()
    return port, ws_url


def list_targets(port=None):
    port = CDP_PORT if port is None else port
    try:
        data = _http_json("http://127.0.0.1:%s/json/list" % port, timeout=2)
    except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, list):
        return None
    return data


def get_version(port=None):
    port = CDP_PORT if port is None else port
    try:
        data = _http_json("http://127.0.0.1:%s/json/version" % port, timeout=2)
    except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _port_is_open(port):
    """Whether a program listens there. Chrome leaves its port file when it ends."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
    except (OSError, OverflowError):
        return False
    return True


def _validate_loopback_ws(url):
    parsed = urlparse(url)
    if parsed.scheme != "ws":
        raise GeminiWebError("CDP WebSocket URL must use ws:// scheme")
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise GeminiWebError("CDP WebSocket URL must target loopback host")
    return parsed


def cdp_status(port=None):
    port = CDP_PORT if port is None else port
    env_ws = (os.environ.get("GEMINI_CDP_WS_URL") or "").strip()
    if env_ws:
        _validate_loopback_ws(env_ws)
        return {"ok": True, "mode": "env_ws", "port": port, "ws_url": env_ws}
    ver = get_version(port)
    if ver:
        return {
            "ok": True,
            "mode": "http",
            "port": port,
            "browser": ver.get("Browser") or "",
            "ws_url": ver.get("webSocketDebuggerUrl") or "",
        }
    active_port, active_ws, denied = _read_devtools_active_port_detail()
    if active_port and active_ws and _port_is_open(active_port):
        return {
            "ok": True,
            "mode": "active_port",
            "port": active_port,
            "ws_url": active_ws,
        }
    out = {"ok": False, "mode": "none", "port": port, "ws_url": ""}
    if denied:
        out["permission_denied"] = denied
    return out


def child_env():
    """The environment for Chrome. paihuo puts its own function here."""
    return dict(os.environ)


def _touch_activity():
    global _LAST_ACTIVITY
    with _LIFECYCLE_LOCK:
        _LAST_ACTIVITY = time.monotonic()


def _track_tab(target_id, url=""):
    if not target_id:
        return
    now = time.monotonic()
    with _LIFECYCLE_LOCK:
        prev = _MANAGED_TABS.get(target_id) or {}
        _MANAGED_TABS[target_id] = {
            "url": url or prev.get("url") or GEMINI_URL,
            "last_used": now,
        }


def _untrack_tab(target_id):
    if not target_id:
        return
    with _LIFECYCLE_LOCK:
        _MANAGED_TABS.pop(target_id, None)


def launch_profile_chrome(
    port=None, profile_dir=None, timeout=20, stop_event=None, background=False
):
    """Launch a dedicated Chrome instance with a persistent user-data-dir (never touches default profile)."""
    global _OWN_CHROME_LAUNCHED
    port = CDP_PORT if port is None else port
    profile_dir = CHROME_PROFILE if profile_dir is None else profile_dir
    # Not cdp_status(): that would take the everyday Chrome for this one.
    if get_version(port):
        _touch_activity()
        return {"port": port, "launched": False, "mode": "http"}
    if _port_is_open(port):
        raise GeminiWebError(
            "port %s is in use, perhaps by the everyday Chrome. "
            "Set GEMINI_CDP_PORT to another port" % port
        )
    if not os.path.exists(CHROME_BIN):
        raise GeminiWebError("Chrome binary not found: %s" % CHROME_BIN)
    os.makedirs(profile_dir, mode=0o700, exist_ok=True)
    try:
        os.chmod(profile_dir, 0o700)
    except OSError:
        pass
    args = [
        "--remote-debugging-port=%s" % port,
        "--remote-debugging-address=127.0.0.1",
        "--user-data-dir=%s" % profile_dir,
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
        GEMINI_URL,
    ]
    if sys.platform == "darwin" and ".app/" in CHROME_BIN:
        app_bundle = CHROME_BIN.split(".app/", 1)[0] + ".app"
        cmd = ["open"] + (["-g"] if background else []) + ["-na", app_bundle, "--args"] + args
    else:
        cmd = [CHROME_BIN] + args
    subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=child_env(),
        start_new_session=True,  # It stays open when paihuo ends.
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        if get_version(port):
            with _LIFECYCLE_LOCK:
                _OWN_CHROME_LAUNCHED = True
            _touch_activity()
            return {"port": port, "launched": True, "mode": "http"}
        _pause(stop_event, 0.25)
    raise GeminiWebError(
        "Chrome started but debug port %s never opened. If a Chrome with the profile "
        "%s is already open, quit it and try again" % (port, profile_dir)
    )


def _open_own_chrome(port, stop_event):
    """Start the Chrome of launch_profile_chrome() if no Chrome answers.

    Not before `launch` has been used once: nobody is signed in to a new profile,
    and the user may want the everyday Chrome for this.
    """
    if os.path.isdir(CHROME_PROFILE) and not cdp_status(port)["ok"]:
        launch_profile_chrome(port, stop_event=stop_event, background=True)


class _WS(object):
    def __init__(self, url, timeout=10):
        parsed = _validate_loopback_ws(url)
        host = parsed.hostname
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        self.sock = socket.create_connection((host, port), timeout=timeout)
        try:
            self.sock.settimeout(timeout)
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            req = (
                "GET %s HTTP/1.1\r\n"
                "Host: %s:%s\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "\r\n" % (path, host, port, key)
            )
            self.sock.sendall(req.encode("ascii"))
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise GeminiWebError("CDP websocket handshake closed")
                buf += chunk
            header, rest = buf.split(b"\r\n\r\n", 1)
            if b"101" not in header.split(b"\r\n", 1)[0]:
                raise GeminiWebError("CDP websocket handshake failed")
            accept = base64.b64encode(
                hashlib.sha1(
                    (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                ).digest()
            )
            if accept not in header:
                raise GeminiWebError("CDP websocket accept mismatch")
            self._rx = bytearray(rest)
        except Exception:
            self.close()
            raise

    def send_text(self, text, timeout=30):
        self.sock.settimeout(timeout)
        payload = text.encode("utf-8")
        header = bytearray([0x81])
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

    def _read_exact(self, n):
        while len(self._rx) < n:
            chunk = self.sock.recv(max(4096, n - len(self._rx)))
            if not chunk:
                raise GeminiWebError("CDP websocket closed")
            self._rx.extend(chunk)
        out = bytes(self._rx[:n])
        del self._rx[:n]
        return out

    def wait(self, timeout):
        """Whether something to read has come within this time."""
        if not self._rx:
            self.sock.settimeout(timeout)
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                return False
            if not chunk:
                raise GeminiWebError("CDP websocket closed")
            self._rx.extend(chunk)
        return True

    def recv_text(self, timeout=None):
        if timeout is not None:
            self.sock.settimeout(timeout)
        fragments = None
        frag_size = 0
        while True:
            hdr = self._read_exact(2)
            fin = bool(hdr[0] & 0x80)
            opcode = hdr[0] & 0x0F
            masked = hdr[1] & 0x80
            n = hdr[1] & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read_exact(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read_exact(8))[0]
            if n > WS_MAX_BYTES:
                raise GeminiWebError("CDP websocket message exceeds size limit")
            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(n)
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise GeminiWebError("CDP websocket closed")
            if opcode == 0x9:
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
                if frag_size > WS_MAX_BYTES:
                    raise GeminiWebError("CDP websocket message exceeds size limit")
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", "replace")

    def _send_pong(self, payload):
        payload = payload[:125]
        header = bytearray([0x8A])
        n = len(payload)
        header.append(0x80 | n)
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class CDP(object):
    """Every call raises Stopped as soon as the stop_event is set."""

    def __init__(self, ws, session_id=None, stop_event=None):
        self.ws = ws
        self.session_id = session_id
        self.stop_event = stop_event
        self.next_id = 0

    def send(self, method, params=None, timeout=30, session_id=None):
        _pause(self.stop_event)
        self.next_id += 1
        msg_id = self.next_id
        payload = {"id": msg_id, "method": method, "params": params or {}}
        use_sid = self.session_id if session_id is None else session_id
        if use_sid:
            payload["sessionId"] = use_sid
        self.ws.send_text(json.dumps(payload), timeout)
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise GeminiWebError("%s timed out" % method)
            _pause(self.stop_event)
            if not self.ws.wait(min(remaining, 0.2)):
                continue
            raw = self.ws.recv_text(timeout=remaining)
            try:
                msg = json.loads(raw)
            except (ValueError, json.JSONDecodeError):
                continue
            if msg.get("id") != msg_id:
                continue
            if "error" in msg:
                err = msg.get("error") or {}
                raise GeminiWebError(err.get("message") or str(err))
            return msg.get("result")

    def eval(self, expression, timeout=30):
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
            raise GeminiWebError("Runtime.evaluate returned no result")
        details = result.get("exceptionDetails")
        if details:
            exc = details.get("exception") or {}
            raise GeminiWebError(exc.get("description") or details.get("text") or "eval failed")
        inner = result.get("result") or {}
        return inner.get("value")

    def close(self):
        self.ws.close()


def _create_tab_http(port, url):
    encoded = urllib.parse.quote(url, safe="")
    for method in ("PUT", "GET"):
        try:
            data = _http_json("http://127.0.0.1:%s/json/new?%s" % (port, encoded), method=method, timeout=5)
            if isinstance(data, dict) and data.get("webSocketDebuggerUrl"):
                return data
        except Exception:
            continue
    return None


def _browser_ws_for_port(port):
    st = cdp_status(port)
    if not st.get("ok"):
        return st, ""
    ws_url = (st.get("ws_url") or "").strip()
    return st, ws_url


def _create_tab_background(port, url, browser_ws=None, stop_event=None):
    """Open a new tab in the background via browser-level CDP without stealing OS focus."""
    ws_url = (browser_ws or "").strip()
    if not ws_url:
        ver = get_version(port) or {}
        ws_url = (ver.get("webSocketDebuggerUrl") or "").strip()
    if ws_url:
        bcdp = None
        try:
            bcdp = CDP(_WS(ws_url), stop_event=stop_event)
            created = bcdp.send(
                "Target.createTarget",
                {"url": url, "background": True},
                timeout=10,
                session_id="",
            ) or {}
            tid = created.get("targetId")
            if tid:
                deadline = time.time() + 3.0
                while time.time() < deadline:
                    for t in list_targets(port) or []:
                        if isinstance(t, dict) and t.get("id") == tid and t.get("webSocketDebuggerUrl"):
                            return t
                    _pause(stop_event, 0.15)
                # Target was already created; do not fall back to _create_tab_http.
                return {"id": tid, "_pre_created": True}
        except Stopped:
            raise
        except Exception:
            pass
        finally:
            if bcdp is not None:
                bcdp.close()
    return _create_tab_http(port, url)


def _prepare_page_session(cdp):
    try:
        cdp.send("Page.enable", timeout=5)
    except Exception:
        pass
    try:
        cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=5)
    except Exception:
        pass
    if BRING_TO_FRONT:
        try:
            cdp.send("Page.bringToFront", timeout=5)
        except Exception:
            pass


def _list_pages_for_status(st):
    if st.get("mode") == "http":
        targets = list_targets(st["port"]) or []
        return [t for t in targets if isinstance(t, dict) and t.get("type") == "page"], "id"
    ws_url = (st.get("ws_url") or "").strip()
    if not ws_url:
        return [], "targetId"
    bcdp = None
    try:
        bcdp = CDP(_WS(ws_url, timeout=3))
        infos = (bcdp.send("Target.getTargets", timeout=5, session_id="") or {}).get("targetInfos") or []
        return [t for t in infos if isinstance(t, dict) and t.get("type") == "page"], "targetId"
    except Exception:
        return [], "targetId"
    finally:
        if bcdp is not None:
            bcdp.close()


def close_tab(target_id=None, tab_url=None, port=None, force=False, timeout=3):
    """Close a managed Gemini tab safely; refuse to close tabs the user navigated away."""
    if not target_id and not tab_url:
        return False
    port = CDP_PORT if port is None else port
    st, ws_url = _browser_ws_for_port(port)
    if not st.get("ok"):
        _untrack_tab(target_id)
        return False
    pages, id_key = _list_pages_for_status(st)
    chosen = None
    if target_id:
        chosen = next((p for p in pages if p.get(id_key) == target_id), None)
    if chosen is None and tab_url and _conversation(tab_url):
        chosen = next((p for p in pages if p.get("url") == tab_url), None)
    if chosen is None:
        _untrack_tab(target_id)
        return False
    real_id = chosen.get(id_key) or ""
    actual_url = chosen.get("url") or ""
    if not force and tab_url and not _shows(actual_url, tab_url):
        _untrack_tab(real_id)
        _untrack_tab(target_id)
        return False
    bcdp = None
    try:
        if ws_url:
            bcdp = CDP(_WS(ws_url, timeout=timeout))
            if len(pages) <= 1:
                try:
                    bcdp.send(
                        "Target.createTarget",
                        {"url": "about:blank", "background": True},
                        timeout=timeout,
                        session_id="",
                    )
                except Exception:
                    pass
            bcdp.send(
                "Target.closeTarget",
                {"targetId": real_id},
                timeout=timeout,
                session_id="",
            )
            _untrack_tab(real_id)
            _untrack_tab(target_id)
            return True
        if st.get("mode") == "http":
            if len(pages) <= 1:
                _create_tab_http(st["port"], "about:blank")
            req = urllib.request.Request(
                "http://127.0.0.1:%s/json/close/%s"
                % (st["port"], urllib.parse.quote(real_id, safe="")),
                method="GET",
            )
            with OPENER.open(req, timeout=timeout):
                pass
            _untrack_tab(real_id)
            _untrack_tab(target_id)
            return True
    except Exception:
        return False
    finally:
        if bcdp is not None:
            bcdp.close()
    return False


def prune_managed_tabs(port=None, keep_target_id=None, idle_only=False):
    """Close idle managed tabs and enforce MAX_MANAGED_TABS (LRU). Never touches user tabs."""
    port = CDP_PORT if port is None else port
    with _LIFECYCLE_LOCK:
        tracked = {tid: dict(meta) for tid, meta in _MANAGED_TABS.items()}
    if not tracked:
        return 0
    st = cdp_status(port)
    if not st.get("ok"):
        with _LIFECYCLE_LOCK:
            _MANAGED_TABS.clear()
        return 0
    pages, id_key = _list_pages_for_status(st)
    live_ids = {p.get(id_key): (p.get("url") or "") for p in pages if p.get(id_key)}
    with _LIFECYCLE_LOCK:
        for tid in list(_MANAGED_TABS):
            if tid not in live_ids:
                _MANAGED_TABS.pop(tid, None)
        tracked = {tid: dict(meta) for tid, meta in _MANAGED_TABS.items()}
    if not tracked:
        return 0

    closed = 0
    now = time.monotonic()
    # 1. Close tabs idle longer than TAB_IDLE_SEC
    if TAB_IDLE_SEC > 0:
        for tid, meta in list(tracked.items()):
            if tid == keep_target_id:
                continue
            if (now - float(meta.get("last_used") or 0.0)) >= TAB_IDLE_SEC:
                if close_tab(target_id=tid, tab_url=meta.get("url"), port=port):
                    closed += 1
                    tracked.pop(tid, None)

    if idle_only:
        return closed

    # 2. Enforce MAX_MANAGED_TABS LRU cap
    if MAX_MANAGED_TABS == 0:
        for tid, meta in list(tracked.items()):
            if tid == keep_target_id:
                continue
            if close_tab(target_id=tid, tab_url=meta.get("url"), port=port):
                closed += 1
                tracked.pop(tid, None)
    elif len(tracked) > MAX_MANAGED_TABS:
        ordered = sorted(tracked.items(), key=lambda kv: float(kv[1].get("last_used") or 0.0))
        excess = len(ordered) - MAX_MANAGED_TABS
        for tid, meta in ordered:
            if excess <= 0:
                break
            if tid == keep_target_id:
                continue
            if close_tab(target_id=tid, tab_url=meta.get("url"), port=port):
                closed += 1
                excess -= 1
    return closed


def _is_own_profile_chrome(port=None):
    """True only when port serves HTTP CDP and belongs to CHROME_PROFILE."""
    port = CDP_PORT if port is None else port
    st = cdp_status(port)
    if not st.get("ok") or st.get("mode") != "http":
        return False
    with _LIFECYCLE_LOCK:
        launched = _OWN_CHROME_LAUNCHED
    if launched:
        return True
    if os.name != "posix" or not os.path.isdir(CHROME_PROFILE):
        return False
    profile_arg = "--user-data-dir=" + os.path.abspath(CHROME_PROFILE)
    raw_profile_arg = "--user-data-dir=" + CHROME_PROFILE
    port_arg = "--remote-debugging-port=%s" % port
    try:
        out = subprocess.check_output(
            ["ps", "-ax", "-o", "args="],
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).decode("utf-8", "replace")
    except Exception:
        return False
    for line in out.splitlines():
        if port_arg in line and (profile_arg in line or raw_profile_arg in line):
            return True
    return False


def close_own_browser(port=None):
    """Gracefully close the dedicated profile Chrome via Browser.close (never everyday Chrome)."""
    global _OWN_CHROME_LAUNCHED
    port = CDP_PORT if port is None else port
    if not _is_own_profile_chrome(port):
        return False
    st, ws_url = _browser_ws_for_port(port)
    if not st.get("ok") or not ws_url:
        return False
    bcdp = None
    try:
        bcdp = CDP(_WS(ws_url, timeout=5))
        bcdp.send("Browser.close", timeout=5, session_id="")
    except Exception:
        # Chrome may close the socket immediately upon receiving Browser.close.
        pass
    finally:
        if bcdp is not None:
            bcdp.close()
    with _LIFECYCLE_LOCK:
        _MANAGED_TABS.clear()
        _OWN_CHROME_LAUNCHED = False
    return True


def reap_idle(port=None, busy=False):
    """Prune idle managed tabs and optionally close idle dedicated Chrome."""
    if busy:
        return {"closed_tabs": 0, "closed_browser": False}
    port = CDP_PORT if port is None else port
    closed_tabs = prune_managed_tabs(port=port, idle_only=True)
    closed_browser = False
    with _LIFECYCLE_LOCK:
        last_act = _LAST_ACTIVITY
    if (
        IDLE_CLOSE_BROWSER_SEC > 0
        and last_act is not None
        and (time.monotonic() - last_act) >= IDLE_CLOSE_BROWSER_SEC
    ):
        closed_browser = close_own_browser(port=port)
    return {"closed_tabs": closed_tabs, "closed_browser": closed_browser}


def _on_gemini(url):
    return urlparse(url or "").netloc == urlparse(GEMINI_URL).netloc


def _conversation(url):
    """Its path without the number of the account (/u/1). Empty for the start page."""
    path, start = (
        re.sub(r"^/u/\d+(?=/)", "", urlparse(item or "").path).rstrip("/")
        for item in (url, GEMINI_URL)
    )
    return "" if path in (start, "/app") else path  # The bare host leads to /app.


def _shows(url, tab_url):
    """Whether a tab at this address still shows the conversation of tab_url.

    As long as that is the start page, any page of Gemini may be the conversation.
    """
    chat = _conversation(tab_url)
    return _on_gemini(url) and (not chat or _conversation(url) == chat)


def _still(url, tab_url):
    """The address, but an error if the user has opened something else there."""
    if not _shows(url, tab_url):
        raise GeminiWebError("the Gemini tab shows another site or conversation now")
    return url


def _find_tab(pages, id_key, target_id, tab_url):
    """The tab of this conversation. Any other one may hold the user's own work."""
    for page in pages:
        if target_id and page.get(id_key) == target_id and _shows(page.get("url"), tab_url):
            return page
    # The bare start page is no conversation, so its address identifies no tab.
    if _conversation(tab_url):
        for page in pages:
            if page.get("url") == tab_url:
                return page
    return None


def _url_to_open(target_id, tab_url, create_new):
    if target_id and not tab_url and not create_new:
        raise GeminiWebError("the Gemini tab of this conversation is gone")
    return tab_url or GEMINI_URL


def connect_tab(target_id=None, tab_url=None, create_new=False, port=None, stop_event=None):
    """Connect to the tab of a conversation, or open one, via HTTP or browser WS."""
    if tab_url and not _on_gemini(tab_url):
        raise GeminiWebError("tab URL must be on %s" % urlparse(GEMINI_URL).netloc)
    port = CDP_PORT if port is None else port
    st = cdp_status(port)
    if not st.get("ok"):
        if st.get("permission_denied"):
            raise GeminiWebError(
                "Permission denied reading %s. Grant macOS permission or copy it to %s"
                % (st["permission_denied"], os.path.join(BASE_DIR, "DevToolsActivePort"))
            )
        raise GeminiWebError(
            "Chrome debug port %s not reachable. Enable chrome://inspect/#remote-debugging "
            "or run: python3 gemini_web.py launch" % port
        )

    # Path A: HTTP /json/list available (classic --remote-debugging-port)
    pre_created_id = None
    if st.get("mode") == "http":
        targets = list_targets(st["port"]) or []
        pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page"]
        chosen = _find_tab(pages, "id", target_id, tab_url)
        if chosen is None:
            open_url = _url_to_open(target_id, tab_url, create_new)
            chosen = _create_tab_background(
                st["port"],
                open_url,
                browser_ws=st.get("ws_url"),
                stop_event=stop_event,
            )
            if chosen and chosen.get("_pre_created"):
                pre_created_id = chosen.get("id")
        if chosen and chosen.get("webSocketDebuggerUrl"):
            cdp = CDP(_WS(chosen["webSocketDebuggerUrl"]), stop_event=stop_event)
            _prepare_page_session(cdp)
            return cdp, chosen.get("id") or ""

    # Path B: Browser-level WebSocket (Chrome 144+ DevToolsActivePort or /json/version WS)
    browser_ws = st.get("ws_url")
    if not browser_ws:
        raise GeminiWebError("Chrome debug port reachable, but no WebSocket URL available")
    cdp = CDP(_WS(browser_ws), stop_event=stop_event)
    try:
        chosen_id = pre_created_id
        if not chosen_id:
            infos = (cdp.send("Target.getTargets", timeout=10, session_id="") or {}).get("targetInfos") or []
            pages = [t for t in infos if isinstance(t, dict) and t.get("type") == "page"]
            chosen = _find_tab(pages, "targetId", target_id, tab_url) or {}
            chosen_id = chosen.get("targetId")
        if not chosen_id:
            open_url = _url_to_open(target_id, tab_url, create_new)
            created = cdp.send(
                "Target.createTarget",
                {"url": open_url, "background": True},
                timeout=10,
                session_id="",
            ) or {}
            chosen_id = created.get("targetId")
        if not chosen_id:
            raise GeminiWebError("Failed to open Gemini tab in Chrome")
        attached = cdp.send(
            "Target.attachToTarget",
            {"targetId": chosen_id, "flatten": True},
            timeout=10,
            session_id="",
        ) or {}
        sid = attached.get("sessionId")
        if not sid:
            raise GeminiWebError("Failed to attach to Gemini tab")
        cdp.session_id = sid
        _prepare_page_session(cdp)
        return cdp, chosen_id
    except Exception:
        cdp.close()
        raise


def _reconnect(cdp, target_id, port):
    """Connect to the same tab again."""
    fresh, _target_id = connect_tab(
        target_id=target_id, port=port, stop_event=cdp.stop_event
    )
    cdp.close()
    cdp.ws, cdp.session_id = fresh.ws, fresh.session_id


def _dismiss_popups(cdp):
    """Best-effort close of occasional acknowledgement dialogs."""
    try:
        clicked = cdp.eval(
            r"""(() => {
              const labelRe = /^(Acknowledge|Got it|Accept|知道了|同意|好的)$/i;
              const containers = document.querySelectorAll('[role="dialog"], mat-dialog-container, .cdk-overlay-pane');
              for (const box of containers) {
                if (box.offsetParent === null) continue;
                for (const b of box.querySelectorAll("button")) {
                  if (b.offsetParent === null || b.disabled) continue;
                  const txt = ((b.innerText || "").trim() || (b.getAttribute("aria-label") || "").trim());
                  if (labelRe.test(txt)) {
                    b.click();
                    return txt;
                  }
                }
              }
              return null;
            })()""",
            timeout=5,
        )
        if clicked:
            _pause(cdp.stop_event, 0.5)
    except Stopped:
        raise
    except Exception:
        pass


def _wait_ready(cdp):
    deadline = time.time() + LOAD_TIMEOUT_SEC
    while time.time() < deadline:
        st = cdp.eval(
            r"""(() => {
              const href = location.href || "";
              if (href.includes("accounts.google.com")) return { state: "login", href };
              const ed = document.querySelector(
                'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
              );
              const nudge = document.querySelector("sign-in-nudge");
              const loginLink = document.querySelector('a[href*="accounts.google.com/ServiceLogin"]');
              if (ed) {
                if (nudge || loginLink) return { state: "signed_out", href };
                return { state: "ready", href };
              }
              return { state: "loading", href };
            })()""",
            timeout=10,
        )
        if isinstance(st, dict):
            state = st.get("state")
            if state == "ready" and _on_gemini(st.get("href")):
                if READY_SETTLE_SEC > 0:
                    _pause(cdp.stop_event, READY_SETTLE_SEC)
                _dismiss_popups(cdp)
                return st.get("href") or GEMINI_URL
            if state in ("login", "signed_out"):
                raise GeminiWebError(
                    "Gemini web is not signed in in Chrome (%s). Please sign in to gemini.google.com in Chrome."
                    % (st.get("href") or "")
                )
        _pause(cdp.stop_event, 0.4)
    raise GeminiWebError("Timed out waiting for Gemini web editor to load")


def _snapshot_responses(cdp):
    return cdp.eval(
        r"""(() => {
          const nodes = [...document.querySelectorAll("model-response")];
          const dlDirectSel = [
            'button[aria-label*="Download full size"]',
            'button[aria-label*="下载完整尺寸"]',
            'button[aria-label*="下载原图"]',
            'button[data-test-id*="download-generated-image"]'
          ].join(", ");
          const dlOverflowSel = [
            'generated-image-overflow-menu button',
            'generated-image button[aria-label*="More options"]',
            'generated-image button[aria-label*="更多"]'
          ].join(", ");
          const imgContainerSel = "generated-image, single-image, image-generation-loader, .image-placeholder";
          const loaderSel = "image-generation-loader, .image-placeholder, .shimmer, mat-spinner, [aria-busy=\"true\"]";
          const stripSel = "generated-image, single-image, edit-button, generated-image-overflow-menu, model-thoughts, .thoughts-container, thinking-overlay";
          const extractCleanText = (root) => {
            if (!root) return "";
            const clone = root.cloneNode(true);
            for (const bad of clone.querySelectorAll(stripSel)) {
              bad.remove();
            }
            const lines = [];
            const blockTags = new Set(["P", "DIV", "LI", "H1", "H2", "H3", "H4", "H5", "H6", "PRE", "BLOCKQUOTE", "TR"]);
            const walk = (node) => {
              if (node.nodeType === 3) {
                lines.push(node.nodeValue || "");
                return;
              }
              if (node.nodeType !== 1) return;
              const tag = node.tagName;
              if (tag === "BR") {
                lines.push("\n");
                return;
              }
              const isBlock = blockTags.has(tag);
              if (isBlock && lines.length && !lines[lines.length - 1].endsWith("\n")) {
                lines.push("\n");
              }
              for (const child of node.childNodes) {
                walk(child);
              }
              if (isBlock && lines.length && !lines[lines.length - 1].endsWith("\n")) {
                lines.push("\n");
              }
            };
            walk(clone);
            return lines.join("").replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
          };
          const extractNode = (el) => {
            const md = el.querySelector("message-content .markdown, .markdown, message-content, .model-response-text");
            let text = "";
            if (md) {
              if (md.querySelector(stripSel)) {
                text = extractCleanText(md);
              } else {
                text = (md.innerText || "").trim();
              }
            } else {
              text = extractCleanText(el);
            }
            const imgBoxSel = "generated-image, single-image, .generated-image, .image-container, response-element";
            const imgEls = [...el.querySelectorAll("img")];
            let imagesLoading = false;
            let loadedValidCount = 0;
            const imgs = [];
            for (const img of imgEls) {
              const src = img.currentSrc || img.getAttribute("src") || img.src || "";
              if (!src) continue;
              const lower = src.toLowerCase();
              const isDataImg = lower.startsWith("data:image/") && !lower.startsWith("data:image/svg+xml");
              const isHttp = lower.startsWith("http://") || lower.startsWith("https://");
              const isBlob = lower.startsWith("blob:");
              if (!isHttp && !isDataImg && !isBlob) continue;
              const inBox = !!img.closest(imgBoxSel);
              let isGoogleHost = false;
              if (isHttp) {
                try {
                  const host = new URL(src, location.href).hostname.toLowerCase();
                  isGoogleHost = host === "googleusercontent.com" || host.endsWith(".googleusercontent.com");
                } catch (_err) {
                  isGoogleHost = false;
                }
              }
              const isGoogleImg = isGoogleHost || isBlob;
              if (!img.complete) {
                if (inBox || isGoogleImg) imagesLoading = true;
                continue;
              }
              const rect = img.getBoundingClientRect ? img.getBoundingClientRect() : { width: 0, height: 0 };
              const w = img.naturalWidth || img.width || rect.width || 0;
              const h = img.naturalHeight || img.height || rect.height || 0;
              if (w >= 128 && (h === 0 || h >= 64)) {
                loadedValidCount += 1;
                imgs.push(src);
              } else if (inBox && w >= 64) {
                imgs.push(src);
              }
            }
            const hasImageContainer = !!el.querySelector(imgContainerSel);
            const hasVisibleLoader = [...el.querySelectorAll(loaderSel)].some((node) => {
              if (node.getAttribute && node.getAttribute("aria-busy") === "true" && loadedValidCount > 0) return false;
              return node.offsetParent !== null;
            });
            if ((hasImageContainer && loadedValidCount === 0) || (hasVisibleLoader && loadedValidCount === 0)) {
              imagesLoading = true;
            }
            let downloadButtons = 0;
            const seenBtns = new Set();
            for (const b of el.querySelectorAll(dlDirectSel + ", " + dlOverflowSel)) {
              if (b.offsetParent !== null && !seenBtns.has(b)) {
                seenBtns.add(b);
                downloadButtons += 1;
              }
            }
            return {
              text,
              images: [...new Set(imgs)],
              imagesLoading,
              hasImageContainer,
              downloadButtons,
            };
          };
          const stopBtn = document.querySelector(
            'button[aria-label*="停止"], button[aria-label*="Stop"], button.stop-button, button[mattooltip*="停止"], button[mattooltip*="Stop"]'
          );
          const busyEl = document.querySelector(
            'mat-progress-bar, [aria-busy="true"], .loading-indicator, model-response .loading'
          );
          const ed = document.querySelector(
            'rich-textarea .ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
          );
          return {
            url: location.href || "",
            count: nodes.length,
            responses: nodes.map(extractNode),
            stopVisible: !!(stopBtn && stopBtn.offsetParent !== null),
            busy: !!(stopBtn && stopBtn.offsetParent !== null) || !!(busyEl && busyEl.offsetParent !== null),
            editorText: ed ? (ed.innerText || "").trim() : "",
          };
        })()""",
        timeout=15,
    )


def _poll(cdp, target_id, port):
    """A snapshot. The page may reload: only errors in a row are the end."""
    failed = 0
    while True:
        try:
            if failed:
                _reconnect(cdp, target_id, port)
            snap = _snapshot_responses(cdp)
            if isinstance(snap, dict):
                return snap
            raise GeminiWebError("the Gemini page returned nothing")
        except Stopped:
            raise
        except Exception:
            failed += 1
            if failed >= POLL_TRIES:
                raise
        _pause(cdp.stop_event, POLL_SEC)


def _history(cdp, conversation, reopened):
    """A snapshot with all earlier answers, before the prompt.

    A conversation that was opened again has its editor first and its messages
    later. An earlier answer that comes after the prompt would pass for the new one.
    In the tab that was open all the time, a stop may have left no answer.
    """
    deadline = time.time() + LOAD_TIMEOUT_SEC
    count, since = -1, 0.0
    while True:
        snap = _snapshot_responses(cdp) or {}
        found = int(snap.get("count") or 0)
        if not conversation:
            return snap
        if found != count or snap.get("busy"):
            count, since = found, time.time()
        elif (count or not reopened) and time.time() - since >= HISTORY_SETTLE_SEC:
            return snap
        if time.time() >= deadline:
            break
        _pause(cdp.stop_event, 0.3)
    if snap.get("busy"):
        raise GeminiWebError("Gemini is still at work on an earlier message")
    raise GeminiWebError("the earlier messages of the conversation did not load")


def _editor_text(cdp):
    return cdp.eval(
        r"""(() => {
          const ed = document.querySelector(
            'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
          );
          return ed ? (ed.innerText || "").trim() : "";
        })()""",
        timeout=10,
    )


def _type_prompt(cdp, prompt):
    found = cdp.eval(
        r"""(() => {
          const ed = document.querySelector(
            'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
          );
          if (!ed) return false;
          ed.scrollIntoView({ block: "center" });
          ed.focus();
          if ((ed.innerText || "").trim()) {
            document.execCommand("selectAll", false, null);
            document.execCommand("delete", false, null);
          }
          return true;
        })()""",
        timeout=10,
    )
    if not found:
        raise GeminiWebError("Gemini editor not found")

    # Prefer synthetic ClipboardEvent paste (matches manual paste on Quill editor),
    # then fall back to CDP Input.insertText and execCommand if needed.
    cdp.eval(
        r"""((txt) => {
          const ed = document.querySelector(
            'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
          );
          if (ed) {
            ed.focus();
            const dt = new DataTransfer();
            dt.setData("text/plain", txt);
            ed.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
          }
        })(%s)"""
        % json.dumps(prompt),
        timeout=10,
    )
    if PASTE_SETTLE_SEC > 0:
        _pause(cdp.stop_event, PASTE_SETTLE_SEC)

    # Verify text is in editor; fallback to CDP Input.insertText / execCommand if empty
    if not _editor_text(cdp):
        cdp.send("Input.insertText", {"text": prompt}, timeout=15)
        if PASTE_SETTLE_SEC > 0:
            _pause(cdp.stop_event, min(0.35, PASTE_SETTLE_SEC))
    if not _editor_text(cdp):
        cdp.eval(
            r"""((txt) => {
              const ed = document.querySelector(
                'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
              );
              if (ed) {
                ed.focus();
                document.execCommand("insertText", false, txt);
              }
            })(%s)"""
            % json.dumps(prompt),
            timeout=10,
        )
        if PASTE_SETTLE_SEC > 0:
            _pause(cdp.stop_event, min(0.3, PASTE_SETTLE_SEC))
        if not _editor_text(cdp):
            raise GeminiWebError("the prompt could not be typed into the editor")


def _submit_prompt(cdp, before_count, target_id, port):
    # Prefer pressing Enter in the focused editor (avoids synthetic mouse-click BotGuard issues)
    cdp.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "text": "\r", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
    cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})

    # Wait briefly to confirm submission took effect; fallback to clicking send button once if still in editor
    fallback_tried = False
    deadline = time.time() + SEND_CHECK_SEC
    while time.time() < deadline:
        snap = _poll(cdp, target_id, port)
        if int(snap.get("count") or 0) > before_count or snap.get("busy") or not snap.get("editorText"):
            return
        if not fallback_tried and (deadline - time.time()) <= (SEND_CHECK_SEC / 2.0):
            fallback_tried = True
            cdp.eval(
                r"""(() => {
                  const b = document.querySelector(
                    'button.send-button, button[aria-label*="发送"], button[aria-label*="Send"], button[mattooltip*="发送"], button[mattooltip*="Send"]'
                  );
                  if (b && !b.disabled) b.click();
                })()""",
                timeout=10,
            )
        _pause(cdp.stop_event, 0.3)
    raise GeminiWebError("the prompt was not sent: it is still in the editor")


def _strip_report_suffix(prompt):
    if not isinstance(prompt, str):
        return prompt
    stripped = prompt.rstrip()
    if stripped.endswith(REPORT_SUFFIX):
        return stripped[: -len(REPORT_SUFFIX)].rstrip()
    return prompt


def is_image_prompt(prompt):
    if not isinstance(prompt, str):
        return False
    return bool(_IMAGE_PROMPT_RE.search(_strip_report_suffix(prompt)))


def strip_report_suffix_for_image(prompt):
    if not isinstance(prompt, str):
        return prompt
    if is_image_prompt(prompt):
        return _strip_report_suffix(prompt)
    return prompt


def extract_result(text):
    found = None
    if not isinstance(text, str):
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("RESULT:"):
            found = stripped[7:].strip()
    return found


_IMAGE_HELPER = None
_IMAGE_HELPER_CHECKED = False


def _load_image_helper():
    """Load sibling gemini_web_images.py if present; return None otherwise."""
    global _IMAGE_HELPER, _IMAGE_HELPER_CHECKED
    if _IMAGE_HELPER_CHECKED:
        return _IMAGE_HELPER
    _IMAGE_HELPER_CHECKED = True
    try:
        path = os.path.join(BASE_DIR, "gemini_web_images.py")
        if not os.path.lexists(path):
            return None
        if not os.path.isfile(path):
            raise OSError("gemini_web_images.py is not a regular file")
        spec = importlib.util.spec_from_file_location("gemini_web_images_helper", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except (Exception, SystemExit) as exc:
        sys.stderr.write("gemini_web_images.py is not used: %s\n" % exc)
        return None
    _IMAGE_HELPER = module
    return module


def default_image_dir():
    custom = (os.environ.get("GEMINI_IMAGES_DIR") or "").strip()
    if custom:
        return os.path.abspath(os.path.expanduser(custom))
    return os.path.join(BASE_DIR, "logs", "images")


def _format_reply(resp):
    text = (resp.get("text") or "").strip()
    imgs = [u for u in (resp.get("images") or []) if isinstance(u, str) and u]
    if imgs:
        extra = "\n".join("![generated](%s)" % u for u in imgs if u not in text)
        if extra:
            text = (text + "\n\n" + extra).strip() if text else extra
    return text, imgs


def _apply_downloaded_images(resps, downloaded, errors):
    """Rebuild response markdown replacing downloaded URLs with local paths."""
    url_to_path = {
        item["url"]: item["path"]
        for item in (downloaded or [])
        if isinstance(item, dict) and item.get("url") and item.get("path")
    }
    url_to_err = {
        item["url"]: item.get("error") or "download failed"
        for item in (errors or [])
        if isinstance(item, dict) and item.get("url")
    }
    parts = []
    for resp in resps or []:
        text = (resp.get("text") or "").strip()
        imgs = [u for u in (resp.get("images") or []) if isinstance(u, str) and u]
        extras = []
        for u in imgs:
            local = url_to_path.get(u)
            if local:
                if u in text:
                    text = text.replace(u, local)
                elif local not in text:
                    extras.append("![generated](%s)" % local)
            else:
                err = url_to_err.get(u)
                if u.lower().startswith("data:"):
                    if err:
                        extras.append("[image download failed: %s]" % err)
                else:
                    if u not in text:
                        extras.append("![generated](%s)" % u)
                    if err:
                        extras.append("[image download failed: %s]" % err)
        if extras:
            extra_block = "\n".join(extras)
            text = (text + "\n\n" + extra_block).strip() if text else extra_block
        if text:
            parts.append(text)
    return "\n\n".join(parts).strip()


def _result_with_files(text, files):
    extracted = extract_result(text)
    clean_files = [p for p in (files or []) if isinstance(p, str) and p]
    if not clean_files:
        return extracted
    if extracted is None:
        return ", ".join(clean_files)
    missing = [p for p in clean_files if p not in extracted]
    if missing:
        return "%s | %s" % (extracted, ", ".join(missing))
    return extracted


def _click_stop_button(cdp, tab_url, timeout):
    """False if there is none, or if the tab shows something else by now."""
    return bool(
        cdp.eval(
            "location.host === %s && location.pathname.endsWith(%s) && "
            % (json.dumps(urlparse(GEMINI_URL).netloc), json.dumps(_conversation(tab_url)))
            + r"""(() => {
              const b = document.querySelector(
                'button[aria-label*="停止"], button[aria-label*="Stop"], button.stop-button, button[mattooltip*="停止"], button[mattooltip*="Stop"]'
              );
              if (b && b.offsetParent !== null) { b.click(); return true; }
              return false;
            })()""",
            timeout=timeout,
        )
    )


def _stop_answer(cdp, target_id, tab_url, port):
    """Press the stop button until it is gone, for a few seconds at most.

    It takes a moment until the page shows it after a prompt was sent.
    """
    cdp.stop_event = None
    deadline = time.time() + STOP_TRY_SEC
    pressed, quiet, lost = False, 0, False
    while quiet < (2 if pressed else 7) and time.time() < deadline:
        try:
            if lost:
                _reconnect(cdp, target_id, port)
            busy = _click_stop_button(cdp, tab_url, max(0.1, deadline - time.time()))
            lost = False
        except Exception:
            busy, lost = False, True
        pressed = pressed or busy
        quiet = 0 if busy else quiet + 1
        time.sleep(STOP_AGAIN_SEC)


def _alias_tokens(value, alias_map):
    raw = " ".join(str(value or "").split()).strip()
    if not raw:
        return ()
    low = raw.lower()
    for canonical, aliases in alias_map.items():
        if low == canonical or low in aliases:
            return tuple(dict.fromkeys((canonical,) + aliases))
    return (low,)


def _normalize_option_id(value, alias_map):
    raw = " ".join(str(value or "").split()).strip()
    if not raw:
        return ""
    low = raw.lower()
    for canonical, aliases in alias_map.items():
        if low == canonical or low in aliases:
            return canonical
    return raw


def _match_menu_item(items, tokens):
    for item in items or []:
        text = (item.get("text") or "").strip().lower()
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        for tok in tokens:
            if tok in lines or tok == text:
                return item
    for item in items or []:
        text = (item.get("text") or "").strip().lower()
        for tok in tokens:
            if tok and re.search(r"(?<![a-z0-9])" + re.escape(tok) + r"(?![a-z0-9])", text):
                return item
    return None


def _close_overlays(cdp):
    saved_stop = getattr(cdp, "stop_event", None)
    try:
        cdp.stop_event = None
        for _ in range(2):
            cdp.send(
                "Input.dispatchKeyEvent",
                {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27},
                timeout=3,
            )
            cdp.send(
                "Input.dispatchKeyEvent",
                {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27},
                timeout=3,
            )
            time.sleep(0.15)
    except Exception:
        pass
    finally:
        cdp.stop_event = saved_stop


def _read_mode_menu(cdp):
    return cdp.eval(
        r"""(() => {
          const btn = document.querySelector('button[data-test-id="bard-mode-menu-button"], bard-mode-switcher button');
          const panes = [...document.querySelectorAll('.cdk-overlay-pane')];
          const primaryPane = panes.find(p => p.querySelector('[role="menuitemradio"]')) || null;
          if (!primaryPane) {
            return { open: false, btnText: btn ? (btn.innerText || "").trim() : "", models: [], hasThinking: false, thinkingDisabled: false };
          }
          const models = [...primaryPane.querySelectorAll('[role="menuitemradio"]')].map((el, idx) => ({
            idx,
            text: (el.innerText || "").trim(),
            checked: el.getAttribute("aria-checked") === "true",
            disabled: !!el.disabled || el.getAttribute("aria-disabled") === "true",
            testid: el.getAttribute("data-test-id") || "",
            locked: !!el.querySelector('mat-icon[fonticon="lock"], mat-icon[data-mat-icon-name="lock"]')
              || /upsell_/i.test(el.getAttribute("data-test-id") || "")
              || /lock/i.test((el.querySelector("mat-icon")?.getAttribute("fonticon") || "")),
          }));
          const tl = [...primaryPane.querySelectorAll('[role="menuitem"], button')].find(
            el => /thinking level|思考/i.test((el.innerText || "").trim())
          );
          return {
            open: true,
            btnText: btn ? (btn.innerText || "").trim() : "",
            models,
            hasThinking: !!tl,
            thinkingDisabled: tl ? (!!tl.disabled || tl.getAttribute("aria-disabled") === "true") : false,
          };
        })()""",
        timeout=10,
    )


def _open_mode_menu(cdp):
    opened = cdp.eval(
        r"""(() => {
          const btn = document.querySelector('button[data-test-id="bard-mode-menu-button"], bard-mode-switcher button');
          if (!btn) return false;
          btn.click();
          return true;
        })()""",
        timeout=10,
    )
    if not opened:
        raise GeminiWebError("Gemini mode picker button not found")
    _pause(cdp.stop_event, 0.4)
    return _read_mode_menu(cdp) or {}


def _select_model_and_effort(cdp, model=None, effort=None):
    """Select Gemini Web model and/or Thinking level via mode picker overlay."""
    want_model = (model or "").strip() if isinstance(model, str) else ""
    want_effort = (effort or "").strip() if isinstance(effort, str) else ""
    if not want_model and not want_effort:
        return {}

    deadline = time.time() + 20.0
    found_btn = False
    while time.time() < deadline:
        has_btn = cdp.eval(
            '!!document.querySelector(\'button[data-test-id="bard-mode-menu-button"], bard-mode-switcher button\')',
            timeout=5,
        )
        if has_btn:
            found_btn = True
            break
        _pause(cdp.stop_event, 0.3)
    if not found_btn:
        raise GeminiWebError("Gemini mode picker button not found")

    selected = {}
    try:
        menu = _open_mode_menu(cdp)
        if not menu.get("open"):
            raise GeminiWebError("Gemini mode picker menu did not open")

        if want_model:
            tokens = _alias_tokens(want_model, _MODEL_ALIASES)
            models = menu.get("models") or []
            hit = _match_menu_item(models, tokens)
            if hit is None:
                avail = ", ".join((m.get("text") or "").replace("\n", " / ") for m in models)
                raise GeminiWebError(
                    "Gemini model %r not found in mode picker (available: %s)" % (want_model, avail)
                )
            if hit.get("locked") or hit.get("disabled"):
                raise GeminiWebError(
                    "Gemini model %r is locked or unavailable on this account" % want_model
                )
            if not hit.get("checked"):
                cdp.eval(
                    r"""((idx) => {
                      const panes = [...document.querySelectorAll('.cdk-overlay-pane')];
                      const primary = panes.find(p => p.querySelector('[role="menuitemradio"]'));
                      if (!primary) return false;
                      const items = [...primary.querySelectorAll('[role="menuitemradio"]')];
                      if (idx >= items.length) return false;
                      items[idx].click();
                      return true;
                    })(%d)""" % int(hit["idx"]),
                    timeout=10,
                )
                _pause(cdp.stop_event, 0.6)
                menu = _read_mode_menu(cdp) or {}
                if not menu.get("open"):
                    menu = _open_mode_menu(cdp)
                verified = _match_menu_item(menu.get("models") or [], tokens)
                if not verified or not verified.get("checked"):
                    raise GeminiWebError("Failed to switch Gemini model to %r" % want_model)
            selected["model"] = _normalize_option_id(want_model, _MODEL_ALIASES)
            if not want_effort:
                _close_overlays(cdp)
                return selected

        if want_effort:
            menu = _read_mode_menu(cdp) or {}
            if not menu.get("open"):
                menu = _open_mode_menu(cdp)
            cur_btn = menu.get("btnText") or "unknown"
            if not menu.get("hasThinking") or menu.get("thinkingDisabled"):
                raise GeminiWebError(
                    "Thinking level (%r) is not available for the current Gemini model (%s)"
                    % (want_effort, cur_btn)
                )
            opened_sub = cdp.eval(
                r"""(() => {
                  const panes = [...document.querySelectorAll('.cdk-overlay-pane')];
                  const primary = panes.find(p => p.querySelector('[role="menuitemradio"]'));
                  if (!primary) return false;
                  const tl = [...primary.querySelectorAll('[role="menuitem"], button')].find(
                    el => /thinking level|思考/i.test((el.innerText || "").trim())
                  );
                  if (!tl) return false;
                  tl.dispatchEvent(new MouseEvent("mouseenter", { bubbles: true }));
                  tl.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
                  tl.click();
                  return true;
                })()""",
                timeout=10,
            )
            if not opened_sub:
                raise GeminiWebError("Thinking level submenu could not be opened")
            _pause(cdp.stop_event, 0.4)
            sub_items = cdp.eval(
                r"""(() => {
                  const panes = [...document.querySelectorAll('.cdk-overlay-pane')];
                  const primary = panes.find(p => p.querySelector('[role="menuitemradio"]'));
                  const sub = [...panes].reverse().find(p => p !== primary && p.querySelector('[role="menuitemradio"]'));
                  if (!sub) return null;
                  return [...sub.querySelectorAll('[role="menuitemradio"]')].map((el, idx) => ({
                    idx,
                    text: (el.innerText || "").trim(),
                    checked: el.getAttribute("aria-checked") === "true",
                    disabled: !!el.disabled || el.getAttribute("aria-disabled") === "true",
                  }));
                })()""",
                timeout=10,
            )
            if not isinstance(sub_items, list) or not sub_items:
                raise GeminiWebError("Thinking level submenu did not appear")
            e_tokens = _alias_tokens(want_effort, _EFFORT_ALIASES)
            e_hit = _match_menu_item(sub_items, e_tokens)
            if e_hit is None or e_hit.get("disabled"):
                avail = ", ".join((x.get("text") or "").split("\n")[0] for x in sub_items)
                raise GeminiWebError(
                    "Thinking level %r not found in submenu (available: %s)" % (want_effort, avail)
                )
            if not e_hit.get("checked"):
                cdp.eval(
                    r"""((idx) => {
                      const panes = [...document.querySelectorAll('.cdk-overlay-pane')];
                      const primary = panes.find(p => p.querySelector('[role="menuitemradio"]'));
                      const sub = [...panes].reverse().find(p => p !== primary && p.querySelector('[role="menuitemradio"]'));
                      if (!sub) return false;
                      const items = [...sub.querySelectorAll('[role="menuitemradio"]')];
                      if (idx >= items.length) return false;
                      items[idx].click();
                      return true;
                    })(%d)""" % int(e_hit["idx"]),
                    timeout=10,
                )
                _pause(cdp.stop_event, 0.4)
            selected["effort"] = _normalize_option_id(want_effort, _EFFORT_ALIASES)
            if "model" not in selected and cur_btn:
                selected["model"] = _normalize_option_id(cur_btn, _MODEL_ALIASES)
        _close_overlays(cdp)
        return selected
    except Exception:
        _close_overlays(cdp)
        raise


_TRANSITIONAL_RE = re.compile(
    r"^(正在生成图片|正在创建图片|生成中|正在思考|思考中|generating(\s+an?)?\s+image|creating(\s+an?)?\s+image|thinking)(\s*[.…]+)?$",
    re.IGNORECASE,
)

_SERVER_ERROR_PATTERNS = (
    "something went wrong",
    "encountering an error",
    "try again later",
    "出了点问题",
    "出现错误",
    "发生错误",
    "请稍后重试",
    "无法完成你的请求",
)

_REFUSAL_PATTERNS = (
    "身为一个语言模型，我没办法提供这方面的帮助",
    "我只是一个语言模型，理解不了这个问题",
    "请恕我爱莫能助，我只是一个语言模型",
    "i'm a language model and can't help with that",
    "as a language model, i can't help",
)


def _is_transitional_text(text):
    clean = " ".join((text or "").split())
    if not clean or len(clean) >= 60:
        return False
    return bool(_TRANSITIONAL_RE.match(clean))


def _is_server_error_reply(text, images=None):
    if images:
        return False
    clean = " ".join((text or "").split())
    if not clean or len(clean) > 180:
        return False
    lower = clean.lower()
    return any(pat in lower for pat in _SERVER_ERROR_PATTERNS)


def _is_transient_error_reply(text, images=None):
    if images:
        return False
    clean = " ".join((text or "").split())
    if not clean or len(clean) > 180:
        return False
    lower = clean.lower()
    if any(pat in lower for pat in _SERVER_ERROR_PATTERNS):
        return True
    if len(clean) < 80 and any(pat in lower for pat in _REFUSAL_PATTERNS):
        return True
    return False


def _run_turn_once(
    prompt,
    target_id=None,
    tab_url=None,
    create_new=True,
    timeout=None,
    settle=None,
    port=None,
    on_started=None,
    stop_event=None,
    download_images=True,
    image_dir=None,
    model=None,
    effort=None,
):
    timeout = TURN_HARD_SEC if timeout is None else timeout
    settle = SETTLE_SEC if settle is None else settle
    cdp, sent = None, False
    created_here = bool(create_new and not target_id and not tab_url)
    real_target_id = target_id or ""
    current_url = tab_url or ""
    last_text = ""
    last_images = []
    last_resps = []
    downloaded = []
    files = []
    image_errors = []
    selected_opts = {}

    def outcome(status):
        out = {
            "status": status,
            "target_id": real_target_id,
            "url": current_url,
            "text": last_text,
            "images": last_images,
            "files": files,
            "downloaded": downloaded,
            "image_errors": image_errors,
            "result": _result_with_files(last_text, files),
        }
        if selected_opts.get("model"):
            out["selected_model"] = selected_opts["model"]
        if selected_opts.get("effort"):
            out["selected_effort"] = selected_opts["effort"]
        return out

    try:
        _pause(stop_event)
        _open_own_chrome(port, stop_event)
        _touch_activity()
        cdp, real_target_id = connect_tab(
            target_id=target_id,
            tab_url=tab_url,
            create_new=created_here,
            port=port,
            stop_event=stop_event,
        )
        _track_tab(real_target_id, current_url)
        if on_started is not None:
            on_started({"target_id": real_target_id})
        current_url = _still(_wait_ready(cdp), tab_url)
        _track_tab(real_target_id, current_url)
        selected_opts = _select_model_and_effort(cdp, model=model, effort=effort)
        snap = _history(
            cdp,
            conversation=(target_id or tab_url) and _conversation(current_url),
            reopened=real_target_id != target_id,
        )
        _still(snap.get("url"), current_url)
        before_count = int(snap.get("count") or 0)
        send_prompt = strip_report_suffix_for_image(prompt)
        _type_prompt(cdp, send_prompt)
        sent = True
        _submit_prompt(cdp, before_count, real_target_id, port)
        t0 = time.time()
        last_change = 0.0
        img_no_dl_since = 0.0
        while True:
            snap = _poll(cdp, real_target_id, port)
            known, current_url = _conversation(current_url), _still(snap.get("url"), current_url)
            _track_tab(real_target_id, current_url)
            if on_started is not None and _conversation(current_url) and not known:
                # Not only at the end: an error would not return it.
                on_started({"target_id": real_target_id, "url": current_url})
            responses = snap.get("responses") or []
            new_resps = responses[before_count:] if len(responses) > before_count else []
            text = ""
            imgs = []
            images_loading = False
            has_img_container = False
            dl_buttons = 0
            if new_resps:
                parts = []
                for r in new_resps:
                    if r.get("imagesLoading"):
                        images_loading = True
                    if r.get("hasImageContainer"):
                        has_img_container = True
                    dl_buttons += int(r.get("downloadButtons") or 0)
                    t, im = _format_reply(r)
                    if t:
                        parts.append(t)
                    imgs.extend(im)
                text = "\n\n".join(parts).strip()

            if text != last_text or imgs != last_images:
                last_text = text
                last_images = imgs
                last_resps = new_resps
                last_change = time.time()

            elapsed = time.time() - t0
            transitional = (
                not last_images
                and elapsed < TRANSITIONAL_WAIT_SEC
                and (not last_text or _is_transitional_text(last_text))
            )
            waiting_dl_btn = False
            if last_images and dl_buttons == 0:
                if img_no_dl_since == 0.0:
                    img_no_dl_since = time.time()
                if (time.time() - img_no_dl_since) < IMG_DL_BTN_GRACE_SEC:
                    waiting_dl_btn = True
            else:
                img_no_dl_since = 0.0

            if snap.get("busy") or images_loading or transitional or waiting_dl_btn:
                if not waiting_dl_btn:
                    last_change = time.time()
            elif last_text or last_images or has_img_container:
                if last_change == 0.0:
                    last_change = time.time()
                elif (last_text or last_images) and (time.time() - last_change) >= settle:
                    if download_images and last_images:
                        _still(current_url, tab_url)
                        helper = _load_image_helper()
                        if helper is not None:
                            dl_kwargs = {
                                "out_dir": image_dir or default_image_dir(),
                                "stop_event": stop_event,
                                "stopped_cls": Stopped,
                                "deadline": t0 + timeout,
                                "full_size": True,
                                "port": port,
                                "response_start_index": before_count,
                            }
                            dl = helper.download_images(cdp, last_images, **dl_kwargs)
                            downloaded = dl.get("downloaded") or []
                            files = dl.get("files") or []
                            image_errors = dl.get("errors") or []
                            last_text = _apply_downloaded_images(
                                last_resps, downloaded, image_errors
                            )
                    _touch_activity()
                    _track_tab(real_target_id, current_url)
                    return outcome("done")

            if (time.time() - t0) >= timeout:
                _stop_answer(cdp, real_target_id, current_url, port)
                _touch_activity()
                return outcome("timeout")
            _pause(stop_event, POLL_SEC)
    except Stopped:
        if sent:
            _stop_answer(cdp, real_target_id, current_url, port)
        elif created_here and real_target_id:
            close_tab(target_id=real_target_id, tab_url=current_url or GEMINI_URL, port=port)
        _touch_activity()
        return outcome("stopped")
    except Exception:
        if sent:
            _stop_answer(cdp, real_target_id, current_url, port)
        if created_here and real_target_id and (not sent or not _conversation(current_url)):
            close_tab(target_id=real_target_id, tab_url=current_url or GEMINI_URL, port=port)
        _touch_activity()
        raise
    finally:
        if cdp is not None:
            cdp.close()


def run_turn(
    prompt,
    target_id=None,
    tab_url=None,
    create_new=True,
    timeout=None,
    settle=None,
    port=None,
    on_started=None,
    stop_event=None,
    download_images=True,
    image_dir=None,
    max_retries=MAX_TRANSIENT_RETRIES,
    model=None,
    effort=None,
):
    timeout = TURN_HARD_SEC if timeout is None else timeout
    started = time.time()
    retries_left = max(0, int(max_retries or 0))
    cur_target_id = target_id
    cur_tab_url = tab_url
    cur_create_new = create_new
    while True:
        remaining = timeout - (time.time() - started)
        if remaining <= 0:
            remaining = 1
        res = _run_turn_once(
            prompt,
            target_id=cur_target_id,
            tab_url=cur_tab_url,
            create_new=cur_create_new,
            timeout=remaining,
            settle=settle,
            port=port,
            on_started=on_started,
            stop_event=stop_event,
            download_images=download_images,
            image_dir=image_dir,
            model=model,
            effort=effort,
        )
        will_retry = False
        if (
            res.get("status") == "done"
            and retries_left > 0
            and not (stop_event is not None and stop_event.is_set())
            and (time.time() - started) + TRANSIENT_RETRY_DELAY_SEC + 5 < timeout
        ):
            r_text = res.get("text") or ""
            r_imgs = res.get("images") or []
            if cur_create_new and not target_id and not tab_url:
                if _is_transient_error_reply(r_text, r_imgs):
                    will_retry = True
                    # Close the failed throwaway tab before opening a fresh one.
                    close_tab(
                        target_id=res.get("target_id"),
                        tab_url=res.get("url") or GEMINI_URL,
                        port=port,
                    )
                    cur_target_id = None
                    cur_tab_url = None
                    cur_create_new = True
            else:
                if _is_server_error_reply(r_text, r_imgs):
                    will_retry = True
                    cur_target_id = res.get("target_id") or cur_target_id
                    cur_tab_url = res.get("url") or cur_tab_url
                    cur_create_new = False
        if not will_retry:
            if res.get("status") in ("done", "timeout", "stopped"):
                keep = None if MAX_MANAGED_TABS == 0 else res.get("target_id")
                prune_managed_tabs(port=port, keep_target_id=keep)
            return res
        retries_left -= 1
        sys.stderr.write("gemini_web: transient reply detected, retrying once\n")
        try:
            _pause(stop_event, TRANSIENT_RETRY_DELAY_SEC)
        except Stopped:
            res["status"] = "stopped"
            return res


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else "check"
    if cmd == "check":
        print(json.dumps(cdp_status(), ensure_ascii=False, indent=2))
        return 0
    if cmd == "launch":
        res = launch_profile_chrome()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if cmd == "cleanup":
        rest = args[1:]
        do_browser = False
        port = None
        usage = "usage: gemini_web.py cleanup [--close-browser] [--port PORT]"
        idx = 0
        while idx < len(rest):
            if rest[idx] == "--close-browser":
                do_browser = True
                idx += 1
            elif rest[idx] == "--port":
                if idx + 1 >= len(rest) or not re.fullmatch("[0-9]{1,5}", rest[idx + 1]):
                    print(usage, file=sys.stderr)
                    return 2
                port = int(rest[idx + 1])
                idx += 2
            else:
                print(usage, file=sys.stderr)
                return 2
        closed_tabs = prune_managed_tabs(port=port, keep_target_id=None, idle_only=False)
        closed_browser = close_own_browser(port=port) if do_browser else False
        print(
            json.dumps(
                {"closed_tabs": closed_tabs, "closed_browser": closed_browser},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if cmd == "run":
        rest = args[1:]
        out_dir = None
        download = True
        model = None
        effort = None
        usage = "usage: gemini_web.py run [--out-dir DIR] [--no-download] [--model MODEL] [--effort EFFORT] <prompt>"
        idx = 0
        while idx < len(rest):
            if rest[idx] == "--out-dir":
                if idx + 1 >= len(rest):
                    print(usage, file=sys.stderr)
                    return 2
                out_dir = rest[idx + 1]
                idx += 2
            elif rest[idx] == "--model":
                if idx + 1 >= len(rest):
                    print(usage, file=sys.stderr)
                    return 2
                model = rest[idx + 1]
                idx += 2
            elif rest[idx] == "--effort":
                if idx + 1 >= len(rest):
                    print(usage, file=sys.stderr)
                    return 2
                effort = rest[idx + 1]
                idx += 2
            elif rest[idx] == "--no-download":
                download = False
                idx += 1
            elif rest[idx] == "--":
                idx += 1
                break
            else:
                break
        prompt_parts = rest[idx:]
        if not prompt_parts:
            print(usage, file=sys.stderr)
            return 2
        prompt = " ".join(prompt_parts)
        res = run_turn(
            prompt,
            download_images=download,
            image_dir=out_dir,
            model=model,
            effort=effort,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "done" else 1
    print(
        "usage: gemini_web.py [check|launch|cleanup [--close-browser] [--port PORT]|"
        "run [--out-dir DIR] [--no-download] [--model MODEL] [--effort EFFORT] <prompt>]",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except GeminiWebError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        sys.exit(1)
