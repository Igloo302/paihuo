"""`paihuo server`: the switch to the new server and back, and all that goes wrong there.

Nothing here reaches the real launchctl or systemctl: they are a model in this process, and so are the servers.
Those in test_server_switch_real.py are processes. What is wrong with an archive is in test_server_archive.py.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import plistlib
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

import paihuo_cli
import paihuo_switch
from tests import test_service_file as service_file
from tests.harness import ROOT

STUB = os.path.join(ROOT, "tests", "stub_server.py")
HERE = paihuo_switch.this_platform()
SAYS = "paihuo 0.2.0 (Node v24.0.0, %s)\n"
SECRET = service_file.SECRET
# What Node says of an error that nobody has caught.
TRACE = """file:///x/paihuo.mjs:2
throw new TypeError('the real reason');
      ^

TypeError: the real reason
    at file:///x/paihuo.mjs:2:7
    at ModuleJob.run (node:internal/modules/esm/module_job:561:25)
    at async node:internal/modules/esm/loader:647:26
    at async asyncRunEntryPointWithESMLoader (node:internal/modules/run_main:101:5) {
  code: 'X'
}

Node.js v24.24.0
"""


class Killed(BaseException):
    """The command goes no further, as after kill -9."""


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(text if isinstance(text, bytes) else text.encode("utf-8"))
    os.chmod(path, mode)
    return path


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


def everything(folder):
    """{path: its bytes and rights} of all files below a folder."""
    found = {}
    for path, _folders, names in os.walk(folder):
        for name in names:
            full = os.path.join(path, name)
            found[os.path.relpath(full, folder)] = read(full), stat.S_IMODE(os.stat(full).st_mode)
    return found


def new_server(folder, mark="one"):
    """A folder as an archive of ts/pack has it, as far as the command looks at it."""
    python = "#!/bin/sh\nexec '%s' -S \"$@\"\n" % sys.executable
    write(os.path.join(folder, "node"), python, 0o755)
    write(os.path.join(folder, "paihuo.mjs"), read(STUB) + b"# " + mark.encode() + b"\n")
    write(os.path.join(folder, "RUNTIME"), "v24.0.0\n")
    write(os.path.join(folder, "docs", "plugins.md"), mark)
    return folder


def packed(folder, path, name="paihuo", more=()):
    """An archive of this folder, and in it also `more`: [(a TarInfo, its bytes)]."""
    with tarfile.open(path, "w:" + path.rpartition(".")[2]) as tar:
        tar.add(folder, name)
        for info, data in more:
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


class SwitchCase(service_file.ServiceFileCase):
    """launchd and systemd are a model: it knows what runs, and which server that is."""

    def new_home(self):
        super().new_home()
        self.loaded = self.up = None  # The file that launchd has read, and which server runs.
        self.sick = ()  # Those servers never answer.
        self.stuck = ()  # Those do not end before they are killed,
        self.immortal = False  # and not even then.
        self.by_hand = False  # The one that runs is not that of the system.
        self.slow = 0  # So many seconds /targets needs.
        self.more = {}  # What a server has besides its usual targets.
        self.says = subprocess.CompletedProcess([], 0, SAYS % HERE, "")
        self.source = new_server(os.path.join(self.home, "unpacked"))
        write(os.path.join(self.install_dir, "paihuo.py"), 'VERSION = "0.1.0"\n')

    def setUp(self):
        super().setUp()
        for patch in (
            mock.patch("paihuo_cli.is_lock_held", side_effect=lambda _folder: self.up is not None),
            mock.patch("paihuo_cli._wait_lock_released", side_effect=lambda _folder, **_options: self.up is None),
            mock.patch("paihuo_cli.http_get_json", side_effect=self.fake_get),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        for number in paihuo_cli.BREAKS:  # Whoever runs the tests may ignore some of them, as nohup does.
            handler = signal.default_int_handler if number == signal.SIGINT else lambda *_args: None
            self.addCleanup(signal.signal, number, signal.signal(number, handler))

    def fake_get(self, *_args, timeout=0, **_options):
        return (200, self.targets()) if timeout > self.slow else (None, None)

    def targets(self):
        names = ("acp:both", "%s:only" % self.up) + self.more.get(self.up, ())
        return {"stdout": json.dumps({"targets": [{"id": name} for name in names]})}

    def fake_run(self, cmd, **options):
        if cmd[-1] == "--version":
            self.asked = options
            if isinstance(self.says, Exception):
                raise self.says
            return self.says
        words = set(cmd)
        if {"print", "is-active"} & words:
            state = "inactive" if self.by_hand else "active"
            return subprocess.CompletedProcess(cmd, 113 if self.by_hand else 0, state + "\n", "")
        done = super().fake_run(cmd, **options)
        if {"bootout", "stop", "disable", "restart"} & words and (self.immortal or self.up in self.stuck):
            raise subprocess.TimeoutExpired(cmd, options["timeout"])
        if {"bootout", "stop", "disable"} & words or "kill" in words and not self.immortal:
            self.loaded = self.up = None
        elif "bootstrap" in words:
            if self.loaded:
                return subprocess.CompletedProcess(cmd, 5, "", "Bootstrap failed: 5: Input/output error")
            self.loaded = self.up = self.in_file(cmd[-1])
        elif "restart" in words or "enable" in words and "--now" in words and not self.up:
            self.up = self.in_file(service_file.Systemd.path(self.home))
        return done

    @staticmethod
    def in_file(path):
        return "ts" if b"paihuo.mjs" in read(path) else "python"

    def fake_health(self, *_args, **_options):
        if self.up in self.sick:
            detail = "older words\npaihuo cannot start: " + self.up
            raise paihuo_cli.CliError("not ready。", ["paihuo logs"], detail, code="health_failed")
        return {"targets": {}}, self.targets()

    def server(self, kind, *args, as_json=True, code=0):
        said = io.StringIO()
        words = ["server", "--dir", self.install_dir] + list(args) + (["--json"] if as_json else [])
        mode = mock.Mock(side_effect=lambda no_service=False: ("background" if no_service else kind.mode, None))
        with mock.patch("paihuo_cli.choose_service_mode", mode):
            with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                found = paihuo_cli.main(words)
        self.assertEqual(found, code, said.getvalue())
        return json.loads(said.getvalue()) if as_json else said.getvalue()

    def meta(self):
        return paihuo_cli.read_service_meta(self.install_dir)

    def command(self, kind):
        """What the service file starts."""
        path = kind.path(self.home)
        if kind is service_file.Launchd:
            return kind.load(path)["ProgramArguments"]
        (line,) = [line for line in kind.load(path).splitlines() if line.startswith("ExecStart=")]
        return [word.strip('"') for word in line.partition("=")[2].split()]

    @staticmethod
    def all_but_the_command(kind, content):
        if kind is service_file.Launchd:
            return {name: value for name, value in plistlib.loads(content).items() if name != "ProgramArguments"}
        return [line for line in content.splitlines() if not line.startswith(b"ExecStart=")]

    def commands(self):
        folder = self.install_dir
        python = [paihuo_cli.default_python_bin(), os.path.join(folder, "paihuo.py")]
        new = [os.path.join(folder, "app", name) for name in ("paihuo", "paihuo.mjs")]
        return python, new + ["--instead-of", os.path.join(folder, "paihuo.py")]

    def left(self):
        """What a switch may have left in the folder."""
        return sorted(name for name in os.listdir(self.install_dir) if name.startswith("app"))


class SwitchTest(SwitchCase):
    mine = {"PAIHUO_FOLDERS": "/srv/a:/srv/b", "MY_PLUGIN_TOKEN": SECRET}

    @service_file.for_both
    def test_without_the_command_nothing_is_different(self, kind):
        path = self.first_start(kind)
        for command in ("start", "restart", "setup"):
            self.up = self.loaded = None if command == "start" else "python"
            code, said = self.cli(kind, command, "--json")
            self.assertEqual(code, 0, said)
            self.assertFalse([name for name in json.loads(said) if name.startswith("server")], said)
            self.assertEqual(self.command(kind), self.commands()[0])
            self.assertLessEqual(set(self.meta()), {"port", "mode", "python", "label", "bin_path", "written"})
            self.assertEqual(set(self.meta()["written"]), {"python", "port", "path"})
        self.assertFalse(hasattr(self, "asked"))  # Nobody has looked for the new one.
        answer = self.server(kind)
        self.assertEqual((answer["server"], answer["chosen"], answer["version"]), ("python", "python", "0.1.0"))
        self.assertIn("Python 版", self.server(kind, as_json=False))
        self.assertEqual((self.left(), self.in_file(path)), ([], "python"))

    @service_file.for_both
    def test_there_and_back(self, kind):
        path = self.first_start(kind)
        kind.change(path, self.mine)
        self.assertEqual(self.cli(kind, "restart")[0], 0)
        before, meta = read(path), self.meta()
        python, new = self.commands()
        answer = self.server(kind, "ts", self.source)
        self.assertEqual((self.up, self.command(kind)), ("ts", new))
        self.assertEqual((answer["status"], answer["server"], answer["version"]), ("switched", "ts", "0.2.0"))
        self.assertEqual((answer["port"], answer["service_mode"], answer["service_note"]), (9301, kind.mode, None))
        self.assertEqual(answer["missing_targets"], ["python:only"])
        self.assertEqual(self.meta(), dict(meta, server="ts", written=dict(meta["written"], server="ts")))
        self.assertEqual(self.all_but_the_command(kind, read(path)), self.all_but_the_command(kind, before))
        app = os.path.join(self.install_dir, "app")
        self.assertEqual(sorted(everything(app)), ["RUNTIME", "docs/plugins.md", "paihuo", "paihuo.mjs"])
        self.assertTrue(os.access(os.path.join(app, "paihuo"), os.X_OK))
        self.assertEqual(self.left(), ["app"])
        whole = everything(app)
        # Every other command goes on with it, also `setup`, which is what install.sh calls.
        for command, *more in (("start",), ("restart",), ("setup",), ("setup", "--no-start"), ("restart",)):
            self.up = None if command == "start" else self.up
            code, said = self.cli(kind, command, "--json", *more)
            self.assertEqual(code, 0, said)
            answer = json.loads(said)
            if not more:
                self.assertEqual((answer["server"], answer["server_note"], answer["service_note"]), ("ts", None, None))
            self.assertEqual((self.meta()["server"], self.command(kind)), ("ts", new))
        self.assertEqual((everything(app), self.copies()), (whole, []))
        self.assertIn("新版", self.server(kind, as_json=False))
        answer = self.server(kind, "python")
        self.assertEqual((self.up, answer["server"], answer["missing_targets"]), ("python", "python", []))
        self.assertEqual((read(path), self.copies()), (before, []))
        self.assertNotIn("server", self.meta())
        # It is still there, so nobody has to unpack it again.
        self.assertEqual(self.server(kind, "ts")["server"], "ts")
        self.assertEqual((self.up, everything(app)), ("ts", whole))

    @service_file.for_both
    def test_what_is_in_use_already_is_not_started_again(self, kind):
        self.first_start(kind)
        self.calls = []
        self.assertEqual(self.server(kind, "python")["status"], "unchanged")
        self.up = None
        self.assertEqual(self.server(kind, "python")["running"], False)
        self.assertIn("paihuo start", self.server(kind, "python", as_json=False))
        self.assertEqual((self.calls, self.up), ([], None))
        self.server(kind, "ts", self.source)
        self.calls = []
        self.assertEqual(self.server(kind, "ts")["status"], "unchanged")
        self.assertEqual(self.calls, [])
        # With an archive it is a new version.
        write(os.path.join(self.source, "docs", "plugins.md"), "two")
        self.assertEqual(self.server(kind, "ts", self.source)["status"], "switched")
        self.assertEqual(read(os.path.join(self.install_dir, "app", "docs", "plugins.md")), b"two")
        self.assertEqual((self.up, self.left()), ("ts", ["app"]))

    @service_file.for_both
    def test_the_variables_of_the_terminal_do_not_count(self, kind):
        path = self.first_start(kind)
        found = kind.variables(path)
        tools = os.path.join(self.home, "tools")
        os.makedirs(tools)
        for server in (("ts", self.source), ("python",)):
            with mock.patch.dict(os.environ, PATH=tools, PAIHUO_PORT="9999", PAIHUO_SERVICE_LABEL="other", NODE_OPTIONS="-x"):
                self.assertEqual(self.server(kind, *server)["port"], 9301)
            self.assertEqual(kind.variables(path), found)
        self.assertNotIn("NODE_OPTIONS", self.asked["env"])
        self.assertEqual(os.listdir(os.path.dirname(path)), [os.path.basename(path)])

    @service_file.for_both
    def test_a_server_that_does_not_start_leaves_all_as_it_was(self, kind):
        path = self.first_start(kind)
        kind.change(path, self.mine)
        docs = os.path.join(self.source, "docs", "plugins.md")
        installed = os.path.join(self.install_dir, "app", "docs", "plugins.md")
        usual = self.fake_health

        def health(*args, **options):  # Of two new ones, only that of the archive is sick.
            self.sick = ("ts",) if self.up == "ts" and read(installed) == b"sick" else ()
            return usual(*args, **options)

        for old in ("python", "ts"):
            if old == "ts":
                write(docs, "fine")
                self.server(kind, "ts", self.source)
            before, folder = read(path), everything(self.install_dir)
            write(docs, "sick")
            for running in (True, False):
                self.up = self.loaded = old if running else None
                with mock.patch("paihuo_cli.wait_until_healthy", side_effect=health):
                    answer = self.server(kind, "ts", self.source, code=1)
                self.assertEqual((answer["code"], answer["server"]), ("switch_failed", old), answer)
                self.assertIn("not ready", answer["detail"])
                self.assertIn("paihuo cannot start: ts", answer["detail"])
                self.assertEqual((self.up, answer["running"]), (old, True) if running else (None, False))
                self.assertEqual((read(path), everything(self.install_dir)), (before, folder))
                self.sick = ()

    @service_file.for_both
    def test_the_same_where_paihuo_has_never_run(self, kind):
        self.sick = ("ts",)
        self.assertIn("已经恢复原样", self.server(kind, "ts", self.source, code=1)["message"])
        files = (kind.path(self.home), paihuo_cli.service_meta_path(self.install_dir))
        self.assertEqual((self.up, self.left(), list(filter(os.path.exists, files))), (None, [], []))

    @service_file.for_both
    def test_if_the_old_server_does_not_come_back_either_it_is_said(self, kind):
        path = self.first_start(kind)
        before = read(path)
        self.sick = ("ts", "python")
        answer = self.server(kind, "ts", self.source, code=1)
        self.assertIn("paihuo doctor", answer["message"])
        self.assertIn("cannot start: python", answer["detail"])
        self.assertEqual((read(path), self.left(), self.meta().get("server")), (before, [], None))

    @service_file.for_both
    def test_python_starts_if_the_new_one_cannot(self, kind):
        path = self.first_start(kind)
        self.server(kind, "ts", self.source)
        python, new = self.commands()
        app = os.path.join(self.install_dir, "app")
        away = os.path.join(self.home, "away")
        works = self.says

        def sick():
            self.sick = ("ts",)

        def gone():
            self.sick = ()
            os.rename(app, away)

        def broken():
            os.rename(away, app)
            os.unlink(os.path.join(app, "paihuo.mjs"))

        def silent():
            write(os.path.join(app, "paihuo.mjs"), "")
            self.says = subprocess.CompletedProcess([], 1, "", "a word of Node")

        # The first one while the service file still has the new server: that is what the system then gets back.
        for trouble, reason in ((sick, "cannot start: ts"), (gone, "app/"), (broken, "paihuo.mjs"), (silent, "a word of Node")):
            trouble()
            for command in ("restart", "start", "setup"):
                self.up = self.loaded = None if command == "start" else "ts"
                code, said = self.cli(kind, command, "--json")
                answer = json.loads(said)
                self.assertEqual((code, self.up, answer["server"]), (0, "python", "python"), said)
                self.assertIn(reason, answer["server_note"])
                self.assertIn("paihuo server python", answer["server_note"])
                self.assertEqual((self.command(kind), answer["service_note"]), (python, None))
                self.assertEqual(self.meta()["server"], "ts")  # Only `paihuo server` changes what was chosen.
            self.assertIn(reason, self.server(kind)["server_note"])
            self.assertIn(reason, self.server(kind, as_json=False))
            self.assertIn("Python 版", self.cli(kind, "restart")[1])
        self.says = works
        code, said = self.cli(kind, "restart", "--json")
        self.assertEqual((self.up, json.loads(said)["server_note"], self.command(kind)), ("ts", None, new))
        self.assertNotIn("fallback", self.meta())
        self.assertEqual((self.copies(), self.in_file(path)), ([], "ts"))

    @service_file.for_both
    def test_back_to_python_without_a_start_if_it_runs_already(self, kind):
        self.first_start(kind)
        self.server(kind, "ts", self.source)
        shutil.rmtree(os.path.join(self.install_dir, "app"))
        self.assertEqual(self.cli(kind, "restart")[0], 0)
        self.calls = []
        answer = self.server(kind, "python")
        self.assertEqual((answer["server"], answer["chosen"], self.calls, self.up), ("python", "python", [], "python"))
        self.assertFalse({"server", "fallback"} & set(self.meta()))
        self.assertEqual(self.server(kind, "ts", code=2)["code"], "invalid_args")  # There is none to go back to.

    @service_file.for_both
    def test_an_earlier_version_of_the_command_goes_back_to_python(self, kind):
        """It knows nothing of the choice, and drops it from service.json."""
        self.first_start(kind)
        self.server(kind, "ts", self.source)
        with mock.patch("paihuo_cli.chosen_server", return_value="python"):
            self.assertEqual(self.cli(kind, "setup")[0], 0)
        self.assertEqual((self.up, self.command(kind)), ("python", self.commands()[0]))
        code, said = self.cli(kind, "restart", "--json")
        self.assertEqual((code, self.up, "server" in json.loads(said)), (0, "python", False))
        self.assertEqual(self.server(kind, "ts")["server"], "ts")  # app/ is still there.

    @service_file.for_both
    def test_a_service_file_that_cannot_be_replaced_stops_it_before_the_service(self, kind):
        path = self.first_start(kind)
        before, folder = read(path), everything(self.install_dir)
        self.calls = []
        with service_file.closed(os.path.dirname(path)):
            answer = self.server(kind, "ts", self.source, code=1)
        self.assertEqual(answer["code"], "service_file_unwritable")
        self.assertEqual((read(path), everything(self.install_dir), self.up), (before, folder, "python"))
        self.assertEqual(self.calls, [])

    def test_a_plain_process_stays_one(self):
        kind = service_file.Launchd
        plain = mock.Mock(mode="background", label=kind.label)
        with mock.patch("paihuo_cli.start_background") as start:
            self.assertEqual(self.cli(plain, "start", "--port", "9301")[0], 0)
            self.assertEqual(self.server(kind, "ts", self.source)["service_mode"], "background")
            self.assertEqual([call.args[-1] for call in start.call_args_list], ["python", "ts"])
        self.assertFalse(os.path.exists(kind.path(self.home)))

    def interrupted(self, number, times=2):
        """Instead of an answer of the server that starts, this signal comes to the command, and once more later."""
        left = [number] * times

        def health(*args, **options):
            if left:
                os.kill(os.getpid(), left.pop())
            return self.fake_health(*args, **options)

        return mock.patch("paihuo_cli.wait_until_healthy", side_effect=health)

    @service_file.for_both
    def test_ctrl_c_puts_all_back(self, kind):
        path = self.first_start(kind)
        before, folder = read(path), everything(self.install_dir)
        usual = [signal.getsignal(number) for number in paihuo_cli.BREAKS]
        # So do `kill` and a terminal that is closed. The second one does not break off the way back.
        for number in paihuo_cli.BREAKS:
            for running in (True, False):
                self.up = self.loaded = "python" if running else None
                with self.interrupted(number):
                    self.assertEqual(self.server(kind, "ts", self.source, code=130)["code"], "cancelled")
                self.assertEqual(self.up, "python" if running else None)
                self.assertEqual((read(path), everything(self.install_dir)), (before, folder))
        self.assertEqual([signal.getsignal(number) for number in paihuo_cli.BREAKS], usual)

    def test_ctrl_c_when_the_way_back_fails_too(self):
        kind = service_file.Launchd
        self.first_start(kind)
        self.sick = ("python",)
        with self.interrupted(signal.SIGINT):
            answer = self.server(kind, "ts", self.source, code=1)
        self.assertEqual(answer["code"], "switch_failed")
        self.assertIn("paihuo doctor", answer["message"])
        self.assertIn("Ctrl-C", answer["detail"])

    def test_ctrl_c_after_the_switch_changes_nothing(self):
        kind = service_file.Launchd
        self.first_start(kind)
        usual = self.fake_run

        def run(cmd, **options):  # The last thing is to ask for the version.
            if cmd[-1] == "--version" and self.up == "ts":
                os.kill(os.getpid(), signal.SIGINT)
            return usual(cmd, **options)

        with mock.patch("paihuo_cli.subprocess.run", side_effect=run):
            self.assertEqual(self.server(kind, "ts", self.source)["status"], "switched")
        self.assertEqual((self.up, self.meta()["server"], self.left()), ("ts", "ts", ["app"]))

    def test_nohup_stays_nohup(self):
        kind = service_file.Launchd
        self.first_start(kind)
        self.addCleanup(signal.signal, signal.SIGHUP, signal.signal(signal.SIGHUP, signal.SIG_IGN))
        with self.interrupted(signal.SIGHUP):
            self.assertEqual(self.server(kind, "ts", self.source)["status"], "switched")
        self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)

    def test_ctrl_c_waits_for_the_pid_file(self):
        kind = service_file.Launchd
        self.first_start(kind)

        def popen(*_args, **_options):
            os.kill(os.getpid(), signal.SIGINT)
            return mock.Mock(pid=12345)

        with mock.patch("paihuo_cli.subprocess.Popen", side_effect=popen), self.assertRaises(KeyboardInterrupt):
            paihuo_cli.start_background(self.install_dir, sys.executable, 9301, "/usr/bin:/bin")
        self.assertEqual(paihuo_cli.read_pid_file(self.install_dir), 12345)

    @service_file.for_both
    def test_a_server_that_hangs_is_killed(self, kind):
        path = self.first_start(kind)
        before = read(path)
        self.sick = self.stuck = ("ts",)
        answer = self.server(kind, "ts", self.source, code=1)
        self.assertIn("已经恢复原样", answer["message"])
        self.assertEqual((self.up, read(path), self.left()), ("python", before, []))
        # The one that runs may hang as well, in both directions.
        self.sick, self.stuck = (), ("python", "ts")
        self.assertEqual(self.server(kind, "ts", self.source)["status"], "switched")
        self.assertEqual((self.server(kind, "python")["status"], self.up), ("switched", "python"))
        # If the new one hangs at a later start, Python takes its place.
        self.stuck = ()
        self.server(kind, "ts")
        self.sick = self.stuck = ("ts",)
        self.up = self.loaded = None
        code, said = self.cli(kind, "start", "--json")
        self.assertEqual((code, self.up, json.loads(said)["server"]), (0, "python", "python"), said)

    def test_launchctl_that_does_not_wait_for_the_end(self):
        """It answers 36 then. The server has no lock yet, so nothing else says that it still runs."""
        answers, asked = [36, 0, 3], []

        def ask(words, *_args):
            asked.append(words[0])
            return subprocess.CompletedProcess(words, answers[len(asked) - 1], "", "")

        with mock.patch("paihuo_cli._ask_manager", side_effect=ask):
            self.assertTrue(paihuo_cli._stop_service(self.install_dir, ["stop"], ["kill"], 1, 1))
            self.assertEqual(asked, ["stop", "kill", "stop"])
            asked.clear()
            self.assertTrue(paihuo_cli._stop_service(self.install_dir, ["stop"], ["kill"], 1, None))
            self.assertEqual(asked, ["stop"])

    @service_file.for_both
    def test_one_that_does_not_even_end_then(self, kind):
        path = self.first_start(kind)
        before = read(path)
        self.immortal = True
        answer = self.server(kind, "ts", self.source, code=1)
        self.assertEqual((answer["code"], answer["running"]), ("switch_failed", True))
        # It is said of both ways: nothing was started next to it, and it runs on.
        self.assertEqual(answer["detail"].count("一直没有退出"), 2)
        self.assertEqual((self.up, read(path), self.left()), ("python", before, []))
        code, said = self.cli(kind, "stop", "--json")
        self.assertEqual((code, json.loads(said)["code"]), (1, "stop_failed"))

    @service_file.for_both
    def test_a_full_disk(self, kind):
        """What cannot be written must not keep the old server from starting."""
        path = self.first_start(kind)
        for old, new in (("python", ("ts", self.source)), ("ts", ("python",))):
            if old == "ts":
                self.server(kind, "ts", self.source)
            before, folder = read(path), everything(self.install_dir)
            full = [paihuo_cli.service_meta_path(self.install_dir)]
            usual, health = paihuo_cli.atomic_write, self.fake_health

            def write_there(path, *args, **options):
                if path in full:
                    raise OSError(28, "No space left on device")
                return usual(path, *args, **options)

            def full_now(*args, **options):
                full.append(paihuo_cli.service_meta_path(self.install_dir))
                return health(*args, **options)

            with mock.patch("paihuo_cli.atomic_write", side_effect=write_there):
                self.calls = []
                answer = self.server(kind, *new, code=1)
                self.assertEqual((answer["code"], self.calls, self.up), ("folder_unwritable", [], old))
                self.assertEqual((read(path), everything(self.install_dir)), (before, folder))
                # It is full only later.
                full.clear()
                with mock.patch("paihuo_cli.wait_until_healthy", side_effect=full_now):
                    answer = self.server(kind, *new, code=1)
            self.assertEqual((answer["code"], answer["running"], self.up), ("switch_failed", True, old))
            self.assertIn("No space left", answer["detail"])
            self.assertEqual((read(path), self.left()), (before, ["app"] if old == "ts" else []))
            self.assertIsNone(answer["server"])  # service.json could not be put back, and says so.
            self.assertEqual(self.server(kind, *new)["status"], "switched")

    @service_file.for_both
    def test_a_command_that_was_killed(self, kind):
        self.first_start(kind)
        registry = write(os.path.join(self.install_dir, "registry.json"), "one")
        killed = mock.patch("paihuo_cli.wait_until_healthy", side_effect=Killed)
        with killed, self.assertRaises(Killed):
            self.server(kind, "ts", self.source)
        self.assertEqual(self.up, "ts")
        # Nobody says that it is the Python version, as service.json still has it.
        answer = self.server(kind)
        self.assertEqual((answer["server"], answer["version"], answer["chosen"]), (None, None, "python"))
        self.assertIn("paihuo restart", answer["server_note"])
        said = self.server(kind, as_json=False)
        self.assertIn("中途断了", said)
        self.assertNotIn("[OK]", said)
        self.assertEqual(self.cli(kind, "setup", "--no-start")[0], 0)
        self.assertEqual(self.server(kind)["server"], None)
        # `server python` is no longer "unchanged", and a start puts it right too.
        self.assertEqual((self.server(kind, "python")["status"], self.up), ("switched", "python"))
        self.assertEqual(self.server(kind)["server"], "python")
        with killed, self.assertRaises(Killed):
            self.server(kind, "ts", self.source)
        code, said = self.cli(kind, "restart", "--json")
        self.assertEqual((code, self.up, "server" in json.loads(said)), (0, "python", False))
        self.assertEqual(self.server(kind)["server"], "python")
        # The copy of the sessions that was made on the way is out of date.
        write(registry, "two")
        copy = registry + ".before-ts"
        self.assertEqual((os.path.exists(copy), self.server(kind, "ts", self.source)["registry_copy"]), (False, copy))
        self.assertEqual((read(copy), os.path.exists(copy + ".new")), (b"two", False))
        with killed, self.assertRaises(Killed):
            self.server(kind, "python")
        self.assertEqual((self.up, self.server(kind, "ts")["status"], self.up), ("python", "switched", "ts"))

    def test_a_command_that_was_killed_while_it_moved_app(self):
        kind = service_file.Launchd
        self.first_start(kind)
        self.server(kind, "ts", self.source)
        app = os.path.join(self.install_dir, "app")
        whole = everything(app)
        usual = os.rename

        def rename(old, new):
            usual(old, new)
            raise Killed

        for words in (("ts",), ("python",)):
            with mock.patch("paihuo_switch.os.rename", side_effect=rename), self.assertRaises(Killed):
                self.server(kind, "ts", self.source)
            self.assertEqual(self.left(), ["app.old"])
            self.assertEqual((self.server(kind, *words)["status"], everything(app)), ("switched", whole))
            self.server(kind, "ts")
        # What an older one has left, or one that was killed later, is in nobody's way.
        for name in ("app.old", "app.new"):
            write(os.path.join(self.install_dir, name, "docs", "x"), "x")
        self.assertEqual(self.server(kind, "ts", self.source)["status"], "switched")
        self.assertEqual((self.left(), everything(app)), (["app"], whole))

    @service_file.for_both
    def test_a_server_from_a_terminal_is_left_alone(self, kind):
        self.first_start(kind)
        self.by_hand, self.calls = True, []
        folder = everything(self.install_dir)
        answer = self.server(kind, "ts", self.source, code=1)
        self.assertEqual((answer["code"], self.calls, everything(self.install_dir)), ("started_by_hand", [], folder))
        os.unlink(kind.path(self.home))
        self.by_hand = False  # Without a service file there is nothing to ask for.
        self.assertEqual(self.server(kind, "ts", self.source, code=1)["code"], "started_by_hand")
        self.assertEqual((self.calls, self.up), ([], "python"))

    def test_a_python_that_is_gone(self):
        kind = service_file.Launchd
        self.first_start(kind)
        paihuo_cli.write_service_meta(self.install_dir, dict(self.meta(), python="/gone/python3"))
        for server in (("ts", self.source), ("python",)):
            self.server(kind, *server)
        self.assertEqual(self.command(kind), self.commands()[0])

    def test_the_targets_that_nobody_can_name(self):
        kind = service_file.Launchd
        self.first_start(kind)
        for slow, running, missing in ((5, True, ["python:only"]), (60, True, None), (0, False, None)):
            self.slow = slow
            self.up = self.loaded = "python" if running else None
            self.assertEqual(self.server(kind, "ts", self.source)["missing_targets"], missing)
            self.assertEqual(self.server(kind, "python")["missing_targets"], [])
        self.up = self.loaded = None
        self.assertIn("没能查到会少哪些目标", self.server(kind, "ts", as_json=False))
        self.assertNotIn("目标", self.server(kind, "python", as_json=False))

    def test_only_the_bridges_are_called_unsupported(self):
        kind = service_file.Launchd
        self.first_start(kind)
        # A machine that is away just now, or a Vibe Island that is closed, has no targets in the list either.
        self.more = {"python": ("claude", "box/cli:codex", "gemini:web", "box/gemini:web")}
        said = self.server(kind, "ts", self.source, as_json=False).splitlines()
        self.assertIn("[!] 这些目标新版还不支持：gemini:web", said)
        (others,) = [line for line in said if "box/cli:codex" in line]
        self.assertIn("：python:only、claude、box/cli:codex、box/gemini:web。", others)
        self.assertNotIn("不支持", others)
        self.server(kind, "python")
        self.more = {}
        said = self.server(kind, "ts", as_json=False)
        self.assertIn("python:only", said)
        self.assertNotIn("不支持", said)

    def test_scan_knows_what_the_new_server_cannot_do(self):
        self.first_start(service_file.Launchd)
        nodes = [{"name": name, "url": "http://127.0.0.1:1/"} for name in ("tokyo", "oslo")]
        write(os.path.join(self.install_dir, "nodes.json"), json.dumps(nodes + [{"name": "bergen"}]))
        write(os.path.join(self.home, ".vibe-island", "bin", "island"), "")
        health = {"status": "ok", "island": "missing", "targets": {"acp": 1, "nodes": 0, "gemini": 0}}

        def found():
            with mock.patch.dict(os.environ, GEMINI_CDP_WS_URL="ws://127.0.0.1:1/"):
                write(os.path.join(self.install_dir, "gemini_web.py"), "")
                rows = paihuo_cli.scan_all_targets(self.install_dir, 9301, {"owned": True, "health": health})["targets"]
            return {row["id"]: (row["status"], row["fix"]) for row in rows}

        before = found()
        names = ("node:tokyo", "node:oslo", "island", "gemini:web", "node:bergen")
        self.assertEqual([before[name][0] for name in names], ["ready"] * 4 + ["error"])
        self.server(service_file.Launchd, "ts", self.source)
        # It has other machines and Vibe Island. If it uses none of them, that has another reason.
        after = found()
        status, fix = after.pop("gemini:web")
        self.assertEqual(status, "disabled")
        self.assertIn("paihuo server python", fix)
        self.assertEqual(after, {name: before[name] for name in before if name != "gemini:web"})
        # It says so itself once it can do more.
        health["targets"]["gemini"] = 1
        self.assertEqual(found(), before)

    def test_two_at_the_same_time(self):
        kind = service_file.Launchd
        path = self.first_start(kind)
        before, folder = read(path), everything(self.install_dir)
        self.calls = []
        for switching in (True, False):
            with paihuo_cli.only_one_switch(self.install_dir, switching):
                self.assertEqual(self.server(kind, "ts", self.source, code=1)["code"], "switch_running")
        with paihuo_cli.only_one_switch(self.install_dir, switching=True):
            for command in ("setup", "start", "stop", "restart", "uninstall"):
                code, said = self.cli(kind, command, "--json")
                self.assertEqual((code, json.loads(said)["code"]), (1, "switch_running"), command)
        self.assertEqual((read(path), everything(self.install_dir)), (before, folder))
        self.assertEqual((self.up, self.calls), ("python", []))
        with paihuo_cli.only_one_switch(self.install_dir):  # All others may still do it together.
            self.assertEqual(self.cli(kind, "restart")[0], 0)

    def test_wrong_words(self):
        kind = service_file.Launchd
        self.first_start(kind)
        wrong = (("node",), ("",), ("ts",), ("ts", ""), ("python", self.source), ("ts", self.source, "x"), ("ts", self.source, "-x"))
        for words in wrong:
            answer = self.server(kind, *words, code=2)
            self.assertEqual(answer["code"], "invalid_args", words)
        self.assertEqual((self.up, self.left()), ("python", []))

    def test_only_one_copy_of_the_sessions_from_before(self):
        kind = service_file.Launchd
        self.first_start(kind)
        registry = os.path.join(self.install_dir, "registry.json")
        copy = registry + ".before-ts"
        write(registry, "one", 0o644)
        self.sick = ("ts",)
        self.server(kind, "ts", self.source, code=1)
        self.assertFalse(os.path.exists(copy) or os.path.exists(copy + ".new"))  # Nothing has been switched yet.
        self.sick = ()
        self.assertEqual(self.server(kind, "ts", self.source)["registry_copy"], copy)
        self.assertEqual((read(copy), stat.S_IMODE(os.stat(copy).st_mode)), (b"one", 0o600))
        write(registry, "two")
        self.server(kind, "python")
        self.assertIsNone(self.server(kind, "ts")["registry_copy"])
        self.assertEqual(read(copy), b"one")

    def test_sessions_that_a_sick_server_has_changed_come_back(self):
        kind = service_file.Launchd
        self.first_start(kind)
        registry = write(os.path.join(self.install_dir, "registry.json"), "the sessions")
        self.sick = ("ts",)
        real = self.fake_health

        def health(*args, **options):
            if self.up == "ts":
                write(registry, "")
            return real(*args, **options)

        with mock.patch("paihuo_cli.wait_until_healthy", side_effect=health):
            self.server(kind, "ts", self.source, code=1)
        self.assertEqual(read(registry), b"the sessions")

    def test_the_tasks_that_run_are_counted(self):
        rows = {
            "cli-1": {"kind": "cli", "activity": "processing"},
            "acp-2": {"kind": "acp", "activity": "processing", "expired": False},
            "cli-3": {"kind": "cli", "activity": "processing", "expired": True},
            "cli-4": {"kind": "cli", "activity": "done"},
            "x": {"target": "island"},
            "y": "no session",
        }
        path = os.path.join(self.install_dir, "registry.json")
        whole = json.dumps({"sessions": rows})
        for text, count in ((whole, 2), ("{", 0), ("[]", 0), ('{"sessions": []}', 0), ("\xff", 0)):
            write(path, text.encode("latin-1"))
            self.assertEqual(paihuo_switch.running_tasks(self.install_dir), count, text)
        os.unlink(path)
        self.assertEqual(paihuo_switch.running_tasks(self.install_dir), 0)


class ReasonTest(unittest.TestCase):
    """Why a start has failed, out of what the server has said."""

    def test_a_trace_of_node(self):
        lines = ["before it"] + TRACE.splitlines()
        self.assertEqual(paihuo_cli.reason_in(lines), "TypeError: the real reason")
        shown = paihuo_cli.end_of_log(lines)
        self.assertEqual((shown.splitlines()[0], len(shown.splitlines())), ("TypeError: the real reason", 5))
        failed = paihuo_cli.CliError("not ready。", detail=shown)
        self.assertEqual(paihuo_cli.why_not_started(failed), "not ready：TypeError: the real reason")
        # What main.ts says of a mistake of ours, and something that is no Error.
        ours = ["x", "paihuo cannot start: RangeError: y"]
        ours += ["    at f (file:///x/paihuo.mjs:%d:1)" % n for n in range(9)]
        self.assertEqual(paihuo_cli.reason_in(ours), ours[1])
        self.assertEqual(paihuo_cli.end_of_log(ours).splitlines()[0], ours[1])
        self.assertEqual(paihuo_cli.reason_in(["a string", "", "Node.js v24.24.0"]), "a string")

    def test_all_others(self):
        lines = ["Traceback (most recent call last):", '  File "x", line 1', "    y", "ValueError: z"]
        lines += ["", "the last one", ""]
        self.assertEqual(paihuo_cli.reason_in(lines), "the last one")
        self.assertEqual(paihuo_cli.end_of_log(lines), "\n".join(lines[-5:]))
        # A trace of before does not count any more.
        self.assertEqual(paihuo_cli.reason_in(TRACE.splitlines() + ["cannot listen"]), "cannot listen")
        self.assertEqual((paihuo_cli.reason_in([]), paihuo_cli.end_of_log([])), ("", ""))

    def test_only_what_was_said_since_the_start(self):
        with tempfile.TemporaryDirectory() as folder:
            log = write(os.path.join(folder, "stderr.log"), "old\n")
            begin = os.path.getsize(log)
            self.assertEqual(paihuo_cli.read_tail_lines(log, begin=begin), [])
            with open(log, "a", encoding="utf-8") as fh:
                fh.write("new\n")
            self.assertEqual(paihuo_cli.read_tail_lines(log, begin=begin), ["new"])
            write(log, "x\n")  # Somebody has emptied it meanwhile.
            self.assertEqual(paihuo_cli.read_tail_lines(log, begin=begin), ["x"])

    def test_the_journal(self):
        """What the service itself has said comes first. systemd puts its own lines below that."""
        asked = []

        def journal(words, **_options):
            asked.append(words[1:])
            return subprocess.CompletedProcess(words, 0, said.get("-u" in words, ""), "")

        with mock.patch("paihuo_cli.shutil.which", return_value="journalctl"):
            with mock.patch("paihuo_cli.subprocess.run", side_effect=journal):
                said = {False: TRACE, True: "paihuo.service: Scheduled restart job"}
                lines = paihuo_cli._systemd_journal_tail("paihuo", since=5.5)
                self.assertEqual(paihuo_cli.reason_in(lines), "TypeError: the real reason")
                said = {True: "paihuo.service: Failed to execute"}
                self.assertEqual(paihuo_cli._systemd_journal_tail("paihuo", since=5.5), [said[True]])
                self.assertEqual([words[words.index("--since") + 1] for words in asked], ["@5"] * 3)
                self.assertEqual(paihuo_cli._systemd_journal_tail("paihuo"), [said[True]])
                self.assertNotIn("--since", asked[-1])


if __name__ == "__main__":
    unittest.main()
