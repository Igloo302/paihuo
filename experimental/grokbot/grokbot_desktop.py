#!/usr/bin/env python3
"""Experimental Grok Bot desktop bridge over local CDP. No login-state access."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import urlparse


def _port(name, default):
    raw = os.environ.get(name) or default
    if not re.fullmatch("[0-9]{1,5}", raw) or not 1 <= int(raw) <= 65535:
        raise SystemExit("%s must be a number from 1 to 65535, not %.40r" % (name, raw))
    return int(raw)


CDP_PORT = _port("GROKBOT_CDP_PORT", "9333")
APP_PATH = os.environ.get("GROKBOT_APP") or "/Applications/Grok Bot.app"
PROCESS_MATCH = "Grok Bot.app/Contents/MacOS/Grok Bot"
SETTLE_SEC = 8
TURN_HARD_SEC = 600
CONNECT_SEC = 20
POLL_SEC = 1
POLL_TRIES = 5  # so many failed polls in a row end the turn
SEND_CHECK_SEC = 15
STOP_TRY_SEC = 4  # less than the 5 seconds until paihuo kills the plugin
STOP_AGAIN_SEC = 0.3
# A proxy from the environment is of no use for a port of this computer.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class GrokbotError(Exception):
    pass


class Stopped(GrokbotError):
    """The stop_event of the turn is set."""


def _pause(stop_event, seconds=0):
    """Sleep, but raise Stopped as soon as the turn is to end."""
    if stop_event is None:
        time.sleep(seconds)
    elif stop_event.wait(seconds):
        raise Stopped("stopped")


def _http_json(url, timeout=2):
    with OPENER.open(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def list_targets(port=None):
    port = CDP_PORT if port is None else port
    try:
        data = _http_json("http://127.0.0.1:%s/json/list" % port, timeout=2)
    except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, list):
        return None
    return data


def cdp_open(port=None):
    return list_targets(port) is not None


def _pgrep_running():
    try:
        proc = subprocess.run(
            ["pgrep", "-f", PROCESS_MATCH],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _start_app():
    args = [
        "open",
        "-a",
        APP_PATH,
        "--args",
        "--remote-debugging-port=%s" % CDP_PORT,
        "--remote-debugging-address=127.0.0.1",
    ]
    subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,  # It stays open when the session ends.
    )


def missing():
    """Why this bridge cannot be used on this computer, or an empty string."""
    return "" if os.path.exists(APP_PATH) else "Grok Bot app not found: %s" % APP_PATH


def launch(timeout=30, stop_event=None):
    if cdp_open():
        wait_ready(timeout=timeout, stop_event=stop_event)
        return {"port": CDP_PORT, "restarted": False}
    if missing():
        raise GrokbotError(missing())
    # Never quit it here: the user may be in the middle of something.
    if _pgrep_running():
        raise GrokbotError(
            "Grok Bot is open without debug port %s. Quit it and try again; "
            "paihuo then starts it with the port" % CDP_PORT
        )
    _start_app()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cdp_open():
            wait_ready(max(1, deadline - time.time()), stop_event)
            return {"port": CDP_PORT, "restarted": True}
        _pause(stop_event, 0.25)
    raise GrokbotError("Grok Bot started but debug port %s never opened" % CDP_PORT)


def _validate_loopback_ws(url):
    parsed = urlparse(url)
    if parsed.scheme != "ws":
        raise GrokbotError("CDP WebSocket URL must use ws:// scheme")
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise GrokbotError("CDP WebSocket URL must target loopback host")
    return parsed


class _WS(object):
    def __init__(self, url, timeout=8, stop_event=None):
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
                _pause(stop_event)  # An app that hangs takes the connection and is silent.
                if time.time() >= deadline:
                    raise GrokbotError("CDP websocket handshake timed out")
                self._rx = b""
                if self.wait(0.2):
                    buf += self._rx
            header, rest = buf.split(b"\r\n\r\n", 1)
            if b"101" not in header.split(b"\r\n", 1)[0]:
                raise GrokbotError("CDP websocket handshake failed")
            accept = base64.b64encode(
                hashlib.sha1(
                    (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                ).digest()
            )
            if accept not in header:
                raise GrokbotError("CDP websocket accept mismatch")
            self._rx = rest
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
                raise GrokbotError("CDP websocket closed")
            self._rx += chunk
        out = self._rx[:n]
        self._rx = self._rx[n:]
        return out

    def wait(self, timeout):
        """Whether something to read has come within this time."""
        if not self._rx:
            self.sock.settimeout(timeout)
            try:
                self._rx = self.sock.recv(4096)
            except socket.timeout:
                return False
            if not self._rx:
                raise GrokbotError("CDP websocket closed")
        return True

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
                raise GrokbotError("CDP websocket closed")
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
    """Every call raises Stopped as soon as the stop_event is set."""

    def __init__(self, ws, stop_event=None):
        self.ws = ws
        self.stop_event = stop_event
        self.next_id = 0

    def send(self, method, params=None, timeout=30):
        _pause(self.stop_event)
        self.next_id += 1
        msg_id = self.next_id
        message = {"id": msg_id, "method": method, "params": params or {}}
        self.ws.send_text(json.dumps(message), timeout)
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise GrokbotError("%s timed out" % method)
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
                raise GrokbotError(err.get("message") or str(err))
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
            raise GrokbotError("Runtime.evaluate returned no result")
        details = result.get("exceptionDetails")
        if details:
            exc = details.get("exception") or {}
            raise GrokbotError(exc.get("description") or details.get("text") or "eval failed")
        inner = result.get("result") or {}
        return inner.get("value")

    def close(self):
        self.ws.close()


PAGE_CTX = r"""
  const start = document.querySelector(".sand-agent-item[data-agent-id]");
  const fiberKey = start && Object.keys(start).find((k) => k.startsWith("__reactFiber"));
  let ctx = null;
  for (let f = fiberKey ? start[fiberKey] : null; f; f = f.return) {
    const v = f.memoizedProps && f.memoizedProps.value;
    if (v && v.transcript && v.sendJournal && v.roster) { ctx = v; break; }
  }
  if (!ctx) throw new Error("Couldn't reach Grok Bot stores. Is the app signed in?");
  const roster = ctx.roster, transcript = ctx.transcript, journal = ctx.sendJournal;
  const rows = () => roster.snapshots.get().agents.rows.filter((r) => !r.isGroup);
  const rowOf = (id) => roster.snapshots.get().agentsById.get(id);
  const busy = (r) => !!(r && (r.isRunning || r.isRunningTurn || r.isComposingMessage));
  const snap = (id) => transcript.snapshotsFor(id).get();
  const isUser = (e) => (e.kind === "message" && e.role === "user") || e.kind === "user-attachment";
  const textOf = (e) => {
    const m = e.message;
    if (e.kind === "message") return e.content || "";
    if (e.kind === "send-message" && m && m.type === "text") return m.content || "";
    if (e.kind === "send-message" && m && m.type === "widget" && m.widget) return m.widget.prompt || "";
    return "";
  };
  const open = async (id) => {
    const release = transcript.observeEntries(id, () => {});
    try {
      if (snap(id).loadState !== "ready") transcript.load(id);
      for (const t0 = Date.now(); snap(id).loadState !== "ready"; await new Promise((r) => setTimeout(r, 150))) {
        if (snap(id).failure) throw new Error("Couldn't load conversation");
        if (Date.now() - t0 > 20000) throw new Error("Timed out loading conversation");
      }
    } catch (e) { release(); throw e; }
    return release;
  };
"""


def connect(stop_event=None, timeout=None):
    deadline = time.time() + (CONNECT_SEC if timeout is None else timeout)
    targets = list_targets()
    if targets is None:
        raise GrokbotError("Grok Bot isn't reachable on debug port %s" % CDP_PORT)
    pages = [
        t
        for t in targets
        if isinstance(t, dict)
        and t.get("type") == "page"
        and isinstance(t.get("url"), str)
        and ("app.asar" in t.get("url") or "/renderer/index.html" in t.get("url"))
    ]
    ranked = [
        t
        for t in pages
        if "/renderer/index.html" in t.get("url", "") and "element-pick-overlay" not in t.get("url", "")
    ] + [t for t in pages if "/renderer/index.html" not in t.get("url", "")]
    best_score = -1
    best_cdp = None
    for cand in ranked[:6]:
        ws_url = cand.get("webSocketDebuggerUrl")
        left = deadline - time.time()
        if not isinstance(ws_url, str) or left <= 0:
            continue
        cdp = None
        try:
            cdp = CDP(_WS(ws_url, timeout=min(8, left), stop_event=stop_event), stop_event)
            score_raw = cdp.eval(
                'JSON.stringify({s:document.querySelectorAll(".sand-agent-item[data-agent-id]").length,b:document.querySelectorAll("button").length})',
                timeout=4,
            )
            sig = json.loads(score_raw or "{}")
            score = int(sig.get("s") or 0) * 1000 + int(sig.get("b") or 0)
            if score > best_score:
                if best_cdp is not None:
                    best_cdp.close()
                best_score = score
                best_cdp = cdp
                cdp = None
                if score >= 1000:
                    break
        except Stopped:
            if best_cdp is not None:
                best_cdp.close()
            raise
        except Exception:
            pass
        finally:
            if cdp is not None:
                cdp.close()
    if best_cdp is None:
        raise GrokbotError("Debug port is open, but no Grok Bot window was found")
    return best_cdp


def wait_ready(timeout=30, stop_event=None):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        cdp = None
        try:
            cdp = connect(stop_event)
            ready = cdp.eval('document.querySelector(".sand-agent-item[data-agent-id]") !== null', timeout=4)
            if ready:
                return True
        except Stopped:
            raise
        except Exception as exc:
            last = exc
        finally:
            if cdp is not None:
                cdp.close()
        _pause(stop_event, 0.25)
    if last:
        raise GrokbotError(str(last))
    raise GrokbotError("Grok Bot main window not ready")


def list_bots(stop_event=None):
    launch(stop_event=stop_event)
    cdp = connect(stop_event)
    try:
        bots = cdp.eval(
            "(() => { %s; return rows().map((r) => ({id:r.id,name:r.name,running:busy(r),needsInput:r.awaitingUserResponse!=null})); })()"
            % PAGE_CTX
        )
        if not isinstance(bots, list) or not bots:
            raise GrokbotError("No Bots found")
        return bots
    finally:
        cdp.close()


def pick_bot(bots, query=None):
    if not bots:
        raise GrokbotError("No Bots found")
    if not query:
        for bot in bots:
            if bot.get("name") == "Grok Bot":
                return bot
        return bots[0]
    q = str(query).strip()
    exact = [b for b in bots if b.get("id") == q or str(b.get("name") or "").lower() == q.lower()]
    if len(exact) == 1:
        return exact[0]
    partial = [b for b in bots if str(b.get("name") or "").lower().startswith(q.lower())]
    if len(exact) == 0 and len(partial) == 1:
        return partial[0]
    names = ", ".join(str(b.get("name") or "") for b in bots)
    raise GrokbotError("No unique Bot named %s. Bots: %s" % (q, names))


def send_prompt(bot_id, prompt, stop_event=None):
    """Returns the key of the prompt. After an error or a stop nothing is sent."""
    cdp = connect(stop_event)
    token = uuid.uuid4().hex
    try:
        expr = """(async () => {
          %s
          const id = %s;
          const prompt = %s;
          const send = (window.__paihuoSend = { token: %s, off: false, sent: false });
          const release = await open(id);
          try {
            await Promise.resolve(window.desktop?.main?.signalBoxIntent?.({ agentId: id, intent: "composer_focus" })).catch(() => {});
            if (send.off) return "";
            send.sent = true;
            let nonce = null;
            await journal.sendPrompt({ agentId: id, prompt, attachments: [], onNonceAssigned: (n) => { nonce = n.nonce; } });
            for (let n = 0; n < 50; n++) {
              const entry = snap(id).entries.find((e) => e.clientNonce === nonce);
              if (entry) return entry.clientNonce || entry.id;
              await new Promise((r) => setTimeout(r, 100));
            }
            return nonce;
          } finally { release(); }
        })()""" % (
            PAGE_CTX,
            json.dumps(bot_id),
            json.dumps(prompt),
            json.dumps(token),
        )
        try:
            key = cdp.eval(expr, timeout=30)
            if not key:
                raise GrokbotError("sendPrompt returned no key")
            return key
        except Exception:
            cdp.stop_event = None
            if _call_off(cdp, token):
                _stop_bot(bot_id)
            raise
    finally:
        cdp.close()


def _call_off(cdp, token):
    """Keep a script that still loads from sending. True if it may have sent."""
    try:
        return cdp.eval(
            "(() => { const s = window.__paihuoSend; if (!s || s.token !== %s) return false; "
            "s.off = true; return s.sent; })()" % json.dumps(token),
            timeout=STOP_TRY_SEC,
        )
    except Exception:
        return True


def poll_turn(bot_id, key, stop_event=None):
    cdp = connect(stop_event)
    try:
        expr = """(async () => {
          %s
          const id = %s;
          const key = %s;
          const release = await open(id);
          try {
            const row = rowOf(id);
            const all = snap(id).entries;
            const i = all.findIndex((e) => e.id === key || (e.clientNonce != null && e.clientNonce === key));
            const after = (i >= 0 ? all.slice(i + 1) : []).filter((e) => !isUser(e) && e.kind !== "tool-call");
            return {
              busy: busy(row),
              needsInput: !!(row && row.awaitingUserResponse != null),
              found: i >= 0,
              replies: after.map((e) => ({ key: e.id, streaming: !!e.isStreaming, text: textOf(e).trim() })),
            };
          } finally { release(); }
        })()""" % (
            PAGE_CTX,
            json.dumps(bot_id),
            json.dumps(key),
        )
        state = cdp.eval(expr, timeout=20)
        if not isinstance(state, dict):
            raise GrokbotError("poll returned unexpected payload")
        return state
    finally:
        cdp.close()


def _poll(bot_id, key, stop_event):
    """poll_turn(), but the window may reload: only errors in a row are the end."""
    for _ in range(POLL_TRIES - 1):
        try:
            return poll_turn(bot_id, key, stop_event)
        except Stopped:
            raise
        except Exception:
            _pause(stop_event, POLL_SEC)
    return poll_turn(bot_id, key, stop_event)


def interrupt(bot_id, timeout=15):
    """Ask the bot to stop. False if it is not busy."""
    cdp = connect(timeout=timeout)
    try:
        expr = """(async () => {
          %s
          const id = %s;
          const row = rowOf(id);
          if (!busy(row)) return false;
          const sessions = (row && row.runningSessionIds) || [];
          if (!sessions.length) await roster.interruptAgentRun({ agentId: id });
          else await Promise.allSettled(sessions.map((s) => roster.interruptAgentRun({ agentId: id, sessionId: s })));
          return true;
        })()""" % (
            PAGE_CTX,
            json.dumps(bot_id),
        )
        return bool(cdp.eval(expr, timeout=timeout))
    finally:
        cdp.close()


def _stop_bot(bot_id):
    """Interrupt the bot until it is quiet, for a few seconds at most.

    It takes a moment until a bot that has just got a prompt shows as busy.
    """
    deadline = time.time() + STOP_TRY_SEC
    asked, quiet = False, 0
    while quiet < (2 if asked else 7) and time.time() < deadline:
        try:
            busy = interrupt(bot_id, timeout=max(0.1, deadline - time.time()))
        except Exception:
            busy = False
        asked = asked or busy
        quiet = 0 if busy else quiet + 1
        time.sleep(STOP_AGAIN_SEC)


def extract_result(text):
    found = None
    if not isinstance(text, str):
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("RESULT:"):
            found = stripped[7:].strip()
    return found


def run_turn(
    prompt,
    bot_query=None,
    timeout=None,
    settle=None,
    on_started=None,
    stop_event=None,
):
    timeout = TURN_HARD_SEC if timeout is None else timeout
    settle = SETTLE_SEC if settle is None else settle
    bot = {}
    key = ""
    last_texts = []

    def outcome(status):
        text = "\n\n".join(last_texts)
        return {
            "status": status,
            "bot": bot.get("name") or "",
            "bot_id": bot.get("id") or "",
            "key": key,
            "text": text,
            "result": extract_result(text),
        }

    try:
        _pause(stop_event)
        bot = pick_bot(list_bots(stop_event), bot_query)
        if on_started is not None:
            on_started({"bot": bot.get("name") or "", "bot_id": bot.get("id") or ""})
        key = send_prompt(bot["id"], prompt, stop_event)
        t0 = last_found = time.time()
        last_busy = 0.0
        while True:
            state = _poll(bot["id"], key, stop_event)
            replies = [
                m
                for m in (state.get("replies") or [])
                if isinstance(m, dict) and (m.get("text") or "").strip()
            ]
            last_texts = [m.get("text") or "" for m in replies]
            if state.get("needsInput"):
                return outcome("needs_input")
            streaming = any(m.get("streaming") for m in replies)
            if state.get("busy") or streaming:
                last_busy = time.time()
            elif last_texts:
                if last_busy == 0:
                    last_busy = time.time()
                elif (time.time() - last_busy) >= settle:
                    return outcome("done")
            if state.get("found") or state.get("busy"):
                last_found = time.time()
            elif time.time() - last_found >= SEND_CHECK_SEC:
                raise GrokbotError(
                    "the prompt did not show up in the chat with %s" % bot.get("name")
                )
            if time.time() - t0 >= timeout:
                _stop_bot(bot["id"])
                return outcome("timeout")
            _pause(stop_event, POLL_SEC)
    except Stopped:
        if key:
            _stop_bot(bot["id"])
        return outcome("stopped")
    except Exception:
        if key:
            _stop_bot(bot["id"])
        raise
