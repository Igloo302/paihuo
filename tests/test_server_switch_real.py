"""`paihuo server` and all other commands with either server, as processes: with a real lock, port and signals.

The servers are stand-ins, but for one test that has both real ones. Nothing here reaches the real launchctl or
systemctl: a stand-in for both of them is first in PATH.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import paihuo_cli
from tests import quick
from tests import test_service_file as service_file
from tests.harness import ROOT, free_port, http_json
from tests.test_installer import _isolated_env
from tests.test_server_switch import HERE, SECRET, STUB, everything, new_server, packed, read, write
from tests.test_ts import NOT_FOR_NODE, TS, find_node

KEY = "a-key-for-tests"


class RealCase(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-switch-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.dir = os.path.join(self.home, ".paihuo")
        self.env = _isolated_env(self.home)
        self.port = free_port()
        # First in PATH. Nobody may ask the real ones, whatever goes wrong.
        self.asked = os.path.join(self.home, "asked")
        for name in ("launchctl", "systemctl"):
            write(os.path.join(self.home, "empty-bin", name), "#!/bin/sh\necho x >> '%s'\nexit 1\n" % self.asked, 0o755)
        self.addCleanup(lambda: self.assertFalse(os.path.exists(self.asked)))
        for name in ("paihuo_cli.py", "paihuo_switch.py", "cli-targets.example.json"):
            os.makedirs(self.dir, exist_ok=True)
            shutil.copy(os.path.join(ROOT, name), self.dir)
        shutil.copy(STUB, os.path.join(self.dir, "paihuo.py"))
        shutil.copy(os.path.join(ROOT, "paihuo_platform.py"), self.dir)
        write(os.path.join(self.dir, "api-key.txt"), KEY + "\n", 0o600)
        self.source = new_server(os.path.join(self.home, "unpacked"))
        self.addCleanup(self.run_it, "stop", code=None)

    def run_it(self, *words, code=0, script="paihuo_cli.py", **more):
        """The answer of the command, or what it has said if that is no JSON."""
        done = quick.run([os.path.join(self.dir, script)] + list(words), self.home, dict(self.env, **more))
        said = done.stdout.decode("utf-8") + done.stderr.decode("utf-8")
        if code is not None:
            self.assertEqual(done.returncode, code, said)
        self.assertNotIn(KEY, said)
        return json.loads(done.stdout.decode("utf-8")) if "--json" in words and code is not None else said

    def set_up(self):
        words = ("setup", "--no-service", "--no-path-edit", "--port", str(self.port), "--json")
        return self.run_it(*words)

    def started(self):
        """[which server, its arguments, whether it got NODE_OPTIONS] of each start since the last call."""
        path = os.path.join(self.dir, "started.jsonl")
        rows = [json.loads(line) for line in read(path).splitlines()] if os.path.exists(path) else []
        write(path, "")
        return rows

    def answers(self):
        """The server that answers on the port, or None."""
        try:
            stdout = http_json(self.port, "GET", "/targets", key=KEY)[1]["stdout"]
        except OSError:
            return None
        return json.loads(stdout)["targets"][1]["id"].partition(":")[0]


class RealTest(RealCase):
    def test_all_commands_with_the_new_server(self):
        self.set_up()
        old = paihuo_cli.read_pid_file(self.dir)
        rows = {"cli-1": {"kind": "cli", "activity": "processing"}}
        write(os.path.join(self.dir, "registry.json"), json.dumps({"runs": {}, "sessions": rows}), 0o600)
        self.started()
        archive = packed(self.source, os.path.join(self.home, "paihuo-%s.tar.gz" % HERE))
        said = self.run_it("server", "ts", os.path.relpath(archive, self.home), NODE_OPTIONS="--none")
        self.assertIn("1 个", said)
        self.assertIn("python:only", said)
        line = ["--instead-of", os.path.join(self.dir, "paihuo.py")]
        self.assertEqual((self.started(), self.answers()), ([["ts", line, False]], "ts"))
        self.assertNotEqual(paihuo_cli.read_pid_file(self.dir), old)
        self.assertEqual(self.run_it("status", "--json")["server"], "ts")
        self.assertIn("新版", self.run_it("status"))
        checks = {row["name"]: row for row in self.run_it("doctor", "--json")["checks"]}
        self.assertEqual((checks["server"]["status"], checks["service"]["status"]), ("ok", "ok"))
        self.assertIn("listening", self.run_it("logs"))
        self.run_it("restart", "--no-service")
        self.assertEqual((self.started()[-1][0], self.answers()), ("ts", "ts"))
        answer = self.run_it("check-plugin", "x", "--json", NODE_OPTIONS="--none")
        self.assertEqual(answer["stdout_lines"], ["checked by ts"])
        self.assertEqual(self.started(), [["ts", ["--check-plugin", "x"], False]])
        self.run_it("stop")
        self.assertFalse(paihuo_cli.is_lock_held(self.dir))
        self.run_it("start", "--no-service")
        self.assertEqual(self.answers(), "ts")
        # Somebody deletes it while it runs.
        shutil.rmtree(os.path.join(self.dir, "app"))
        self.assertIn("app", self.run_it("status", "--json")["server_note"])
        self.assertIn("Python 版", self.run_it("restart", "--no-service"))
        self.assertIn("Python 版", self.run_it("start", "--no-service"))  # It runs already, and says that once more.
        self.assertEqual(self.answers(), "python")
        self.assertIn("Python 版", self.run_it("check-plugin", "x"))
        answer = self.run_it("check-plugin", "x", "--json")
        self.assertEqual((answer["server"], answer["stdout_lines"]), ("python", ["checked by python"]))
        self.assertIn("app", answer["server_note"])
        checks = {row["name"]: row for row in self.run_it("doctor", "--json")["checks"]}
        self.assertEqual((checks["server"]["status"], checks["service"]["status"]), ("warn", "ok"))
        self.assertEqual(self.run_it("server", "python", "--json")["status"], "unchanged")  # But nobody wants the new one now.
        self.assertNotIn("server_note", self.run_it("status", "--json"))
        self.assertEqual(self.run_it("server", "ts", self.source, "--json")["port"], self.port)
        self.run_it("uninstall", "--purge")
        self.assertEqual((os.path.exists(self.dir), self.answers()), (False, None))

    def test_a_new_server_that_refuses(self):
        self.set_up()
        write(os.path.join(self.dir, "refuse-ts"), "cannot lock: the program flock is missing (it is part of util-linux)")
        answer = self.run_it("server", "ts", self.source, "--json", code=1)
        self.assertEqual((answer["code"], answer["server"], answer["running"]), ("switch_failed", "python", True))
        self.assertIn("flock", answer["detail"])
        self.assertIn("util-linux", answer["hints"][0])
        self.assertEqual((self.answers(), [row[0] for row in self.started()]), ("python", ["python", "ts", "python"]))
        # And the same if it refuses later.
        os.unlink(os.path.join(self.dir, "refuse-ts"))
        self.run_it("server", "ts", self.source)
        write(os.path.join(self.dir, "refuse-ts"), "paihuo cannot start: a reason")
        self.assertIn("a reason", self.run_it("restart", "--no-service", "--json")["server_note"])
        self.assertEqual(self.answers(), "python")
        # If the reason is one for both, it is said once more, and nothing runs.
        write(os.path.join(self.dir, "refuse-python"), "PAIHUO_KEEP_DAYS must be a whole number of days")
        self.assertIn("PAIHUO_KEEP_DAYS", self.run_it("restart", "--no-service", "--json", code=1)["message"])
        self.assertEqual((self.answers(), paihuo_cli.is_lock_held(self.dir)), (None, False))
        # Back to Python when that does not start: the new one runs again.
        os.unlink(os.path.join(self.dir, "refuse-ts"))
        self.run_it("start", "--no-service")
        answer = self.run_it("server", "python", "--json", code=1)
        self.assertEqual((answer["server"], answer["running"], self.answers()), ("ts", True, "ts"))
        # The one that runs is gone and the next one is bad: then it is Python once more.
        os.unlink(os.path.join(self.dir, "refuse-python"))
        write(os.path.join(self.dir, "refuse-ts"), "paihuo cannot start: a reason")
        shutil.rmtree(os.path.join(self.dir, "app"))
        answer = self.run_it("server", "ts", self.source, "--json", code=1)
        self.assertEqual((answer["server"], answer["running"], self.answers()), ("python", True, "python"))
        self.assertIn("app/", answer["server_note"])

    def test_ctrl_c_ends_a_server_that_has_no_lock_yet(self):
        self.set_up()
        old = paihuo_cli.read_pid_file(self.dir)
        write(os.path.join(self.dir, "hang-ts"), "")
        soon = "import paihuo_cli\npaihuo_cli.SICK_SERVER_SEC = 0.1\nraise SystemExit(paihuo_cli.main())\n"
        words = [write(os.path.join(self.dir, "soon.py"), soon), "server", "ts", self.source]
        said = os.path.join(self.home, "said")
        proc = quick.start(words, self.home, self.env, None, said, said)
        self.addCleanup(proc.kill)
        deadline, new = time.monotonic() + 30, old
        while new in (old, None) and time.monotonic() < deadline:
            time.sleep(0.005)
            new = paihuo_cli.read_pid_file(self.dir)
        self.addCleanup(self.end, new)
        while self.started_last() != "ts" and time.monotonic() < deadline:  # From here on it ignores SIGTERM.
            time.sleep(0.005)
        os.kill(proc.pid, signal.SIGINT)
        self.assertEqual(proc.wait(30), 130, read(said))
        self.assertEqual((self.answers(), paihuo_cli.pid_looks_like_paihuo(new, self.dir)), ("python", False))
        self.assertEqual(self.run_it("server", "--json")["server"], "python")
        self.run_it("stop")
        self.assertFalse(paihuo_cli.is_lock_held(self.dir))

    def started_last(self):
        lines = read(os.path.join(self.dir, "started.jsonl")).splitlines()
        return json.loads(lines[-1])[0]

    def end(self, pid):
        if pid and paihuo_cli.pid_looks_like_paihuo(pid, self.dir):
            os.kill(pid, signal.SIGKILL)

    def test_an_earlier_command_stops_it_and_starts_python(self):
        """Without a service it looks for paihuo.py in the command line of the process."""
        self.set_up()
        self.run_it("server", "ts", self.source)
        self.assertTrue(paihuo_cli.pid_looks_like_paihuo(paihuo_cli.read_pid_file(self.dir), self.dir))
        earlier = "import paihuo_cli\npaihuo_cli.chosen_server = lambda _folder: 'python'\npaihuo_cli.main()\n"
        write(os.path.join(self.dir, "earlier.py"), earlier)
        self.run_it("setup", "--no-service", "--no-path-edit", script="earlier.py")
        self.assertEqual(self.answers(), "python")
        self.assertNotIn("server", paihuo_cli.read_service_meta(self.dir))
        self.assertEqual(self.run_it("server", "--json")["chosen"], "python")

    def test_serve(self):
        self.set_up()
        self.run_it("server", "ts", self.source)
        self.run_it("stop")
        self.started()
        for gone in (False, True):
            if gone:
                shutil.rmtree(os.path.join(self.dir, "app"))
            paths = [os.path.join(self.home, "%s-%s" % (name, gone)) for name in ("out", "err")]
            words = [os.path.join(self.dir, "paihuo_cli.py"), "serve"]
            proc = quick.start(words, self.home, dict(self.env, NODE_OPTIONS="--none"), None, *paths)
            self.addCleanup(proc.kill)
            deadline = time.monotonic() + 30
            while self.answers() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            which = "python" if gone else "ts"
            self.assertEqual((self.answers(), self.started()[-1][0]), (which, which))
            self.assertEqual("Python 版" in read(paths[1]).decode("utf-8"), gone)
            os.kill(self.holder(), signal.SIGTERM)
            self.assertEqual(proc.wait(30), 0)

    def holder(self):
        """The process that serves: a child of the command, and nobody has written down its number."""
        done = subprocess.run(["ps", "-axww", "-o", "pid=,command="], stdout=subprocess.PIPE, check=True)
        lines = [line.split(None, 1) for line in done.stdout.decode("utf-8", "replace").splitlines()]
        (found,) = [int(pid) for pid, command in lines if os.path.join(self.dir, "paihuo.py") in command]
        return found


class ServiceManagerTest(RealCase):
    """With stand-ins for launchctl and systemctl, which start what the service file says and remember their calls."""

    environment = service_file.WholeWayTest.environment
    write = staticmethod(service_file.WholeWayTest.write)

    def test_a_service_there_and_back(self):
        folder = self.dir
        for system, kind in (("Darwin", service_file.Launchd), ("Linux", service_file.Systemd)):
            with self.subTest(system):
                self.tmp = self.home
                home, env = self.environment(system)
                self.env, self.dir = env, os.path.join(home, ".paihuo")
                shutil.copytree(folder, self.dir)
                self.addCleanup(lambda place=self.dir, env=env: self.end(place, env))
                port = str(free_port())
                self.port = int(port)
                script = os.path.join(self.dir, "paihuo_cli.py")
                setup = [sys.executable, script, "setup", "--no-path-edit", "--port", port, "--json"]
                self.assertEqual(self.go(setup)["service_mode"], kind.mode)
                path = kind.path(home)
                kind.change(path, {"MY_PLUGIN_TOKEN": SECRET})
                command = [sys.executable, script, "server", "--json"]
                asked = os.path.join(home, "tools", "asked.txt")
                before = read(path)
                write(asked, "")
                # Its Python has to know which system this is.
                write(os.path.join(self.source, "node"), "#!/bin/sh\nexec '%s' \"$@\"\n" % sys.executable, 0o755)
                self.assertEqual(self.go(command + ["ts", self.source])["service_mode"], kind.mode)
                self.assertEqual(self.answers(), "ts")
                words = [line.split() for line in read(asked).decode("utf-8").splitlines()]
                verbs = [line[1] if line[0] == "launchctl" else line[2] for line in words]
                wanted = ["print", "bootout", "bootout", "bootstrap", "kickstart"]
                if kind is service_file.Systemd:
                    wanted = ["is-active", "stop", "daemon-reload", "enable"]
                self.assertEqual([verb for verb in verbs if verb != "show-environment"], wanted)
                self.assertEqual((self.go(command + ["python"])["service_mode"], self.answers()), (kind.mode, "python"))
                # In a unit, the lines of paihuo now come after the one that was added.
                self.assertEqual(sorted(read(path).splitlines()), sorted(before.splitlines()))
                self.assertEqual((self.go(command + ["ts"])["server"], self.answers()), ("ts", "ts"))
                shutil.rmtree(os.path.join(self.dir, "app"))
                self.assertIn("app", self.go(setup)["server_note"])
                self.assertEqual(self.answers(), "python")

    def go(self, words):
        done = subprocess.run(words, env=self.env, capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn(SECRET.encode(), done.stdout + done.stderr)
        return json.loads(done.stdout.decode("utf-8"))

    @staticmethod
    def end(place, env):
        command = [sys.executable, os.path.join(place, "paihuo_cli.py"), "stop"]
        subprocess.run(command, env=env, capture_output=True, timeout=60)


class BothTest(RealCase):
    """The real servers in one folder, and the real install.sh."""

    def test_sessions_and_the_choice_stay(self):
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        self.env = {name: value for name, value in self.env.items() if name not in NOT_FOR_NODE}
        shutil.rmtree(self.dir)
        write(os.path.join(self.source, "node"), "#!/bin/sh\nexec '%s' \"$@\"\n" % node, 0o755)
        write(os.path.join(self.source, "paihuo.mjs"), "import %s;\n" % json.dumps(os.path.join(TS, "src", "main.ts")))
        install = ["bash", os.path.join(ROOT, "install.sh"), "--no-service", "--no-path-edit", "--json"]
        env = dict(self.env, PAIHUO_PYTHON=sys.executable, PAIHUO_PORT=str(self.port))

        def installed():
            done = subprocess.run(install, env=env, capture_output=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            return json.loads(done.stdout.decode("utf-8"))

        self.assertNotIn("server", installed())
        with open(os.path.join(self.dir, "api-key.txt"), encoding="utf-8") as fh:
            self.key = fh.read().strip()
        say = {"name": "say", "cmd": sys.executable, "args": ["-S", "-c", "print('RESULT: said')", "{prompt}"]}
        write(os.path.join(self.dir, "cli-targets.json"), json.dumps([dict(say, extract="last-line")]))
        sids = [self.task()]
        answer = self.run_it("server", "ts", self.source, "--json")
        self.assertEqual((answer["server"], answer["node"]), ("ts", "v%d.%d.%d" % version))
        self.assertEqual(self.results(sids), ["said"])
        sids.append(self.task())
        app = everything(os.path.join(self.dir, "app"))
        answer = installed()  # The same again is an upgrade.
        self.assertEqual((answer["server"], answer["server_note"]), ("ts", None))
        self.assertEqual(everything(os.path.join(self.dir, "app")), app)
        self.assertEqual(self.results(sids), ["said"] * 2)
        self.assertEqual(self.run_it("server", "python", "--json")["server"], "python")
        self.assertEqual(self.results(sids), ["said"] * 2)
        copy = json.loads(read(os.path.join(self.dir, "registry.json.before-ts")).decode("utf-8"))
        self.assertEqual(list(copy["sessions"]), sids[:1])
        # A crash as Node reports it: the reason is not in its last line.
        broken = "if (!process.argv.includes('--version')) throw new TypeError('the real reason');\n"
        write(os.path.join(self.source, "crash.mjs"), broken)
        imports = ["import %s;\n" % json.dumps(path) for path in ("./crash.mjs", os.path.join(TS, "src", "main.ts"))]
        write(os.path.join(self.source, "paihuo.mjs"), "".join(imports))
        answer = self.run_it("server", "ts", self.source, "--json", code=1)
        self.assertEqual((answer["server"], answer["detail"].splitlines()[1]), ("python", "TypeError: the real reason"))

    def ask(self, method, path, body=None):
        status, answer = http_json(self.port, method, path, body, self.key)
        self.assertEqual(status, 200, answer)
        return answer

    def task(self):
        sid = self.ask("POST", "/start", {"target": "cli:say", "text": "x"})["sid"]
        self.assertFalse(self.ask("GET", "/wait?timeout=30&sid=" + sid)["timed_out"])
        return sid

    def results(self, sids):
        return [self.ask("GET", "/show?extract=result&sid=" + sid)["result"] for sid in sids]


if __name__ == "__main__":
    unittest.main()
