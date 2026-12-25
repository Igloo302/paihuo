"""Stands in for the Antigravity app: its local server, its transcripts and agentapi.

A turn runs until the test says what became of it. agentapi is a small program that
asks the server here what to print, so every call is counted in one place.
"""

import contextlib
import http.client
import importlib.util
import json
import os
import re
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from tests.harness import ROOT, load_module
from tests.stub_a2a import RemoteCase

PLUGIN = os.path.join(ROOT, "examples", "antigravity")
SIDECAR = os.path.join(PLUGIN, "sidecars", "a2a", "server.py")
IDLE, RUNNING = "RUN_STATE_IDLE", "RUN_STATE_RUNNING"
STOP = "exa.language_server_pb.LanguageServerService/CancelCascadeInvocation"
SERVICE = "product.v1.ConversationService/"
# Like the real one: a script that starts a program. What it says here is private.
AGENTAPI = """#!/bin/sh
echo "$ANTIGRAVITY_CSRF_TOKEN $*" >&2
'%s' "$0.py" "$@"
"""
PROGRAM = """
import http.client, json, os, sys, time
app = http.client.HTTPConnection(os.environ["ANTIGRAVITY_LS_ADDRESS"])
head = {"x-antigravity-csrf-token": os.environ["ANTIGRAVITY_CSRF_TOKEN"], "x-pid": os.getpid()}
app.request("POST", "/agentapi", json.dumps(sys.argv[1:]), head)
code, out, delay = json.loads(app.getresponse().read())
time.sleep(delay)
sys.stdout.write(out)
sys.exit(code)
"""


def load_sidecar():
    """The program as a module, with nothing started."""
    name = "sidecar_" + uuid.uuid4().hex
    spec = importlib.util.spec_from_file_location(name, SIDECAR)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "dont_write_bytecode", True):  # Not into examples/.
        spec.loader.exec_module(module)
    return module


class StubApp(object):
    def __init__(self, folder):
        self.home = os.path.join(folder, ".gemini", "antigravity")
        self.data = os.path.join(self.home, "sidecar_data", "paihuo", "a2a", "data")
        self.tools = os.path.join(folder, "tools")
        self.calls = []  # (what was asked for, its body)
        self.states = {}  # conversation -> its run state
        self.faults = {}  # method -> [(HTTP status, body, headers, delay)], used up
        self.tells = []  # What agentapi does instead: (exit code, stdout, delay)
        self.pid = None  # That of the last agentapi.
        self.logs = ["transcript.jsonl", "transcript_full.jsonl"]
        self.stops = True  # Whether the stop call has an effect.
        self.late = False  # Whether a message that has arrived does not begin yet.
        self.wraps = False  # Whether an answer has the conversation in an object.
        self.open()
        os.makedirs(self.tools)
        path = os.path.join(self.tools, "agentapi")
        with open(path, "w") as fh:
            fh.write(AGENTAPI % sys.executable)
        with open(path + ".py", "w") as fh:
            fh.write(PROGRAM)
        os.chmod(path, 0o755)

    def open(self):
        """Start the local server; every start has another address and token."""
        self.token = "csrf-" + uuid.uuid4().hex
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # It keeps a connection open, as the app does.

            def handle(self):
                with contextlib.suppress(ConnectionResetError):
                    super().handle()

            def log_message(self, *_args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                known = self.headers.get("x-antigravity-csrf-token") == stub.token
                answer = (401, "{}", {}, 0)
                if known:
                    stub.pid = int(self.headers.get("x-pid") or stub.pid or 0)
                    answer = stub.answer(self.path[1:], json.loads(body.decode("utf-8")))
                self.reply(*answer)

            def reply(self, status, text, headers, delay):
                time.sleep(delay)
                raw = text.encode("utf-8")
                try:
                    self.send_response(status)
                    for name, value in headers.items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass  # The sidecar did not wait.

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.address = "127.0.0.1:%d" % self.httpd.server_address[1]
        thread = threading.Thread(target=self.httpd.serve_forever, args=(0.05,))
        thread.daemon = True
        thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def env(self):
        """What the app gives a sidecar."""
        return {
            "ANTIGRAVITY_LS_ADDRESS": self.address,
            "ANTIGRAVITY_CSRF_TOKEN": self.token,
            "ANTIGRAVITY_EXECUTABLE_DATA_DIR": self.data,
            "PATH": self.tools + ":/usr/bin:/bin",
        }

    def fault(self, method, status=200, body="{}", headers=None, delay=0, times=1):
        """The next answers to a method, such as an HTTP error."""
        text = body if isinstance(body, str) else json.dumps(body)
        self.faults[method] = [(status, text, headers or {}, delay)] * times

    def asked(self, method):
        """The bodies of the calls of one method."""
        return [body for name, body in self.calls if name.endswith(method)]

    def answer(self, path, body):
        self.calls.append((path, body))
        if path == "agentapi":
            return 200, json.dumps(self.agentapi(*body)), {}, 0
        method = path.partition("/")[2]
        if self.faults.get(method):
            return self.faults[method].pop(0)
        if path == SERVICE + "ListConversations":
            return 200, '{"conversations": []}', {}, 0
        if path == SERVICE + "GetConversation":
            return self.conversation(body["conversationId"])
        if path == STOP:
            if self.stops and self.states[body["cascadeId"]] != IDLE:
                self.step(body["cascadeId"], "PLANNER_RESPONSE", "", "CANCELED")
                self.states[body["cascadeId"]] = IDLE
            return 200, "{}", {}, 0
        return 404, "404 page not found", {}, 0

    def conversation(self, cid):
        if cid not in self.states:
            return 404, '{"code": "not_found", "message": "no such row"}', {}, 0
        found = {"id": cid, "state": {"summary": "private", "runState": self.states[cid]}}
        found = {"conversation": found} if self.wraps else found
        return 200, json.dumps(found), {}, 0

    def agentapi(self, action, *args):
        """(exit code, stdout, delay) of one call."""
        if self.tells:
            return self.tells.pop(0)
        if action == "new-conversation":
            dashes, text = args
            assert dashes == "--"
            cid = str(uuid.uuid4())
            self.begin(cid, "USER_INPUT", text)
            said = {"newConversation": {"conversationId": cid, "prompt": text}}
        else:
            cid, text = args
            if cid in self.states:  # Else the real one reports success as well.
                self.begin(cid, "SYSTEM_MESSAGE", text)
            said = {"sendMessage": {"recipientId": cid, "content": text}}
        return 0, json.dumps({"response": said}) + "\n", 0

    def sent(self):
        """The arguments of each call of agentapi."""
        return self.asked("agentapi")

    def begin(self, cid, kind, text):
        self.states[cid] = IDLE if self.late else RUNNING
        self.step(cid, kind, text)

    def folder(self, cid):
        path = os.path.join(self.home, "brain", cid, ".system_generated", "logs")
        os.makedirs(path, exist_ok=True)
        return path

    def step(self, cid, kind, text, status="DONE", **fields):
        """Write one step of a conversation into its transcripts."""
        step = dict(fields, type=kind, status=status, content=text)
        self.write(cid, json.dumps(step) + "\n")

    def write(self, cid, line):
        for name in self.logs:
            with open(os.path.join(self.folder(cid), name), "a", encoding="utf-8") as fh:
                fh.write(line)

    def says(self, cid, text, state=IDLE, **fields):
        """The agent says something; with it the turn is over."""
        self.step(cid, "PLANNER_RESPONSE", text, **fields)
        self.states[cid] = state


def readme_blocks(kind):
    """The code blocks of one kind in the README of the plugin."""
    with open(os.path.join(PLUGIN, "README.md"), encoding="utf-8") as fh:
        found = re.findall(r"^( *)```%s\n(.*?)^ *```" % kind, fh.read(), re.S | re.M)
    return [re.sub("^" + space, "", text, flags=re.M) for space, text in found]


class SidecarCase(RemoteCase):
    """The sidecar runs in this process, so that a test can shorten its limits."""

    def setUp(self):
        super().setUp()
        self.app = StubApp(os.path.join(self.dir, "user"))
        self.addCleanup(self.app.close)
        self.set_env(**self.app.env())
        self.lines = []  # What the sidecar logs.
        self.door = None
        self.addCleanup(self.stop_sidecar)
        self.run_sidecar()
        self.targets(self.config())

    def set_env(self, **env):
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)

    def config(self, **fields):
        token = os.path.join(self.app.data, "token")
        url = "http://127.0.0.1:%d/" % self.door.server_port
        return dict({"name": "antigravity", "url": url, "token_file": token}, **fields)

    def run_sidecar(self, port=0):
        self.side = load_sidecar()
        self.side.QUIET_SEC = 0.1
        self.side.log = self.lines.append
        door = self.side.Server(("127.0.0.1", port), self.side.Handler)
        self.side.prepare(door)
        thread = threading.Thread(target=door.serve_forever, args=(0.02,))
        thread.daemon = True
        thread.start()
        self.door = door

    def stop_sidecar(self):
        if self.door is not None:
            self.door.shutdown()
            self.door.server_close()
            self.door = None

    def restart_sidecar(self):
        port = self.door.server_port
        self.stop_sidecar()
        self.run_sidecar(port)

    def restart_paihuo(self):
        self._shutdown()
        self.mod = load_module(self.dir)
        self.mod.WAIT_POLL_SEC = 0.05
        self.mod.ISLAND = os.path.join(self.dir, "no-island")
        self.mod.REMOTE_POLL_SEC = self.mod.REMOTE_POLL_MAX_SEC = 0.02
        self.mod.recover_sessions()
        self.httpd = self.mod.Server(("127.0.0.1", 0), self.mod.Handler)
        self.port = self.httpd.server_address[1]
        thread = threading.Thread(target=self.httpd.serve_forever, args=(0.05,))
        thread.daemon = True
        thread.start()

    def begin(self, text="hello", **extra):
        """Start a task; (sid, conversation) once paihuo knows its id."""
        sid = self.start("a2a:antigravity", text=text, **extra)
        self.until(lambda: self.entry(sid)["remote"]["task"])
        return sid, self.entry(sid)["remote"]["context"]

    def send(self, sid, text="more"):
        """Send a message; waits until paihuo knows its task or the turn is over."""
        self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": text})[0], 200)
        self.until(lambda: self.entry(sid)["remote"]["task"] or self.is_over(sid))

    def is_over(self, sid):
        return self.entry(sid)["activity"] != "processing"

    def fails(self, sid=None):
        """The FAIL line of this session, or of a new one."""
        activity, result, _text = self.ends(sid or self.start("a2a:antigravity"))
        self.assertEqual(activity, "failed")
        return result

    def goes_on(self, sid, limit=0.4):
        """The task is not over, however often paihuo asks."""
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            self.assertFalse(self.is_over(sid), self.entry(sid))
            time.sleep(0.02)

    def age(self, cid, seconds):
        """The last sign of the turn is that old, also for a new sidecar."""
        then = time.time() - seconds
        for name in self.app.logs:
            os.utime(os.path.join(self.app.folder(cid), name), (then, then))
        self.side.keep(cid, dict(self.side.TABLE[cid], at=then))

    def markdown(self, sid):
        return self.show(sid)["markdown"]

    def stop(self, sid):
        """/stop; returns what /show says then."""
        began = time.monotonic()
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertLess(time.monotonic() - began, 6)
        return self.markdown(sid)

    def http(self, method="POST", path="/", body=b"", **headers):
        """(status, body) of one request to the sidecar; None leaves a header out."""
        port = self.door.server_port
        head = {"Host": "127.0.0.1:%d" % port, "Content-Length": str(len(body))}
        with open(os.path.join(self.app.data, "token")) as fh:
            head["Authorization"] = "Bearer " + fh.read().strip()
        head.update({name.replace("_", "-"): value for name, value in headers.items()})
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in head.items():
                if value is not None:
                    conn.putheader(name, value)
            conn.endheaders(body)
            resp = conn.getresponse()
            self.assertNotIn("Access-Control-Allow-Origin", resp.headers)
            return resp.status, resp.read()
        finally:
            conn.close()

    def rpc(self, method, params):
        """The result of a call to the sidecar, or its error."""
        call = {"jsonrpc": "2.0", "id": 7, "method": method, "params": params}
        _status, raw = self.http(body=json.dumps(call).encode("utf-8"))
        reply = json.loads(raw.decode("utf-8"))
        self.assertEqual((reply.pop("jsonrpc"), reply.pop("id")), ("2.0", 7))
        [value] = reply.values()
        return value

    def message(self, text, cid=None):
        message = {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": text}]}
        return {"message": dict(message, contextId=cid) if cid else message}
