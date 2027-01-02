"""experimental/: every plugin can be copied alone, and its README tells how."""

import ast
import filecmp
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

import paihuo_cli
from tests.experimental import FOLDER, TARGETS, ExperimentalCase
from tests.harness import ROOT, load_module

PYTHON = tuple(sorted(TARGETS))  # muse is written in JavaScript.
ALL = dict(TARGETS, muse="muse:gadget")
NAMES = tuple(sorted(ALL))
TARBALL = "https://github.com/Igloo302/paihuo/archive/main.tar.gz"


def tree(folder):
    """Every file below a folder, without what Python and npm write there."""
    found = []
    for path, folders, files in os.walk(folder):
        folders[:] = set(folders) - {"__pycache__", "node_modules"}
        found += [os.path.relpath(os.path.join(path, name), folder) for name in files]
    return sorted(found)


class FolderTest(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        shutil.copy(os.path.join(ROOT, "paihuo.py"), self.dir)

    def test_every_plugin_has_a_good_manifest_and_a_readme(self):
        listed = [row for row in os.listdir(FOLDER) if row != "README.md"]
        self.assertEqual(sorted(listed), list(NAMES))
        mod = load_module(self.dir)
        for name in NAMES:
            folder = os.path.join(FOLDER, name)
            data, problems = mod.read_manifest(folder, name, name)
            self.assertEqual(problems, [])
            self.assertEqual(set(data) - set(mod.PLUGIN_FIELDS), set())
            [target] = data["targets"]
            self.assertEqual((data["name"], name + ":" + target), (name, ALL[name]))
            self.assertEqual((data["tier"], data["concurrent"]), ("experimental", 1))
            self.assertIn("README.md", os.listdir(folder))

    def test_a_folder_is_complete_without_the_others(self):
        for shared in ("acp_loop.py", "cdp_base.py"):
            copies = set()
            for name in PYTHON:
                with open(os.path.join(FOLDER, name, shared), "rb") as fh:
                    copies.add(fh.read())
            self.assertEqual(len(copies), 1, "%s has to be the same everywhere" % shared)
        for name in NAMES:
            folder = os.path.join(FOLDER, name)
            others = self.ours() - {row[:-3] for row in tree(folder)}
            for path in (os.path.join(folder, row) for row in tree(folder)):
                self.assertFalse(os.path.islink(path), path)
                if path.endswith(".py"):
                    self.assertEqual(self.imported(path) & others, set(), path)

    @staticmethod
    def imported(path):
        """The modules that a program names in its import statements."""
        with open(path, encoding="utf-8") as fh:
            nodes = list(ast.walk(ast.parse(fh.read())))
        names = [n.module or "" for n in nodes if isinstance(n, ast.ImportFrom)]
        names += [a.name for n in nodes if isinstance(n, ast.Import) for a in n.names]
        return {name.partition(".")[0] for name in names}

    @staticmethod
    def ours():
        """Every module of this repository."""
        rows = [row for row in tree(FOLDER) if row.endswith(".py")]
        rows += [row for row in os.listdir(ROOT) if row.endswith(".py")]
        return {os.path.basename(row)[:-3] for row in rows}


class CheckTest(ExperimentalCase):
    """`paihuo check-plugin`, as the READMEs recommend it."""

    name = "grokbot"

    def check(self, name, *more):
        done = subprocess.run(
            [sys.executable, "-B", "paihuo.py", "--check-plugin", "plugins/" + name] + list(more),
            cwd=self.dir,
            env=dict(os.environ, PAIHUO_PORT="0"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=90,
        )
        return done.returncode, done.stdout.decode("utf-8")

    def test_the_check_says_what_is_missing_or_that_all_is_well(self):
        for name, words in (
            ("grokbot", "Grok Bot app not found"),
            ("gemini", "Chrome not found"),
            ("doubao", "Doubao Work app not found"),
        ):
            self.name = name
            self.copy()
            code, said = self.check(name, "--prompt", "hi")
            self.assertEqual(code, 0, said)
            self.assertRegex(said, r"RESULT: ok \d")
            with mock.patch.dict(os.environ):
                self.remove_app()
                code, said = self.check(name)
            self.assertEqual(code, 1, said)
            self.assertIn(words, said)
        self.assertEqual(self.opened(), [])


class ReadmeTest(unittest.TestCase):
    """The commands of experimental/README.md, without the network."""

    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-test-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.tools = os.path.join(self.home, "tools")
        os.mkdir(self.tools)
        with open(os.path.join(FOLDER, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        self.halves = readme.split("\n## 中文")[1].split("\n## English")
        blocks = [re.findall(r"```(\w+)\n(.*?)```", half, re.S) for half in self.halves]
        self.assertEqual(blocks[0], blocks[1])
        self.assertEqual([kind for kind, _text in blocks[0]], ["bash", "json", "bash"])
        self.install, self.entry, self.from_clone = [text for _kind, text in blocks[0]]

    def shells(self):
        """Not every system has zsh, the shell of macOS."""
        return [shell for shell in ("bash", "zsh") if shutil.which(shell)]

    def run_in(self, shell, script, folder=None):
        done = subprocess.run(
            [shell, "-c", script],
            cwd=folder or self.home,
            env=dict(os.environ, HOME=self.home, PATH=self.tools + os.pathsep + os.environ["PATH"]),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        return done.stdout.decode("utf-8"), done.stderr.decode("utf-8")

    def curl(self, code):
        """`curl` as a script of these tests; it has to be given the right address."""
        path = os.path.join(self.tools, "curl")
        with open(path, "w") as fh:
            fh.write('#!/bin/sh\n[ "$*" = "-fsSL %s" ] || exit 9\n%s\n' % (TARBALL, code))
        os.chmod(path, 0o755)

    def download(self, shell, name):
        """Run the first block for this plugin, and remove what it unpacks."""
        self.assertIn("NAME=grokbot\n", self.install)
        script = self.install.replace("NAME=grokbot\n", "NAME=%s\n" % name)
        out, err = self.run_in(shell, script + '\necho "$NEW"')
        unpacked = out.splitlines()[-1]
        self.assertTrue(os.path.isdir(unpacked), out)
        shutil.rmtree(unpacked)
        return err

    def assert_installed(self, name, plugins):
        source, copy = os.path.join(FOLDER, name), os.path.join(plugins, name)
        self.assertEqual(tree(copy), tree(source))
        same, other, errors = filecmp.cmpfiles(source, copy, tree(source), shallow=False)
        self.assertEqual((sorted(same), other, errors), (tree(source), [], []))

    def test_the_commands_install_and_update(self):
        archive = os.path.join(self.home, "main.tar.gz")
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(FOLDER, "paihuo-main/experimental")
        paihuo = os.path.join(self.home, ".paihuo")
        plugins = os.path.join(paihuo, "plugins")
        profiles = [os.path.join(paihuo, name) for name in ("doubao-profile", "chrome-profile")]
        for profile in profiles:
            os.makedirs(profile)
        for shell in self.shells():
            for name in NAMES:
                self.curl('cat "%s"' % archive)
                self.assertEqual(self.download(shell, name), "")
                self.assert_installed(name, plugins)
                with open(os.path.join(plugins, name, "of-an-old-version.py"), "w"):
                    pass
                self.assertEqual(self.download(shell, name), "")
                self.assert_installed(name, plugins)
                self.curl("exit 22")  # Without a network the old one stays.
                self.download(shell, name)
                self.assert_installed(name, plugins)
        self.assertTrue(all(map(os.path.isdir, profiles)))

    def test_the_command_for_a_clone(self):
        clone = os.path.join(self.home, "clone")
        shutil.copytree(FOLDER, os.path.join(clone, "experimental"))
        for shell in self.shells():
            for name in NAMES:
                for _again in range(2):
                    said = self.run_in(shell, "NAME=%s\n%s" % (name, self.from_clone), clone)
                    self.assertEqual(said, ("", ""))
                    self.assert_installed(name, os.path.join(clone, "plugins"))

    def test_it_says_how_long_start_waits_for_grok_bot(self):
        with open(os.path.join(FOLDER, "grokbot", "plugin.py"), encoding="utf-8") as fh:
            [sec] = re.findall(r"launch\(timeout=(\d+)\)", fh.read())
        with open(os.path.join(ROOT, "paihuo.py"), encoding="utf-8") as fh:
            [limit] = re.findall(r"\nACP_INIT_TIMEOUT_SEC = (\d+)", fh.read())
        self.assertLess(int(sec), int(limit))  # Else paihuo kills it without a reason.
        for half, words in zip(self.halves, ("最多 %s 秒。", "up to %s seconds.")):
            self.assertTrue(words % sec in half, words % sec)

    def test_the_entries_are_those_that_scan_names(self):
        known = {row["name"]: row["permission"] for row in json.loads(self.entry)}
        self.assertEqual(sorted(known), sorted(TARGETS))
        self.assertEqual(known, paihuo_cli.MOVED_PERMISSIONS)


if __name__ == "__main__":
    unittest.main()
