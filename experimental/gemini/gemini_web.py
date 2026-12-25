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
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse

# The folder of paihuo, seen from plugins/gemini. An update replaces the folder of the
# plugin, and the sign-in has to last.
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _port(name, default):
    raw = os.environ.get(name) or default
    if not re.fullmatch("[0-9]{1,5}", raw) or not 1 <= int(raw) <= 65535:
        raise SystemExit("%s must be a number from 1 to 65535, not %.40r" % (name, raw))
    return int(raw)


CDP_PORT = _port("GEMINI_CDP_PORT", "9222")
CHROME_BIN = os.environ.get("GEMINI_CHROME_BIN") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
# Relative to the folder of paihuo, not to workspace/, where a plugin runs.
CHROME_PROFILE = os.path.join(
    BASE_DIR, os.environ.get("GEMINI_CHROME_PROFILE") or "chrome-profile"
)
GEMINI_URL = os.environ.get("GEMINI_WEB_URL") or "https://gemini.google.com/app"
SETTLE_SEC = 5
TURN_HARD_SEC = 600
LOAD_TIMEOUT_SEC = 30
IMAGES_SEC = 120  # for all pictures of an answer: without one it is still an answer
HISTORY_SETTLE_SEC = 2
POLL_SEC = 1
POLL_TRIES = 5  # so many failed polls in a row end the turn
SEND_CHECK_SEC = 8
STOP_TRY_SEC = 4  # less than the 5 seconds until paihuo kills the plugin
STOP_AGAIN_SEC = 0.3
WS_MAX_BYTES = 100 * 1024 * 1024  # upper bound for a single CDP WebSocket message
DEVTOOLS_ACTIVE_PORT_PATHS = (
    os.path.expanduser("~/Library/Application Support/Google/Chrome/DevToolsActivePort"),
    os.path.expanduser("~/.config/google-chrome/DevToolsActivePort"),
)
# A proxy from the environment is of no use for a port of this computer.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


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


def _read_devtools_active_port():
    for path in DEVTOOLS_ACTIVE_PORT_PATHS:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                lines = [ln.strip() for ln in fh.read().splitlines() if ln.strip()]
            if len(lines) >= 2 and lines[0].isdigit():
                port = int(lines[0])
                ws_path = lines[1]
                if not ws_path.startswith("/"):
                    ws_path = "/" + ws_path
                return port, "ws://127.0.0.1:%d%s" % (port, ws_path)
        except OSError:
            continue
    return None, None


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
    active_port, active_ws = _read_devtools_active_port()
    if active_port and active_ws and _port_is_open(active_port):
        return {
            "ok": True,
            "mode": "active_port",
            "port": active_port,
            "ws_url": active_ws,
        }
    return {"ok": False, "mode": "none", "port": port, "ws_url": ""}


def launch_profile_chrome(port=None, profile_dir=None, timeout=20, stop_event=None):
    """Launch a dedicated Chrome instance with a persistent user-data-dir (never touches default profile)."""
    port = CDP_PORT if port is None else port
    profile_dir = CHROME_PROFILE if profile_dir is None else profile_dir
    # Not cdp_status(): that would take the everyday Chrome for this one.
    if get_version(port):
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
    subprocess.Popen(
        [
            CHROME_BIN,
            "--remote-debugging-port=%s" % port,
            "--remote-debugging-address=127.0.0.1",
            "--user-data-dir=%s" % profile_dir,
            "--no-first-run",
            "--no-default-browser-check",
            GEMINI_URL,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,  # It stays open when the session ends.
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        if get_version(port):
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
        launch_profile_chrome(port, stop_event=stop_event)


class _WS(object):
    def __init__(self, url, timeout=10, stop_event=None):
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
            deadline = time.time() + timeout
            buf = b""
            while b"\r\n\r\n" not in buf:
                _pause(stop_event)  # A Chrome that hangs takes the connection and is silent.
                if time.time() >= deadline:
                    raise GeminiWebError("CDP websocket handshake timed out")
                self._rx = bytearray()
                if self.wait(0.2):
                    buf += self._rx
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
        raise GeminiWebError(
            "Chrome debug port %s not reachable. Enable chrome://inspect/#remote-debugging "
            "or run: python3 %s launch" % (port, os.path.abspath(__file__))
        )

    # Path A: HTTP /json/list available (classic --remote-debugging-port)
    if st.get("mode") == "http":
        targets = list_targets(st["port"]) or []
        pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page"]
        chosen = _find_tab(pages, "id", target_id, tab_url)
        if chosen is None:
            open_url = _url_to_open(target_id, tab_url, create_new)
            chosen = _create_tab_http(st["port"], open_url)
        if chosen and chosen.get("webSocketDebuggerUrl"):
            ws = _WS(chosen["webSocketDebuggerUrl"], stop_event=stop_event)
            cdp = CDP(ws, stop_event=stop_event)
            try:
                cdp.send("Page.enable", timeout=5)
            except Exception:
                pass
            return cdp, chosen.get("id") or ""

    # Path B: Browser-level WebSocket (Chrome 144+ DevToolsActivePort or /json/version WS)
    browser_ws = st.get("ws_url")
    if not browser_ws:
        raise GeminiWebError("Chrome debug port reachable, but no WebSocket URL available")
    cdp = CDP(_WS(browser_ws, stop_event=stop_event), stop_event=stop_event)
    try:
        infos = (cdp.send("Target.getTargets", timeout=10, session_id="") or {}).get("targetInfos") or []
        pages = [t for t in infos if isinstance(t, dict) and t.get("type") == "page"]
        chosen = _find_tab(pages, "targetId", target_id, tab_url) or {}
        chosen_id = chosen.get("targetId")
        if not chosen_id:
            open_url = _url_to_open(target_id, tab_url, create_new)
            created = cdp.send("Target.createTarget", {"url": open_url}, timeout=10, session_id="") or {}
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
        try:
            cdp.send("Page.enable", timeout=5)
        except Exception:
            pass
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
          const extractNode = (el) => {
            const md = el.querySelector(".markdown, message-content, .model-response-text");
            const text = ((md ? md.innerText : el.innerText) || "").trim();
            const imgBoxSel = "generated-image, single-image, .generated-image, .image-container, response-element";
            const imgEls = [...el.querySelectorAll("img")];
            let imagesLoading = false;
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
              if ((w >= 128 && (h === 0 || h >= 64)) || (inBox && w >= 64)) {
                imgs.push(src);
              }
            }
            return { text, images: [...new Set(imgs)], imagesLoading };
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
    rect = cdp.eval(
        r"""(() => {
          const ed = document.querySelector(
            'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
          );
          if (!ed) return null;
          ed.scrollIntoView({ block: "center" });
          ed.focus();
          const r = ed.getBoundingClientRect();
          return { x: r.x + Math.max(10, r.width / 2), y: r.y + Math.max(10, r.height / 2) };
        })()""",
        timeout=10,
    )
    if not rect:
        raise GeminiWebError("Gemini editor not found")

    # Click and clear editor
    cdp.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": rect["x"], "y": rect["y"], "button": "left", "clickCount": 1})
    cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": rect["x"], "y": rect["y"], "button": "left", "clickCount": 1})
    cdp.eval(
        r"""(() => {
          const ed = document.querySelector(
            'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
          );
          if (ed) {
            ed.focus();
            document.execCommand("selectAll", false, null);
            document.execCommand("delete", false, null);
          }
        })()""",
        timeout=10,
    )
    # Insert text via CDP Input.insertText (safe for multiline prompts)
    cdp.send("Input.insertText", {"text": prompt}, timeout=15)
    _pause(cdp.stop_event, 0.35)

    # Verify text is in editor; fallback to execCommand if empty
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
        _pause(cdp.stop_event, 0.3)
        if not _editor_text(cdp):
            raise GeminiWebError("the prompt could not be typed into the editor")


def _submit_prompt(cdp, before_count, target_id, port):
    # Click send button
    btn = cdp.eval(
        r"""(() => {
          const b = document.querySelector(
            'button.send-button, button[aria-label*="发送"], button[aria-label*="Send"], button[mattooltip*="发送"], button[mattooltip*="Send"]'
          );
          if (!b) return null;
          const r = b.getBoundingClientRect();
          return { x: r.x + r.width / 2, y: r.y + r.height / 2, disabled: !!b.disabled };
        })()""",
        timeout=10,
    )
    if btn and not btn.get("disabled"):
        cdp.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": btn["x"], "y": btn["y"], "button": "left", "clickCount": 1})
        cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": btn["x"], "y": btn["y"], "button": "left", "clickCount": 1})
    else:
        cdp.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "text": "\r", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
        cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})

    # Wait briefly to confirm submission took effect
    deadline = time.time() + SEND_CHECK_SEC
    while time.time() < deadline:
        snap = _poll(cdp, target_id, port)
        if int(snap.get("count") or 0) > before_count or snap.get("busy") or not snap.get("editorText"):
            return
        _pause(cdp.stop_event, 0.3)
    raise GeminiWebError("the prompt was not sent: it is still in the editor")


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
        folder = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(folder, "gemini_web_images.py")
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
):
    timeout = TURN_HARD_SEC if timeout is None else timeout
    settle = SETTLE_SEC if settle is None else settle
    cdp, sent = None, False
    real_target_id = target_id or ""
    current_url = tab_url or ""
    last_text = ""
    last_images = []
    last_resps = []
    downloaded = []
    files = []
    image_errors = []

    def outcome(status):
        return {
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

    try:
        _pause(stop_event)
        _open_own_chrome(port, stop_event)
        cdp, real_target_id = connect_tab(
            target_id=target_id,
            tab_url=tab_url,
            create_new=(create_new and not target_id and not tab_url),
            port=port,
            stop_event=stop_event,
        )
        if on_started is not None:
            on_started({"target_id": real_target_id})
        current_url = _still(_wait_ready(cdp), tab_url)
        snap = _history(
            cdp,
            conversation=(target_id or tab_url) and _conversation(current_url),
            reopened=real_target_id != target_id,
        )
        _still(snap.get("url"), current_url)
        before_count = int(snap.get("count") or 0)
        _type_prompt(cdp, prompt)
        sent = True
        _submit_prompt(cdp, before_count, real_target_id, port)
        t0 = time.time()
        last_change = 0.0
        while True:
            snap = _poll(cdp, real_target_id, port)
            known, current_url = _conversation(current_url), _still(snap.get("url"), current_url)
            if on_started is not None and _conversation(current_url) and not known:
                # Not only at the end: an error would not return it.
                on_started({"target_id": real_target_id, "url": current_url})
            responses = snap.get("responses") or []
            new_resps = responses[before_count:] if len(responses) > before_count else []
            text = ""
            imgs = []
            images_loading = False
            if new_resps:
                parts = []
                for r in new_resps:
                    if r.get("imagesLoading"):
                        images_loading = True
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

            if snap.get("busy") or images_loading:
                last_change = time.time()
            elif last_text:
                if last_change == 0.0:
                    last_change = time.time()
                elif (time.time() - last_change) >= settle:
                    if download_images and last_images:
                        _still(current_url, tab_url)
                        helper = _load_image_helper()
                        if helper is not None:
                            dl = helper.download_images(
                                cdp,
                                last_images,
                                out_dir=image_dir or default_image_dir(),
                                stop_event=stop_event,
                                stopped_cls=Stopped,
                                deadline=min(t0 + timeout, time.time() + IMAGES_SEC),
                            )
                            downloaded = dl.get("downloaded") or []
                            files = dl.get("files") or []
                            image_errors = dl.get("errors") or []
                            last_text = _apply_downloaded_images(
                                last_resps, downloaded, image_errors
                            )
                    return outcome("done")

            if (time.time() - t0) >= timeout:
                _stop_answer(cdp, real_target_id, current_url, port)
                return outcome("timeout")
            _pause(stop_event, POLL_SEC)
    except Stopped:
        if sent:
            _stop_answer(cdp, real_target_id, current_url, port)
        return outcome("stopped")
    except Exception:
        if sent:
            _stop_answer(cdp, real_target_id, current_url, port)
        raise
    finally:
        if cdp is not None:
            cdp.close()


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
    if cmd == "run":
        rest = args[1:]
        out_dir = None
        download = True
        idx = 0
        while idx < len(rest):
            if rest[idx] == "--out-dir":
                if idx + 1 >= len(rest):
                    print("usage: gemini_web.py run [--out-dir DIR] [--no-download] <prompt>", file=sys.stderr)
                    return 2
                out_dir = rest[idx + 1]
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
            print("usage: gemini_web.py run [--out-dir DIR] [--no-download] <prompt>", file=sys.stderr)
            return 2
        prompt = " ".join(prompt_parts)
        res = run_turn(prompt, download_images=download, image_dir=out_dir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "done" else 1
    print("usage: gemini_web.py [check|launch|run [--out-dir DIR] [--no-download] <prompt>]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except GeminiWebError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        sys.exit(1)
