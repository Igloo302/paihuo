"""Run a private copy of paihuo on a random port with its own state directory."""

import http.client
import importlib.util
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest
import uuid

os.environ.pop("PAIHUO_PORT", None)  # Tests pick their own port.
os.environ.pop("PAIHUO_FOLDERS", None)  # And their own folders.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STUB = os.path.join(ROOT, "tests", "stub_agent.py")
STUB_CLI = os.path.join(ROOT, "tests", "stub_cli.py")
CLI_MODES = ("echo", "json", "long", "cwd", "fail", "sleep")
MODES = (
    "ok",
    "long",
    "wide",
    "emoji",
    "lone",
    "first-only",
    "slow-second",
    "slow-start",
    "hang",
    "cancellable",
    "tool-between",
    "message-ids",
    "same-message",
    "update-inside-text",
    "quiet-tool",
    "quiet-pending-tool",
    "quiet",
    "refusal",
    "permission",
    "big-permission",
    "huge-line",
    "v2",
    "auth",
    "rpc-error",
    "wrapped-error",
    "result-then-error",
    "bad-text-error",
    "crash-with-child",
    "crash-in-turn",
    "exit-on-cancel",
    "exit-after",
    "exit-slowly",
    "deaf",
    "cwd",
    "stubborn-child",
    "crash",
)


def write_state_dir(path):
    shutil.copy(os.path.join(ROOT, "paihuo.py"), path)
    for bridge in ("grokbot_desktop.py", "gemini_web.py"):
        src = os.path.join(ROOT, bridge)
        if os.path.exists(src):
            shutil.copy(src, path)
    shutil.copytree(os.path.join(ROOT, "examples"), os.path.join(path, "examples"))
    targets = [
        {
            "name": "mock",
            "cmd": sys.executable,
            "args": ["examples/mock_acp.py"],
            "permission": "work",
        },
        {
            "name": "permission-readonly",
            "cmd": sys.executable,
            "args": [STUB, "permission"],
            "permission": "readonly",
        },
        {
            "name": "no-such-binary",
            "cmd": "/nonexistent/agent",
            "args": [],
            "permission": "work",
        },
    ]
    for mode in MODES:
        targets.append(
            {
                "name": mode,
                "cmd": sys.executable,
                "args": [STUB, mode],
                "permission": "work",
            }
        )
    with open(os.path.join(path, "acp-targets.json"), "w") as fh:
        json.dump(targets, fh)
    clis = [
        {
            "name": mode,
            "cmd": sys.executable,
            "args": [STUB_CLI, mode, "{prompt}"],
            "extract": "json-field:out.0.text" if mode == "json" else "last-line",
        }
        for mode in CLI_MODES
    ]
    with open(os.path.join(path, "cli-targets.json"), "w") as fh:
        json.dump(clis, fh)


def load_module(path):
    name = "paihuo_" + uuid.uuid4().hex
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(path, "paihuo.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http_json(port, method, path, body=None, key=None, raw=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        data = raw
        if body is not None:
            data = json.dumps(body).encode("utf-8")
        headers = {}
        if key is not None:
            headers["Authorization"] = b"Bearer " + key.encode("utf-8")
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        try:
            return resp.status, json.loads(text)
        except ValueError:
            return resp.status, text
    finally:
        conn.close()


class ServerCase(unittest.TestCase):
    """Each test gets a fresh module, so no state leaks between tests."""

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        write_state_dir(self.dir)
        self.mod = load_module(self.dir)
        self.mod.WAIT_POLL_SEC = 0.05
        self.mod.ACP_CANCEL_WAIT_SEC = 0.5
        self.mod.ISLAND = os.path.join(self.dir, "no-island")
        self.mod.ensure_logs_dir()
        self.httpd = self.mod.ThreadingHTTPServer(("127.0.0.1", 0), self.mod.Handler)
        self.port = self.httpd.server_address[1]
        thread = threading.Thread(target=self.httpd.serve_forever, args=(0.05,))
        thread.daemon = True
        thread.start()
        self.addCleanup(self._shutdown)

    def _shutdown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.mod.stop_all("test over")

    def fake_island(self, script):
        path = os.path.join(self.dir, "fake-island")
        with open(path, "w") as fh:
            fh.write("#!%s\nimport json, sys\nargs = sys.argv[2:]\n" % sys.executable)
            fh.write(script)
        os.chmod(path, 0o755)
        self.mod.ISLAND = path

    def call(self, method, path, body=None, key=None, raw=None):
        token = self.mod.API_KEY if key is None else key
        return http_json(self.port, method, path, body, token, raw)

    def start(self, name, **extra):
        target = name if ":" in name else "acp:" + name
        body = dict({"target": target, "text": "hello"}, **extra)
        status, payload = self.call("POST", "/start", body)
        self.assertEqual(status, 200, payload)
        return payload["sid"]

    def wait(self, sid, timeout=10):
        status, payload = self.call("GET", "/wait?sid=%s&timeout=%d" % (sid, timeout))
        self.assertEqual(status, 200, payload)
        self.assertFalse(payload["timed_out"], payload)
        return payload["activity"]

    @staticmethod
    def together(count, func):
        """Call func from `count` threads at once and return the results."""
        gate = threading.Barrier(count)
        out = []

        def work():
            gate.wait()
            out.append(func())

        threads = [threading.Thread(target=work) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return out

    def result(self, sid):
        return self.call("GET", "/show?sid=%s&extract=result" % sid)[1]

    def show(self, sid, query=""):
        payload = self.call("GET", "/show?sid=%s%s" % (sid, query))[1]
        return json.loads(payload["stdout"])

    def rows(self, path="/sessions"):
        payload = self.call("GET", path)[1]
        return payload, json.loads(payload["stdout"])
