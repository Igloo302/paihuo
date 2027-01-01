#!/usr/bin/env python3
"""Offers the Antigravity app to paihuo as an A2A agent on this computer. Stdlib only.

The app starts this program and gives it the address and the token of its own local
server; both stay in here. A task of paihuo is a conversation in the app: agentapi
starts it and sends the messages, the app's service says whether it runs, and the
answer is read from the transcript that the app writes. See the README of the plugin.
"""

import contextlib
import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "0.1.0"
HOST = "127.0.0.1"
CARD_PATH = "/.well-known/agent-card.json"
CONVERSATIONS = "product.v1.ConversationService"
LANGUAGE_SERVER = "exa.language_server_pb.LanguageServerService"
BODY_MAX = 1_000_000
DROP_MAX = 10_000_000
TEXT_MAX = 100_000  # Bytes. It is one argument of a program; Linux allows 128 KB.
READ_MAX = 8_000_000  # Of a transcript.
ANSWER_MAX = 5_000_000  # Of the app.
REASON_MAX = 200
KEEP_MAX = 1000  # Conversations.
SOCKET_SEC = 30
CALL_SEC = 10
AGENTAPI_SEC = 60
QUIET_SEC = 2  # An idle app with an answer has said its last word after that.
UNSURE_SEC = 30  # The same if the app does not say that it is idle.
RETRY_SEC = 15  # After an error the app may try again by itself.
GIVE_UP_SEC = 120  # Idle without an answer.
CANCEL_SEC = 4  # paihuo waits 5 seconds for the answer to CancelTask.
CANCEL_CALL_SEC = 1.5
CANCEL_ASK_SEC = 1
CHECK_SEC = 3
PORT_SEC = 5
LOCAL = re.compile(r"(127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})")
UUID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.I)
NAME = re.compile(r"[A-Za-z0-9_]{1,60}")
IDLE = "RUN_STATE_IDLE"
BUSY = ("RUN_STATE_RUNNING", "RUN_STATE_CANCELLING")
NOTE = (
    "This task runs in the Antigravity app. Answer its questions there. "
    "If /stop is not confirmed, stop it there."
)
WAITING = "Antigravity is waiting for you: answer its question in the app."
IS_BUSY = "the conversation is busy in Antigravity"
LOCK = threading.Lock()  # For the four below. Nobody holds it for long.
TABLE = {}  # conversation -> its latest turn; no other may be read or written
SENDING = set()  # the conversations that a message is on its way to
IDLE_SINCE = {}  # conversation -> when it was last seen busy, or first seen at all
LOGGED = {}  # the last line about each conversation and each method


class Refused(Exception):
    """A JSON-RPC error. -32602 is for an unknown context only: paihuo then sends
    its first message once more, without one. After any other code it never does."""

    def __init__(self, code, reason):
        Exception.__init__(self, reason)
        self.code = code


class AppError(Exception):
    """Why the app was of no use. `kind` is "away" if it may answer later, "method"
    if it does not know the call, "conversation" if it does not know that one."""

    def __init__(self, reason, kind=""):
        Exception.__init__(self, reason)
        self.kind = kind


def log(line):
    """One line for the app to keep: no text, title, folder, address or token."""
    with contextlib.suppress(OSError):  # The app may be gone already.
        sys.stderr.write(line + "\n")
        sys.stderr.flush()


def log_change(about, line):
    with LOCK:
        before, LOGGED[about] = LOGGED.get(about), line
    if line != before:
        log(line)


def data_path(name):
    return os.path.join(os.environ["ANTIGRAVITY_EXECUTABLE_DATA_DIR"], name)


def write_private(name, text):
    """Replace a file in the data folder. Only its owner may read it."""
    path = data_path(name)
    fd, new = tempfile.mkstemp(dir=os.path.dirname(path))  # With mode 0600.
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(new, path)
    except OSError:
        os.unlink(new)
        raise


def json_object(raw):
    """The JSON object in these bytes, or None."""
    try:
        value = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def field(value, *names):
    for name in names:
        value = value.get(name) if isinstance(value, dict) else None
    return value


def plain_name(value):
    """The name of a state or a kind; anything else could be a private text."""
    return value if isinstance(value, str) and NAME.fullmatch(value) else "?"


def short_reason(value):
    """One line of what the app or agentapi says, without its token and address."""
    text = str(field(value, "message") or value or "")
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
    text = text.replace(token, "[token]") if token else text
    return " ".join(LOCAL.sub("[app]", text).split())[:REASON_MAX]


def app_access():
    """(host, port, token) of the local server of the app."""
    place = LOCAL.fullmatch(os.environ.get("ANTIGRAVITY_LS_ADDRESS", ""))
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
    if not place or int(place.group(2)) > 65535:
        raise AppError("Antigravity gave the sidecar no local address")
    if not token:
        raise AppError("Antigravity gave the sidecar no token")
    return place.group(1).strip("[]"), int(place.group(2)), token


def ask_app(service, method, body, limit=None):
    """The JSON object that the app answers. No proxy, and no redirect is followed."""
    host, port, token = app_access()
    limit = limit or CALL_SEC
    headers = {
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
        "x-antigravity-csrf-token": token,
        "x-codeium-csrf-token": token,
    }
    conn = http.client.HTTPConnection(host, port, timeout=limit)
    # The time limit of a socket is only for each piece of the answer.
    timer = threading.Timer(limit, lambda: hang_up(sock))
    try:
        conn.connect()
        sock = conn.sock
        timer.start()
        conn.request("POST", "/%s/%s" % (service, method), json.dumps(body), headers)
        resp = conn.getresponse()
        status, found = resp.status, json_object(resp.read(ANSWER_MAX) or b"{}")
    except (OSError, http.client.HTTPException) as exc:
        log_change(method, "%s: no answer (%s)" % (method, type(exc).__name__))
        raise AppError("Antigravity does not answer", "away")
    finally:
        timer.cancel()
        conn.close()
    if status == 200 and found is not None:
        log_change(method, method + ": HTTP 200")
        return found
    code = plain_name(field(found, "code"))  # The name that Connect gives an error.
    log_change(method, "%s: HTTP %d %s" % (method, status, code))
    raise app_problem(method, status, code)


def hang_up(sock):
    with contextlib.suppress(OSError):  # It may be over already.
        sock.shutdown(socket.SHUT_RDWR)


def app_problem(method, status, code):
    if code == "not_found":
        return AppError("Antigravity does not know this conversation", "conversation")
    if status in (404, 501) or code == "unimplemented":
        return AppError("this version of Antigravity does not know " + method, "method")
    if status in (401, 403):
        reason = "Antigravity refused the token it gave the sidecar (HTTP %d); "
        return AppError(reason % status + "switch the plugin off and on")
    if status == 429 or status >= 500:
        return AppError("Antigravity does not answer", "away")
    return AppError("Antigravity gave no usable answer to " + method)


def run_state(cid, limit=None, strict=False):
    """RUN_STATE_IDLE and so on; "?" if the app says nothing of the kind. AppError if
    it is away, and with `strict` also if it does not know the question."""
    try:
        got = ask_app(CONVERSATIONS, "GetConversation", {"conversationId": cid}, limit)
    except AppError as exc:
        if exc.kind == "conversation":
            raise Refused(-32001, "the conversation is no longer in Antigravity")
        if strict or exc.kind == "away":
            raise
        return "?"
    return plain_name(field(got.get("conversation", got), "state", "runState"))


def find_agentapi():
    app_access()  # agentapi needs it too.
    path = shutil.which("agentapi")
    if path is None:
        raise AppError("agentapi was not found")
    return path


def run_agentapi(exe, *args):
    """(exit code, stdout), or None if it did not end in time."""
    proc = subprocess.Popen(
        # As bytes: the locale of the app may know fewer characters.
        [exe] + [arg.encode("utf-8") for arg in args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,  # agentapi is a script that starts a program.
    )
    try:
        out, _none = proc.communicate(timeout=AGENTAPI_SEC)
    except subprocess.TimeoutExpired:
        # It may have ended, but something that it started holds its output.
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.stdout.close()
        proc.wait()
        return None
    return proc.returncode, out.decode("utf-8", "replace")


def agentapi(gone, doubt, action, *args):
    """What agentapi printed. It runs once for a message, and nobody repeats that.
    `gone` says whether the client has hung up. paihuo does that after a /stop, and it
    does not know the task then: it must not begin, or begun() has to stop it."""
    exe = find_agentapi()
    if gone():
        raise AppError("the client has hung up")
    try:
        done = run_agentapi(exe, action, *args)
    except OSError as exc:  # It did not even begin.
        raise AppError("agentapi %s failed: %s" % (action, exc.strerror))
    if done is None:
        log("agentapi %s: no end after %g s" % (action, AGENTAPI_SEC))
        raise Refused(-32603, "agentapi did not end in %g s; %s" % (AGENTAPI_SEC, doubt))
    code, out = done
    log("agentapi %s: exit code %d" % (action, code))
    problem = printed_object(out).get("error")
    if code or problem:  # The app may have taken the text all the same.
        reason = short_reason(problem)
        end = ": " + reason if reason else " (exit code %d)" % code
        raise Refused(-32603, "agentapi %s failed%s; %s" % (action, end, doubt))
    return out


def printed_object(out):
    """The first JSON object in what agentapi printed, or an empty one."""
    try:
        return json.JSONDecoder().raw_decode(out, out.index("{"))[0]
    except (ValueError, RecursionError):
        return {}


def named_conversation(out, text):
    """The id that new-conversation printed, or None if that is not clear. One that
    is in the text of the task as well may be a conversation of the user."""
    told = field(printed_object(out), "response", "newConversation", "conversationId")
    if isinstance(told, str) and UUID.fullmatch(told):
        return told
    found = {one for one in UUID.findall(out) if one not in text}
    return found.pop() if len(found) == 1 else None


def new_turn(number, start):
    """What is kept of a turn. `start` is the size of the transcript before it."""
    return {"turn": number, "start": start, "at": time.time(), "canceled": False}


def load_table():
    """The conversations of earlier; what is not as new_turn() makes it is left out."""
    try:
        with open(data_path("conversations.json"), "rb") as fh:
            rows = json_object(fh.read())
    except FileNotFoundError:
        return {}
    if rows is None:
        log("conversations.json cannot be read")
        return {}
    kinds = {name: type(value) for name, value in new_turn(1, 0).items()}
    return {
        cid: turn
        for cid, turn in rows.items()
        if UUID.fullmatch(cid)
        and all(type(field(turn, name)) is kind for name, kind in kinds.items())
    }


def keep(cid, turn):
    """Note the latest turn of a conversation, here and for the next start."""
    with LOCK:
        if turn["turn"] < TABLE.get(cid, turn)["turn"]:
            return  # A stop that is late: the conversation has gone on.
        TABLE[cid] = turn
        for old in sorted(TABLE, key=lambda one: TABLE[one]["at"])[:-KEEP_MAX]:
            del TABLE[old]
        try:
            write_private("conversations.json", json.dumps(TABLE))
        except OSError as exc:
            # The task already runs, and this process still knows it.
            log("conversations.json cannot be written (%s)" % exc.strerror)


def find_turn(task_id):
    """(conversation, turn) of a task. Only the latest one is known."""
    cid, _colon, number = str(task_id).partition(":")
    turn = TABLE.get(cid)
    if turn is None or number != str(turn["turn"]):
        raise Refused(-32001, "Task not found")
    return cid, turn


def find_transcript(cid):
    """The file in which the app writes the steps of a conversation, or None."""
    app_data = os.path.dirname(data_path("")).rpartition("/sidecar_data/")[0]
    logs = os.path.join(app_data, "brain", cid, ".system_generated", "logs")
    # The first one has long answers in full; the second one is documented.
    for name in ("transcript_full.jsonl", "transcript.jsonl"):
        path = os.path.join(logs, name)
        if os.path.isfile(path):
            return path
    return None


def read_steps(path, start):
    """The steps that were written after `start`, a position in the file."""
    with open(path, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        if size < start:
            return None  # Undone in the app: nobody knows what belongs to this turn.
        place = max(start, size - READ_MAX)
        fh.seek(place)
        lines = fh.read(READ_MAX).split(b"\n")
    # A line that is no object is empty, or the last one, which is half written.
    steps = map(json_object, lines[1:] if place > start else lines)
    return [step for step in steps if step is not None]


def so_far(steps):
    """(what the agent said last, how the turn stands, why it failed)."""
    said, stands, why = "", "open", ""
    for step in steps:
        kind = str(step.get("type") or "")
        status = str(step.get("status") or "").upper()
        text = step.get("content")
        text = text if isinstance(text, str) and text.strip() else ""
        if "WAITING" in status:
            stands = "waiting"
        elif "CANCEL" in status:
            stands = "canceled"
        elif kind == "ERROR_MESSAGE":
            stands, why = "error", short_reason(step.get("error") or text)
        elif kind in ("USER_INPUT", "SYSTEM_MESSAGE"):
            stands = "open"
        elif kind == "PLANNER_RESPONSE":
            said = text or said
            stands = (
                "final"
                if text and not step.get("tool_calls") and "RUNNING" not in status
                else "open"
            )
        elif stands == "waiting" or (stands == "final" and "RUNNING" in status):
            stands = "open"
    return said, stands, why


def read_turn(cid, turn):
    """so_far(), the last step, and the seconds since something was written."""
    path, steps, changed = find_transcript(cid), [], turn["at"]
    try:
        if path:
            steps = read_steps(path, turn["start"])
            # Only now: what was written after the reading has to count as a change.
            changed = max(changed, os.path.getmtime(path))
    except OSError:
        path = None
    quiet = time.time() - changed
    if path is None or steps is None:
        return "", "changed" if path else "missing", "", "", quiet
    names = [plain_name(steps[-1].get(key)) for key in ("type", "status") if steps]
    return so_far(steps) + ("/".join(names), quiet)


def judge(run, canceled, stands, why, quiet, rest):
    """(state of the task, reason). Only the states in BUSY count as busy; with any
    other one, a new one too, the transcript decides. Nothing was written for `quiet`
    seconds. For `rest` the app was not busy either: a command may take minutes."""
    if run in BUSY:
        return "WORKING", ""
    if canceled and run == IDLE:
        return "CANCELED", ""
    if stands == "final" and quiet >= (QUIET_SEC if run == IDLE else UNSURE_SEC):
        return "COMPLETED", ""
    if quiet >= QUIET_SEC:
        if stands == "canceled":
            return "CANCELED", "stopped in the app"
        if stands == "changed":
            reason = "the conversation was changed in the app; read the answer there"
            return "FAILED", reason
    if stands == "error" and rest >= RETRY_SEC:
        return "FAILED", why or "the turn failed in Antigravity"
    if stands == "waiting" or rest < GIVE_UP_SEC:
        return "WORKING", ""
    if run != IDLE:
        reason = "Antigravity is silent (%s) without a final answer; " % run
        return "FAILED", reason + "the task may still be running in the app"
    if stands == "missing":
        reason = "the turn is over, but its transcript was not found; "
        return "FAILED", reason + "read the answer in the app"
    reason = "Antigravity is idle (%s) without a final answer; " % run
    return "FAILED", reason + "it may be waiting for you in the app"


def view(cid, turn, run, idle=None):
    """The task as the run state and the transcript show it. `idle` is how long the app
    has not been busy; without it, as far as this process has seen."""
    now = time.monotonic()
    with LOCK:
        IDLE_SINCE[cid] = since = now if run in BUSY else IDLE_SINCE.get(cid, now)
    said, stands, why, last, quiet = read_turn(cid, turn)
    rest = min(quiet, now - since if idle is None else idle)
    line = "%s turn %d: %s, last step %s, %s"
    log_change(cid, line % (cid[:8], turn["turn"], run, last or "none", stands))
    state, reason = judge(run, turn["canceled"], stands, why, quiet, rest)
    if state != "WORKING":
        return task(cid, turn, state, reason, said)
    note = WAITING + "\n" + NOTE if stands == "waiting" else NOTE
    return task(cid, turn, state, note + "\n\n" + said if said else note)


def task(cid, turn, state, note="", text=""):
    """A Task of A2A. A conversation is a context, and each message to it a task."""
    status = {"state": "TASK_STATE_" + state}
    if note:
        parts = [{"text": note}]
        status["message"] = {"messageId": "note", "role": "ROLE_AGENT", "parts": parts}
    found = {"id": "%s:%d" % (cid, turn["turn"]), "contextId": cid, "status": status}
    if text:
        found["artifacts"] = [{"artifactId": "answer", "parts": [{"text": text}]}]
    return found


def message_text(message):
    parts = field(message, "parts")
    texts = [field(part, "text") for part in parts] if isinstance(parts, list) else []
    text = "\n".join(text for text in texts if isinstance(text, str))
    if not text.strip():
        raise Refused(-32004, "no text")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        size = 0
    if not size or "\0" in text:
        raise Refused(-32004, "the text has characters that agentapi cannot take")
    if size > TEXT_MAX:
        reason = "the text is too long for agentapi; put it into a file and name the file"
        raise Refused(-32004, reason)
    return text


def send_message(message, gone):
    text, cid = message_text(message), field(message, "contextId")
    if not cid:
        return start(text, gone)
    if not isinstance(cid, str) or cid not in TABLE:
        raise Refused(-32602, "unknown conversation")
    with LOCK:
        if cid in SENDING:
            raise Refused(-32004, IS_BUSY)
        SENDING.add(cid)
    try:
        return go_on(cid, text, gone)
    finally:
        with LOCK:
            SENDING.discard(cid)


def start(text, gone):
    """A new conversation. All that can be checked is checked before agentapi runs."""
    look = "look in the app before you start it again"
    doubt = "the task may be running, " + look
    try:
        find_agentapi()
        ask_app(CONVERSATIONS, "ListConversations", {"pageSize": 1})
        out = agentapi(gone, doubt, "new-conversation", "--", text)
    except AppError as exc:
        raise Refused(-32603, "%s; nothing was started" % exc)
    cid = named_conversation(out, text)
    if cid is None:
        reason = "Antigravity took the task but named no conversation; "
        raise Refused(-32603, reason + look)
    return begun(cid, new_turn(1, 0), gone)


def begun(cid, turn, gone):
    """The task that agentapi has just handed to the app."""
    keep(cid, turn)
    return cancel(cid, turn) if gone() else task(cid, turn, "WORKING", NOTE)


def go_on(cid, text, gone):
    """One more message, if the conversation is there and at rest: agentapi may
    report success for one that does not exist."""
    turn = TABLE[cid]
    # send-message takes no "--" before a text that looks like an option.
    text = " " + text if text.startswith("-") else text
    doubt = "the message may have arrived, look in the app before you send it again"
    try:
        # For paihuo the last turn is over, so a new sidecar does not wait once more.
        found = view(cid, turn, run_state(cid, strict=True), GIVE_UP_SEC)
        if found["status"]["state"] == "TASK_STATE_WORKING":
            raise Refused(-32004, IS_BUSY)
        path = find_transcript(cid)
        size = os.path.getsize(path) if path else 0
        agentapi(gone, doubt, "send-message", cid, text)
    except AppError as exc:
        raise Refused(-32603, "%s; nothing was sent" % exc)
    return begun(cid, new_turn(turn["turn"] + 1, size), gone)


def cancel(cid, turn):
    """Stop a turn. If that is not certain the task still works, and paihuo says so.
    An idle app proves nothing if it was idle before: it may have the message and not
    work on it yet, or wait for the user. A stop call may do nothing then."""
    deadline = time.monotonic() + CANCEL_SEC
    called = False
    while True:
        left = max(deadline - time.monotonic(), 0.1)
        try:
            run = run_state(cid, min(CANCEL_ASK_SEC, left))
        except AppError:
            run = "?"  # A slow app may take the stop call all the same.
        found = view(cid, turn, run)
        left = deadline - time.monotonic()
        if found["status"]["state"] != "TASK_STATE_WORKING" or left < 0.1:
            return found
        busy = run in BUSY
        if not called or busy and not turn["canceled"]:
            call_stop(cid, min(CANCEL_CALL_SEC, left))
            called = True
            if busy:  # From now on idle means that it was stopped.
                turn = dict(turn, canceled=True)
                keep(cid, turn)
        time.sleep(0.2)


def call_stop(cid, limit):
    try:
        ask_app(LANGUAGE_SERVER, "CancelCascadeInvocation", {"cascadeId": cid}, limit)
    except AppError as exc:
        reason = "Antigravity did not take the stop call"
        if exc.kind == "method":
            reason = "this version of Antigravity does not know the stop call"
        raise Refused(-32002, reason + "; stop the task in the app")


def answer(call, gone):
    """The result of one JSON-RPC call."""
    method, params = field(call, "method"), field(call, "params") or {}
    known = field(call, "jsonrpc") == "2.0" and isinstance(method, str)
    if not known or not isinstance(params, dict):
        raise Refused(-32600, "Invalid Request")
    if method == "SendMessage":
        return {"task": send_message(params.get("message"), gone)}
    if method == "GetTask":
        cid, turn = find_turn(params.get("id"))
        return view(cid, turn, run_state(cid))
    if method == "CancelTask":
        return cancel(*find_turn(params.get("id")))
    raise Refused(-32601, "Method not found")


def respond(raw, gone):
    """(HTTP status, JSON-RPC reply) to the body of a request."""
    call, status, code = None, 200, -32603
    try:
        try:
            call = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            raise Refused(-32700, "Parse error")
        return 200, {"jsonrpc": "2.0", "id": field(call, "id"), "result": answer(call, gone)}
    except Refused as exc:
        code, reason = exc.code, str(exc)
    except AppError as exc:
        status = 503  # The app is away. paihuo asks again; with 200 the turn would fail.
        reason = "%s; the task may still be running in the app" % exc
    except Exception as exc:
        log_mistake(exc)
        reason = type(exc).__name__ + " in the sidecar"
    error = {"code": code, "message": reason}
    return status, {"jsonrpc": "2.0", "id": field(call, "id"), "error": error}


def log_mistake(exc):
    """Only its kind and place: its text could hold something private."""
    places = traceback.extract_tb(exc.__traceback__)
    lines = [place.lineno for place in places if place.filename == __file__]
    log("%s in line %s" % (type(exc).__name__, lines[-1] if lines else "?"))


def agent_card(port):
    url = "http://%s:%d/" % (HOST, port)
    offer = {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    about = "Runs a task as a conversation in the Antigravity app."
    skill = {"id": "run-task", "name": "Run a task", "description": about, "tags": ["task"]}
    return {
        "name": "Antigravity app",
        "description": about,
        "version": VERSION,
        "supportedInterfaces": [offer],
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [skill],
    }


class Handler(BaseHTTPRequestHandler):
    timeout = SOCKET_SEC
    server_version = "paihuo-antigravity/" + VERSION
    sys_version = ""

    def log_message(self, *_args):
        pass

    def refusal(self):
        """The HTTP status for a request that does not get in, or None."""
        port = self.server.server_port
        hosts = ("127.0.0.1:%d" % port, "localhost:%d" % port)
        if self.headers.get("Host") not in hosts or "Origin" in self.headers:
            return 403  # A web page: browsers send an Origin, paihuo does not.
        given = self.headers.get("Authorization", "").encode("utf-8")
        if not hmac.compare_digest(given, b"Bearer " + self.server.key):
            return 401
        if (self.command, self.path) not in (("GET", CARD_PATH), ("POST", "/")):
            return 404
        size = self.headers.get("Content-Length", "")
        if self.command == "POST" and not re.fullmatch("[0-9]+", size):
            return 411
        if self.command == "POST" and (len(size) > 9 or int(size) > BODY_MAX):
            return 413
        return None

    def do_GET(self):
        status = self.refusal()
        self.reply(status or 200, None if status else agent_card(self.server.server_port))

    def do_POST(self):
        status = self.refusal()
        if status:
            self.drop_body()
            self.reply(status)
        else:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            self.reply(*respond(body, self.client_has_gone))

    def client_has_gone(self):
        self.connection.settimeout(0)
        try:
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError as exc:
            return not isinstance(exc, BlockingIOError)  # That one still waits.
        finally:
            self.connection.settimeout(self.timeout)

    def drop_body(self):
        """Else the connection breaks, and the client may never see the answer."""
        size = self.headers.get("Content-Length", "")
        left = min(int(size), DROP_MAX) if re.fullmatch("[0-9]{1,9}", size) else 0
        while left > 0:
            piece = self.rfile.read(min(left, 65536))
            left = left - len(piece) if piece else 0

    def reply(self, status, value=None):
        value = value or {"error": http.client.responses[status]}
        # In ASCII: a text from the app may hold half of a surrogate pair.
        raw = json.dumps(value).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32
    allow_reuse_port = False  # Some versions of Python set it; then two could listen.
    key = b""

    def server_bind(self):
        """Without the lookup of the host name, which takes half a minute on some Macs."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, _request, _client_address):
        exc = sys.exc_info()[1]
        if not isinstance(exc, OSError):  # That is a client that has hung up.
            log_mistake(exc)


def own_key():
    """The key that paihuo has to send. It stays the same over restarts."""
    path = data_path("token")
    try:
        with open(path, encoding="ascii") as fh:
            key = fh.readline().strip()
    except (FileNotFoundError, ValueError):
        key = ""
    if not re.fullmatch("[!-~]{32,}", key):  # An empty one would let everybody in.
        key = secrets.token_urlsafe(32)
        write_private("token", key + "\n")
    os.chmod(path, 0o600)
    return key.encode("ascii")


def prepare(httpd):
    """Only with the port in hand: then no other sidecar writes these files."""
    os.makedirs(data_path(""), exist_ok=True)
    httpd.key = own_key()
    TABLE.update(load_table())


def listen(port):
    """The server, as soon as the port is free. To exit would be a restart loop."""
    line = "port %d is taken (%s); trying again every %g s"
    while True:
        try:
            return Server((HOST, port), Handler)
        except OSError as exc:
            log_change("port", line % (port, exc.strerror, PORT_SEC))
        time.sleep(PORT_SEC)


def watch_app():
    """End with the app: without it, this program would only hold the port."""
    try:
        place = app_access()[:2]
    except AppError:
        return  # Every start of a task says so.
    failed = 0
    while failed < 3:
        time.sleep(CHECK_SEC)
        try:
            socket.create_connection(place, timeout=CHECK_SEC).close()
            failed = 0
        except (ConnectionRefusedError, socket.timeout):
            failed += 1
        except OSError:
            pass  # Such as no free file in here: it says nothing about the app.
    log("the app has gone")
    os._exit(1)  # An app that has only restarted its server starts it anew.


def main():
    port = sys.argv[1] if len(sys.argv) == 2 else ""
    given = re.fullmatch("[0-9]{1,5}", port) and 0 < int(port) < 65536
    if not given or not os.environ.get("ANTIGRAVITY_EXECUTABLE_DATA_DIR"):
        sys.exit("The Antigravity app starts this program: server.py PORT")
    threading.Thread(target=watch_app, daemon=True).start()
    httpd = listen(int(port))
    prepare(httpd)
    log("paihuo sidecar %s, listening on %s:%s" % (VERSION, HOST, port))
    httpd.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except Exception as mistake:
        log_mistake(mistake)
        sys.exit(1)
