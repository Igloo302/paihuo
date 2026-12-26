"""The tests of ServerCase against another server than paihuo.py, such as the TypeScript version:

    PAIHUO_TEST_SERVER="node ts/src/main.ts" python3 -m unittest tests.test_mcp -v

The server is a process of its own in the folder of the test, and a test reaches it over HTTP and
through its files only. One that wants more of the module of paihuo.py is skipped and says what.
What the module only reads is still that of paihuo.py, so its texts and limits count. Three things
that tests change in it have another way in: the usual time limit of a command, the folders that are
allowed, and HOME.
"""

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
START_SEC = 30
END_SEC = 15
# They look at files or at their arguments, and change nothing.
READS = ("acp_log_path", "acp_stderr_path", "created_sec", "files_folder", "load_registry", "log_size", "read_acp_log")
READS += ("read_folder_roots", "registry_session", "run_sids")
HOME = os.environ.get("HOME")
KINDS = ("cli",)  # Of the agents of this machine that the other server can start. Each step makes it longer.
LISTENS = re.compile(r"^paihuo listening on http://127\.0\.0\.1:(\d+)$", re.M)


def command():
    """The command of the other server, with the paths in it from the root of the repository."""
    words = shlex.split(os.environ.get("PAIHUO_TEST_SERVER") or "")
    paths = [os.path.join(ROOT, word) for word in words]
    return [path if os.path.exists(path) else word for word, path in zip(words, paths)]


def as_started(sigint):
    """The command as somebody starts it who has left SIGINT to the "SIG_DFL" or "SIG_IGN" of `signal`."""
    code = (
        "import os, signal, sys; signal.signal(signal.SIGHUP, signal.SIG_DFL); "
        "signal.signal(signal.SIGINT, signal.%s); os.execvp(sys.argv[1], sys.argv[1:])"
    )
    return [sys.executable, "-c", code % sigint] + command()


def only(targets):
    """Those of these targets that the server can start, for a test that tries one of each kind."""
    return tuple(target for target in targets if not command() or target.partition(":")[0] in KINDS)


class Live(dict):
    """The sessions whose turn runs, by sid. What the module has of each of them nobody outside knows."""

    def __getitem__(self, sid):
        raise unittest.SkipTest("it needs the job of a turn")


class Module(object):
    """Stands for the module of paihuo.py, but serves only what can be known from outside."""

    def __init__(self, module, server, island):
        self.__dict__.update(_module=module, _server=server, ISLAND=island)

    def __getattr__(self, name):
        if name == "CLI_LIVE":
            entries = self._module.load_registry()["sessions"].items()
            return Live((sid, None) for sid, entry in entries if entry.get("activity") == "processing")
        if name == "lock_folder":
            return lambda: open(os.devnull, encoding="utf-8")  # The server has the lock itself.
        value = getattr(self._module, name)
        is_fixed = isinstance(value, (str, int, float, tuple, re.Pattern)) or name == "MCP_TOOLS"
        if name in READS or (name.isupper() and is_fixed):
            return value
        raise unittest.SkipTest("it needs %s of the module" % name)

    def __setattr__(self, name, value):
        if name == "FOLDER_ROOTS":
            self._server.allow(value)
        elif name == "CLI_TURN_HARD_SEC" and isinstance(value, int) and value > 0:
            path = self._module.CLI_TARGETS_PATH
            with open(path, encoding="utf-8") as fh:
                targets = [dict({"timeout": value}, **target) for target in json.load(fh)]
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(targets, fh)
        else:
            raise unittest.SkipTest("it changes %s in the module" % name)


class Server(object):
    """The other server. It starts with the first request, for a test writes its files before that."""

    def __init__(self, folder, port):
        self.folder = folder
        self.wanted = port
        self.proc = None
        self.is_over = False
        self.folders = self.started_with = None
        self.lock = threading.Lock()  # Some tests ask from many threads at once.

    def allow(self, folders):
        """What the list FOLDER_ROOTS of the module stands for."""
        nowhere = os.path.join(self.folder, "nowhere")  # None at all cannot be said in the variable.
        os.makedirs(nowhere, exist_ok=True)
        self.folders = None if folders is None else os.pathsep.join(folders or [nowhere])

    def settings(self):
        """The variables that a test may change while the server runs."""
        own = os.path.join(self.folder, "home")
        os.makedirs(own, exist_ok=True)
        found = {name: os.environ.get(name) for name in ("GEMINI_CHROME_PROFILE", "DOUBAO_PROFILE")}
        home = os.environ.get("HOME")
        return dict(found, HOME=own if home == HOME else home, PAIHUO_FOLDERS=self.folders)

    def port(self):
        with self.lock:
            # A thread may ask when its test has failed already. Nobody would end that server.
            if self.is_over:
                return self.wanted
            settings = self.settings()
            if self.proc is not None and settings != self.started_with:
                self.stop()  # It reads them only at the start.
            if self.proc is None:
                self.start(settings)
        return self.wanted

    def start(self, settings):
        self.started_with = settings
        env = dict(os.environ, **{name: value or "" for name, value in settings.items()})
        env.update(PAIHUO_PORT=str(self.wanted), PAIHUO_EXPERIMENTAL="0")
        before = len(self.said())
        with open(os.path.join(self.folder, "stderr.log"), "ab") as log:
            streams = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": log}
            self.proc = subprocess.Popen(command(), cwd=self.folder, env=env, start_new_session=True, **streams)
        deadline = time.monotonic() + START_SEC
        while not LISTENS.search(self.said()[before:]):
            if self.proc.poll() is not None or time.monotonic() > deadline:
                raise AssertionError("the server does not start: " + self.said()[-1000:])
            time.sleep(0.02)

    def said(self):
        try:
            with open(os.path.join(self.folder, "stderr.log"), encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except FileNotFoundError:
            return ""

    def end(self):
        with self.lock:
            self.is_over = True
            self.stop()

    def stop(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        proc.send_signal(signal.SIGTERM)
        try:
            code = proc.wait(END_SEC)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise AssertionError("the server does not end")
        if code != 0:
            raise AssertionError("the server has ended with %d: %s" % (code, self.said()[-1000:]))


def take_over(case, harness):
    """Lets each test of this class start the other server in the place of the module."""

    def set_up(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-test-"))
        self.addCleanup(harness.shutil.rmtree, self.dir, True)
        harness.write_state_dir(self.dir)
        module = harness.load_module(self.dir)  # It makes the key.
        self.outside = Server(self.dir, harness.free_port())
        self.mod = Module(module, self.outside, os.path.join(self.dir, "home", ".vibe-island", "bin", "island"))
        module.ensure_logs_dir()
        self.addCleanup(self.outside.end)

    def no_island(_self, _script):
        raise unittest.SkipTest("it needs a stand-in for Vibe Island")

    case.setUp = set_up
    case.fake_island = no_island
    case.port = property(lambda self: self.outside.port())
