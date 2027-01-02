"""What the user has added to the launchd plist or the systemd unit survives start, restart and setup.

Nothing here reaches the real launchctl or systemctl: the first tests replace
subprocess.run, the last one has a stand-in for both of them first in PATH.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import io
import itertools
import json
import os
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import paihuo_cli
from tests.harness import ROOT, free_port, http_json

SECRET = "value-that-nobody-may-see"
STAND_IN = os.path.join(ROOT, "tests", "stub_service_manager.py")


class Launchd:
    mode = "launchd"
    system = "Darwin"
    label = "com.igloo.paihuo"
    stop_verbs = ("bootout",)
    start_verb = "bootstrap"

    @staticmethod
    def path(home):
        return paihuo_cli.launchd_plist_path(Launchd.label, home=home)

    @staticmethod
    def load(path):
        with open(path, "rb") as fh:
            return plistlib.load(fh)

    @classmethod
    def change(cls, path, variables=(), **settings):
        data = cls.load(path)
        data["EnvironmentVariables"].update(variables)
        data.update(settings)
        with open(path, "wb") as fh:
            plistlib.dump(data, fh)

    @classmethod
    def variables(cls, path):
        return cls.load(path)["EnvironmentVariables"]


class Systemd:
    mode = "systemd"
    system = "Linux"
    label = "paihuo"
    stop_verbs = ("stop", "disable")
    start_verb = "restart"

    @staticmethod
    def path(home):
        return paihuo_cli.systemd_unit_path(Systemd.label, home=home)

    @staticmethod
    def load(path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    @classmethod
    def change(cls, path, variables=(), **settings):
        """Add lines at the end of [Service], as somebody would by hand."""
        lines = ["Environment=%s=%s\n" % item for item in dict(variables).items()]
        lines += ["%s=%s\n" % item for item in settings.items()]
        text = cls.load(path)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.replace("\n[Install]", "".join(lines) + "\n[Install]"))

    @classmethod
    def variables(cls, path):
        found = {}
        for value in re.findall(r"^Environment=(.*)$", cls.load(path), re.M):
            words = shlex.split(value)
            found = dict(found, **dict(word.split("=", 1) for word in words)) if words else {}
        return found


def for_both(test):
    """Run the test for the plist, then for the unit, each time in a new folder."""

    def run(self):
        for kind in (Launchd, Systemd):
            with self.subTest(kind.mode):
                self.new_home()
                test(self, kind)

    run.__name__ = test.__name__
    return run


@contextlib.contextmanager
def closed(folder):
    """A folder in which nobody can create, replace or delete a file."""
    if os.geteuid() == 0:
        raise unittest.SkipTest("root may write everywhere")
    os.chmod(folder, 0o555)
    try:
        yield
    finally:
        os.chmod(folder, 0o755)


class ServiceFileCase(unittest.TestCase):
    def new_home(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-service-file-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.install_dir = os.path.join(self.home, "paihuo")
        os.makedirs(self.install_dir)
        with open(os.path.join(self.install_dir, "paihuo.py"), "w", encoding="utf-8") as fh:
            fh.write("# stub\n")
        self.calls = []
        self.unhealthy = None

    def setUp(self):
        self.new_home()
        clean = {k: v for k, v in os.environ.items() if not k.startswith("PAIHUO_")}
        for patch in (
            mock.patch.dict(os.environ, clean, clear=True),
            mock.patch("paihuo_cli.default_home", side_effect=lambda: self.home),
            mock.patch("paihuo_cli.port_listening", return_value=False),
            mock.patch("paihuo_cli.http_get_json", return_value=(None, None)),
            mock.patch("paihuo_cli.subprocess.run", side_effect=self.fake_run),
            mock.patch("paihuo_cli.wait_until_healthy", side_effect=self.fake_health),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def fake_run(self, cmd, **_kwargs):
        self.calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_health(self, *_args, **_kwargs):
        if self.unhealthy:
            raise self.unhealthy
        return {"targets": {}}, {}

    def cli(self, kind, command, *args):
        """(exit code, everything that was printed)"""
        said = io.StringIO()
        if command == "setup":
            args = ("--bin-dir", os.path.join(self.home, "bin"), "--no-path-edit") + args
        with mock.patch("paihuo_cli.choose_service_mode", return_value=(kind.mode, None)):
            with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                code = paihuo_cli.main(
                    [command, "--dir", self.install_dir, "--label", kind.label] + list(args)
                )
        return code, said.getvalue()

    def uninstall(self, kind, *args, as_json=True):
        """What `paihuo uninstall` answers on the system of `kind`."""
        with mock.patch("paihuo_cli.platform.system", return_value=kind.system), mock.patch(
            "paihuo_cli.shutil.which", side_effect=lambda name: "/nonexistent/" + name
        ):
            args = ("--bin-dir", os.path.join(self.home, "bin")) + args
            if as_json:
                return json.loads(self.cli(kind, "uninstall", "--json", *args)[1])
            return self.cli(kind, "uninstall", *args)[1]

    def first_start(self, kind):
        """The service file as paihuo writes it, and its path."""
        code, said = self.cli(kind, "start", "--port", "9301")
        self.assertEqual(code, 0, said)
        return kind.path(self.home)

    def copies(self):
        return sorted(name for name in os.listdir(self.install_dir) if ".bak" in name)

    @staticmethod
    def read(path):
        with open(path, "rb") as fh:
            return fh.read()


class KeepTest(ServiceFileCase):
    added = {"PAIHUO_FOLDERS": "/srv/a:/srv/b", "PAIHUO_KEEP_DAYS": "30", "MY_PLUGIN_TOKEN": SECRET}

    @for_both
    def test_added_variables_survive_every_command_and_are_not_printed(self, kind):
        path = self.first_start(kind)
        kind.change(path, self.added)
        for command, *more in (
            ("restart",),
            ("start",),
            ("setup",),
            ("restart", "--port", "9302"),
            ("restart", "--json"),
        ):
            code, said = self.cli(kind, command, *more)
            self.assertEqual(code, 0, said)
            found = kind.variables(path)
            self.assertEqual({name: found.get(name) for name in self.added}, self.added, command)
            self.assertNotIn(SECRET, said)
            self.assertNotIn("/srv/a", said)
            self.assertNotIn(".bak", said)
        self.assertEqual(self.copies(), [])

    @for_both
    def test_paihuo_goes_on_setting_its_own_variables(self, kind):
        path = self.first_start(kind)
        kind.change(path, self.added)
        tools = os.path.join(self.home, "tools of another terminal")
        os.makedirs(tools)
        with mock.patch.dict(os.environ, PATH=tools):
            code, said = self.cli(kind, "restart", "--port", "9303")
            self.assertEqual(code, 0, said)
        found = kind.variables(path)
        self.assertEqual(found["PAIHUO_PORT"], "9303")
        self.assertEqual(found["PATH"].split(os.pathsep)[0], tools)
        self.assertEqual(found["MY_PLUGIN_TOKEN"], SECRET)
        if kind is Launchd:
            self.assertEqual(found["HOME"], self.home)
        # The new port was asked for, the PATH is that of the terminal: nothing of the user's was replaced.
        self.assertNotIn("PATH", said)
        self.assertEqual(self.copies(), [])

    def test_other_settings_survive_and_paihuo_fills_in_what_is_missing(self):
        path = self.first_start(Launchd)
        limits = {"NumberOfFiles": 4096}
        Launchd.change(path, ProcessType="Background", SoftResourceLimits=limits, KeepAlive={"Crashed": True})
        data = Launchd.load(path)
        del data["RunAtLoad"]
        with open(path, "wb") as fh:
            plistlib.dump(data, fh)
        self.assertEqual(self.cli(Launchd, "restart")[0], 0)
        self.assertEqual(
            Launchd.load(path),
            dict(data, RunAtLoad=True),
        )

        path = self.first_start(Systemd)
        Systemd.change(path, MemoryMax="2G", EnvironmentFile="-%h/.config/paihuo.env")
        text = Systemd.load(path).replace("RestartSec=5\n", "RestartSec=60\n").replace("KillMode=mixed\n", "")
        text = text.replace("[Unit]\n", "# mine\n[Unit]\nAfter=network-online.target\n")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        self.assertEqual(self.cli(Systemd, "restart")[0], 0)
        now = Systemd.load(path)
        for line in (
            "# mine",
            "After=network-online.target",
            "MemoryMax=2G",
            "EnvironmentFile=-%h/.config/paihuo.env",
            "RestartSec=60",
            "KillMode=mixed",
        ):
            self.assertEqual(now.splitlines().count(line), 1, now)
        self.assertNotIn("RestartSec=5\n", now)
        self.assertLess(now.index("KillMode=mixed"), now.index("[Install]"))
        self.assertEqual(self.copies(), [])

    @for_both
    def test_a_file_that_needs_no_change_is_left_alone(self, kind):
        path = self.first_start(kind)
        comment = b"<!-- mine -->\n" if kind is Launchd else b"# mine\n"
        with open(path, "ab") as fh:
            fh.write(comment)
        before = self.read(path)
        for command in ("restart", "start"):
            code, said = self.cli(kind, command)
            self.assertEqual((code, self.read(path)), (0, before), said)
        self.assertEqual(self.copies(), [])

    @for_both
    def test_only_the_owner_can_read_what_paihuo_writes(self, kind):
        path = self.first_start(kind)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        kind.change(path, self.added)
        os.chmod(path, 0o644)  # As versions before this one wrote it.
        self.assertEqual(self.cli(kind, "restart", "--port", "9302")[0], 0)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_every_value_of_a_plist_survives(self):
        values = {"CR": "a\rb\r\nc", "SPACE": " a  b ", "XML": "<!-- & ]]>", "EMPTY": "", "HAN": "\u4e2d\u6587"}
        for number, more in enumerate(({}, {"ESC": "\x1b[1m"})):  # XML cannot hold the last one at all.
            path = self.first_start(Launchd)
            data = Launchd.load(path)
            data["EnvironmentVariables"].update(values, **more)
            with open(path, "wb") as fh:
                plistlib.dump(data, fh, fmt=plistlib.FMT_BINARY)
            port = str(9311 + number)
            code, said = self.cli(Launchd, "restart", "--port", port, "--json")
            self.assertEqual((code, json.loads(said)["service_note"]), (0, None))
            data["EnvironmentVariables"]["PAIHUO_PORT"] = port
            self.assertEqual(Launchd.load(path), data)

    def test_a_plist_may_begin_with_an_empty_line(self):
        path = self.first_start(Launchd)
        Launchd.change(path, self.added)
        text = self.read(path)
        with open(path, "wb") as fh:
            fh.write(b"\n  \n" + text)
        code, said = self.cli(Launchd, "restart", "--port", "9313", "--json")
        self.assertEqual(code, 0, said)
        self.assertEqual(Launchd.variables(path)["MY_PLUGIN_TOKEN"], SECRET)

    @for_both
    def test_a_link_to_the_file_stays_a_link(self, kind):
        path = self.first_start(kind)
        kind.change(path, self.added)
        real = os.path.join(self.home, kind.mode + "-dotfile")
        os.rename(path, real)
        os.symlink(real, path)
        self.assertEqual(self.cli(kind, "restart", "--port", "9304")[0], 0)
        self.assertTrue(os.path.islink(path))
        found = kind.variables(real)
        self.assertEqual((found["PAIHUO_PORT"], found["MY_PLUGIN_TOKEN"]), ("9304", SECRET))

    @for_both
    def test_a_link_into_a_closed_folder_becomes_a_file_and_is_mentioned(self, kind):
        path = self.first_start(kind)
        kind.change(path, self.added)
        store = os.path.join(self.home, "store")
        os.makedirs(store)
        real = os.path.join(store, "service")
        os.rename(path, real)
        os.symlink(real, path)
        before = self.read(real)
        with closed(store):
            code, said = self.cli(kind, "restart", "--port", "9304", "--json")
        self.assertEqual(code, 0, said)
        self.assertIn(real, json.loads(said)["service_note"])
        self.assertFalse(os.path.islink(path))
        found = kind.variables(path)
        self.assertEqual((found["PAIHUO_PORT"], found["MY_PLUGIN_TOKEN"]), ("9304", SECRET))
        self.assertEqual((self.read(real), self.copies()), (before, []))  # The old file is still there.


class SayTest(ServiceFileCase):
    @for_both
    def test_replaced_settings_are_named_and_the_old_file_is_kept(self, kind):
        changes = {
            Launchd: {
                "Label": "com.igloo.other",
                "ProgramArguments": ["/usr/bin/caffeinate", "-i", SECRET],
                "StandardOutPath": "/tmp/other.log",
                "StandardErrorPath": "/tmp/other.log",
                "Program": "/usr/bin/caffeinate",
                "Disabled": True,
            },
            Systemd: {"ExecStart": "/usr/bin/env " + SECRET},
        }
        for command, as_json in itertools.product(("start", "restart", "setup"), (False, True)):
            path = self.first_start(kind)
            fresh = self.read(path)
            kind.change(path, {"PAIHUO_PORT": "9999", "MINE": SECRET}, **changes[kind])
            edited = self.read(path)
            code, said = self.cli(kind, command, *(["--json"] if as_json else []))
            self.assertEqual(code, 0, said)
            note = json.loads(said)["service_note"] if as_json else said
            for name in list(changes[kind]) + ["PAIHUO_PORT", "--port"]:
                self.assertIn(name, note)
            self.assertNotIn("MINE", note)
            self.assertNotIn(SECRET, said)
            self.assertNotIn("9999", said)
            # All is as paihuo writes it, and the variable is still there.
            self.assertEqual(kind.variables(path)["MINE"], SECRET)
            if kind is Launchd:
                now = Launchd.load(path)
                del now["EnvironmentVariables"]["MINE"]
                self.assertEqual(now, plistlib.loads(fresh))
            else:
                now = Systemd.load(path).replace("Environment=MINE=%s\n" % SECRET, "")
                self.assertEqual(sorted(now.splitlines()), sorted(fresh.decode().splitlines()))
            # Only one copy, although it happens every time.
            (copy,) = self.copies()
            copy = os.path.join(self.install_dir, copy)
            self.assertIn(copy, note)
            self.assertEqual(self.read(copy), edited)
            self.assertEqual(stat.S_IMODE(os.stat(copy).st_mode), 0o600)
            # Once is enough: the next start has nothing to say.
            code, said = self.cli(kind, "restart", "--json")
            self.assertEqual((code, json.loads(said)["service_note"]), (0, None))
            with open(path, "wb") as fh:
                fh.write(fresh)

    @for_both
    def test_a_path_that_somebody_edited_is_replaced_but_mentioned(self, kind):
        path = self.first_start(kind)
        kind.change(path, {"PATH": "/opt/mine/bin:/usr/bin"})
        code, said = self.cli(kind, "restart", "--json")
        self.assertEqual(code, 0, said)
        self.assertIn("PATH", json.loads(said)["service_note"])
        self.assertNotIn("/opt/mine", said)
        self.assertNotIn("/opt/mine", kind.variables(path)["PATH"])
        self.assertEqual(len(self.copies()), 1)

    def forget_what_was_written(self):
        """Make service.json what it was before it said what is in the service file."""
        meta = paihuo_cli.read_service_meta(self.install_dir)
        with open(paihuo_cli.service_meta_path(self.install_dir), "w", encoding="utf-8") as fh:
            json.dump({name: value for name, value in meta.items() if name != "written"}, fh)

    @for_both
    def test_the_first_upgrade_mentions_folders_that_the_path_loses(self, kind):
        """Nobody can tell then who wrote the PATH, but folders that are there must not go in silence."""
        mine = os.path.join(self.home, "mine")
        os.makedirs(mine)
        cases = [(mine + ":/usr/bin", True), ("/nonexistent/tools:/usr/bin", False)]
        if kind is Systemd:
            cases.append(("%h/mine:/usr/bin", True))
        for command in ("restart", "setup"):
            for old, told in cases:
                path = self.first_start(kind)
                kind.change(path, {"PATH": old})
                self.forget_what_was_written()
                code, said = self.cli(kind, command, "--json")
                self.assertEqual(code, 0, said)
                note = json.loads(said)["service_note"]
                self.assertEqual("PATH" in (note or ""), told, (old, note))
                self.assertEqual(len(self.copies()), 1 if told else 0)
                self.assertNotIn(mine, said)
                for name in self.copies():
                    os.unlink(os.path.join(self.install_dir, name))

    @for_both
    def test_what_paihuo_noted_for_another_kind_of_start_is_not_an_edit(self, kind):
        """`setup --no-start` and a time as a plain process change service.json, but not the service file."""
        plain = mock.Mock(mode="background", label=kind.label)
        python = os.path.join(self.home, "python3")
        os.symlink(sys.executable, python)
        for old_version in (False, True):
            for run, *args in ((kind, "setup", "--no-start"), (plain, "restart")):
                path = self.first_start(kind)
                if old_version:
                    self.forget_what_was_written()
                with mock.patch("paihuo_cli.start_background"), mock.patch.dict(
                    os.environ, PATH=self.home, PAIHUO_PYTHON=python
                ):
                    self.assertEqual(self.cli(run, *args, "--port", "9302")[0], 0)
                with mock.patch.dict(os.environ, {} if old_version else {"PATH": self.install_dir}):
                    code, said = self.cli(kind, "restart", "--json")
                self.assertEqual((code, json.loads(said)["service_note"]), (0, None))
                self.assertEqual(kind.variables(path)["PAIHUO_PORT"], "9302")
                self.assertEqual(self.copies(), [])
                # What the user changes is still noticed after that.
                kind.change(path, {"PAIHUO_PORT": "9999", "PATH": "/opt/mine/bin"})
                self.assertEqual(self.cli(kind, "setup", "--no-start", "--port", "9303")[0], 0)
                note = json.loads(self.cli(kind, "restart", "--json")[1])["service_note"]
                self.assertIn("PAIHUO_PORT", note)
                self.assertIn("PATH", note)
                for name in self.copies():
                    os.unlink(os.path.join(self.install_dir, name))

    @for_both
    def test_the_folder_through_a_link_is_not_an_edit(self, kind):
        path = self.first_start(kind)
        fresh = self.read(path)
        link = os.path.join(self.home, "link")
        os.symlink(self.install_dir, link)
        with open(path, "wb") as fh:
            fh.write(fresh.replace(self.install_dir.encode(), link.encode()))
        code, said = self.cli(kind, "restart", "--json")
        self.assertEqual((code, json.loads(said)["service_note"]), (0, None))
        self.assertEqual(self.read(path), fresh)

    @for_both
    def test_uninstall_names_the_copies_that_stay(self, kind):
        path = self.first_start(kind)
        self.assertIsNone(self.uninstall(kind)["service_note"])
        path = self.first_start(kind)
        kind.change(path, {"PAIHUO_PORT": "9999", "MINE": SECRET})
        self.assertEqual(self.cli(kind, "restart")[0], 0)
        answer = self.uninstall(kind)
        self.assertEqual((answer["ok"], answer["removed_service"], os.path.exists(path)), (True, True, False))
        (copy,) = self.copies()
        self.assertIn(os.path.join(self.install_dir, copy), answer["service_note"])
        self.assertIn(answer["service_note"], self.uninstall(kind, as_json=False))
        self.assertIsNone(self.uninstall(kind, "--purge")["service_note"])
        self.assertFalse(os.path.exists(self.install_dir))

    def test_another_edited_file_does_not_replace_the_first_copy(self):
        path = self.first_start(Launchd)
        for number in range(3):
            Launchd.change(path, ProgramArguments=["/bin/echo", str(number)])
            self.assertEqual(self.cli(Launchd, "restart")[0], 0)
        kept = [plistlib.loads(self.read(os.path.join(self.install_dir, name))) for name in self.copies()]
        self.assertEqual(sorted(item["ProgramArguments"][1] for item in kept), ["0", "1", "2"])

    def test_comments_that_a_plist_loses_are_mentioned(self):
        path = self.first_start(Launchd)
        text = self.read(path).replace(b"<dict>", b"<!-- %s -->\n<dict>" % SECRET.encode(), 1)
        with open(path, "wb") as fh:
            fh.write(text)
        code, said = self.cli(Launchd, "restart", "--port", "9305")
        self.assertEqual(code, 0)
        self.assertIn("注释", said)
        self.assertNotIn(SECRET, said)
        self.assertEqual(self.read(os.path.join(self.install_dir, self.copies()[0])), text)

    @for_both
    def test_a_new_python_or_port_of_paihuo_itself_is_not_an_edit(self, kind):
        path = self.first_start(kind)
        meta = paihuo_cli.read_service_meta(self.install_dir)
        text = self.read(path).replace(meta["python"].encode(), b"/opt/old/python3")
        with open(path, "wb") as fh:
            fh.write(text)
        written = dict(meta["written"], python="/opt/old/python3")
        paihuo_cli.write_service_meta(self.install_dir, dict(meta, python="/opt/old/python3", written=written))
        code, said = self.cli(kind, "setup", "--port", "9306", "--json")
        self.assertEqual((code, json.loads(said)["service_note"]), (0, None))
        self.assertNotIn(b"/opt/old/python3", self.read(path))
        self.assertEqual(self.copies(), [])


class RefuseTest(ServiceFileCase):
    def setUp(self):
        super().setUp()
        stop = mock.Mock(side_effect=lambda *_args, **_options: self.calls.append(["background"]))
        patch = mock.patch("paihuo_cli.stop_background", stop)
        patch.start()
        self.addCleanup(patch.stop)

    def first_start(self, kind):
        with open(paihuo_cli.pid_file_path(self.install_dir), "w", encoding="utf-8") as fh:
            fh.write("a server that runs without launchd and systemd\n")
        return super().first_start(kind)

    @contextlib.contextmanager
    def running(self, command):
        """As if the server of this folder were running, unless the command is `start`."""
        with open(os.path.join(self.install_dir, "paihuo.lock"), "w", encoding="utf-8") as fh:
            if command != "start":
                fcntl.flock(fh, fcntl.LOCK_EX)
            yield

    def stops(self, kind):
        """The calls that would have stopped the service."""
        return [call for call in self.calls if {"background", *kind.stop_verbs} & set(call)]

    def after_the_last_stop(self, kind):
        """The words of all calls after the last one that stops the service."""
        last = max(number for number, call in enumerate(self.calls) if call in self.stops(kind))
        return sum(self.calls[last + 1 :], [])

    broken = {
        Launchd: (
            b"<?xml version='1.0'?>\n<plist version='1.0'>\n<dict><key>A</key>%s</dict></plist>",
            b"not a plist: %s",
            b"<?xml version='1.0'?>\n<plist version='1.0'><dict><key>A</key><integer>%s</integer></dict></plist>",
            b"<?xml version='1.0'?>\n<plist version='1.0'><array><string>%s</string></array></plist>",
            b"<?xml version='1.0'?>\n<plist version='1.0'><dict><key>EnvironmentVariables</key>"
            b"<string>%s</string></dict></plist>",
            b"",
        ),
        Systemd: (b'{"Service": "%s"}', b"[Unit]\nDescription=%s\n", b""),
    }

    @for_both
    def test_a_file_that_cannot_be_read_stops_the_command_before_the_service(self, kind):
        path = self.first_start(kind)
        for text in self.broken[kind]:
            text = text.replace(b"%s", SECRET.encode())
            with open(path, "wb") as fh:
                fh.write(text)
            for mode in (kind.mode, "background"):
                meta = paihuo_cli.read_service_meta(self.install_dir)
                paihuo_cli.write_service_meta(self.install_dir, dict(meta, mode=mode))
                for command in ("start", "restart", "setup"):
                    self.calls = []
                    with self.running(command):
                        code, said = self.cli(kind, command, "--json")
                    answer = json.loads(said)
                    self.assertEqual((code, answer["code"]), (1, "service_file_unreadable"), said)
                    self.assertEqual(answer["service_path"], path)
                    self.assertTrue(answer["hints"])
                    self.assertNotIn(SECRET, said)
                    self.assertEqual(self.read(path), text)
                    self.assertEqual(self.stops(kind), [])
        self.assertEqual(self.copies(), [])

    @for_both
    def test_a_file_that_cannot_be_replaced_stops_the_command_before_the_service(self, kind):
        path = self.first_start(kind)
        before = self.read(path)

        @contextlib.contextmanager
        def locked_file():
            os.chflags(path, stat.UF_IMMUTABLE)
            try:
                yield
            finally:
                os.chflags(path, 0)

        ways = [lambda: closed(os.path.dirname(path))]
        if hasattr(os, "chflags"):
            ways.append(locked_file)
        for way, command in itertools.product(ways, ("start", "restart", "setup")):
            self.calls = []
            with way(), self.running(command):
                code, said = self.cli(kind, command, "--port", "9310", "--json")
            answer = json.loads(said)
            self.assertEqual((code, answer["code"]), (1, "service_file_unwritable"), said)
            self.assertEqual((answer["service_path"], self.read(path)), (path, before))
            self.assertTrue(answer["hints"])
            self.assertEqual(self.stops(kind), [])
            self.assertEqual(os.listdir(os.path.dirname(path)), [os.path.basename(path)])
        self.assertFalse(os.path.exists(os.path.join(self.home, "bin")))

    @for_both
    def test_a_closed_folder_does_not_matter_if_nothing_changes(self, kind):
        path = self.first_start(kind)
        with closed(os.path.dirname(path)):
            code, said = self.cli(kind, "restart")
            self.assertEqual(code, 0, said)
            self.calls = []
            self.unhealthy = paihuo_cli.CliError("health failed")
            self.assertEqual(self.cli(kind, "restart")[0], 1)
        self.assertIn(kind.start_verb, self.after_the_last_stop(kind))

    @for_both
    def test_the_old_service_comes_back_if_the_file_cannot_be_written_after_all(self, kind):
        path = self.first_start(kind)
        kind.change(path, {"MINE": SECRET, "PATH": "/opt/mine/bin"})
        before = self.read(path)

        def full_disk(target, *_args, **_options):
            if self.stops(kind):
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), target)
            return write(target, *_args, **_options)

        write = paihuo_cli.atomic_write
        self.calls = []
        with mock.patch("paihuo_cli.atomic_write", side_effect=full_disk):
            code, said = self.cli(kind, "restart", "--port", "9310", "--json")
        self.assertEqual((code, json.loads(said)["code"]), (1, "service_file_unwritable"), said)
        self.assertEqual(self.read(path), before)
        self.assertIn(kind.start_verb, self.after_the_last_stop(kind))

    @for_both
    def test_stop_and_uninstall_go_on_if_nothing_runs(self, kind):
        self.first_start(kind)
        wrapper = os.path.join(self.home, "bin", "paihuo")
        for text in self.broken[kind]:
            self.assertEqual(self.cli(kind, "setup")[0], 0)
            path = kind.path(self.home)
            fresh = self.read(path)
            with open(path, "wb") as fh:
                fh.write(text.replace(b"%s", SECRET.encode()))
            broken = self.read(path)
            self.calls = []
            with self.running("restart"):  # Only the file could tell whether this one may be stopped.
                code, said = self.cli(kind, "stop", "--json")
                for answer in (json.loads(said), self.uninstall(kind)):
                    self.assertEqual(answer["code"], "service_file_unreadable")
                    self.assertIn(" stop " if kind is Systemd else " bootout ", "".join(answer["hints"]))
            self.assertTrue(os.path.exists(wrapper))
            code, said = self.cli(kind, "stop", "--json")
            self.assertEqual(code, 0, said)
            answer = self.uninstall(kind)
            self.assertEqual((answer["ok"], answer["removed_service"]), (True, False), answer)
            self.assertIn(path, answer["service_note"])
            self.assertNotIn(SECRET, said + str(answer))
            self.assertEqual((os.path.exists(wrapper), self.read(path)), (False, broken))
            self.assertFalse(set(kind.stop_verbs) & set(sum(self.calls, [])))
            with open(path, "wb") as fh:
                fh.write(fresh)

    @for_both
    def test_uninstall_says_that_it_could_not_delete_the_file(self, kind):
        path = self.first_start(kind)
        with closed(os.path.dirname(path)):
            answer = self.uninstall(kind)
        self.assertEqual((answer["ok"], answer["removed_service"]), (True, False), answer)
        self.assertIn(path, answer["service_note"])

    def test_the_hint_helps_with_a_plist_that_plutil_accepts(self):
        path = self.first_start(Launchd)
        with open(path, "wb") as fh:
            fh.write(b'{Label="com.igloo.paihuo";}')
        code, said = self.cli(Launchd, "restart", "--json")
        self.assertEqual(json.loads(said)["code"], "service_file_unreadable")
        self.assertIn("plutil -convert xml1 " + path, "".join(json.loads(said)["hints"]))

    def test_a_wrong_line_is_counted_from_the_beginning_of_the_file(self):
        path = self.first_start(Launchd)
        with open(path, "wb") as fh:
            fh.write(b"\n\n<plist>\n<dict>\n</plist>\n")
        code, said = self.cli(Launchd, "restart", "--json")
        self.assertIn(" 5 ", json.loads(said)["detail"])

    def test_a_folder_name_that_is_not_utf8_can_be_shown(self):
        path = Systemd.path(self.home)
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as fh:
            fh.write(b"[Service]\nWorkingDirectory=/srv/\xc4\xe3\nExecStart=/bin/true\n")
        code, said = self.cli(Systemd, "restart", "--json")
        answer = json.loads(said.encode("utf-8"))
        self.assertEqual((code, answer["code"]), (1, "service_conflict"))
        self.assertEqual(answer["existing_dir"], "/srv/\ufffd\ufffd")

    @for_both
    def test_the_file_of_another_folder_stops_the_command_before_the_service(self, kind):
        path = self.first_start(kind)
        with open(path, "rb+") as fh:
            text = fh.read().replace(self.install_dir.encode(), b"/somewhere/else")
            fh.seek(0)
            fh.truncate()
            fh.write(text)
        meta = paihuo_cli.read_service_meta(self.install_dir)
        paihuo_cli.write_service_meta(self.install_dir, dict(meta, mode="background"))
        for command in ("restart", "setup"):
            self.calls = []
            with self.running(command):
                code, said = self.cli(kind, command, "--json")
            self.assertEqual((code, json.loads(said)["code"]), (1, "service_conflict"), said)
            self.assertEqual((self.read(path), self.stops(kind)), (text, []))

    @for_both
    def test_a_file_without_permission_is_not_replaced_either(self, kind):
        if os.geteuid() == 0:
            self.skipTest("root may read everything")
        path = self.first_start(kind)
        before = self.read(path)
        os.chmod(path, 0)
        code, said = self.cli(kind, "restart", "--json")
        os.chmod(path, 0o600)
        self.assertEqual((code, json.loads(said)["code"]), (1, "service_file_unreadable"), said)
        self.assertEqual(self.read(path), before)

    @for_both
    def test_a_failed_start_puts_the_old_file_back_byte_by_byte(self, kind):
        path = self.first_start(kind)
        kind.change(path, {"MINE": SECRET})
        if kind is Launchd:  # plutil and Xcode can save it like this.
            text = plistlib.dumps(Launchd.load(path), fmt=plistlib.FMT_BINARY)
        else:
            text = self.read(path) + b"# caf\xe9\r\n"
        with open(path, "wb") as fh:
            fh.write(text)
        os.chmod(path, 0o600)
        self.unhealthy = paihuo_cli.CliError("health failed")
        self.assertEqual(self.cli(kind, "restart", "--port", "9307")[0], 1)
        self.assertEqual(self.read(path), text)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)


class UnitTextTest(ServiceFileCase):
    """How systemd reads a unit: quotes, several variables in a line, lines that go on in the next one."""

    def restarted(self, text):
        path = Systemd.path(self.home)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        code, said = self.cli(Systemd, "restart", "--port", "9308")
        self.assertEqual(code, 0, said)
        now, self.said = Systemd.load(path), said
        code, said = self.cli(Systemd, "restart")
        self.assertEqual((code, Systemd.load(path)), (0, now), said)  # Nothing piles up.
        return now

    def test_only_the_own_variables_leave_a_shared_line(self):
        now = self.restarted(
            "[Service]\n"
            "WorkingDirectory=%s\n"
            'Environment=PAIHUO_PORT=9000 "MINE=a b" PATH=/bin OTHER="c \\" d"\n'
            "Environment='PATH=/usr/bin'\n"
            "Environment=LONG=1 \\\n"
            "# a comment in between\n"
            "  PAIHUO_PORT=9001 \\\n"
            "  LAST=%%h\n"
            "NoNewPrivileges=yes" % self.install_dir
        )
        self.assertIn('Environment="MINE=a b" OTHER="c \\" d"\n', now)
        self.assertIn("Environment=LONG=1 LAST=%h\n", now)
        self.assertIn("NoNewPrivileges=yes\n", now)
        found = Systemd.variables(Systemd.path(self.home))
        self.assertEqual((found["MINE"], found["OTHER"], found["LAST"]), ("a b", 'c " d', "%h"))
        self.assertEqual(found["PAIHUO_PORT"], "9308")
        self.assertEqual(now.count("PAIHUO_PORT="), 1)
        self.assertEqual(now.count("PATH="), 1)
        # The comment was in the middle of a line that had to change.
        self.assertIn("注释", self.said)
        self.assertEqual(len(self.copies()), 1)

    def test_the_own_variables_come_after_a_line_that_empties_the_list(self):
        self.restarted(
            "[Service]\nWorkingDirectory=%s\nEnvironment=A=1 PAIHUO_PORT=9000\nEnvironment=\nEnvironment=B=2\n"
            % self.install_dir
        )
        found = Systemd.variables(Systemd.path(self.home))
        self.assertEqual((found.get("A"), found["B"], found["PAIHUO_PORT"]), (None, "2", "9308"))

    def test_a_line_with_an_open_quote_stays_as_it_is(self):
        now = self.restarted(
            '[Service]\nWorkingDirectory=%s\nEnvironment=PATH=/bin "A=1\n' % self.install_dir
        )
        self.assertIn('Environment=PATH=/bin "A=1\n', now)
        self.assertGreater(now.index('Environment="PATH='), now.index('"A=1'))

    def test_a_last_line_that_goes_on_does_not_swallow_the_next_setting(self):
        now = self.restarted("[Service]\nWorkingDirectory=%s\nEnvironment=A=1 \\" % self.install_dir)
        self.assertRegex(now, r"(?m)^ExecStart=")
        self.assertRegex(now, r"(?m)^Environment=\"PAIHUO_PORT=9308\"$")
        self.assertIn("A=1", now)


class ReadmeTest(ServiceFileCase):
    """The files that the README lets people write by hand, with a variable added as it says."""

    @for_both
    def test_the_files_of_the_readme(self, kind):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        plist = re.search(r"```xml\n(.*?)```", readme, re.S).group(1)
        unit = re.search(r"```ini\n(\[Unit\].*?)```", readme, re.S).group(1)
        plist = plist.replace("/Users/YOU/Projects/paihuo", self.install_dir).replace("/Users/YOU", self.home)
        unit = unit.replace("%h/Projects/paihuo", "%h/paihuo")
        path = kind.path(self.home)
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(plist if kind is Launchd else unit)
        kind.change(path, {"PAIHUO_KEEP_DAYS": "30"})
        code, said = self.cli(kind, "restart", "--port", "9309")
        self.assertEqual(code, 0, said)
        found = kind.variables(path)
        self.assertEqual((found["PAIHUO_KEEP_DAYS"], found["PAIHUO_PORT"]), ("30", "9309"))
        self.assertIn("PATH", said)  # It was written by hand.


class WholeWayTest(unittest.TestCase):
    """install.sh, a variable by hand, `paihuo restart`, install.sh again: with a real paihuo.

    launchctl and systemctl are a stand-in that starts what the service file says.
    """

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-service-way-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def environment(self, system):
        """Everything that asks for the system hears `system`, so both ways run on every machine."""
        home = os.path.join(self.tmp, system)
        tools = os.path.join(home, "tools")
        os.makedirs(tools)
        for name in ("launchctl", "systemctl", "journalctl"):
            script = '#!/bin/sh\nexec %s %s %s "$@"\n' % tuple(map(shlex.quote, (sys.executable, STAND_IN, name)))
            self.write(os.path.join(tools, name), script)
        self.write(os.path.join(tools, "uname"), "#!/bin/sh\necho %s\n" % system)
        self.write(
            os.path.join(tools, "sitecustomize.py"),
            "import platform\nplatform.system = lambda: %r\n" % system,
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith("PAIHUO_")}
        env.update(HOME=home, SHELL="/bin/sh", PYTHONPATH=tools, PAIHUO_PYTHON=sys.executable)
        env.update(GROKBOT_APP="/nonexistent", GROKBOT_CDP_PORT="1", GEMINI_CDP_PORT="1", DOUBAO_CDP_PORT="1")
        env.update(GEMINI_CHROME_BIN="/nonexistent", DOUBAO_APP="/nonexistent", PYTHONDONTWRITEBYTECODE="1")
        env["PATH"] = tools + os.pathsep + env["PATH"]
        for name in ("launchctl", "systemctl"):
            self.assertEqual(shutil.which(name, path=env["PATH"]), os.path.join(tools, name))
        return home, env

    @staticmethod
    def write(path, text):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o755)

    def go(self, env, *cmd, code=0):
        done = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        self.assertNotIn(SECRET, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def may_use(self, port, key, folder):
        body = {"target": "acp:mock", "text": "hello", "folder": folder}
        return http_json(port, "POST", "/start", body, key)[0]

    def test_a_variable_takes_effect_and_outlives_an_upgrade(self):
        for system, kind in (("Darwin", Launchd), ("Linux", Systemd)):
            with self.subTest(system):
                home, env = self.environment(system)
                install_dir = os.path.join(home, ".paihuo")
                folder = os.path.join(self.tmp, "work-" + system)  # Outside of HOME.
                os.makedirs(folder)
                port = free_port()
                install = ["bash", os.path.join(ROOT, "install.sh"), "--json", "--no-path-edit"]
                command = os.path.join(home, ".local", "bin", "paihuo")
                self.addCleanup(
                    subprocess.run, [command, "stop"], env=env, capture_output=True, timeout=30
                )
                first = self.go(env, *install, "--port", str(port))
                self.assertEqual(first["service_mode"], kind.mode)
                with open(first["key_path"], encoding="utf-8") as fh:
                    key = fh.read().strip()
                self.assertEqual(self.may_use(port, key, folder), 403)

                path = kind.path(home)
                kind.change(path, {"PAIHUO_FOLDERS": folder, "MY_PLUGIN_TOKEN": SECRET})
                for step in ([command, "restart", "--json"], install):
                    answer = self.go(env, *step)
                    self.assertEqual((answer["service_mode"], answer["port"]), (kind.mode, port))
                    self.assertIsNone(answer.get("service_note"))
                    found = kind.variables(path)
                    self.assertEqual((found["PAIHUO_FOLDERS"], found["MY_PLUGIN_TOKEN"]), (folder, SECRET))
                    self.assertEqual(self.may_use(port, key, folder), 200)
                if os.geteuid() != 0:  # Root may write everywhere.
                    with closed(os.path.dirname(path)):
                        restart = (command, "restart", "--port", str(free_port()), "--json")
                        answer = self.go(env, *restart, code=1)
                    self.assertEqual(answer["code"], "service_file_unwritable")
                    self.assertEqual(self.may_use(port, key, folder), 200)  # The service has never stopped.
                self.go(env, command, "stop", "--json")
                self.assertFalse(paihuo_cli.is_lock_held(install_dir))


if os.name == "nt":

    def load_tests(loader, tests, pattern):
        return unittest.TestSuite()


if __name__ == "__main__":
    unittest.main()
