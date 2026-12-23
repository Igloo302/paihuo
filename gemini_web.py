#!/usr/bin/env python3
"""Minimal Chrome CDP bridge for Gemini Web (gemini.google.com). No login-state access."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CDP_PORT = int(os.environ.get("GEMINI_CDP_PORT") or os.environ.get("CHROME_CDP_PORT") or "9222")
CHROME_BIN = os.environ.get("GEMINI_CHROME_BIN") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CHROME_PROFILE = os.environ.get("GEMINI_CHROME_PROFILE") or os.path.join(
    BASE_DIR, "chrome-profile"
)
GEMINI_URL = os.environ.get("GEMINI_WEB_URL") or "https://gemini.google.com/app"
SETTLE_SEC = 5
TURN_HARD_SEC = 600
LOAD_TIMEOUT_SEC = 30
DEVTOOLS_ACTIVE_PORT_PATHS = (
    os.path.expanduser("~/Library/Application Support/Google/Chrome/DevToolsActivePort"),
    os.path.expanduser("~/.config/google-chrome/DevToolsActivePort"),
)


class GeminiWebError(Exception):
    pass


def _http_json(url, method="GET", timeout=3):
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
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
    if active_port and active_ws:
        return {
            "ok": True,
            "mode": "active_port",
            "port": active_port,
            "ws_url": active_ws,
        }
    return {"ok": False, "mode": "none", "port": port, "ws_url": ""}


def launch_profile_chrome(port=None, profile_dir=None, timeout=20):
    """Launch a dedicated Chrome instance with a persistent user-data-dir (never touches default profile)."""
    port = CDP_PORT if port is None else port
    profile_dir = CHROME_PROFILE if profile_dir is None else profile_dir
    st = cdp_status(port)
    if st.get("ok"):
        return {"port": st["port"], "launched": False, "mode": st["mode"]}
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
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = cdp_status(port)
        if st.get("ok"):
            return {"port": st["port"], "launched": True, "mode": st["mode"]}
        time.sleep(0.25)
    raise GeminiWebError("Chrome started but debug port %s never opened" % port)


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
            self._rx = rest
        except Exception:
            self.close()
            raise

    def send_text(self, text):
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
            self._rx += chunk
        out = self._rx[:n]
        self._rx = self._rx[n:]
        return out

    def recv_text(self, timeout=None):
        if timeout is not None:
            self.sock.settimeout(timeout)
        while True:
            hdr = self._read_exact(2)
            opcode = hdr[0] & 0x0F
            masked = hdr[1] & 0x80
            n = hdr[1] & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read_exact(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(n)
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise GeminiWebError("CDP websocket closed")
            if opcode == 0x9:
                self._send_pong(payload)
                continue
            if opcode in (0x1, 0x2):
                return payload.decode("utf-8", "replace")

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
    def __init__(self, ws, session_id=None):
        self.ws = ws
        self.session_id = session_id
        self.next_id = 0

    def send(self, method, params=None, timeout=30, session_id=None):
        self.next_id += 1
        msg_id = self.next_id
        payload = {"id": msg_id, "method": method, "params": params or {}}
        use_sid = self.session_id if session_id is None else session_id
        if use_sid:
            payload["sessionId"] = use_sid
        self.ws.send_text(json.dumps(payload))
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise GeminiWebError("%s timed out" % method)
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


def connect_tab(target_id=None, tab_url=None, create_new=False, port=None):
    """Connect to a Gemini Chrome tab via HTTP /json/list or browser-level WS."""
    port = CDP_PORT if port is None else port
    st = cdp_status(port)
    if not st.get("ok"):
        raise GeminiWebError(
            "Chrome debug port %s not reachable. Enable chrome://inspect/#remote-debugging "
            "or run: python3 gemini_web.py launch" % port
        )

    # Path A: HTTP /json/list available (classic --remote-debugging-port)
    if st.get("mode") == "http":
        targets = list_targets(st["port"]) or []
        pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page"]
        chosen = None
        if target_id:
            for p in pages:
                if p.get("id") == target_id:
                    chosen = p
                    break
        if chosen is None and tab_url:
            for p in pages:
                if p.get("url") == tab_url:
                    chosen = p
                    break
        if chosen is None and not create_new:
            for p in pages:
                if "gemini.google.com" in (p.get("url") or ""):
                    chosen = p
                    break
        if chosen is None:
            open_url = tab_url if tab_url else GEMINI_URL
            chosen = _create_tab_http(st["port"], open_url)
        if chosen and chosen.get("webSocketDebuggerUrl"):
            cdp = CDP(_WS(chosen["webSocketDebuggerUrl"]))
            try:
                cdp.send("Page.enable", timeout=5)
            except Exception:
                pass
            return cdp, chosen.get("id") or ""

    # Path B: Browser-level WebSocket (Chrome 144+ DevToolsActivePort or /json/version WS)
    browser_ws = st.get("ws_url")
    if not browser_ws:
        raise GeminiWebError("Chrome debug port reachable, but no WebSocket URL available")
    cdp = CDP(_WS(browser_ws))
    try:
        infos = (cdp.send("Target.getTargets", timeout=10, session_id="") or {}).get("targetInfos") or []
        pages = [t for t in infos if isinstance(t, dict) and t.get("type") == "page"]
        chosen_id = None
        if target_id and any(p.get("targetId") == target_id for p in pages):
            chosen_id = target_id
        if not chosen_id and tab_url:
            for p in pages:
                if p.get("url") == tab_url:
                    chosen_id = p.get("targetId")
                    break
        if not chosen_id and not create_new:
            for p in pages:
                if "gemini.google.com" in (p.get("url") or ""):
                    chosen_id = p.get("targetId")
                    break
        if not chosen_id:
            open_url = tab_url if tab_url else GEMINI_URL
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


def _wait_ready(cdp, timeout=LOAD_TIMEOUT_SEC):
    deadline = time.time() + timeout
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
            if state == "ready":
                return st.get("href") or GEMINI_URL
            if state in ("login", "signed_out"):
                raise GeminiWebError(
                    "Gemini web is not signed in in Chrome (%s). Please sign in to gemini.google.com in Chrome."
                    % (st.get("href") or "")
                )
        time.sleep(0.4)
    raise GeminiWebError("Timed out waiting for Gemini web editor to load")


def _snapshot_responses(cdp):
    return cdp.eval(
        r"""(() => {
          const nodes = [...document.querySelectorAll("model-response")];
          const extractNode = (el) => {
            const md = el.querySelector(".markdown, message-content, .model-response-text");
            const text = ((md ? md.innerText : el.innerText) || "").trim();
            const imgs = [...el.querySelectorAll("img")]
              .filter((img) => {
                const src = img.getAttribute("src") || "";
                const w = img.naturalWidth || img.width || 0;
                return (src.startsWith("http") || src.startsWith("data:")) && w >= 128;
              })
              .map((img) => img.getAttribute("src") || "");
            return { text, images: [...new Set(imgs)] };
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


def _send_prompt(cdp, prompt):
    before = _snapshot_responses(cdp) or {}
    before_count = int(before.get("count") or 0)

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
    time.sleep(0.35)

    # Verify text is in editor; fallback to execCommand if empty
    in_ed = cdp.eval(
        r"""(() => {
          const ed = document.querySelector(
            'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
          );
          return ed ? (ed.innerText || "").trim() : "";
        })()""",
        timeout=10,
    )
    if not in_ed:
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
        time.sleep(0.3)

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
    deadline = time.time() + 8
    while time.time() < deadline:
        snap = _snapshot_responses(cdp) or {}
        if int(snap.get("count") or 0) > before_count or snap.get("busy") or not snap.get("editorText"):
            return before_count
        time.sleep(0.3)
    return before_count


def extract_result(text):
    found = None
    if not isinstance(text, str):
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("RESULT:"):
            found = stripped[7:].strip()
    return found


def _format_reply(resp):
    text = (resp.get("text") or "").strip()
    imgs = [u for u in (resp.get("images") or []) if isinstance(u, str) and u]
    if imgs:
        extra = "\n".join("![generated](%s)" % u for u in imgs if u not in text)
        if extra:
            text = (text + "\n\n" + extra).strip() if text else extra
    return text, imgs


def _click_stop_button(cdp):
    return bool(
        cdp.eval(
            r"""(() => {
              const b = document.querySelector(
                'button[aria-label*="停止"], button[aria-label*="Stop"], button.stop-button, button[mattooltip*="停止"], button[mattooltip*="Stop"]'
              );
              if (b && b.offsetParent !== null) { b.click(); return true; }
              return false;
            })()""",
            timeout=10,
        )
    )


def interrupt(target_id, port=None):
    if not target_id:
        return False
    cdp = None
    try:
        cdp, _ = connect_tab(target_id=target_id, create_new=False, port=port)
        return _click_stop_button(cdp)
    except Exception:
        return False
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
):
    timeout = TURN_HARD_SEC if timeout is None else timeout
    settle = SETTLE_SEC if settle is None else settle
    if stop_event is not None and stop_event.is_set():
        return {
            "status": "stopped",
            "target_id": target_id or "",
            "url": tab_url or "",
            "text": "",
            "images": [],
            "result": None,
        }
    cdp, real_target_id = connect_tab(
        target_id=target_id,
        tab_url=tab_url,
        create_new=(create_new and not target_id and not tab_url),
        port=port,
    )
    try:
        if on_started is not None:
            on_started({"target_id": real_target_id})
        if stop_event is not None and stop_event.is_set():
            return {
                "status": "stopped",
                "target_id": real_target_id,
                "url": tab_url or "",
                "text": "",
                "images": [],
                "result": None,
            }
        current_url = _wait_ready(cdp, timeout=LOAD_TIMEOUT_SEC)
        before_count = _send_prompt(cdp, prompt)
        t0 = time.time()
        last_change = 0.0
        last_text = ""
        last_images = []
        while True:
            if stop_event is not None and stop_event.is_set():
                try:
                    _click_stop_button(cdp)
                except Exception:
                    pass
                return {
                    "status": "stopped",
                    "target_id": real_target_id,
                    "url": current_url,
                    "text": last_text,
                    "images": last_images,
                    "result": extract_result(last_text),
                }
            snap = _snapshot_responses(cdp) or {}
            current_url = snap.get("url") or current_url
            responses = snap.get("responses") or []
            new_resps = responses[before_count:] if len(responses) > before_count else []
            text = ""
            imgs = []
            if new_resps:
                parts = []
                for r in new_resps:
                    t, im = _format_reply(r)
                    if t:
                        parts.append(t)
                    imgs.extend(im)
                text = "\n\n".join(parts).strip()

            if text != last_text or imgs != last_images:
                last_text = text
                last_images = imgs
                last_change = time.time()

            if snap.get("busy"):
                last_change = time.time()
            elif last_text:
                if last_change == 0.0:
                    last_change = time.time()
                elif (time.time() - last_change) >= settle:
                    return {
                        "status": "done",
                        "target_id": real_target_id,
                        "url": current_url,
                        "text": last_text,
                        "images": last_images,
                        "result": extract_result(last_text),
                    }

            if (time.time() - t0) >= timeout:
                return {
                    "status": "timeout",
                    "target_id": real_target_id,
                    "url": current_url,
                    "text": last_text,
                    "images": last_images,
                    "result": extract_result(last_text),
                }
            if stop_event is not None:
                stop_event.wait(1)
            else:
                time.sleep(1)
    finally:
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
        if len(args) < 2:
            print("usage: gemini_web.py run <prompt>", file=sys.stderr)
            return 2
        prompt = " ".join(args[1:])
        res = run_turn(prompt)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "done" else 1
    print("usage: gemini_web.py [check|launch|run <prompt>]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except GeminiWebError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        sys.exit(1)
