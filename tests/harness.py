"""Run a private copy of paihuo on a random port with its own state directory."""

import contextlib
import http.client
import importlib.machinery
import importlib.util
import io
import json
import os
import random
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest import mock

from tests import outside

os.environ.pop("PAIHUO_PORT", None)  # Tests pick their own port.
os.environ.pop("PAIHUO_FOLDERS", None)  # And their own folders.
os.environ.pop("PAIHUO_EXPERIMENTAL", None)  # Default experimental policy.
# And they never reach the real Grok Bot, Chrome or Doubao Work.
os.environ.update(GROKBOT_APP="/nonexistent", GROKBOT_CDP_PORT="1")
os.environ.update(GEMINI_CHROME_BIN="/nonexistent", GEMINI_CDP_PORT="1")
os.environ.update(DOUBAO_APP="/nonexistent", DOUBAO_CDP_PORT="1")
for name in ("GEMINI_CDP_WS_URL", "GEMINI_CHROME_PROFILE", "GEMINI_WEB_URL", "GEMINI_IMAGES_DIR", "DOUBAO_PROFILE"):
    os.environ.pop(name, None)
# Apple's Python keeps below HOME what it has compiled, also its own modules. Many tests give a
# program another HOME, and there each start would compile them anew.
if sys.pycache_prefix:
    os.environ.setdefault("PYTHONPYCACHEPREFIX", sys.pycache_prefix)
# The stub servers look up their host name, which takes half a minute on some Macs.
socket.getfqdn = lambda name="": name
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STUB = os.path.join(ROOT, "tests", "stub_agent.py")
STUB_CLI = os.path.join(ROOT, "tests", "stub_cli.py")
STUB_PLUGIN = os.path.join(ROOT, "tests", "stub_plugin.py")
LEAN = "-S"  # They use nothing that is installed, and without a look for it Python starts sooner.
MISSING = object()  # Leaves a field out of a manifest.
CLI_MODES = ("echo", "json", "long", "cwd", "fail", "sleep")
MODES = (
    "ok",
    "long",
    "wide",
    "emoji",
    "lone",
    "first-only",
    "late-words",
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
    "echo",
    "silent",
    "gives-up",
)


def write_state_dir(path):
    shutil.copy(os.path.join(ROOT, "paihuo.py"), path)
    for bridge in ("grokbot_desktop.py", "gemini_web.py", "gemini_web_images.py", "doubao_desktop.py"):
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
            "args": [LEAN, STUB, "permission"],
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
                "args": [LEAN, STUB, mode],
                "permission": "work",
            }
        )
    with open(os.path.join(path, "acp-targets.json"), "w") as fh:
        json.dump(targets, fh)
    clis = [
        {
            "name": mode,
            "cmd": sys.executable,
            "args": [LEAN, STUB_CLI, mode, "{prompt}"],
            "extract": "json-field:out.0.text" if mode == "json" else "last-line",
        }
        for mode in CLI_MODES
    ]
    with open(os.path.join(path, "cli-targets.json"), "w") as fh:
        json.dump(clis, fh)


class CompiledOnce(importlib.machinery.SourceFileLoader):
    """Loads a copy of a file of ours without compiling it again: that took longer than most tests."""

    known = {}  # name of the file: (its bytes, the code)

    def get_code(self, fullname):
        name, source = os.path.basename(self.path), self.get_data(self.path)
        if self.known.get(name, (None, None))[0] == source:
            return self.known[name][1]
        original = os.path.join(ROOT, name)
        if self.path == original or not os.path.exists(original) or self.get_data(original) != source:
            return super().get_code(fullname)  # A test has changed it.
        # Python keeps the code of this one in __pycache__, for all processes.
        code = importlib.machinery.SourceFileLoader(fullname, original).get_code(fullname)
        self.known[name] = source, code
        return code


usual_spec = importlib.util.spec_from_file_location


def spec_of(name, path):
    return usual_spec(name, path, loader=CompiledOnce(name, path))


def load_module(path):
    name = "paihuo_" + uuid.uuid4().hex
    spec = spec_of(name, os.path.join(path, "paihuo.py"))
    module = importlib.util.module_from_spec(spec)
    # The bridges talk to this computer only. Newer Pythons read all certificates for each of them.
    no_certificates = mock.patch.object(ssl.SSLContext, "load_default_certs", lambda *_args: None)
    with mock.patch.object(importlib.util, "spec_from_file_location", spec_of), no_certificates:
        spec.loader.exec_module(module)
    if module.gemini_web is not None:
        module.gemini_web.DEVTOOLS_ACTIVE_PORT_PATHS = ()  # Not of the real Chrome.
    return module


def write_island(path, script):
    """A stand-in for the command of Vibe Island, in Python. `args` is what it is asked."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write("#!%s\nimport json, sys\nargs = sys.argv[2:]\n" % sys.executable)
        fh.write(script)
    os.chmod(path, 0o755)


PORT_SEC = 300  # So long a port that was chosen belongs to its test, even if nobody listens there.


def free_port():
    """A port for a server that starts soon.

    The system gives none of these to a connection in the meantime, and no other test
    chooses it: there is a file with its number. freePort() in ts/test looks at it too.
    """
    chosen = os.path.join(tempfile.gettempdir(), "paihuo-test-ports")
    os.makedirs(chosen, exist_ok=True)
    while True:
        port = random.SystemRandom().randrange(20000, 32000)
        path = os.path.join(chosen, str(port))
        with contextlib.suppress(OSError):
            if time.time() - os.stat(path).st_mtime > PORT_SEC:
                os.unlink(path)
        with contextlib.suppress(OSError), socket.socket() as sock:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL))
            sock.bind(("127.0.0.1", port))
            return port


def is_running(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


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
        # Whether Vibe Island is open on this computer must not matter: nobody knows.
        self.mod.running_programs = lambda: ""
        self.mod.ensure_logs_dir()
        self.httpd = self.mod.Server(("127.0.0.1", 0), self.mod.Handler)
        self.port = self.httpd.server_address[1]
        # So often it looks whether it has to end, and until then the end of a test waits.
        thread = threading.Thread(target=self.httpd.serve_forever, args=(0.01,))
        thread.daemon = True
        thread.start()
        self.addCleanup(self._shutdown)

    def _shutdown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.mod.stop_all("test over")

    @contextlib.contextmanager
    def stderr(self):
        """Keeps what paihuo says there meanwhile, but not its lines about requests. Gives a function that returns the lines."""
        with contextlib.redirect_stderr(io.StringIO()) as said:
            yield lambda: [line for line in said.getvalue().splitlines() if " HTTP/1.1" not in line]

    def full_disk(self):
        """No outcome can be written until the returned function is called."""

        def over(data):
            return [e for e in data["sessions"].values() if e["activity"] != "processing"]

        real, before = self.mod.save_registry, len(over(self.mod.load_registry()))

        def full(data):
            if len(over(data)) > before:
                raise OSError("disk full")
            real(data)

        self.mod.save_registry = full
        return lambda: setattr(self.mod, "save_registry", real)

    def fake_island(self, script):
        path = os.path.join(self.dir, "fake-island")
        write_island(path, script)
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


if outside.command():
    outside.take_over(ServerCase, sys.modules[__name__])


class A2aCase(ServerCase):
    """Talks to /a2a/<target>/ the way an A2A client does."""

    def setUp(self):
        super().setUp()
        self.mod.A2A_KEEP_ALIVE_SEC = 0.1

    def http(self, method, path, body=None, key=None, headers=None, timeout=30):
        """Returns (status, headers, body). Without a key it sends none."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = dict(headers or {})
        if key is not None:
            headers["Authorization"] = "Bearer " + key
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.headers, resp.read()
        finally:
            conn.close()

    def post(self, target, raw, headers=None, timeout=30):
        """POST a body as it is and return the JSON-RPC reply."""
        if headers is None:
            headers = {"Content-Type": "application/json"}
        status, _headers, body = self.http(
            "POST", "/a2a/%s/" % target, raw, self.mod.API_KEY, headers, timeout
        )
        self.assertEqual(status, 200, body)
        reply = json.loads(body.decode("utf-8"))
        self.assertEqual(reply["jsonrpc"], "2.0")
        self.assertEqual(len(reply), 3, reply)
        return reply

    def rpc(self, target, method, params=None, **options):
        call = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        return self.post(target, json.dumps(call).encode("utf-8"), **options)

    def ok(self, *args, **options):
        reply = self.rpc(*args, **options)
        self.assertIn("result", reply, reply)
        return reply["result"]

    def fails(self, code, *args, **options):
        """The call is refused with this code; returns the message."""
        reply = self.rpc(*args, **options)
        self.assertIn("error", reply, reply)
        self.assertEqual(reply["error"]["code"], code, reply)
        for detail in reply["error"].get("data", []):
            self.assertIn("@type", detail)
        return reply["error"]["message"]

    @staticmethod
    def message(text="hello", **fields):
        message = {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": text}]}
        return dict(message, **fields)

    def send(self, target, text="hello", at_once=False, extra=None, **fields):
        """SendMessage; returns the task. `fields` go into the message."""
        params = {"message": self.message(text, **fields)}
        params["configuration"] = {"returnImmediately": at_once}
        if extra is not None:
            params["metadata"] = {"paihuo": extra}
        result = self.ok(target, "SendMessage", params)
        self.assertEqual(list(result), ["task"])
        return result["task"]

    def task(self, target, task_id):
        return self.ok(target, "GetTask", {"id": task_id})

    def finished(self, target, task_id, limit=10):
        """Poll like a client until the task is over."""
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            task = self.task(target, task_id)
            if self.state(task) != "WORKING":
                return task
            time.sleep(0.02)
        self.fail("the task did not end")

    @staticmethod
    def state(task):
        return task["status"]["state"].replace("TASK_STATE_", "")

    def text(self, task):
        """The text of the only artifact."""
        [artifact] = task["artifacts"]
        [part] = artifact["parts"]
        return part["text"]

    def reason(self, task):
        """The text of the status message of a task without a result."""
        self.assertNotIn("artifacts", task)
        [part] = task["status"]["message"]["parts"]
        return part["text"]


class PluginCase(ServerCase):
    """Writes plugins and plugins.json the way an author and a user do."""

    def install(self, name="echo", folder=None, **fields):
        """Write plugins/<folder>/plugin.json; the plugin does as its target is called."""
        self.heard = os.path.join(self.dir, "heard.txt")
        manifest = {
            "api": 1,
            "name": name,
            "version": "0.1.0",
            "cmd": sys.executable,
            "args": [LEAN, STUB_PLUGIN, self.heard],
            "targets": ["plain", "loud"],
        }
        manifest.update(fields)
        manifest = {k: v for k, v in manifest.items() if v is not MISSING}
        return self.write_manifest(folder or name, json.dumps(manifest))

    def write_manifest(self, folder, text):
        path = os.path.join(self.dir, "plugins", folder)
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, "plugin.json"), "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def enable(self, *names, **fields):
        """Write plugins.json. The fields go into every entry."""
        rows = [dict({"name": n, "permission": "work"}, **fields) for n in names]
        rows = [{k: v for k, v in row.items() if v is not MISSING} for row in rows]
        self.write_enabled(json.dumps(rows))

    def write_enabled(self, text):
        with open(os.path.join(self.dir, "plugins.json"), "w") as fh:
            fh.write(text)

    def add(self, name="echo", enabled=None, **fields):
        """Install a plugin and enable only this one."""
        path = self.install(name, **fields)
        self.enable(name, **(enabled or {}))
        return path

    def try_start(self, target, **extra):
        body = dict({"target": target, "text": "hello"}, **extra)
        return self.call("POST", "/start", body)

    def until(self, func, limit=30):
        deadline = time.monotonic() + limit
        while not func():
            self.assertLess(time.monotonic(), deadline, "it did not happen")
            time.sleep(0.02)

    def messages(self):
        """Every line that the plugin was sent, as it came."""
        if not os.path.exists(self.heard):
            return []
        with open(self.heard, encoding="utf-8") as fh:
            return fh.read().splitlines()

    def states(self):
        """What /targets says about the plugins; None if it says nothing."""
        return self.rows("/targets")[0].get("plugins")

    def ids(self):
        return [row["id"] for row in self.rows("/targets")[1]["targets"]]
