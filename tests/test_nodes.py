"""Nodes: one paihuo shows and uses the targets of the paihuo on other machines.

Real paihuo processes that have each other in nodes.json, reached over HTTP. What
goes wrong on the way is in test_nodes_errors.py, which shares the helpers here.
With PAIHUO_TEST_SERVER all of them are that server, see outside.py.
"""

import contextlib
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from collections import namedtuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, quote, urlsplit

from tests import outside
from tests.harness import ROOT, STUB, STUB_CLI, STUB_PLUGIN, free_port

LIMIT = 90  # Seconds. Only a test that fails ever waits this long.
NODE_KEY_ENV = "PAIHUO_TEST_NODE_KEY"
BOOT = (
    "import paihuo; paihuo.WAIT_POLL_SEC = 0.05; paihuo.WAIT_MISSING_SEC = 0.5; "
    "paihuo.main()"
)
# It ends when the file that the prompt names is there.
GATE = (
    "import os, sys, time\n"
    "for _ in range(6000):\n"
    "    if os.path.exists(sys.argv[1]):\n"
    "        break\n"
    "    time.sleep(0.05)\n"
    "print('RESULT: gate open')\n"
)
# Says "yes" if it was given the key of a node, and never the key itself.
CLI_ENV = "import os; print('yes' if %r in os.environ else 'no')" % NODE_KEY_ENV
ACP_ENV = (
    "import os, runpy, sys; stub = sys.argv[1]; sys.path[0] = os.path.dirname(stub); "
    "sys.argv = [stub, 'refusal' if %r in os.environ else 'ok']; "
    "runpy.run_path(stub, run_name='__main__')" % NODE_KEY_ENV
)
ROUTES = (
    ("GET", "/wait?timeout=5&sid="),
    ("GET", "/show?sid="),
    ("GET", "/show?extract=result&sid="),
    ("POST", "/send"),
    ("POST", "/stop"),
    ("POST", "/resume"),
    ("POST", "/restart"),
    ("POST", "/archive"),
    ("POST", "/open"),
)
Seen = namedtuple("Seen", "method path query headers body target")


def until(func, limit=LIMIT):
    deadline = time.monotonic() + limit
    while not func():
        if time.monotonic() > deadline:
            raise AssertionError("it did not happen")
        time.sleep(0.02)


def strings(value):
    """Every text in a JSON value, also in the JSON that a text holds."""
    if isinstance(value, dict):
        value = [part for item in value.items() for part in item]
    if isinstance(value, list):
        return [text for item in value for text in strings(item)]
    if not isinstance(value, str):
        return []
    try:
        inner = json.loads(value)
    except (ValueError, RecursionError):
        inner = None
    return [value] + (strings(inner) if isinstance(inner, (dict, list)) else [])


class Machine(object):
    """A paihuo process with a folder, a home, a key and a port of its own."""

    def __init__(self, name):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-%s-" % name))
        self.dir, self.home = (os.path.join(self.base, n) for n in ("app", "home"))
        os.mkdir(self.dir)
        os.mkdir(self.home)
        # Without the bridges: no test here may ever start Chrome or Grok Bot.
        shutil.copy(os.path.join(ROOT, "paihuo.py"), self.dir)
        self.key = "k-" + uuid.uuid4().hex
        self.write("api-key.txt", self.key)
        python = {"cmd": sys.executable, "permission": "work", "extract": "last-line"}
        acps = [dict(python, name=n, args=[STUB, n]) for n in ("echo", "long")]
        acps.append(dict(python, name="env", args=["-c", ACP_ENV, STUB]))
        self.write("acp-targets.json", json.dumps(acps))
        clis = [
            dict(python, name=n, args=[STUB_CLI, n, "{prompt}"])
            for n in ("echo", "cwd", "fail")
        ]
        clis.append(dict(python, name="gate", args=["-c", GATE, "{prompt}"]))
        clis.append(dict(python, name="env", args=["-c", CLI_ENV]))
        self.write("cli-targets.json", json.dumps(clis))
        self.port = free_port()
        self.url = "http://127.0.0.1:%d" % self.port
        self.secrets = set()  # The keys of its nodes. They must appear nowhere.
        self.proc = None

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def write(self, name, text):
        fd = os.open(self.path(name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)

    def read(self, *parts):
        with open(self.path(*parts), encoding="utf-8") as fh:
            return fh.read()

    def nodes(self, *entries):
        self.write("nodes.json", json.dumps(entries))

    def start(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PAIHUO_")}
        env.update(HOME=self.home, PAIHUO_PORT=str(self.port))
        env.update(GROKBOT_APP="/nonexistent", GEMINI_CHROME_BIN="/nonexistent")
        env.update(GROKBOT_CDP_PORT="1", GEMINI_CDP_PORT="1")
        env.update(DOUBAO_APP="/nonexistent", DOUBAO_CDP_PORT="1")
        env.update(PYTHONDONTWRITEBYTECODE="1")
        # A proxy that is not there: a request that used it would fail.
        for name in ("http_proxy", "https_proxy", "all_proxy"):
            env[name] = env[name.upper()] = "http://127.0.0.1:1"
        env.pop("no_proxy", None)
        env.pop("NO_PROXY", None)
        env.update(extra)
        with open(os.path.join(self.base, "stderr.txt"), "ab") as err:
            self.proc = subprocess.Popen(
                outside.command() or [sys.executable, "-c", BOOT],
                cwd=self.dir,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=err,
            )
        until(self.is_up)
        return self

    def is_up(self):
        if self.proc.poll() is not None:
            raise AssertionError("paihuo did not start: " + self.stderr()[-2000:])
        try:
            return self.call("GET", "/health", key="")[0] == 200
        except (OSError, http.client.HTTPException):
            return False

    def stderr(self):
        path = os.path.join(self.base, "stderr.txt")
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()

    def stop(self, signum=signal.SIGTERM):
        """Ask again after a while: a SIGTERM that hits paihuo while it starts a
        thread can get lost, and a second one does no harm."""
        for _ in range(3):
            if self.proc is None or self.proc.poll() is not None:
                return
            self.proc.send_signal(signum)
            try:
                self.proc.wait(LIMIT / 3)
            except subprocess.TimeoutExpired:
                pass
        self.proc.kill()
        self.proc.wait()

    def close(self):
        self.stop()
        shutil.rmtree(self.base, True)

    def raw(self, method, target, data=None, headers=None):
        """One request as it is. Returns (status, body)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=LIMIT)
        try:
            conn.request(method, target, data, dict(headers or {}))
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def call(self, method, target, body=None, key=None, hop=False):
        headers = {} if key == "" else {"Authorization": "Bearer " + (key or self.key)}
        if hop:
            headers["X-Paihuo-Hop"] = "1"
        data = None if body is None else json.dumps(body).encode("utf-8")
        status, raw = self.raw(method, target, data, headers)
        payload = json.loads(raw.decode("utf-8"))
        texts = [raw.decode("utf-8")] + strings(payload)
        if any(secret in text for secret in self.secrets for text in texts):
            raise AssertionError("the key of a node is in the answer to " + target)
        return status, payload

    def files_with_secrets(self):
        for _ in range(100):
            with contextlib.suppress(FileNotFoundError):  # It was renamed since we have seen its name.
                return self.find_secrets()
        raise AssertionError("the files never stay as they are")

    def find_secrets(self):
        found = []
        for folder, _dirs, names in os.walk(self.base):
            for name in names:
                if name in ("api-key.txt", "nodes.json") or name.endswith(".token"):
                    continue
                with open(os.path.join(folder, name), "rb") as fh:
                    text = fh.read()
                if any(secret.encode("utf-8") in text for secret in self.secrets):
                    found.append(name)
        return found


class Reply(object):
    """An HTTP answer as it is. Without a status the connection is cut."""

    def __init__(self, status=None, body=b"", **headers):
        self.status = status
        self.body = body  # Bytes, or pieces of them without a Content-Length.
        self.headers = headers


CUT = Reply()


def said(status, **payload):
    return Reply(status, json.dumps(payload).encode("utf-8"))


class StubNode(object):
    """A node that plays its part from a script and records every request.

    script[path] is a list of answers. Each is used once, the last one repeats.
    An answer is a payload, a Reply, a function that gets the request, or None
    for what a paihuo would say: the machine behind it, or else a small model.
    """

    def __init__(self, behind=None):
        self.key = behind.key if behind else "k-" + uuid.uuid4().hex
        self.behind = behind
        self.script, self.seen = {}, []
        self.sessions = {}  # sid: the fields of its row
        self.lock = threading.Condition()
        self.closed = threading.Event()
        self.port = 0
        self.open()
        self.url = "http://127.0.0.1:%d" % self.port

    def open(self):
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                self.reply(None)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.reply(json.loads(self.rfile.read(length).decode("utf-8")))

            def reply(self, body):
                parts = urlsplit(self.path)
                query = dict(parse_qsl(parts.query, keep_blank_values=True))
                seen = (self.command, parts.path, query, self.headers, body, self.path)
                answer = stub.answer(Seen(*seen))
                if answer.status is None:
                    return
                pieces, headers = answer.body, dict(answer.headers)
                if isinstance(pieces, bytes):
                    headers.setdefault("Content_Length", str(len(pieces)))
                    pieces = [pieces]
                try:
                    self.send_response(answer.status)
                    for name, value in headers.items():
                        self.send_header(name.replace("_", "-"), value)
                    self.end_headers()
                    for piece in pieces:
                        self.wfile.write(piece)
                except OSError:
                    pass  # The client has hung up.

        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.port = self.httpd.server_address[1]
        thread = threading.Thread(target=self.httpd.serve_forever, args=(0.01,))
        thread.daemon = True
        thread.start()

    def shut(self):
        """Take no more connections. open() ends that."""
        self.httpd.shutdown()
        self.httpd.server_close()

    def close(self):
        self.closed.set()
        with self.lock:
            self.lock.notify_all()
        self.shut()

    def hold(self, _request=None):
        """An answer that does not come."""
        self.closed.wait(LIMIT)
        return CUT

    def paths(self):
        return [request.path for request in list(self.seen)]

    def change(self, sid, **fields):
        with self.lock:
            self.sessions[sid] = dict(self.sessions.get(sid, {}), **fields)
            self.lock.notify_all()

    def answer(self, request):
        with self.lock:
            self.seen.append(request)
            left = self.script.get(request.path) or [None]
            answer = left.pop(0) if len(left) > 1 else left[0]
        if callable(answer):
            answer = answer(request)
        if answer is None:
            answer = self.forward(request) if self.behind else self.model(request)
        return answer if isinstance(answer, Reply) else said(200, **answer)

    def forward(self, request):
        data = None
        if request.body is not None:
            data = json.dumps(request.body).encode("utf-8")
        headers = {n: request.headers[n] for n in ("Authorization", "X-Paihuo-Hop")}
        try:
            answer = self.behind.raw(request.method, request.target, data, headers)
            return Reply(*answer)
        except (OSError, http.client.HTTPException):
            return CUT

    def row(self, sid):
        row = {"sid": sid, "agent": "cli:stub", "activity": "done", "attention": ""}
        row.update(project="", preview={"user": "hello"}, mine=True, kind="cli")
        row.update(createdAt="2026-01-02T03:04:05Z", target="cli:stub", result="fine")
        return dict(row, duration_sec=1.5, process_exit_code=0, **self.sessions[sid])

    def model(self, request):
        path, output = request.path, {"exit_code": 0, "stdout": "", "stderr": ""}
        if request.headers["Authorization"] != "Bearer " + self.key:
            return said(401, error="unauthorized")
        if path == "/targets":
            row = {"id": "cli:stub", "label": "stub", "agent": "cli"}
            rows = {"targets": [dict(row, agentKey="cli", folder=None)]}
            return dict(output, stdout=json.dumps(rows))
        if path in ("/sessions", "/pending"):
            rows = [self.row(sid) for sid in list(self.sessions)]
            if path == "/pending":
                rows = [row for row in rows if row["attention"]]
            return dict(output, stdout=json.dumps({"sessions": rows}))
        if path == "/start":
            sid = "cli-stub-%d" % (len(self.sessions) + 1)
            self.change(sid)
            return dict(output, stdout=json.dumps({"sid": sid}), sid=sid)
        sid = request.query.get("sid") or (request.body or {}).get("sid")
        if sid not in self.sessions:
            return said(404, error="sid not found")
        if path == "/wait":
            return self.wait(sid, int(request.query["timeout"]))
        if path == "/show" and "extract" in request.query:
            return {"exit_code": 0, "found": True, "result": "fine", "stderr": ""}
        if path == "/show":
            shown = {"sid": sid, "markdown": "fine", "items": [{"text": "fine"}]}
            return dict(output, stdout=json.dumps(shown))
        return dict(output, sid=sid) if path == "/send" else output

    def wait(self, sid, timeout):
        deadline = time.monotonic() + timeout
        with self.lock:
            while self.row(sid)["activity"] == "processing":
                left = deadline - time.monotonic()
                if left <= 0 or self.closed.is_set():
                    break
                self.lock.wait(left)
            row = self.row(sid)
        answer = {k: row[k] for k in ("sid", "activity", "duration_sec")}
        return dict(answer, timed_out=row["activity"] == "processing")


class Later(threading.Thread):
    """Something that goes on while the test does something else."""

    def __init__(self, func):
        threading.Thread.__init__(self, daemon=True)
        self.func = func
        self.start()

    def run(self):
        try:
            self.outcome = self.func()
        except Exception as exc:
            self.outcome = exc

    def answer(self):
        self.join(2 * LIMIT)
        if self.is_alive():
            raise AssertionError("it did not end")
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class NodeCase(unittest.TestCase):
    """self.mac is the entry. Both machines serve all tests of a class."""

    ENV = {}
    TOKYO = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.mac = Machine("mac")
        cls.addClassCleanup(cls.mac.close)
        cls.mac.start(**cls.ENV)
        if cls.TOKYO:
            cls.tokyo = Machine("tokyo")
            cls.addClassCleanup(cls.tokyo.close)
            cls.tokyo.start()

    def setUp(self):
        self.stubs = []
        self.mac.nodes(*([self.node("tokyo", self.tokyo)] if self.TOKYO else []))

    def tearDown(self):
        for stub in self.stubs:
            for request in stub.seen:
                self.assertEqual(request.headers.get_all("X-Paihuo-Hop"), ["1"])
                keys = request.headers.get_all("Authorization")
                right = keys == ["Bearer " + stub.key]
                self.assertTrue(right, "not the key of the node")
        self.assertEqual(self.mac.files_with_secrets(), [])

    def stub(self, behind=None):
        stub = StubNode(behind)
        self.addCleanup(stub.close)
        self.stubs.append(stub)
        return stub

    def node(self, name, machine, **fields):
        """An entry for nodes.json. The key goes into a file of its own."""
        self.mac.write(name + ".token", machine.key + "\n")
        self.mac.secrets.add(machine.key)
        entry = {"name": name, "url": machine.url, "token_file": name + ".token"}
        return dict(entry, **fields)

    def box(self, **config):
        """A stub that is the only node, with the name box."""
        stub = self.stub()
        self.mac.nodes(self.node("box", stub, **config))
        return stub

    def gate(self):
        """The prompt for a cli:gate that runs until open_gate(), and that."""
        path = os.path.join(self.mac.base, "gate-" + uuid.uuid4().hex)

        def open_gate():
            with open(path, "w"):
                pass

        self.addCleanup(open_gate)
        return path, open_gate

    def ask(self, route, sid, text="more", **options):
        method, path = route
        if method == "GET":
            return self.mac.call(method, path + quote(sid, safe="/"), **options)
        return self.mac.call(method, path, {"sid": sid, "text": text}, **options)

    def start(self, target, text="hello", at=None, **extra):
        body = dict({"target": target, "text": text}, **extra)
        status, payload = (at or self.mac).call("POST", "/start", body)
        self.assertEqual(status, 200, payload)
        self.assertIn("sid", payload, "no session was started")
        return payload["sid"]

    def wait(self, sid, at=None):
        target = "/wait?sid=%s&timeout=%d" % (sid, LIMIT - 30)
        status, payload = (at or self.mac).call("GET", target)
        self.assertEqual((status, payload.get("timed_out")), (200, False), payload)
        self.assertEqual(payload["sid"], sid)
        return payload["activity"]

    def wait_run(self, run, timeout=LIMIT - 30):
        """(timed_out, the rows by sid) of a run."""
        target = "/wait?run=%s&timeout=%d" % (run, timeout)
        status, payload = self.mac.call("GET", target)
        self.assertEqual((status, payload.get("run")), (200, run), payload)
        rows = {row["sid"]: row for row in payload["sessions"]}
        self.assertEqual(len(rows), len(payload["sessions"]))
        return payload["timed_out"], rows

    def shown(self, sid):
        payload = self.mac.call("GET", "/show?sid=" + sid)[1]
        return json.loads(payload["stdout"])["markdown"]

    def result(self, sid):
        return self.mac.call("GET", "/show?extract=result&sid=" + sid)[1].get("result")

    def rows(self, path="/sessions", at=None, **options):
        """(the payload, the rows in it)"""
        status, payload = (at or self.mac).call("GET", path, **options)
        self.assertEqual(status, 200, payload)
        kind = "targets" if path == "/targets" else "sessions"
        return payload, json.loads(payload["stdout"])[kind]

    def row(self, sid, path="/sessions"):
        found = [row for row in self.rows(path)[1] if row["sid"] == sid]
        self.assertLessEqual(len(found), 1, found)
        return found[0] if found else None

    def tool(self, name, hop=False, **arguments):
        """(isError, what it says) of an MCP tool."""
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
        call["params"] = {"name": name, "arguments": arguments}
        status, payload = self.mac.call("POST", "/mcp", call, hop=hop)
        self.assertEqual(status, 200, payload)
        result = payload["result"]
        return result["isError"], json.loads(result["content"][0]["text"])


class SessionTest(NodeCase):
    """Two machines: what is started on the mac runs in tokyo."""

    def test_a_task_from_start_to_archive(self):
        body = {"target": "tokyo/cli:echo", "text": "hello", "run": " night "}
        status, payload = self.mac.call("POST", "/start", body)
        self.assertEqual(status, 200, payload)
        sid = payload.get("sid")
        self.assertRegex(str(sid), r"^tokyo/cli-[0-9a-f-]{36}$", payload)
        self.assertEqual((payload["node"], payload["run"]), ("tokyo", "night"))
        self.assertEqual((payload["exit_code"], payload["stderr"]), (0, ""))
        self.assertEqual(json.loads(payload["stdout"]), {"sid": sid})

        target = "/wait?sid=%s&timeout=60" % sid
        status, payload = self.mac.call("GET", target)
        self.assertEqual((status, payload["sid"]), (200, sid), payload)
        self.assertEqual((payload["activity"], payload["timed_out"]), ("done", False))
        self.assertGreaterEqual(payload["duration_sec"], 0)
        self.assertEqual(payload["process_exit_code"], 0)

        payload = self.mac.call("GET", "/show?sid=" + sid)[1]
        shown = json.loads(payload["stdout"])
        self.assertEqual(shown["sid"], sid)
        self.assertEqual(shown["markdown"], "working\nanswer to hello\n")
        self.assertEqual(self.result(sid), "answer to hello")

        row = self.row(sid)
        found = (row["node"], row["mine"], row.get("run"))
        self.assertEqual(found, ("tokyo", True, "night"))
        self.assertEqual((row["activity"], row["result"]), ("done", "answer to hello"))

        status, payload = self.mac.call("POST", "/archive", {"sid": sid})
        self.assertEqual((status, payload.get("exit_code")), (200, 0), payload)
        self.assertIsNone(self.row(sid))
        self.assertEqual(self.result(sid), "answer to hello")
        # The entry stays here, as for any other session.
        self.assertEqual(self.wait_run("night")[1][sid]["activity"], "done")

    def test_the_node_does_not_hear_of_the_run(self):
        sid = self.start("tokyo/cli:echo", run="secret-run")
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.tokyo.call("GET", "/wait?run=secret-run")[0], 404)
        self.assertNotIn("secret-run", self.tokyo.read("registry.json"))

    def test_the_dispatch_is_in_our_registry(self):
        before = time.time()
        sid = self.start("tokyo/cli:echo", run="kept")
        entry = json.loads(self.mac.read("registry.json"))["sessions"][sid]
        self.assertEqual((entry["target"], entry["run"]), ("tokyo/cli:echo", "kept"))
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(before - 1))
        self.assertGreaterEqual(entry["at"], at)

    def test_a_conversation(self):
        sid = self.start("tokyo/acp:echo", "first words")
        self.assertRegex(sid, "^tokyo/acp-")
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.shown(sid), "first words")
        status, payload = self.ask(("POST", "/send"), sid, "second words")
        self.assertEqual((status, payload.get("sid")), (200, sid), payload)
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.shown(sid), "second words")

        for path in ("/resume", "/restart"):
            status, payload = self.ask(("POST", path), sid)
            problem = {"error": "acp session cannot resume or restart", "node": "tokyo"}
            self.assertEqual((status, payload), (400, problem), path)
        status, payload = self.ask(("POST", "/stop"), sid)
        self.assertEqual((status, payload.get("exit_code")), (200, 0), payload)
        self.assertEqual(
            self.ask(("POST", "/send"), sid),
            (410, {"error": "acp session expired", "node": "tokyo"}),
        )

    def test_stop_ends_the_task_on_the_node(self):
        sid = self.start("tokyo/cli:gate", self.gate()[0])
        self.assertEqual(self.row(sid)["activity"], "processing")
        status, payload = self.ask(("POST", "/stop"), sid)
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid), "FAIL stopped")

    def test_show_gives_what_the_node_shows(self):
        sid = self.start("tokyo/acp:long")
        self.wait(sid)
        there = sid.partition("/")[2]
        for query in ("", "&limit=3", "&limit=3&offset=2", "&offset=5", "&limit=0"):
            here = self.mac.call("GET", "/show?sid=%s%s" % (sid, query))
            node = self.tokyo.call("GET", "/show?sid=%s%s" % (there, query))
            self.assertEqual((here[0], node[0]), (200, 200), query)
            shown = json.loads(here[1]["stdout"])
            self.assertEqual(shown.pop("sid"), sid)
            expected = json.loads(node[1]["stdout"])
            self.assertEqual(dict(shown, sid=there), expected, query)
            for key in ("exit_code", "stderr", "duration_sec", "process_exit_code"):
                self.assertEqual(here[1][key], node[1][key], (query, key))
        payload = self.mac.call("GET", "/show?extract=result&sid=" + sid)[1]
        self.assertEqual((payload["found"], payload["result"]), (True, "long ok"))

    def test_the_beginning_of_a_sid_is_enough(self):
        sid = self.start("tokyo/cli:echo")
        self.wait(sid)
        short = sid[: len("tokyo/cli-") + 12]
        payload = self.mac.call("GET", "/wait?timeout=60&sid=" + short)[1]
        self.assertEqual((payload.get("sid"), payload.get("activity")), (sid, "done"))
        self.assertEqual(self.result(short), "answer to hello")

    def test_the_folder_is_a_path_on_the_node(self):
        folder = os.path.join(self.tokyo.home, "project")
        os.mkdir(folder)
        self.addCleanup(os.rmdir, folder)
        for given in ("~/project", folder):
            sid = self.start("tokyo/cli:cwd", folder=given)
            self.wait(sid)
            self.assertEqual(self.result(sid), folder)

    def test_the_files_of_a_plugin_are_paths_on_the_node(self):
        os.makedirs(self.tokyo.path("plugins", "echo"))
        manifest = {"api": 1, "name": "echo", "version": "1", "targets": ["files"]}
        manifest.update(cmd=sys.executable, files=True)
        manifest["args"] = [STUB_PLUGIN, self.tokyo.path("heard.txt")]
        self.tokyo.write("plugins/echo/plugin.json", json.dumps(manifest))
        self.tokyo.write("plugins.json", '[{"name": "echo", "permission": "work"}]')
        self.addCleanup(self.tokyo.write, "plugins.json", "[]")
        orders = {"make": ["a b.png"], "hand": ["file://$F/a%20b.png"]}
        sid = self.start("tokyo/echo:files", json.dumps(orders))
        self.assertEqual(self.wait(sid), "waiting_for_input")
        there = self.tokyo.path("logs", "files", sid.partition("/")[2], "a b.png")
        self.assertTrue(os.path.isfile(there))
        shown = json.loads(self.mac.call("GET", "/show?sid=" + sid)[1]["stdout"])
        result = self.mac.call("GET", "/show?extract=result&sid=" + sid)[1]
        tool = self.tool("show", sid=sid)[1]
        for answer in (shown, result, tool):
            self.assertEqual(answer.get("files"), [there])
        self.assertFalse(os.path.exists(self.mac.path("logs", "files")))

    def test_the_options_are_checked_on_the_node(self):
        for fields in (
            {"target": "cli:nope"},
            {"target": "nope:nope"},
            {"report": [1]},
            {"folder": "relative"},
            {"folder": "~/not-there"},
            {"folder": self.tokyo.dir},
            {"folder": 5},
            {"model": ""},
            {"effort": 5},
        ):
            body = dict({"target": "cli:echo", "text": "x"}, **fields)
            status, payload = self.tokyo.call("POST", "/start", body)
            body["target"] = "tokyo/" + body["target"]
            expected = (status, dict(payload, node="tokyo"))
            self.assertEqual(self.mac.call("POST", "/start", body), expected, fields)

    def test_an_unknown_sid_on_a_node(self):
        for sid in ("cli-000000", "acp-000000-0"):
            for route in ROUTES:
                with self.subTest(route=route, sid=sid):
                    there = self.tokyo.call(*self.request(route, sid))
                    here = self.mac.call(*self.request(route, "tokyo/" + sid))
                    self.assertEqual(here, (there[0], dict(there[1], node="tokyo")))
                    self.assertEqual(here[0], 404)

    @staticmethod
    def request(route, sid):
        method, path = route
        if method == "GET":
            return method, path + sid
        return method, path, {"sid": sid, "text": "more"}

    def test_mcp(self):
        failed, payload = self.tool("targets")
        ids = [row["id"] for row in payload["targets"]]
        self.assertIn("tokyo/cli:echo", ids)
        self.assertIn("cli:echo", ids)
        task = {"target": "tokyo/acp:long", "text": "x", "run": "mcp"}
        failed, payload = self.tool("start", folder="~/not-there", **task)
        self.assertEqual((failed, payload["node"]), (True, "tokyo"), payload)
        failed, payload = self.tool("start", **task)
        self.assertFalse(failed, payload)
        sid = payload["sid"]
        self.assertRegex(sid, "^tokyo/acp-")
        failed, payload = self.tool("wait", sid=sid, timeout=60)
        self.assertEqual((failed, payload["sid"]), (False, sid))
        self.assertEqual(payload["activity"], "waiting_for_input")
        failed, payload = self.tool("wait", run="mcp", timeout=60)
        self.assertEqual((failed, payload["timed_out"]), (False, False))
        self.assertEqual([row["sid"] for row in payload["sessions"]], [sid])
        failed, payload = self.tool("show", sid=sid, limit=2, offset=1)
        self.assertEqual((failed, payload["sid"]), (False, sid))
        lines = [item["text"][:9] for item in payload["items"]]
        self.assertEqual(lines, ["line 0398", "line 0399"])
        failed, payload = self.tool("show", sid=sid, extract="result")
        self.assertEqual((failed, payload["result"]), (False, "long ok"))
        failed, payload = self.tool("send", sid=sid, text="more")
        self.assertFalse(failed, payload)
        failed, payload = self.tool("wait", sid=sid, timeout=60)
        self.assertEqual(payload["activity"], "waiting_for_input", payload)
        failed, payload = self.tool("stop", sid=sid)
        self.assertFalse(failed, payload)
        failed, payload = self.tool("send", sid=sid, text="too late")
        self.assertEqual((failed, payload["node"]), (True, "tokyo"), payload)
        self.assertEqual(payload["error"], "acp session expired")
        failed, payload = self.tool("stop", sid="tokyo/cli-000000")
        self.assertEqual((failed, payload["error"]), (True, "sid not found"))
        for name in ("wait", "show", "archive", "open", "resume", "restart"):
            failed, payload = self.tool(name, sid="tokyo/cli-000000")
            self.assertEqual((failed, payload["error"]), (True, "sid not found"))
        for name in ("resume", "restart"):
            failed, payload = self.tool(name, sid=sid)
            problem = {"error": "acp session cannot resume or restart", "node": "tokyo"}
            self.assertEqual((failed, payload), (True, problem), name)
        self.assertIn(sid, [r["sid"] for r in self.tool("sessions")[1]["sessions"]])
        failed, payload = self.tool("archive", sid=sid)
        self.assertEqual((failed, payload["exit_code"]), (False, 0), payload)
        self.assertNotIn(sid, [r["sid"] for r in self.tool("sessions")[1]["sessions"]])

    def test_the_a2a_server_offers_no_target_of_a_node(self):
        self.assertIn("tokyo/cli:echo", [r["id"] for r in self.rows("/targets")[1]])
        message = {"messageId": "1", "role": "ROLE_USER", "parts": [{"text": "x"}]}
        call = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage"}
        call["params"] = {"message": message}
        for name in ("tokyo/cli:echo", "tokyo%2Fcli:echo", "cli:tokyo%2Fcli:echo"):
            path = "/a2a/%s/" % name
            self.assertEqual(self.mac.call("POST", path, call)[0], 404, name)
            card = path + ".well-known/agent-card.json"
            self.assertEqual(self.mac.call("GET", card)[0], 404, name)


class ListTest(NodeCase):
    """/targets, /sessions and /pending of two machines together."""

    def test_targets(self):
        self.mac.nodes()
        own = self.rows("/targets")[1]
        there = self.rows("/targets", at=self.tokyo)[1]
        stub = self.stub()
        self.mac.nodes(self.node("box", stub), self.node("tokyo", self.tokyo))
        payload, rows = self.rows("/targets")
        self.assertEqual(rows[: len(own)], own)
        self.assertEqual(payload.get("nodes"), {"box": "ok", "tokyo": "ok"})
        [first, *rest] = rows[len(own) :]
        self.assertEqual((first["id"], first["node"]), ("box/cli:stub", "box"))
        self.assertEqual(
            rest, [dict(row, id="tokyo/" + row["id"], node="tokyo") for row in there]
        )
        self.assertEqual(len({row["id"] for row in rows}), len(rows))

    def test_sessions(self):
        own = self.start("cli:echo", run="mixed")
        theirs = "tokyo/" + self.start("cli:echo", at=self.tokyo, run="theirs")
        far = self.start("tokyo/cli:fail", run="mixed")
        plain = self.start("tokyo/cli:echo")
        for sid in (own, theirs, far, plain):
            self.wait(sid)
        there = {row["sid"]: row for row in self.rows(at=self.tokyo)[1]}
        payload, rows = self.rows()
        self.assertEqual(payload["nodes"], {"tokyo": "ok"})
        self.assertEqual((payload["exit_code"], payload["island"]), (0, "missing"))
        nodes = [row.get("node") for row in rows]
        self.assertEqual(nodes, sorted(nodes, key=lambda name: name or ""))
        rows = {row["sid"]: row for row in rows}
        self.assertNotIn("node", rows[own])
        self.assertTrue(rows[own]["mine"])
        for sid, mine, run in (
            (theirs, False, None),
            (far, True, "mixed"),
            (plain, True, None),
        ):
            row = rows[sid]
            self.assertEqual((row["node"], row["mine"]), ("tokyo", mine))
            self.assertEqual(row.get("run"), run)
            same = ("activity", "result", "preview", "createdAt", "attention")
            for key in same + ("target", "agent", "kind", "project"):
                self.assertEqual(row[key], there[sid.partition("/")[2]][key], key)
        self.assertEqual(rows[far]["activity"], "failed")

    def test_pending(self):
        stub = self.stub()
        stub.change("cli-asks", attention="question")
        stub.change("cli-quiet")
        self.mac.nodes(self.node("tokyo", self.tokyo), self.node("box", stub))
        payload, rows = self.rows("/pending")
        self.assertEqual(payload.get("nodes"), {"tokyo": "ok", "box": "ok"})
        self.assertEqual([row["sid"] for row in rows], ["box/cli-asks"])
        self.assertEqual((rows[0]["node"], rows[0]["mine"]), ("box", False))
        for name in ("pending", "sessions"):
            failed, said = self.tool(name)
            self.assertEqual((failed, said["nodes"]), (False, payload["nodes"]), name)
            self.assertEqual(said["sessions"], self.rows("/" + name)[1], name)

    def test_all_nodes_are_asked_at_the_same_time(self):
        first, second = self.stub(), self.stub()
        self.mac.nodes(self.node("one", first), self.node("two", second))
        both = threading.Barrier(2)

        def wait_for_the_other(_request):
            both.wait(LIMIT)

        for path in ("/targets", "/sessions"):
            first.script[path] = second.script[path] = [wait_for_the_other]
            states = self.rows(path)[0].get("nodes")
            self.assertEqual(states, {"one": "ok", "two": "ok"}, path)

    def test_health_counts_the_nodes_and_asks_none(self):
        stubs = [self.stub(), self.stub()]
        good = [self.node(name, stub) for name, stub in zip("ab", stubs)]
        self.mac.nodes(*(good + [{"name": "c"}]))
        status, payload = self.mac.call("GET", "/health", key="")
        self.assertEqual((status, payload["targets"].get("nodes")), (200, 2), payload)
        self.assertNotIn("nodes", payload)
        self.assertEqual([stub.seen for stub in stubs], [[], []])
        os.unlink(self.mac.path("nodes.json"))
        payload = self.mac.call("GET", "/health", key="")[1]
        self.assertEqual(payload["targets"]["nodes"], 0)


class HopTest(NodeCase):
    """Requests between machines go one step and no further."""

    def test_a_request_from_another_machine_stays_here(self):
        sid = self.start("cli:echo")
        self.wait(sid)
        self.mac.nodes()
        own = [self.rows(path)[1] for path in ("/targets", "/sessions", "/pending")]
        stub = self.box()
        stub.change("cli-1", attention="question")
        self.assertIn("box/cli-1", [row["sid"] for row in self.rows()[1]])
        self.start("box/cli:stub", run="far")
        del stub.seen[:]
        for path, rows in zip(("/targets", "/sessions", "/pending"), own):
            self.assertEqual(self.rows(path, hop=True)[1], rows, path)
        no = (400, {"error": "no second hop"})
        body = {"target": "box/cli:stub", "text": "x"}
        self.assertEqual(self.mac.call("POST", "/start", body, hop=True), no)
        for route in ROUTES:
            self.assertEqual(self.ask(route, "box/cli-1", hop=True), no, route)
        target = "/wait?run=far&timeout=5"
        self.assertEqual(self.mac.call("GET", target, hop=True), no)
        for name, rows in zip(("targets", "sessions", "pending"), own):
            said = self.tool(name, hop=True)[1]
            self.assertEqual(said["targets" if name == "targets" else "sessions"], rows)
            self.assertNotIn("nodes", said)
        for name, arguments in (
            ("start", body),
            ("wait", {"sid": "box/cli-1", "timeout": 5}),
            ("wait", {"run": "far", "timeout": 5}),
            ("show", {"sid": "box/cli-1"}),
            ("archive", {"sid": "box/cli-1"}),
            ("open", {"sid": "box/cli-1"}),
            ("resume", {"sid": "box/cli-1"}),
            ("restart", {"sid": "box/cli-1"}),
        ):
            answer = self.tool(name, hop=True, **arguments)
            self.assertEqual(answer, (True, no[1]), name)
        self.assertEqual(stub.paths(), [])

    def test_the_header_opens_nothing_and_closes_nothing_else(self):
        for key in ("", "wrong", self.tokyo.key):
            for path in ("/targets", "/sessions", "/pending", "/show?sid=tokyo/cli-1"):
                self.assertEqual(self.mac.call("GET", path, key=key, hop=True)[0], 401)
        body = {"target": "cli:echo", "text": "from afar"}
        status, payload = self.mac.call("POST", "/start", body, hop=True)
        self.assertEqual(status, 200, payload)
        self.wait(payload["sid"])
        self.assertEqual(self.result(payload["sid"]), "answer to from afar")
        for sid in ("nowhere/cli-1", "cli-000000"):
            for route in ROUTES:
                answers = [self.ask(route, sid, hop=hop) for hop in (True, False)]
                self.assertEqual(answers[0], answers[1], (route, sid))

    def test_two_machines_that_know_each_other(self):
        self.tokyo.write("mac.token", self.mac.key)
        entry = {"name": "mac", "url": self.mac.url, "token_file": "mac.token"}
        self.tokyo.nodes(entry)
        self.tokyo.secrets.add(self.mac.key)
        self.addCleanup(self.tokyo.nodes)
        here = self.start("tokyo/cli:echo", "to tokyo")
        there = self.start("mac/cli:echo", "to the mac", at=self.tokyo)
        self.assertEqual(self.wait(here), "done")
        self.assertEqual(self.wait(there, at=self.tokyo), "done")
        for machine, name in ((self.mac, "tokyo/"), (self.tokyo, "mac/")):
            for path in ("/targets", "/sessions"):
                payload, rows = self.rows(path, at=machine)
                self.assertEqual(payload["nodes"], {name[:-1]: "ok"})
                ids = [row["id" if path == "/targets" else "sid"] for row in rows]
                far = [item for item in ids if "/" in item]
                self.assertTrue(far)
                self.assertEqual([i for i in far if i.count("/") > 1], [])
                self.assertTrue(all(item.startswith(name) for item in far), far)
        body = {"target": "tokyo/mac/cli:echo", "text": "x"}
        no = (400, {"error": "no second hop", "node": "tokyo"})
        self.assertEqual(self.mac.call("POST", "/start", body), no)
        for route in ROUTES:
            self.assertEqual(self.ask(route, "tokyo/" + there), no, route)

    def test_a_node_that_is_this_machine(self):
        self.mac.nodes(self.node("me", self.mac))
        sid = self.start("me/cli:echo", "to myself", run="mirror")
        self.assertRegex(sid, "^me/cli-")
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid), "answer to to myself")
        own = sid.partition("/")[2]
        rows = {row["sid"]: row for row in self.rows()[1]}
        self.assertNotIn("node", rows[own])
        self.assertEqual((rows[sid]["node"], rows[sid]["run"]), ("me", "mirror"))
        self.assertEqual(list(self.wait_run("mirror")[1]), [sid])
        ids = [row["id"] for row in self.rows("/targets")[1]]
        self.assertEqual(ids.count("me/cli:echo"), 1)
        self.assertEqual([item for item in ids if item.startswith("me/me/")], [])


class RunTest(NodeCase):
    """/wait?run= over several machines."""

    def test_a_run_over_two_machines(self):
        prompt, open_gate = self.gate()
        targets = ("cli:echo", "tokyo/cli:fail", "tokyo/cli:gate", "cli:gate")
        sids = [self.start(target, prompt, run="two") for target in targets]
        for sid in sids[:2]:
            self.wait(sid)
        timed_out, rows = self.wait_run("two", 3)
        self.assertTrue(timed_out)
        self.assertEqual(list(rows), sids)
        activities = [row["activity"] for row in rows.values()]
        self.assertEqual(activities, ["done", "failed", "processing", "processing"])
        self.assertEqual(rows[sids[1]]["process_exit_code"], 4)
        self.assertIsNotNone(rows[sids[1]]["duration_sec"])
        waiting = Later(lambda: self.wait_run("two"))
        open_gate()
        timed_out, rows = waiting.answer()
        self.assertFalse(timed_out)
        self.assertEqual(list(rows), sids)
        activities = [row["activity"] for row in rows.values()]
        self.assertEqual(activities, ["done", "failed", "done", "done"])

    def test_an_archived_session_is_not_missing(self):
        sid = self.start("tokyo/cli:echo", run="archived")
        self.wait(sid)
        self.ask(("POST", "/archive"), sid)
        timed_out, rows = self.wait_run("archived")
        self.assertEqual((timed_out, rows[sid]["activity"]), (False, "done"))

    def test_a_session_that_the_node_no_longer_knows(self):
        stub = self.box()
        sids = [self.start(name, run="lost") for name in ("box/cli:stub", "cli:echo")]
        self.wait(sids[1])
        stub.sessions.clear()
        timed_out, rows = self.wait_run("lost")
        self.assertFalse(timed_out)
        activities = [row["activity"] for row in rows.values()]
        self.assertEqual(activities, ["missing", "done"])
        self.assertEqual(
            self.ask(("GET", "/wait?timeout=5&sid="), sids[0]),
            (404, {"error": "sid not found", "node": "box"}),
        )

    def test_a_node_that_does_not_answer(self):
        """Four runs at the same time, each with another kind of broken node."""
        broken = {
            "offline": lambda stub: stub.shut(),
            "silent": lambda stub: self.script_all(stub, stub.hold),
            "refusing": lambda stub: self.script_all(stub, said(401, error="no")),
            "cut": lambda stub: self.script_all(stub, CUT),
        }
        stubs = {name: self.stub() for name in broken}
        nodes = [self.node(name, stub) for name, stub in stubs.items()]
        self.mac.nodes(self.node("tokyo", self.tokyo), *nodes)
        runs = {}
        for name in broken:
            targets = (name + "/cli:stub", "tokyo/cli:echo", "cli:echo")
            runs[name] = [self.start(target, run=name) for target in targets]
            for sid in runs[name][1:]:
                self.wait(sid)
        for name, stub in stubs.items():
            broken[name](stub)
        began = time.monotonic()
        waits = {n: Later(lambda run=n: self.wait_run(run, 3)) for n in broken}
        for name, sids in runs.items():
            with self.subTest(name):
                timed_out, rows = waits[name].answer()
                self.assertLess(time.monotonic() - began, LIMIT / 2)
                self.assertTrue(timed_out)
                self.assertEqual(list(rows), sids)
                self.assertIsNone(rows[sids[0]]["activity"])
                self.assertTrue(rows[sids[0]].get("error"), rows)
                for sid in sids[1:]:
                    self.assertEqual(rows[sid]["activity"], "done")
                    self.assertNotIn("error", rows[sid])

    @staticmethod
    def script_all(stub, *answers):
        """The same for every way to ask how a session is doing."""
        for path in ("/wait", "/sessions", "/show"):
            stub.script[path] = list(answers)

    def test_a_node_that_is_away_for_a_moment(self):
        stub = self.box()
        sid = self.start("box/cli:stub", run="moment")
        self.script_all(stub, CUT, None)
        timed_out, rows = self.wait_run("moment")
        self.assertEqual((timed_out, rows[sid]["activity"]), (False, "done"))
        self.assertNotIn("error", rows[sid])


class IslandTest(NodeCase):
    """Next to Vibe Island on the mac, which is a script here."""

    ENV = {NODE_KEY_ENV: "k-from-the-environment"}

    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.mac.base, "island.log")
        path = os.path.join(self.mac.home, ".vibe-island", "bin", "island")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(
                "#!%s\nimport json, os, sys\nargs = sys.argv[2:]\n"
                "with open(%r, 'a') as fh:\n"
                "    fh.write('%%s %%s\\n' %% (args[0], %r in os.environ))\n"
                "row = {'sid': 'isl-000001', 'activity': 'done'}\n"
                "answers = {'sessions': [row], 'start': {'sid': row['sid']}}\n"
                "if '--list' in args:\n"
                "    answers['start'] = {'targets': [{'id': 'claude'}]}\n"
                "print(json.dumps(answers[args[0]]))\n"
                % (sys.executable, self.log, NODE_KEY_ENV)
            )
        os.chmod(path, 0o755)
        self.asked()  # Forget what an earlier test has asked.

    def asked(self):
        """What Island was asked, and if it got the key of a node, since last time."""
        try:
            with open(self.log) as fh:
                lines = fh.read().splitlines()
            os.unlink(self.log)
        except FileNotFoundError:
            return []
        return [tuple(line.split()) for line in lines]

    def test_island_is_asked_only_for_its_own_sessions(self):
        sids = [self.start(name, run="ours") for name in ("tokyo/cli:echo", "cli:echo")]
        timed_out, rows = self.wait_run("ours")
        self.assertEqual((timed_out, list(rows)), (False, sids))
        self.assertEqual(self.asked(), [])
        sids = [self.start(name, run="all") for name in ("claude", "tokyo/cli:echo")]
        self.assertEqual(sids[0], "isl-000001")
        timed_out, rows = self.wait_run("all")
        self.assertEqual((timed_out, list(rows)), (False, sids))
        self.assertEqual([row["activity"] for row in rows.values()], ["done", "done"])
        self.assertIn("sessions", [what for what, _key in self.asked()])

    def test_the_rows_of_island_come_first(self):
        payload, rows = self.rows("/targets")
        self.assertNotIn("island", payload)
        self.assertEqual(rows[0]["id"], "claude")
        self.assertIn("tokyo/cli:echo", [row["id"] for row in rows])
        self.start("tokyo/cli:echo")
        names = [row.get("node") for row in self.rows()[1]]
        self.assertIsNone(names[0])
        self.assertEqual(names[-1], "tokyo")

    def test_what_paihuo_starts_does_not_get_the_key(self):
        self.mac.secrets.add(self.ENV[NODE_KEY_ENV])
        stub = self.stub()
        stub.key = self.ENV[NODE_KEY_ENV]
        entry = {"name": "box", "url": stub.url, "token_env": NODE_KEY_ENV}
        self.mac.nodes(entry)
        # The node itself gets it.
        self.assertEqual(self.start("box/cli:stub"), "box/cli-stub-1")
        sid = self.start("cli:env")
        self.wait(sid)
        self.assertEqual(self.result(sid), "no")
        sid = self.start("acp:env")
        self.wait(sid)
        self.assertEqual(self.result(sid), "ok 1")
        self.rows()
        self.assertEqual({key for _what, key in self.asked()}, {"False"})


if __name__ == "__main__":
    unittest.main()
