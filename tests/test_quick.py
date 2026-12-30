"""A program that tests/quick.py starts does what it does when Python starts it."""

import json
import os
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from tests import harness, quick, stub_json

PROBE = """
import atexit, json, os, signal, sys, threading, time
import beside

if __name__ == "__main__":
    fed = sys.stdin.read()
    streams = [(s.encoding, s.errors, s.isatty(), s.line_buffering) for s in (sys.stdin, sys.stdout, sys.stderr)]
    json.dump(dict(
        argv=sys.argv, file=__file__, name=__name__, path=sys.path[0], cwd=os.getcwd(), word=beside.WORD,
        env=sorted(os.environ.items()), fed=fed, streams=streams, main=sys.modules["__main__"].__file__,
        code=(lambda: 0).__code__.co_filename, usual=signal.getsignal(signal.SIGINT) is signal.default_int_handler,
        bytecode=sys.dont_write_bytecode, zone=time.tzname, group=os.getpgid(0) == os.getpid(),
    ), sys.stdout)
    print()
    print("\\n\\u6d3e \\u00fc", file=sys.stderr)
    atexit.register(print, "the end")
    threading.Thread(target=lambda: (time.sleep(0.05), print("a thread"))).start()
"""
ENDS = (
    ("pass", 0),
    ("import sys; sys.exit(3)", 3),
    ("import sys; sys.exit('some words')", 1),
    ("raise SystemExit", 0),
    ("print('said'); raise ValueError('a mistake')", 1),
    ("print('said'); 1 +", 1),
    ("import os; os._exit(5)", 5),
    ("import os, signal; os.kill(os.getpid(), signal.SIGKILL)", -signal.SIGKILL),
    ("import os, signal; os.kill(os.getpid(), signal.SIGINT)", -signal.SIGINT),
)


class QuickTest(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-quick-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.write("beside.py", "WORD = 'one'\n")

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def real(self, args, env=None, fed=b""):
        return subprocess.run(
            [sys.executable] + args,
            cwd=self.dir,
            env=env,
            input=fed,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )

    def same(self, args, **options):
        """Both ways give the same. Returns what that is."""
        real, forked = self.real(args, **options), quick.run(args, self.dir, **options)
        self.assertEqual((forked.returncode, forked.stdout), (real.returncode, real.stdout), args)
        self.assertEqual(forked.stderr.splitlines()[-1:], real.stderr.splitlines()[-1:], args)
        return forked

    def test_all_that_a_program_can_see(self):
        path = self.write("probe.py", PROBE)
        env = dict(os.environ, HOME=self.dir, TZ="Asia/Shanghai", MORE="\u6d3e")
        del env["PATH"]
        for name in (path, "probe.py", "../%s/probe.py" % os.path.basename(self.dir)):
            for more in ({}, {"PYTHONDONTWRITEBYTECODE": "1"}, {"PYTHONIOENCODING": "ascii:replace"}, {"LC_ALL": "C"}):
                done = self.same([name, "a b", "\u6d3e", ""], env=dict(env, **more), fed="\u6d3e\nx".encode("utf-8"))
                said, *ends = done.stdout.decode("utf-8").splitlines()
                self.assertEqual(json.loads(said)["word"], "one")
                self.assertEqual(ends, ["a thread", "the end"])

    def test_every_end(self):
        for number, (text, code) in enumerate(ENDS):
            with self.subTest(text):
                self.assertEqual(self.same([self.write("end-%d.py" % number, text + "\n")]).returncode, code)

    def test_a_file_that_has_changed(self):
        """What the process knows counts only for the same bytes, wherever they are."""
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        path = self.write("probe.py", "import beside\nprint(__file__, beside.WORD, beside.__file__)\n")
        self.same([path], env=env)
        self.write("beside.py", "WORD = 'another'\n")
        self.assertIn(b"another", self.same([path], env=env).stdout)
        self.write("probe.py", "print('new')\n")
        self.assertEqual(self.same([path], env=env).stdout, b"new\n")

    def test_a_name_that_is_also_here(self):
        """The folder of the program counts, not the one in which the tests run."""
        name = os.path.relpath(quick.__file__)
        os.makedirs(os.path.join(self.dir, os.path.dirname(name)), exist_ok=True)
        self.write(name, "print('mine')\n")
        self.assertEqual(self.same([name]).stdout, b"mine\n")

    def test_a_program_that_goes_on(self):
        path = self.write("goes-on.py", "import os, sys, time\nprint(os.umask(0), flush=True)\ntime.sleep(30)\n")
        out = os.path.join(self.dir, "out")
        proc = quick.start([path], self.dir, None, None, out, session=True, umask=0o027)
        self.addCleanup(proc.kill)
        self.assertIsNone(proc.poll())
        with self.assertRaises(subprocess.TimeoutExpired):
            proc.wait(0.05)
        limit = time.monotonic() + 10
        while not (os.path.exists(out) and os.path.getsize(out)):
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.02)
        with open(out) as fh:
            self.assertEqual(fh.read(), "%d\n" % 0o027)
        self.assertEqual(os.getpgid(proc.pid), proc.pid)
        proc.terminate()
        self.assertEqual((proc.wait(10), proc.poll(), proc.returncode), (-signal.SIGTERM,) * 3)
        proc.kill()  # It has ended, so nobody gets that.

    def test_it_is_ready_as_soon_as_its_pid_is_known(self):
        """As with Popen, a signal to it or to its group is not too early."""
        path = self.write("goes-on.py", "import time\ntime.sleep(30)\n")
        proc = quick.start([path], self.dir, None, session=True)
        self.addCleanup(proc.kill)
        self.assertEqual(os.getpgid(proc.pid), proc.pid)
        proc.send_signal(signal.SIGINT)
        self.assertEqual(proc.wait(10), -signal.SIGINT)

    def test_many_at_the_same_time(self):
        path = self.write("tells.py", "import sys, time\ntime.sleep(0.1)\nprint(sys.argv[1])\n")
        with ThreadPoolExecutor(8) as pool:
            said = list(pool.map(lambda n: quick.run([path, str(n)], self.dir).stdout, range(16)))
        self.assertEqual(said, [b"%d\n" % n for n in range(16)])

    def test_the_process_that_forks_is_gone(self):
        """Then nobody waits for ever."""
        path = self.write("goes-on.py", "import time\ntime.sleep(30)\n")
        with mock.patch.object(quick.Forks, "one", None):
            proc = quick.start([path], self.dir, None)
            self.addCleanup(os.kill, proc.pid, signal.SIGKILL)
            forks = quick.Forks.one
            self.addCleanup(forks.end)
            forks.proc.kill()
            forks.proc.wait()
            with self.assertRaisesRegex(ChildProcessError, "has ended"):
                quick.start([path], self.dir, None)


class StandInTest(unittest.TestCase):
    def test_a_module_that_a_test_has_changed(self):
        """harness.load_module() takes the code that it has only for the same bytes."""
        folder = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-quick-test-"))
        self.addCleanup(shutil.rmtree, folder, True)
        harness.write_state_dir(folder)
        mod = harness.load_module(folder)
        self.assertEqual((mod.BASE_DIR, os.path.dirname(mod.gemini_web.__file__)), (folder, folder))
        for name in ("paihuo.py", "gemini_web.py"):
            with open(os.path.join(folder, name), "a", encoding="utf-8") as fh:
                fh.write("\nCHANGED = True\n")
        changed = harness.load_module(folder)
        self.assertEqual([hasattr(m, "CHANGED") for m in (changed, changed.gemini_web, mod)], [True, True, False])

    def test_the_json_of_the_stand_ins(self):
        values = [None, True, -1.5e300, 10**30, [], {}, "", {"a": [1, {"\u6d3e": "\ud83d \U0001f600 \n\"\\/"}], "b": 0.1}]
        for value in values:
            text = json.dumps(value)
            self.assertEqual(stub_json.dumps(value), text)
            self.assertEqual(stub_json.loads(" %s\n" % text), value)
        # A line of paihuo that is not JSON ends a stand-in, as it would end a real agent.
        for text in ("", " ", "x", "[1", '{"a": 1} }', '{"a": 1}{"b": 2}', "1 x", "\ufeff{}", "\u00a01", "1\x0c"):
            for loads in (json.loads, stub_json.loads):
                with self.subTest(text, loads=loads), self.assertRaises(ValueError):
                    loads(text)

    def test_a_python_with_another_json_in_c(self):
        """Then the stand-ins take the usual module."""
        for error in (AttributeError, TypeError):
            with mock.patch("_json.make_scanner", side_effect=error):
                self.assertIs(runpy.run_path(stub_json.__file__)["loads"], json.loads)


if __name__ == "__main__":
    unittest.main()
