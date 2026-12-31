#!/usr/bin/env python3
"""Experimental Doubao Work desktop bridge over local CDP.

No login-state access, no decryption, no coordinate clicks.
Not guaranteed for long-term maintenance: Doubao UI updates may break it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

# The folder of paihuo, seen from plugins/doubao. An update replaces the folder of the
# plugin, and the sign-in has to last.
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _port(name, default):
    raw = os.environ.get(name) or default
    if not re.fullmatch("[0-9]{1,5}", raw) or not 1 <= int(raw) <= 65535:
        raise SystemExit("%s must be a number from 1 to 65535, not %.40r" % (name, raw))
    return int(raw)


CDP_PORT = _port("DOUBAO_CDP_PORT", "9334")
DEFAULT_APP_PATHS = (
    "/Applications/DoubaoWork.app",
    os.path.expanduser("~/Applications/DoubaoWork.app"),
    "/Applications/Doubao.app",
    os.path.expanduser("~/Applications/Doubao.app"),
)


def _default_app_path():
    env_app = os.environ.get("DOUBAO_APP")
    if env_app:
        return env_app
    for path in DEFAULT_APP_PATHS:
        if os.path.exists(path):
            return path
    return "/Applications/DoubaoWork.app"


APP_PATH = _default_app_path()
# Relative to the folder of paihuo, not to workspace/, where a plugin runs.
PROFILE_DIR = os.path.join(BASE_DIR, os.environ.get("DOUBAO_PROFILE") or "doubao-profile")
TURN_HARD_SEC = 600
LOAD_TIMEOUT_SEC = 30
CONNECT_SEC = 20
POLL_SEC = 1
POLL_TRIES = 5  # so many failed polls in a row end the turn
SEND_CHECK_SEC = 15
LOCAL_SETTLE_SEC = 5  # so long the page may leave open where the task runs
STOP_TRY_SEC = 4  # less than the 5 seconds until paihuo kills the plugin
STOP_AGAIN_SEC = 0.3
CHAT_URL_RE = re.compile(
    r"^(?:doubao|doubaowork|chrome)://(?:doubao|doubaowork)-chat/chat",
    re.IGNORECASE,
)
SPENT_RE = re.compile(
    r"^(本月|本周|今日|今天)额度已用完"
    r"(?:[，,]\s*(下个月|下月|下周|明天|明日)恢复为你服务)?[。！!.]?"
)
SPENT_MAX_CHARS = 160
# Kinds of blocks in a message.
TEXT = 10000
THOUGHT = 10040
TOOLS = {
    10008: "运行代码",
    10016: "调用工具",
    10019: "操作文件",
    10020: "生成文件",
    10021: "写代码文件",
    10022: "编程",
    10024: "调用工具",
    10028: "打开本地文件夹",
    10030: "生成产物",
    10041: "请求确认操作",
    10047: "操作电脑",
    10058: "修改产物",
    10063: "读写本地文件",
    10066: "申请权限",
    10068: "操作电脑",
    10069: "操作浏览器",
    10071: "调用工具",
    10083: "运行代码",
    10086: "调用 MCP",
    10087: "改代码",
    10100: "操作电脑",
}
LOCAL_FILE_TOOLS = (10028, 10063)
RUNTIME = {1: "cloud", 2: "local", 3: "cloud"}
IN_WINDOW = "What it has written is in the window of Doubao Work"
# A proxy from the environment is of no use for a port of this computer.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class DoubaoError(Exception):
    pass


class NotInCloud(DoubaoError):
    """The task runs on this computer, or the page does not say where."""


class Stopped(DoubaoError):
    """The stop_event of the turn is set."""


def _pause(stop_event, seconds=0):
    """Sleep, but raise Stopped as soon as the turn is to end."""
    if stop_event is None:
        time.sleep(seconds)
    elif stop_event.wait(seconds):
        raise Stopped("stopped")


def missing():
    """Why this bridge cannot be used on this computer, or an empty string."""
    return "" if os.path.exists(APP_PATH) else "Doubao Work app not found: %s" % APP_PATH


def is_chat_url(url):
    return isinstance(url, str) and CHAT_URL_RE.match(url) is not None


def owns(targets):
    if not isinstance(targets, list):
        return False
    return any(
        isinstance(t, dict) and t.get("type") == "page" and is_chat_url(t.get("url") or "")
        for t in targets
    )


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


def _port_is_open(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    except (OSError, OverflowError):
        return False
    return True


def _profile_active_port(profile_dir=None):
    """Read only line 1 (port number) of profile/DevToolsActivePort."""
    base = PROFILE_DIR if profile_dir is None else profile_dir
    path = os.path.join(base, "DevToolsActivePort")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            first = fh.readline().strip()
        if re.fullmatch("[0-9]{1,5}", first) and 1 <= int(first) <= 65535:
            return int(first)
    except OSError:
        return None
    return None


def find_running_port(port=None, profile_dir=None):
    cfg_port = CDP_PORT if port is None else port
    seen = set()
    candidates = [cfg_port]
    active = _profile_active_port(profile_dir)
    if active:
        candidates.append(active)
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        targets = list_targets(cand)
        if targets is not None and owns(targets):
            return cand
    return None


def _bundle_and_binary(app_path):
    text = str(app_path or "")
    idx = text.find(".app/Contents/MacOS/")
    if idx >= 0:
        return text[: idx + 4], text
    if text.endswith(".app"):
        return text, os.path.join(text, "Contents", "MacOS") + "/"
    return "", text


def _line_matches_app(line, binary_hint):
    if " --type=" in line:
        return False
    if binary_hint:
        if binary_hint.endswith("/"):
            if line.startswith(binary_hint):
                return True
        elif line == binary_hint or line.startswith(binary_hint + " "):
            return True
    markers = (
        "DoubaoWork.app/Contents/MacOS/DoubaoWork",
        "Doubao.app/Contents/MacOS/Doubao",
    )
    # They are two apps: if it is clear which one is used, the other does not matter.
    own = [marker for marker in markers if os.path.dirname(marker) in binary_hint]
    for marker in own or markers:
        pos = line.find(marker)
        if pos >= 0:
            end = pos + len(marker)
            if end == len(line) or line[end] == " ":
                return True
    return False


def _running_copies():
    _bundle, binary_hint = _bundle_and_binary(APP_PATH)
    try:
        proc = subprocess.run(
            ["ps", "-axww", "-o", "command="],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode != 0:
            return []
    except (OSError, subprocess.TimeoutExpired):
        return []
    lines = []
    for raw in proc.stdout.splitlines():
        line = raw.strip()
        if line and _line_matches_app(line, binary_hint):
            lines.append(line)
    return lines


def _matches_profile(line, profile_dir):
    for cand in {profile_dir, os.path.realpath(profile_dir)}:
        flag = "--user-data-dir=%s" % cand
        pos = line.find(flag)
        if pos >= 0:
            end = pos + len(flag)
            if end == len(line) or line[end] == " ":
                return True
    return False


def _start_app(port=None, profile_dir=None):
    port = CDP_PORT if port is None else port
    profile_dir = PROFILE_DIR if profile_dir is None else profile_dir
    os.makedirs(profile_dir, mode=0o700, exist_ok=True)
    try:
        os.chmod(profile_dir, 0o700)
    except OSError:
        pass
    try:
        os.unlink(os.path.join(profile_dir, "DevToolsActivePort"))
    except OSError:
        pass
    cdp_args = [
        "--remote-debugging-port=%s" % port,
        "--remote-debugging-address=127.0.0.1",
        "--user-data-dir=%s" % profile_dir,
    ]
    bundle, binary = _bundle_and_binary(APP_PATH)
    if sys.platform == "darwin" and bundle:
        args = ["/usr/bin/open", "-n", "-a", bundle, "--args"] + cdp_args
    else:
        args = [binary] + cdp_args
    subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,  # It stays open when the session ends.
    )


def launch(timeout=45, stop_event=None, port=None, profile_dir=None):
    port = CDP_PORT if port is None else port
    profile_dir = PROFILE_DIR if profile_dir is None else profile_dir
    found = find_running_port(port, profile_dir)
    if found is not None:
        return {"port": found, "launched": False}
    problem = missing()
    if problem:
        raise DoubaoError(problem)
    copies = _running_copies()
    own_starting = any(
        _matches_profile(line, profile_dir) and "--remote-debugging-port=" in line
        for line in copies
    )
    if not own_starting:
        if copies:
            raise DoubaoError(
                "Doubao Work (%s) is already running without debug port %s / dedicated profile. "
                "Quit it and try again; paihuo then starts it with the debug port"
                % (APP_PATH, port)
            )
        if _port_is_open(port):
            raise DoubaoError(
                "port %s is in use by another program. Set DOUBAO_CDP_PORT to another port"
                % port
            )
        _start_app(port, profile_dir)
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = find_running_port(port, profile_dir)
        if found is not None:
            return {"port": found, "launched": not own_starting}
        _pause(stop_event, 0.25)
    raise DoubaoError("Doubao Work started but debug port %s never opened" % port)


def _validate_loopback_ws(url):
    parsed = urlparse(url)
    if parsed.scheme != "ws":
        raise DoubaoError("CDP WebSocket URL must use ws:// scheme")
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise DoubaoError("CDP WebSocket URL must target loopback host")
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
                    raise DoubaoError("CDP websocket handshake timed out")
                self._rx = b""
                if self.wait(0.2):
                    buf += self._rx
            header, rest = buf.split(b"\r\n\r\n", 1)
            if b"101" not in header.split(b"\r\n", 1)[0]:
                raise DoubaoError("CDP websocket handshake failed")
            accept = base64.b64encode(
                hashlib.sha1(
                    (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                ).digest()
            )
            if accept not in header:
                raise DoubaoError("CDP websocket accept mismatch")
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
                raise DoubaoError("CDP websocket closed")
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
                raise DoubaoError("CDP websocket closed")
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
                raise DoubaoError("CDP websocket closed")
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
                raise DoubaoError("%s timed out" % method)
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
                raise DoubaoError(err.get("message") or str(err))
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
            raise DoubaoError("Runtime.evaluate returned no result")
        details = result.get("exceptionDetails")
        if details:
            exc = details.get("exception") or {}
            raise DoubaoError(exc.get("description") or details.get("text") or "eval failed")
        inner = result.get("result") or {}
        return inner.get("value")

    def close(self):
        self.ws.close()


def connect(port=None, profile_dir=None, stop_event=None, timeout=None):
    deadline = time.time() + (CONNECT_SEC if timeout is None else timeout)
    active_port = port if port is not None else find_running_port(profile_dir=profile_dir)
    if not active_port:
        raise DoubaoError("Doubao Work isn't reachable on debug port %s" % CDP_PORT)
    targets = list_targets(active_port)
    if targets is None:
        raise DoubaoError("Doubao Work isn't reachable on debug port %s" % active_port)
    pages = [
        t
        for t in targets
        if isinstance(t, dict)
        and t.get("type") == "page"
        and is_chat_url(t.get("url") or "")
        and isinstance(t.get("webSocketDebuggerUrl"), str)
    ]
    for page in pages:
        left = deadline - time.time()
        if left <= 0:
            break
        ws_url = page["webSocketDebuggerUrl"]
        try:
            cdp = CDP(_WS(ws_url, timeout=min(8, left), stop_event=stop_event), stop_event=stop_event)
            return cdp, active_port
        except Stopped:
            raise
        except Exception:
            continue
    raise DoubaoError("Debug port %s is open, but no Doubao Work chat page was found" % active_port)


def close_browser(port=None, profile_dir=None, timeout=5):
    active_port = port if port is not None else find_running_port(profile_dir=profile_dir)
    if not active_port:
        return False
    ws_url = None
    try:
        ver = _http_json("http://127.0.0.1:%s/json/version" % active_port, timeout=min(2, timeout))
        if isinstance(ver, dict) and isinstance(ver.get("webSocketDebuggerUrl"), str):
            ws_url = ver["webSocketDebuggerUrl"]
    except Exception:
        ws_url = None
    cdp = None
    try:
        if ws_url:
            cdp = CDP(_WS(ws_url, timeout=timeout))
        else:
            cdp, _ = connect(port=active_port, profile_dir=profile_dir, timeout=timeout)
        cdp.send("Browser.close", timeout=timeout)
    except Exception:
        pass
    finally:
        if cdp is not None:
            cdp.close()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _port_is_open(active_port):
            return True
        time.sleep(0.1)
    return not _port_is_open(active_port)


# Page-side helpers: 100% DOM / React fiber / ProseMirror API, no coordinates.
LIB_JS = r"""
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const press = (el) => {
  for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
    el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window }));
  }
};
const dismiss = async () => {
  if (!$$("[role=menu]").some((m) => $$("[role=menuitem]", m).length)) return;
  const at = $(".ProseMirror") || document.body;
  for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup"]) {
    at.dispatchEvent(new PointerEvent(t, { bubbles: true, cancelable: true, view: window, pointerType: "mouse" }));
  }
  await wait(200);
};
const message = (el) => {
  if (!el) return null;
  const k = Object.keys(el).find((k) => k.startsWith("__reactFiber"));
  let f = k && el[k];
  for (let d = 0; f && d < 40; d++, f = f.return) {
    const m = f.memoizedProps && f.memoizedProps.message;
    if (m && m.message_id !== undefined && m.content_blocks_v2) return m;
  }
  return null;
};
"""


def _js(body):
    return "(async () => { %s\n%s })()" % (LIB_JS, body)


STATE_JS = _js(r"""
  const sb = $("[data-testid=sidebar_bottom]");
  const login = sb ? $$("button, [role=button]", sb).some((b) => (b.innerText || "").trim() === "登录") : false;
  const out = location.href.includes("from_logout");
  return {
    url: location.href,
    hasSidebar: !!sb,
    loggedOut: login || out,
    signedIn: !!sb && !login && !out,
    input: !!($(".ProseMirror") && $(".ProseMirror").editor),
    hasNewTask: !!$("[data-testid=create_office_task_button]"),
    sends: $$("[data-testid=send_message]").length,
  };
""")

NEW_TASK_JS = _js(r"""
  const b = $("[data-testid=create_office_task_button] [role=button]") || $("[data-testid=create_office_task_button]");
  if (!b) return "no new-task button";
  b.click();
  for (let i = 0; i < 50; i++) {
    await wait(100);
    const ready = !$$("[data-testid=send_message]").length && $(".ProseMirror") && $(".ProseMirror").editor;
    if (ready && /\/chat\/?$/.test(location.pathname + "")) return "";
    if (ready && !/\/chat\/\d/.test(location.href)) return "";
  }
  return "the new task did not open";
""")

CLOUD_JS = _js(r"""
  const MODE = /^(本地运行|云端运行|本地电脑|云电脑)$/;
  const modeBtn = () =>
    $("[data-testid=chat_input_action_mode]") ||
    $$("[data-testid=config-action-toolbar] button[aria-haspopup=menu]").find(
      (b) => MODE.test((b.innerText || "").trim()) || MODE.test((b.getAttribute("aria-label") || "").trim())
    );
  const label = () => {
    const b = modeBtn();
    return b && b.isConnected !== false ? ((b.innerText || "").trim() || (b.getAttribute("aria-label") || "").trim()) : null;
  };
  const isCloud = (t) => t === "云电脑" || t === "云端运行";
  const settled = async (want) => {
    let last = null;
    let same = 0;
    for (let i = 0; i < 30; i++) {
      const now = label();
      same = now === last ? same + 1 : 0;
      last = now;
      if (same >= 2 && now !== null && (!want || (want === "cloud" ? isCloud(now) : now === want))) return now;
      await wait(100);
    }
    return last;
  };
  const now = await settled();
  if (now === null) return "no mode button";
  if (isCloud(now)) return "";
  const find = () => $$("[role=menuitem]").find((e) => /云电脑|云端运行/.test(e.innerText || ""));
  let it = null;
  for (let i = 0; i < 50 && !it; i++) {
    const b = modeBtn();
    if (i % 10 === 0 && b && !$$("[role=menuitem]").length) {
      if ($("[data-testid=chat_input_action_mode]")) press(b);
      else b.click();
    }
    await wait(100);
    it = find();
  }
  if (!it) return "no cloud option in the mode menu";
  press(it);
  const after = await settled("cloud");
  return after !== null && isCloud(after) ? "" : "the mode stayed " + (after ?? "");
""")


def fill_js(text):
    lines_json = json.dumps(str(text).split("\n"))
    return _js(
        """
  await dismiss();
  const ed = $(".ProseMirror") && $(".ProseMirror").editor;
  if (!ed) return -1;
  const lines = %s;
  ed.chain().clearContent(true).insertContent(
    lines.map((l) => ({ type: "paragraph", content: l ? [{ type: "text", text: l }] : [] }))
  ).focus("end").run();
  return ed.getText({ blockSeparator: "\\n" }).length;
"""
        % lines_json
    )


SEND_JS = _js(r"""
  await dismiss();
  const b = $("[data-testid=chat_input_send_button]");
  if (!b || b.disabled || b.getAttribute("aria-disabled") === "true") return false;
  b.click();
  return true;
""")

READ_JS = _js(
    """
  const sends = $$("[data-testid=send_message]");
  const MODE = /^(本地运行|云端运行|本地电脑|云电脑)$/;
  const mb =
    $("[data-testid=chat_input_action_mode]") ||
    $$("[data-testid=config-action-toolbar] button[aria-haspopup=menu]").find(
      (b) => MODE.test((b.innerText || "").trim()) || MODE.test((b.getAttribute("aria-label") || "").trim())
    );
  const mode = mb ? ((mb.innerText || "").trim() || (mb.getAttribute("aria-label") || "").trim()) : "";
  const RUNTIME = %s;
  const said = (el) => {
    const k = el && Object.keys(el).find((k) => k.startsWith("__reactFiber"));
    let f = k && el[k];
    for (let d = 0; f && d < 40; d++, f = f.return) {
      const m = f.memoizedProps && f.memoizedProps.message;
      if (m && m.ext && typeof m.ext === "object") return m;
    }
    return null;
  };
  const places = [];
  for (const el of [...sends, ...$$("[data-testid=receive_message]")]) {
    const m = said(el);
    let p = m && m.ext.general_task_param;
    if (typeof p === "string") { try { p = JSON.parse(p); } catch (e) { p = null; } }
    const at = p && typeof p === "object" ? RUNTIME[Number(p.runtime_type)] : "";
    if (at) places.push(at);
  }
  const runtime = places.includes("local") ? "local" : places.length ? "cloud" : "";
  const r = message($$("[data-testid=receive_message]").pop());
  if (!r) {
    return { sends: sends.length, reply: false, mode, runtime, blocks: [], finished: false, url: location.href };
  }
  const blocks = (r.content_blocks_v2 || []).filter(Boolean).map((b) => {
    const t = b.content && b.content.text_block;
    const text = t && typeof t.text === "string" ? t.text : "";
    return { id: b.block_id, parent: b.parent_id, type: b.block_type, text };
  });
  const ext = r.ext || {};
  return {
    sends: sends.length,
    reply: true,
    mode,
    runtime,
    blocks,
    finished: ext.is_finish === "1" || !!(r.final_status && r.final_status.session),
    status: (r.final_status && r.final_status.session) || "",
    reason: ext.finish_reason_chat || "",
    error: r.error_details ? JSON.stringify(r.error_details) : "",
    url: location.href,
  };
"""
    % json.dumps({str(k): v for k, v in RUNTIME.items()})
)

STOP_JS = _js(r"""
  const shown = (e) => !String(e.getAttribute("class") || "").split(/\s+/).includes("!hidden");
  const b = $$("[data-testid=chat_input_local_break_button]").find(shown) || $("[data-testid=stop_generate]");
  if (!b) return false;
  press(b);
  for (let i = 0; i < 5; i++) {
    await wait(100);
    const ok = $$("[role=dialog] button, [role=alertdialog] button").find(
      (e) => /^(停止|确定|确认)/.test((e.innerText || "").trim())
    );
    if (ok) { press(ok); break; }
  }
  return true;
""")


def read_blocks(blocks):
    """The answer in a message: (the text after the last tool, the name of that tool).

    What the app says between its tools is only about its work. A block can be inside
    another one, and text inside a thought or a tool is no answer.
    """
    numbers = {block["id"]: n for n, block in enumerate(blocks) if block.get("id")}
    last, tool, said = [], "", []
    for n, block in enumerate(blocks):
        way = []  # From the outermost block around this one to itself.
        while n is not None and n not in way:
            way.insert(0, n)
            n = numbers.get(blocks[n].get("parent"))
        kinds = [blocks[n].get("type") for n in way]
        if kinds[-1] in TOOLS:
            if way > last:
                last, tool = way, TOOLS[kinds[-1]]
        elif kinds[-1] == TEXT and THOUGHT not in kinds and not TOOLS.keys() & kinds:
            said.append((way, block.get("text") or ""))
    return "".join(text for way, text in said if way > last), tool


def cloud_doubt(runtime, mode, blocks):
    """Why the task may not be in the cloud, or "", and whether that is clear at once."""
    label = "" if "云" in mode else mode
    if runtime == "local":
        shown = " (%s)" % label if label else ""
        return "Doubao Work switched from the cloud to this computer" + shown, True
    if runtime:
        return "", False
    kinds = [block.get("type") for block in blocks]
    files = [kind for kind in kinds if kind in LOCAL_FILE_TOOLS]
    tools = files or [kind for kind in kinds if kind in TOOLS]
    if label and not files:
        seen = "is set to " + label
    elif files or (tools and not mode):
        seen = "uses a tool (%s)" % TOOLS[tools[-1]]
    else:
        return "", False
    return "Doubao Work %s, and its page does not say where the task runs" % seen, bool(files)


def spent_notice(text):
    t = str(text or "").strip()
    if not t or len(t) > SPENT_MAX_CHARS:
        return None
    match = SPENT_RE.match(t)
    if not match:
        return None
    rest = [s.strip() for s in re.split(r"[。！!\n]+", t[match.end() :]) if s.strip()]
    if not all(s.startswith("升级") and len(s) <= 30 for s in rest):
        return None
    return re.sub(r"\s*\n\s*", " ", t)


def extract_result(text):
    found = None
    if not isinstance(text, str):
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("RESULT:"):
            found = stripped[7:].strip()
    return found


def _wait_ready(cdp, timeout=None):
    limit = LOAD_TIMEOUT_SEC if timeout is None else timeout
    deadline = time.time() + limit
    while time.time() < deadline:
        st = cdp.eval(STATE_JS, timeout=10)
        if isinstance(st, dict):
            if st.get("loggedOut"):
                raise DoubaoError(
                    "Doubao Work is not signed in. Run: python3 %s launch and sign in."
                    % os.path.abspath(__file__)
                )
            if st.get("signedIn") and (st.get("input") or st.get("hasNewTask")):
                return st
        _pause(cdp.stop_event, 0.3)
    raise DoubaoError("Timed out waiting for Doubao Work chat window to load")


def _reconnect(cdp, active_port, profile_dir):
    fresh, _ = connect(port=active_port, profile_dir=profile_dir, stop_event=cdp.stop_event)
    cdp.close()
    cdp.ws = fresh.ws


def _poll(cdp, active_port, profile_dir):
    failed = 0
    while True:
        try:
            if failed:
                _reconnect(cdp, active_port, profile_dir)
            snap = cdp.eval(READ_JS, timeout=20)
            if isinstance(snap, dict):
                return snap
            raise DoubaoError("Doubao Work page returned no snapshot")
        except Stopped:
            raise
        except Exception:
            failed += 1
            if failed >= POLL_TRIES:
                raise
        _pause(cdp.stop_event, POLL_SEC)


def _stop_once(active_port, profile_dir, timeout):
    cdp = None
    try:
        cdp, _ = connect(port=active_port, profile_dir=profile_dir, timeout=timeout)
        return bool(cdp.eval(STOP_JS, timeout=timeout))
    finally:
        if cdp is not None:
            cdp.close()


def _stop_task(active_port, profile_dir):
    """Click the stop control until the task goes quiet, for a few seconds at most.

    Returns whether that worked: it was there, and then it was gone.
    """
    deadline = time.time() + STOP_TRY_SEC
    pressed = False
    quiet = 0
    while quiet < (2 if pressed else 7) and time.time() < deadline:
        try:
            active = _stop_once(active_port, profile_dir, max(0.1, deadline - time.time()))
        except Exception:
            quiet = 0
            time.sleep(STOP_AGAIN_SEC)
            continue
        pressed = pressed or active
        quiet = 0 if active else quiet + 1
        time.sleep(STOP_AGAIN_SEC)
    return pressed and quiet > 0


def _send_enter(cdp):
    cdp.send(
        "Input.dispatchKeyEvent",
        {
            "type": "keyDown",
            "key": "Enter",
            "code": "Enter",
            "text": "\r",
            "windowsVirtualKeyCode": 13,
            "nativeVirtualKeyCode": 13,
        },
        timeout=10,
    )
    cdp.send(
        "Input.dispatchKeyEvent",
        {
            "type": "keyUp",
            "key": "Enter",
            "code": "Enter",
            "windowsVirtualKeyCode": 13,
            "nativeVirtualKeyCode": 13,
        },
        timeout=10,
    )


def run_turn(
    prompt,
    timeout=None,
    on_started=None,
    stop_event=None,
    port=None,
    profile_dir=None,
    local_ok=False,
):
    """Give the app a task, in the cloud, and wait for the answer.

    Without `local_ok` the task is stopped if the app goes on on this computer, or
    uses tools and does not show that it is in the cloud.
    """
    timeout = TURN_HARD_SEC if timeout is None else timeout
    profile_dir = PROFILE_DIR if profile_dir is None else profile_dir
    cdp = None
    active_port = port if port is not None else CDP_PORT
    sent = False
    last_text = ""

    def outcome(status):
        return {
            "status": status,
            "port": active_port,
            "text": last_text,
            "result": extract_result(last_text),
        }

    try:
        _pause(stop_event)
        info = launch(stop_event=stop_event, port=port, profile_dir=profile_dir)
        active_port = info["port"]
        cdp, active_port = connect(port=active_port, profile_dir=profile_dir, stop_event=stop_event)
        _wait_ready(cdp)

        _pause(stop_event)
        err = cdp.eval(NEW_TASK_JS, timeout=15)
        if err:
            raise DoubaoError("Doubao Work new task failed: %s" % err)

        _pause(stop_event)
        err = cdp.eval(CLOUD_JS, timeout=15)
        if err:
            raise DoubaoError("Doubao Work cloud mode switch failed: %s" % err)

        _pause(stop_event)
        typed = cdp.eval(fill_js(prompt), timeout=15)
        if not isinstance(typed, (int, float)) or typed < 0 or (prompt.strip() and typed == 0):
            raise DoubaoError("the prompt could not be typed into the editor")

        _pause(stop_event)
        sent = True
        if not cdp.eval(SEND_JS, timeout=10):
            _send_enter(cdp)
        if on_started is not None:
            on_started({"port": active_port})

        t0 = time.time()
        sent_confirmed = False
        doubt_since = 0.0
        while True:
            snap = _poll(cdp, active_port, profile_dir)
            if int(snap.get("sends") or 0) > 0:
                sent_confirmed = True
            elif (time.time() - t0) >= SEND_CHECK_SEC:
                raise DoubaoError("the prompt did not show up in Doubao Work")

            blocks = snap.get("blocks") or []
            doubt, sure = cloud_doubt(snap.get("runtime") or "", snap.get("mode") or "", blocks)
            if local_ok or not doubt or not (sure or sent_confirmed):
                doubt_since = 0.0
            elif doubt_since == 0.0:
                doubt_since = time.time()
            if doubt_since > 0.0 and (
                sure
                or snap.get("finished")
                or (time.time() - doubt_since) >= LOCAL_SETTLE_SEC
            ):
                sent = False  # It is stopped here, to say whether that worked.
                if _stop_task(active_port, profile_dir):
                    end = "task stopped"
                elif snap.get("finished"):
                    end = "it has finished, and its answer is not used"
                else:
                    end = "it may still be running: look at the window of Doubao Work"
                raise NotInCloud("%s; %s" % (doubt, end))

            last_text, tool = read_blocks(blocks)

            if snap.get("finished"):
                notice = spent_notice(last_text)
                if notice:
                    raise DoubaoError("Doubao Work quota exhausted: %s" % notice)
                reason = str(snap.get("reason") or "")
                error = snap.get("error") or ""
                # If it succeeded and gave an answer, it got over the error.
                good = reason.lower().startswith("succeed") and (last_text.strip() or not error)
                if (reason or error) and not good:
                    words = dict.fromkeys((str(snap.get("status") or ""), reason, error))
                    raise DoubaoError(
                        "Doubao Work did not finish the task (%.300s). %s"
                        % (", ".join(filter(None, words)), IN_WINDOW)
                    )
                if tool and not last_text.strip():
                    raise DoubaoError(
                        "Doubao Work ended with a tool (%s) and wrote no answer after it. %s"
                        % (tool, IN_WINDOW)
                    )
                return outcome("done")

            if (time.time() - t0) >= timeout:
                _stop_task(active_port, profile_dir)
                return outcome("timeout")
            _pause(stop_event, POLL_SEC)
    except Stopped:
        if sent:
            _stop_task(active_port, profile_dir)
        return outcome("stopped")
    except Exception:
        if sent:
            _stop_task(active_port, profile_dir)
        raise
    finally:
        if cdp is not None:
            cdp.close()


def status_info(port=None, profile_dir=None):
    profile_dir = PROFILE_DIR if profile_dir is None else profile_dir
    found = find_running_port(port=port, profile_dir=profile_dir)
    return {
        "ok": found is not None,
        "port": found if found is not None else (CDP_PORT if port is None else port),
        "app": APP_PATH,
        "profile": profile_dir,
    }


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else "check"
    if cmd == "check":
        print(json.dumps(status_info(), ensure_ascii=False, indent=2))
        return 0
    if cmd == "launch":
        print(json.dumps(launch(), ensure_ascii=False, indent=2))
        return 0
    if cmd == "close":
        print(json.dumps({"closed": close_browser()}, ensure_ascii=False, indent=2))
        return 0
    if cmd == "run":
        if len(args) < 2:
            print("usage: doubao_desktop.py run <prompt>", file=sys.stderr)
            return 2
        prompt = " ".join(args[1:])
        res = run_turn(prompt)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "done" else 1
    print("usage: doubao_desktop.py [check|launch|run <prompt>|close]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DoubaoError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        sys.exit(1)
