"""The TypeScript version in ts/: its own tests, and that it does not drift away from paihuo.py."""

import concurrent.futures
import glob
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.harness import ROOT, is_running
from tests.test_installer import _isolated_env

TS = os.path.join(ROOT, "ts")
TESTS = os.path.join(TS, "test")
VECTORS = ("vectors", "core_vectors", "http_vectors")  # Each is a script that prints what is in the file next to it.
LIMIT = 240  # Seconds for one file. The slowest takes half a minute.
TEST_LIMIT = 100  # For one test. The slowest takes five seconds.
SIDE_BY_SIDE = 3  # Most of the time they wait.
# What the shell of a developer may have, and what would change the tests.
NOT_FOR_NODE = ("NODE_OPTIONS", "NODE_TEST_CONTEXT", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE")


def version_of(node):
    """Such as (22, 18, 0), or None if it does not say."""
    try:
        done = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)\S*", done.stdout.strip())
    return found and tuple(map(int, found.groups()))


def runs_typescript(version):
    """Since 22.18 and 23.6 Node takes the types out of a .ts file without being asked to."""
    return (22, 18) <= version < (23,) or version >= (23, 6)


def find_node(oldest=sys.version_info < (3, 10)):
    """(path, version) of a Node that can run the tests, or (None, why there is none).

    The runners of GitHub have several, and not always a new one on the PATH. The
    jobs with an old Python take the oldest that can do it and the others the
    newest, so both ends of what ts/package.json promises are tried on each system.
    """
    cache = os.environ.get("RUNNER_TOOL_CACHE") or os.devnull
    nodes = glob.glob(os.path.join(glob.escape(cache), "node", "*", "*", "bin", "node"))
    nodes += filter(None, [shutil.which("node")])
    known = [(version_of(node), node) for node in nodes]
    known = sorted(pair for pair in known if pair[0])
    fitting = [pair for pair in known if runs_typescript(pair[0])]
    if fitting:
        version, node = fitting[0 if oldest else -1]
        return node, version
    found = ", ".join("%d.%d.%d" % version for version, _node in known) or "none"
    return None, "needs Node 22.18 or newer; found: " + found


def run_file(node, path, env):
    """None if all tests of a file pass, else what they have said."""
    # A test that hangs ends by itself first, and so it can still clean up.
    command = [node, "--test", "--test-timeout=%d" % (TEST_LIMIT * 1000), path]
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
    with subprocess.Popen(command, cwd=TS, env=env, start_new_session=True, **options) as proc:
        late = ""
        try:
            said = proc.communicate(timeout=LIMIT)[0]
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)  # The tests are in a process of their own.
            said = proc.communicate()[0]
            late = "no end after %g seconds\n" % LIMIT
    if proc.returncode == 0 and not late:
        return None
    return late + said.decode("utf-8", "replace")


class NodeTest(unittest.TestCase):
    def test_the_tests_of_the_typescript_version(self):
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        if os.environ.get("CI"):
            sys.stderr.write("Node %d.%d.%d: %s\n" % (version + (node,)))  # stdout is not shown.
        env = {name: value for name, value in os.environ.items() if name not in NOT_FOR_NODE}
        env["PYTHON"] = sys.executable

        files = sorted(glob.glob(os.path.join(glob.escape(TESTS), "*.test.ts")))
        self.assertGreaterEqual(len(files), 20)
        with concurrent.futures.ThreadPoolExecutor(SIDE_BY_SIDE) as pool:
            for path, said in zip(files, pool.map(lambda path: run_file(node, path, env), files)):
                with self.subTest(os.path.basename(path)):
                    self.assertIsNone(said, said)

    def test_a_node_that_can_run_them_is_found(self):
        folder = tempfile.mkdtemp(prefix="paihuo-ts-node-")
        self.addCleanup(shutil.rmtree, folder)

        def fake(place, version):
            os.makedirs(os.path.join(folder, place))
            path = os.path.join(folder, place, "node")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\necho %s\n" % version)
            os.chmod(path, 0o755)
            return path

        fake("old", "v20.19.0")
        fake("broken", "")
        new = fake("new", "v24.1.0")
        cache = os.path.join(folder, "cache")
        env = {"PATH": os.path.join(folder, "old"), "RUNNER_TOOL_CACHE": cache}
        with mock.patch.dict(os.environ, env):
            why = "needs Node 22.18 or newer; found: 20.19.0"
            self.assertEqual(find_node(), (None, why))
            fake("cache/node/18.20.8/x64/bin", "v18.20.8")
            oldest = fake("cache/node/22.20.0/x64/bin", "v22.20.0")
            self.assertEqual(find_node(), (oldest, (22, 20, 0)))
            newest = fake("cache/node/24.11.1/x64/bin", "v24.11.1")
            for path in ("old", "new"):
                os.environ["PATH"] = os.path.join(folder, path)
                self.assertEqual(find_node(oldest=True), (oldest, (22, 20, 0)))
                self.assertEqual(find_node(oldest=False), (newest, (24, 11, 1)))
            os.environ["RUNNER_TOOL_CACHE"] = os.path.join(folder, "none")
            self.assertEqual(find_node(), (new, (24, 1, 0)))
            os.environ.update(PATH=os.path.join(folder, "broken"), RUNNER_TOOL_CACHE="")
            self.assertEqual(find_node(), (None, why.replace("20.19.0", "none")))

    def test_a_file_that_fails_or_hangs(self):
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        folder = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-ts-node-"))
        self.addCleanup(shutil.rmtree, folder)

        def said(script):
            path = os.path.join(folder, "x.test.ts")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('import { test } from "node:test";\n' + script)
            return run_file(node, path, dict(os.environ))

        self.assertIsNone(said('test("good", () => {});'))
        self.assertIn("a reason", said('test("bad", () => { throw new Error("a reason"); });'))
        with mock.patch.dict(globals(), LIMIT=5):
            script = 'console.log("pid " + process.pid); setInterval(() => {}, 1000); test("x", () => {});'
            late = said(script)
        self.assertIn("no end after 5 seconds", late)
        pid = re.search(r"pid (\d+)$", late, re.M)
        self.assertIsNotNone(pid, late)
        deadline = time.monotonic() + 10
        while is_running(int(pid.group(1))) and time.monotonic() < deadline:
            time.sleep(0.02)  # It is dead, but may not have been collected yet.
        self.assertFalse(is_running(int(pid.group(1))))

    def test_which_versions_can_run_them(self):
        for version in ((22, 18, 0), (22, 99, 1), (23, 6, 0), (24, 0, 0), (100, 0, 0)):
            self.assertTrue(runs_typescript(version), version)
        for version in ((18, 20, 0), (22, 17, 9), (23, 5, 0)):
            self.assertFalse(runs_typescript(version), version)


class VectorsTest(unittest.TestCase):
    def test_the_vectors_are_those_of_this_paihuo(self):
        """Else the two versions would go different ways, and nobody would notice."""
        for name in VECTORS:
            with self.subTest(name):
                path = os.path.join(TESTS, name)
                script = [sys.executable, path + ".py"]
                done = subprocess.run(script, capture_output=True, timeout=120)
                self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
                with open(path + ".json", "rb") as fh:
                    same = fh.read() == done.stdout
                # Not assertEqual(): that would print two times 200 KB.
                self.assertTrue(
                    same,
                    "paihuo.py gives other results than ts/test/%s.json has. Write it again with "
                    "`python3 ts/test/%s.py > ts/test/%s.json` and run the tests in ts/: "
                    "the TypeScript version may need the same change." % (name, name, name),
                )


class InstallerTest(unittest.TestCase):
    def test_install_sh_leaves_the_typescript_version_out(self):
        """It is not finished, and nobody who installs paihuo should get it."""
        home = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-ts-install-"))
        self.addCleanup(shutil.rmtree, home, True)
        target = os.path.join(home, "paihuo")
        command = ["bash", os.path.join(ROOT, "install.sh"), "--dir", target, "--bin-dir", os.path.join(home, "bin")]
        command += ["--no-start", "--no-service", "--no-path-edit"]
        env = _isolated_env(home)
        done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        names = [name for _path, folders, files in os.walk(target) for name in folders + files]
        self.assertIn("paihuo.py", names)
        unwanted = [n for n in names if n == "ts" or n.endswith((".ts", ".mjs")) or n in ("package.json", "vectors.py")]
        self.assertEqual(unwanted, [])


if __name__ == "__main__":
    unittest.main()
