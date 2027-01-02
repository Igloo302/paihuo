"""A server in a folder of its own: how it is started, asked and ended."""

import fcntl
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from ..client import Client, Stop, is_health, must

AGENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent.py")
LIMIT_SEC = 4  # The `timeout` of the targets called hasty.
PATIENCE_SEC = 30  # For everything that should come soon, even on a busy computer.
SEND_SEC = 90  # /send may take 75 to open an old session.
LEAVE_SEC = 10  # Until the last agent has seen that its folder is gone.
PLAIN = "CONFORMANCE_PLAIN"
TOKENS = ("CONFORMANCE_NODE_TOKEN", "CONFORMANCE_A2A_TOKEN")
OWN = ("PAIHUO_", "GROKBOT_", "GEMINI_", "DOUBAO_")  # Settings of the user's own paihuo.
STANDIN = "#!/bin/sh\nexit 1\n"
LAUNCHED = []  # The servers in all folders.
LEAVING = threading.Event()


def leave():
    """End all servers and begin nothing more: whoever still asks one of them, or wants
    to, gets an error at once, and removes its folder."""
    LEAVING.set()
    for server in list(LAUNCHED):
        if server.poll() is None:
            kill_group(server)


def go_on():
    if LEAVING.is_set():
        raise Stop("ended by a signal")


def kill_group(server):
    try:
        os.killpg(server.pid, signal.SIGKILL)
    except OSError:
        pass  # It has ended, and so has everything else in its group.


def configs(state):
    """{config file: what is in it}. The targets of each kind have the same names."""
    agent = ["-B", AGENT, state]  # A plugin does not get PYTHONDONTWRITEBYTECODE, see Router.
    cli = {"cmd": sys.executable, "args": agent + ["cli", "{session}", "{prompt}"]}
    cli.update(extract="last-line", resume=["--resume", "{id}"])
    ours = dict(cli, new=["--new", "{id}"])  # The router makes the id up, not the agent.
    acp = {"cmd": sys.executable, "args": agent + ["resume"]}
    loads = {"cmd": sys.executable, "args": agent + ["load"]}
    rows = [
        {"name": "plain", "permission": "readonly"},
        {"name": "hasty", "permission": "readonly", "timeout": LIMIT_SEC},
        {"name": "work", "permission": "work"},
    ]
    far = {"name": "far", "url": "http://127.0.0.1:1/"}  # Nobody is there.
    files = {
        "cli-targets.json": [
            dict(ours, name="plain"),
            dict(ours, name="hasty", timeout=LIMIT_SEC),
            dict(cli, name="own-id", session_id="json-field:id"),
        ],
        "acp-targets.json": [dict(acp, **row) for row in rows]
        + [dict(loads, name="loads", permission="readonly")],
        "plugins.json": rows,
        "nodes.json": [dict(far, token_env=TOKENS[0])],
        "a2a-targets.json": [dict(far, token_env=TOKENS[1])],
    }
    for row in rows:
        manifest = dict(acp, api=1, name=row["name"], version="1", targets=["agent"])
        manifest.update(accepts=["folder"], env=[PLAIN] + list(TOKENS))
        files["plugins/%s/plugin.json" % row["name"]] = manifest
    return files


def installed(command):
    """A file in the command that has the key or the sessions of a paihuo next to it."""
    for word in filter(os.path.isabs, command):  # Others are looked for in the new folder.
        for folder in map(os.path.dirname, (word, os.path.realpath(word))):
            names = ("api-key.txt", "registry.json")
            if any(os.path.exists(os.path.join(folder, name)) for name in names):
                return word
    return None


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Router(object):
    """The command runs in `folder`. Next to it are a home folder, a project to work on
    and the state of the agents, all in one new folder that is removed at the end.
    """

    def __init__(self, command, copies=()):
        go_on()
        self.command, self.key, self.client = command, "", None
        self.launched = []
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-conformance-"))
        names = ("router", "home", "project", "state", "bin")
        self.folder, home, self.project, self.state, tools = map(self.path, names)
        try:
            for name in names:
                os.mkdir(self.path(name))
            for source in copies:
                copy = shutil.copytree if os.path.isdir(source) else shutil.copy
                abspath = os.path.abspath(source)
                name = os.path.basename(abspath)
                copy(source, os.path.join(self.folder, name))
                if name == "paihuo.py":
                    stats = os.path.join(os.path.dirname(abspath), "history_stats.py")
                    if os.path.isfile(stats):
                        shutil.copy(stats, os.path.join(self.folder, "history_stats.py"))
            for name, data in configs(self.state).items():
                self.write(os.path.join(self.folder, name), json.dumps(data))
            for name in ("launchctl", "systemctl"):  # Nothing here is a service of the user.
                self.write(os.path.join(tools, name), STANDIN, 0o755)
        except OSError as exc:
            self.close()
            raise Stop("cannot prepare a folder: %s" % exc) from None
        self.port = free_port()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(OWN)}
        self.env.update({name: uuid.uuid4().hex for name in (PLAIN,) + TOKENS})
        self.env["PATH"] = tools + os.pathsep + os.environ.get("PATH", os.defpath)
        self.env.update(HOME=home, PAIHUO_FOLDERS=self.root, PAIHUO_EXPERIMENTAL="0")
        # An agent that has just been started can outlive the folder for a moment, and
        # Apple's Python would make it again for its cache, which is below HOME.
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        self.close()

    def path(self, *names):
        return os.path.join(self.root, *names)

    @staticmethod
    def write(path, text, mode=0o600):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, mode)

    # The server

    def launch(self, port):
        """Start the command in a process group of its own, as a service is started."""
        go_on()
        with open(self.path("output"), "ab") as output:
            try:
                server = subprocess.Popen(
                    self.command,
                    cwd=self.folder,
                    env=dict(self.env, PAIHUO_PORT=str(port)),
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=output,
                    start_new_session=True,
                    umask=0o022,
                )
            except OSError as exc:
                raise Stop("cannot start the command: %s" % exc) from None
        self.launched.append(server)
        LAUNCHED.append(server)
        return server

    @staticmethod
    def answers(port):
        """Whether a paihuo answers there."""
        client = Client("http://127.0.0.1:%d" % port, "no-key-yet")
        try:
            return is_health(client.ask("GET", "/health", key="", limit=PATIENCE_SEC))
        except (OSError, http.client.HTTPException):
            return False

    def up(self):
        """Start the server, wait until it answers, and read the key."""
        self.server = self.launch(self.port)
        ended = lambda: self.server.poll() is not None  # noqa: E731
        self.until(lambda: ended() or self.answers(self.port))
        if ended() or not self.answers(self.port):
            with open(self.path("output"), encoding="utf-8", errors="replace") as fh:
                said = fh.read().strip().rpartition("\n")[2] or "nothing"
            state = "ended with %d" % self.server.returncode if ended() else "still runs"
            raise Stop("no server on its port: the command %s and said: %s" % (state, said))
        try:
            with open(os.path.join(self.folder, "api-key.txt"), encoding="utf-8") as fh:
                self.key = fh.read().strip()
        except OSError:
            came = "the server has no api-key.txt in the folder that it runs in. It may have put "
            came += "it next to its program: then that needs --copy, and no path in the command"
            raise Stop(came) from None
        self.client = Client("http://127.0.0.1:%d" % self.port, self.key)

    def end(self, signum=signal.SIGTERM):
        """Send the signal to the server alone, not to its group, and wait for its end."""
        self.server.send_signal(signum)
        ended = self.until(lambda: self.server.poll() is not None)
        must(ended, "the server still runs %d seconds after signal %d" % (PATIENCE_SEC, signum))
        if self.answers(self.port):
            came = "the command has ended, but its port %d still answers: the command has to be "
            came += "the server itself, not a shell or a program that starts it"
            raise Stop(came % self.port)

    def restart(self, signum=signal.SIGTERM):
        self.end(signum)
        self.up()

    def close(self):
        """End what is left, and remove the folder: then the agents end, too."""
        for server in self.launched:
            kill_group(server)
            server.wait()
        end = time.monotonic() + LEAVE_SEC
        while time.monotonic() < end:
            shutil.rmtree(self.root, ignore_errors=True)
            if not os.path.exists(self.root):
                return
            time.sleep(0.05)  # An agent was just writing there.
        sys.stderr.write("cannot remove %s\n" % self.root)

    # Its answers

    def get(self, path):
        return self.client.ask("GET", path, limit=PATIENCE_SEC)

    def post(self, path, **body):
        limit = SEND_SEC if path == "/send" else PATIENCE_SEC
        return self.client.ask("POST", path, body, limit=limit)

    def begin(self, target, text, **more):
        """Start a turn. Returns the sid."""
        answer = self.post("/start", target=target, text=text, **more)
        must(answer.status == 200 and answer.field("sid"), "/start %s: %s" % (target, answer))
        return answer.field("sid")

    def over(self, sid):
        """The answer of /wait once the turn is over."""
        end = time.monotonic() + PATIENCE_SEC
        while True:
            answer = self.get("/wait?timeout=1&sid=" + sid)
            must(answer.status == 200, "/wait: %s" % answer)
            if answer.field("timed_out") is False:
                return answer
            must(time.monotonic() < end, "not over after %d seconds: %s" % (PATIENCE_SEC, answer))

    def result(self, sid):
        return self.get("/show?extract=result&sid=" + sid).field("result")

    def output(self, sid):
        return self.get("/show?sid=" + sid).inner().get("markdown")

    def told(self, target, text, **more):
        """The conclusion of a new session."""
        sid = self.begin(target, text, **more)
        self.over(sid)
        return self.result(sid)

    # The agents

    def began(self, name):
        """Whether the process that locks this file was there at any time."""
        return os.path.exists(os.path.join(self.state, name))

    def runs(self, name):
        """Whether the process that locks this file is there. See alive() in agent.py."""
        try:
            with open(os.path.join(self.state, name)) as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True
        return False

    def let_go(self, name):
        self.write(os.path.join(self.state, name + ".go"), "")

    @staticmethod
    def until(ready):
        """Whether it became true in time."""
        end = time.monotonic() + PATIENCE_SEC
        while not ready():
            go_on()
            if time.monotonic() > end:
                return False
            time.sleep(0.05)
        return True
