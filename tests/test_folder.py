"""The folder an ACP or CLI task runs in, and PAIHUO_FOLDERS."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests import outside
from tests.harness import ServerCase, free_port, http_json, write_state_dir

KINDS = outside.only(("acp:cwd", "cli:cwd"))
MISSING = {"error": "folder must be an existing directory"}
RELATIVE = {"error": "folder must be an absolute path or begin with ~"}


def make_home(case):
    """A home folder for the test, outside paihuo's own folder."""
    home = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-home-"))
    case.addCleanup(shutil.rmtree, home, True)
    for name in ("code/app/.cache", ".ssh/keys", ".config", "Library/Mail"):
        os.makedirs(os.path.join(home, name))
    with open(os.path.join(home, "code", "notes.txt"), "w") as fh:
        fh.write("not a folder\n")
    return home


class FolderCase(ServerCase):
    def setUp(self):
        super().setUp()
        self.home = make_home(self)
        patch = mock.patch.dict(os.environ, HOME=self.home)
        patch.start()
        self.addCleanup(patch.stop)

    def at_home(self, *names):
        return os.path.join(self.home, *names)

    def refusal(self, folder, target="cli:cwd"):
        """The answer to a /start that must not start anything."""
        before = self.mod.load_registry()["sessions"]
        body = {"target": target, "text": "x", "folder": folder}
        status, payload = self.call("POST", "/start", body)
        self.assertNotEqual(status, 200, folder)
        self.assertEqual(self.mod.load_registry()["sessions"], before)
        return status, payload

    def assertForbidden(self, folder, target="cli:cwd"):
        status, payload = self.refusal(folder, target)
        self.assertEqual(status, 403, (folder, payload))
        self.assertEqual(list(payload), ["error"])
        self.assertIn("folder is not allowed: ", payload["error"])
        return payload["error"]

    def check_workspace(self):
        """An agent that works there gives a task to another one, with the folder it stands in."""
        workspace = os.path.realpath(self.mod.WORKSPACE_DIR)
        os.makedirs(os.path.join(workspace, "app"))
        for folder in (workspace, os.path.join(workspace, "app")):
            self.assertRunsIn(folder, folder)
        for name in ("", "logs", "workspace/../logs", "workspace-2"):
            self.assertForbidden(os.path.join(self.dir, name))

    def assertRunsIn(self, folder, resolved, target="cli:cwd"):
        sid = self.start(target, folder=folder)
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], resolved)
        entry = self.mod.load_registry()["sessions"][sid]
        self.assertEqual(entry["folder"], resolved)


class DefaultFolderTest(FolderCase):
    """PAIHUO_FOLDERS is not set: only the home folder, without private parts."""

    def test_a_task_runs_in_the_folder_it_names(self):
        app = self.at_home("code", "app")
        for target in KINDS:
            for folder in (app, app + "/", "~/code/app", " ~/code/app "):
                self.assertRunsIn(folder, app, target)
        self.assertRunsIn(self.at_home("code", "app", ".cache"), app + "/.cache")

    def test_the_session_list_names_the_folder_as_the_project(self):
        for target in KINDS:
            self.start(target, folder="~/code/app")
            row = self.rows()[1]["sessions"][0]
            self.assertEqual((row["target"], row["project"]), (target, "app"))

    def test_a_link_that_cannot_be_read_is_refused(self):
        link = self.at_home("code", "link")
        os.symlink(self.at_home(".ssh"), link)
        try:
            os.chmod(link, 0, follow_symlinks=False)
        except (NotImplementedError, OSError):
            self.skipTest("links have no mode of their own here")
        for folder in ("~/code/link", "~/code/link/keys"):
            for target in KINDS:
                self.assertEqual(self.refusal(folder, target), (400, MISSING))

    def test_an_endless_path_is_refused_at_once(self):
        began = time.monotonic()
        self.assertEqual(self.refusal("~/code" + "/a" * 400000), (400, MISSING))
        self.assertLess(time.monotonic() - began, 5)

    def test_a_given_folder_does_not_need_the_workspace(self):
        os.symlink(os.path.join(self.dir, "gone"), self.mod.WORKSPACE_DIR)
        self.assertRunsIn("~/code/app", self.at_home("code", "app"))

    def test_the_workspace_is_recorded_as_a_resolved_path(self):
        os.symlink(self.at_home("code", "app"), self.mod.WORKSPACE_DIR)
        sid = self.start("cli:cwd")
        self.wait(sid)
        entry = self.mod.load_registry()["sessions"][sid]
        self.assertEqual(entry["folder"], self.at_home("code", "app"))

    def test_without_a_folder_a_task_runs_in_the_workspace(self):
        workspace = os.path.join(self.dir, "workspace")
        for target in KINDS:
            sid = self.start(target)
            self.wait(sid)
            self.assertEqual(self.result(sid)["result"], workspace)
            entry = self.mod.load_registry()["sessions"][sid]
            self.assertEqual(entry["folder"], workspace)

    def test_a_link_is_followed_before_the_task_starts(self):
        os.symlink(self.at_home("code"), self.at_home("link"))
        for target in KINDS:
            self.assertRunsIn("~/link/app", self.at_home("code", "app"), target)

    def test_a_relative_folder_is_400(self):
        # They exist when seen from the folder paihuo was started in.
        os.makedirs(os.path.join(self.dir, "workspace", "sub"))
        start_dir = os.getcwd()
        self.addCleanup(os.chdir, start_dir)
        os.chdir(self.at_home("code"))
        folders = ("app", "./app", ".", "../code/app", " ", "~no-such-user/app")
        for folder in folders:
            for target in KINDS:
                answer = self.refusal(folder, target)
                self.assertEqual(answer, (400, RELATIVE), folder)

    def test_a_missing_folder_or_a_file_is_400(self):
        folders = ("~/nope", "~/code/nope/deeper", "~/code/notes.txt", "~/a\0b", "~\0")
        for folder in folders + ("/a\0b",):
            for target in KINDS:
                answer = self.refusal(folder, target)
                self.assertEqual(answer, (400, MISSING), folder)

    def test_home_itself_and_its_private_folders_are_refused(self):
        os.symlink(self.at_home(".ssh"), self.at_home("code", "keys"))
        folders = ("~", "~/", self.home, "~/.ssh", "~/.ssh/keys", "~/.config")
        folders += ("~/Library", "~/Library/Mail", "~/code/../.ssh", "~/code/keys")
        for folder in folders:
            for target in KINDS:
                self.assertForbidden(folder, target)

    def test_a_refusal_does_not_tell_whether_the_path_exists(self):
        outside = make_home(self)
        os.symlink(outside, self.at_home("way-out"))
        there = (outside, "/", os.path.dirname(self.home), "~/.ssh/keys", "~/way-out")
        there += (outside + "/code/notes.txt", "~/way-out/code", "~/Library/Mail")
        not_there = (outside + "/nope", "/nope/x", "~/.ssh/nope", "~/.nope")
        not_there += ("~/way-out/nope", "~/Library/nope", self.home + "-2")
        errors = {self.assertForbidden(path) for path in there + not_there}
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("PAIHUO_FOLDERS", errors.pop())

    def test_other_spellings_of_a_private_folder_are_refused_too(self):
        if not os.path.exists(self.at_home("LIBRARY")):
            self.skipTest("this file system tells upper from lower case")
        for folder in ("~/library/Mail", "~/LIBRARY", "~/.SSH", self.home.upper()):
            self.assertForbidden(folder)
        # An allowed one still works. getcwd() may give either spelling.
        sid = self.start("cli:cwd", folder=self.home.upper() + "/CODE/app")
        self.wait(sid)
        self.assertTrue(
            os.path.samefile(self.result(sid)["result"], self.at_home("code", "app"))
        )


class HiddenPaihuoTest(FolderCase):
    """As install.sh places it: in ~/.paihuo, and hidden folders are refused."""

    def setUp(self):
        super().setUp()
        hidden = self.at_home(".paihuo")
        os.symlink(self.dir, hidden)

    def test_the_workspace_is_allowed_all_the_same(self):
        self.check_workspace()
        real = os.path.realpath(os.path.join(self.dir, "workspace", "app"))
        self.assertRunsIn("~/.paihuo/workspace/app", real)
        self.assertForbidden("~/.paihuo/logs")


class ListedFolderTest(FolderCase):
    """PAIHUO_FOLDERS is set."""

    def allow(self, *folders):
        value = os.pathsep.join(folders)
        with mock.patch.dict(os.environ, PAIHUO_FOLDERS=value):
            self.mod.FOLDER_ROOTS = self.mod.read_folder_roots()

    def test_a_listed_folder_and_what_is_below_it_are_allowed(self):
        self.allow(self.at_home("code"), "~/.ssh")
        for name in ("code", "code/app", "code/app/.cache", ".ssh", ".ssh/keys"):
            self.assertRunsIn("~/" + name, self.at_home(*name.split("/")))
        self.assertEqual(self.refusal("~/code/nope"), (400, MISSING))

    def test_the_workspace_needs_no_place_on_the_list(self):
        self.allow("~/code")
        self.check_workspace()

    def test_nothing_else_is_allowed_then(self):
        os.mkdir(self.at_home("code2"))
        os.symlink(self.at_home("code2"), self.at_home("code", "way-out"))
        self.allow("~/code")
        for folder in ("~", "~/code2", "~/nope", "/", "~/.ssh", "~/code/way-out"):
            self.assertIn("PAIHUO_FOLDERS", self.assertForbidden(folder))

    def test_a_listed_link_stands_for_the_folder_it_leads_to(self):
        os.symlink(self.at_home("code"), self.at_home("link"))
        self.allow("~/link")
        self.assertRunsIn("~/code/app", self.at_home("code", "app"))
        self.assertRunsIn("~/link", self.at_home("code"))
        # It is read once: pointing it elsewhere does not allow more.
        os.unlink(self.at_home("link"))
        os.symlink(self.at_home(".ssh"), self.at_home("link"))
        self.assertForbidden("~/link")
        self.assertRunsIn("~/code", self.at_home("code"))

    def test_the_home_folder_can_be_listed(self):
        self.allow("~")
        self.assertRunsIn("~", self.home)
        self.assertRunsIn("~/.ssh", self.at_home(".ssh"))

    def test_paihuos_own_folder_is_always_refused(self):
        os.symlink(os.path.join(self.dir, "logs"), self.at_home("logs"))
        self.allow("/", self.dir, os.path.join(self.dir, "logs"))
        folders = [self.dir, os.path.dirname(self.dir), "/", "~/logs"]
        for name in ("logs", "logs/nope", "examples", "nope", "workspace/../logs"):
            folders.append(os.path.join(self.dir, name))
        for folder in folders:
            for target in KINDS:
                # Listing it would not help, so the text does not say so.
                error = self.assertForbidden(folder, target)
                self.assertNotIn("PAIHUO_FOLDERS", error)

    def test_a_folder_that_is_named_by_its_number_is_refused(self):
        """On a Mac the system finds it, and nobody sees what is above it."""
        self.allow("/")
        for path in (self.dir, os.path.join(self.dir, "logs"), self.at_home("code")):
            found = os.stat(path)
            number = "/.vol/%d/%d" % (found.st_dev, found.st_ino)
            for start in ("", "/usr/..", "/.nofollow", "/.resolve/1"):
                error = self.assertForbidden(start + number)
                self.assertNotIn("PAIHUO_FOLDERS", error)
        self.assertRunsIn(self.at_home("code"), self.at_home("code"))

    def test_the_data_volume_of_a_mac_is_above_paihuo_too(self):
        data = "/System/Volumes/Data"
        if not os.path.exists(data + self.dir):
            self.skipTest("only a Mac has a second way to each folder")
        self.allow("/")
        with mock.patch.dict(os.environ, GEMINI_CHROME_PROFILE=self.at_home("code")):
            above = ["/System", "/System/Volumes", data, data + os.path.dirname(self.dir)]
            for folder in above + [data + self.dir + "/logs", data + self.home]:
                self.assertForbidden(folder)

    def test_the_chrome_profile_is_always_refused(self):
        self.allow("~")
        profile = self.at_home("code", "chrome")
        os.makedirs(os.path.join(profile, "Default"))
        os.symlink(profile, self.at_home("link"))
        # The plugin takes a path that is not absolute from the folder of paihuo.
        relative = os.path.relpath(profile, self.dir)
        for value in (profile, self.at_home("link"), profile + "/../chrome/", relative):
            with mock.patch.dict(os.environ, GEMINI_CHROME_PROFILE=value):
                for folder in ("~/code", "~/code/chrome", "~/code/chrome/Default"):
                    error = self.assertForbidden(folder)
                    self.assertNotIn("PAIHUO_FOLDERS", error)
                self.assertRunsIn("~/code/app", self.at_home("code", "app"))

    def test_the_doubao_profile_is_always_refused(self):
        self.allow("~")
        profile = self.at_home("code", "doubao")
        os.makedirs(os.path.join(profile, "Default"))
        os.symlink(profile, self.at_home("doubao-link"))
        relative = os.path.relpath(profile, self.dir)
        for value in (profile, self.at_home("doubao-link"), profile + "/../doubao/", relative):
            with mock.patch.dict(os.environ, DOUBAO_PROFILE=value):
                for folder in ("~/code", "~/code/doubao", "~/code/doubao/Default"):
                    error = self.assertForbidden(folder)
                    self.assertNotIn("PAIHUO_FOLDERS", error)
                self.assertRunsIn("~/code/app", self.at_home("code", "app"))

    def test_a_relative_doubao_profile_uses_base_dir(self):
        self.allow("~")
        in_base = os.path.join(self.mod.BASE_DIR, "workspace", "rel-doubao")
        in_cwd = os.path.join(self.at_home("code"), "workspace", "rel-doubao")
        os.makedirs(in_base)
        os.makedirs(in_cwd)
        old_cwd = os.getcwd()
        os.chdir(self.at_home("code"))
        self.addCleanup(os.chdir, old_cwd)
        with mock.patch.dict(os.environ, DOUBAO_PROFILE="workspace/rel-doubao"):
            error = self.assertForbidden(in_base)
            self.assertNotIn("PAIHUO_FOLDERS", error)
            self.assertRunsIn(in_cwd, in_cwd)

    def test_the_folder_above_paihuo_is_found_through_a_link(self):
        """And so is the one that has the link: the key is below both."""
        real = os.path.join(self.home, "code", "app", "paihuo")
        shutil.copytree(self.dir, real)
        os.mkdir(self.at_home("tools"))
        os.symlink(real, self.at_home("tools", "link"))
        self.mod.BASE_DIR = self.at_home("tools", "link")
        for folder in ("~/code/app", "~/code/app/paihuo/logs", "~/tools", "~/tools/link/logs"):
            self.assertForbidden(folder)
        self.assertRunsIn("~/code/app/.cache", self.at_home("code", "app", ".cache"))

    def test_other_spellings_of_paihuos_own_folder_are_refused_too(self):
        parent, name = os.path.split(self.dir)
        if not os.path.exists(os.path.join(parent, name.upper())):
            self.skipTest("this file system tells upper from lower case")
        self.allow("/")
        self.assertForbidden(parent.upper())
        self.assertForbidden(os.path.join(parent, name.upper()))
        self.assertForbidden(os.path.join(parent, name.upper(), "LOGS"))

    def test_the_workspace_is_the_exception(self):
        workspace = os.path.join(self.dir, "workspace")
        self.allow(self.dir)
        # Nothing has run yet, so paihuo has not made it before.
        self.assertRunsIn(workspace, workspace)
        os.mkdir(os.path.join(workspace, "sub"))
        self.assertRunsIn(workspace + "/sub", workspace + "/sub")
        self.assertEqual(self.refusal(workspace + "/nope"), (400, MISSING))

    def test_where_paihuo_lives_is_not_told_outside_the_listed_folders(self):
        self.allow("~/code")
        # But for the workspace: whoever has the key sees its path in any task without a folder.
        for folder in (self.dir, os.path.dirname(self.dir), self.dir + "/logs"):
            self.assertIn("PAIHUO_FOLDERS", self.assertForbidden(folder))


class IslandFolderTest(FolderCase):
    def test_island_gets_the_folder_as_it_came(self):
        self.fake_island("print(json.dumps({'sid': 'i-1', 'args': args}))\n")
        for folder in ("folder-id-7", "../x", "/nope", " ~/.ssh "):
            body = {"target": "claude", "text": "x", "folder": folder}
            status, payload = self.call("POST", "/start", body)
            self.assertEqual(status, 200, payload)
            self.assertIn('"--folder", "%s"' % folder, payload["stdout"])


class SettingTest(unittest.TestCase):
    """Runs the real main() in a child process."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="paihuo-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        write_state_dir(self.dir)
        self.home = make_home(self)
        self.port = free_port()

    def boot(self, value):
        """Start with PAIHUO_FOLDERS=value. Returns (process, first stderr line)."""
        env = dict(os.environ, HOME=self.home, PAIHUO_PORT=str(self.port))
        if value is not None:
            env["PAIHUO_FOLDERS"] = value
        proc = subprocess.Popen(
            [sys.executable, os.path.join(self.dir, "paihuo.py")],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
        self.addCleanup(self.end, proc)
        return proc, proc.stderr.readline()

    @staticmethod
    def end(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=15)
        proc.stderr.close()

    def start_status(self, folder):
        with open(os.path.join(self.dir, "api-key.txt")) as fh:
            key = fh.read().strip()
        body = {"target": "cli:cwd", "text": "x", "folder": folder}
        return http_json(self.port, "POST", "/start", body, key)[0]

    def test_unset_or_empty_means_the_home_folder(self):
        for value in (None, ""):
            proc, line = self.boot(value)
            self.assertIn("paihuo listening on ", line)
            self.assertEqual(self.start_status("~/code"), 200)
            self.assertEqual(self.start_status("~/.config"), 403)
            self.assertEqual(self.start_status("~"), 403)
            self.end(proc)

    def test_the_listed_folders_replace_the_home_folder(self):
        other = make_home(self)
        _proc, line = self.boot(os.pathsep.join(("~/.config", other)))
        self.assertIn("paihuo listening on ", line)
        self.assertEqual(self.start_status("~/.config"), 200)
        self.assertEqual(self.start_status(other + "/code"), 200)
        self.assertEqual(self.start_status("~/code"), 403)

    def test_a_bad_value_stops_the_start_with_one_line(self):
        good = os.path.join(self.home, "code")
        bad = ("code", ".", "../x", " ", "~no-such-user", good + "/nope")
        bad += (good + "/notes.txt", good + "/a\nb")
        cases = [(value, value) for value in bad]
        cases += [(os.pathsep.join((good, value)), value) for value in bad[:2]]
        cases += [(good + os.pathsep, ""), (os.pathsep, "")]
        for value, culprit in cases:
            proc, line = self.boot(value)
            self.assertIn("PAIHUO_FOLDERS must ", line, repr(value))
            self.assertIn("not %r\n" % culprit, line)
            self.assertEqual(proc.stderr.read(), "", repr(value))
            self.assertEqual(proc.wait(timeout=15), 1, repr(value))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "registry.json")))


if __name__ == "__main__":
    unittest.main()
