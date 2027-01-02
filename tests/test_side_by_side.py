"""`discover` runs the classes side by side and must lose nothing on the way."""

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

from tests.harness import ROOT

GOOD = '''
import unittest

class GoodTest(unittest.TestCase):
    def test_one(self):
        pass

    @unittest.skip("not here")
    def test_two(self):
        pass

    @unittest.expectedFailure
    def test_three(self):
        self.fail("as expected")
'''
BAD = '''
import atexit
import os
import subprocess
import sys
import unittest

class BadTest(unittest.TestCase):
    def test_fails(self):
        self.assertEqual("left", "right")

    def test_raises(self):
        raise OSError("a broken thing")

    def test_parts(self):
        for part in range(3):
            with self.subTest(part=part):
                self.assertEqual(part, 1)

    @unittest.expectedFailure
    def test_passes_by_surprise(self):
        pass

class SetupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise OSError("no setup")

    def test_never(self):
        pass

class DeadTest(unittest.TestCase):
    def test_exits(self):
        print("last words", flush=True)
        os._exit(0)

class LateTest(unittest.TestCase):
    def test_dies_after_its_report(self):
        atexit.register(os._exit, 3)

class LoneTest(unittest.TestCase):
    def test_lone(self):
        self.fail("half a pair: \\ud800")

class ChildTest(unittest.TestCase):
    def test_leaves_a_child(self):
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
'''


MADE = '''
import unittest

class MadeTest(unittest.TestCase):
    def __init__(self, name="test_it", value=0):
        super().__init__(name)
        self.value = value

    def test_it(self):
        self.assertLess(self.value, 2)

def load_tests(loader, tests, pattern):
    return unittest.TestSuite(MadeTest(value=value) for value in range(3))
'''
SLOW = '''
import os
import time
import unittest

class ATest(unittest.TestCase):
    def test_it(self):
        with open(type(self).__name__, "w"):
            time.sleep(1)

class BTest(ATest):
    pass

class CTest(ATest):
    pass
'''
LONG = '''
import unittest

class ManyTest(unittest.TestCase):
    def test_one(self):
        pass

    def test_two(self):
        pass

class LongTest(unittest.TestCase):
    LONG = True

    def test_alone(self):
        pass
'''


class SideBySideTest(unittest.TestCase):
    def folder(self, **files):
        """A folder with these tests, and the command that runs them."""
        top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, top)
        os.mkdir(os.path.join(top, "tests"))
        for name in ("__init__.py", "side_by_side.py"):
            shutil.copy(os.path.join(ROOT, "tests", name), os.path.join(top, "tests"))
        for name, text in files.items():
            with open(os.path.join(top, "tests", name + ".py"), "w") as fh:
                fh.write(text)
        return top, [sys.executable, "-m", "unittest", "discover", "-t", ".", "-s", "tests"]

    def discover(self, *options, **files):
        """Runs `discover` with these tests: (exit code, output)."""
        top, command = self.folder(**files)
        proc = subprocess.run(
            command + list(options), cwd=top, capture_output=True, text=True, timeout=15
        )
        return proc.returncode, proc.stdout + proc.stderr

    def test_all_is_well(self):
        code, said = self.discover("-v", test_good=GOOD)
        self.assertEqual(code, 0, said)
        self.assertIn("Ran 3 tests", said)
        self.assertIn("OK (skipped=1, expected failures=1)", said)
        self.assertRegex(said, r"test_one \(.*\) \.\.\. ok")

    def test_every_kind_of_problem_counts(self):
        code, said = self.discover(test_good=GOOD, test_bad=BAD, test_broken="import nothing_like_it")
        self.assertEqual(code, 1, said)
        # 3 good, 4 bad, the lone one, the one that left a child, the unreadable file.
        self.assertIn("Ran 10 tests", said)
        self.assertIn("FAILED (failures=4, errors=5, skipped=1, expected failures=1, unexpected successes=1)", said)
        for words in ("'left' != 'right'", "a broken thing", "(part=2)", "no setup", "last words", "exit code: 3", "half a pair", "nothing_like_it"):
            self.assertIn(words, said)
        self.assertRegex(said, r"FAIL: test_fails \(tests\.test_bad\.BadTest")
        self.assertRegex(said, r"ERROR: tests\.test_bad\.DeadTest")

    def test_tests_that_a_file_makes_itself_are_not_mixed_up(self):
        code, said = self.discover(test_made=MADE)
        self.assertEqual(code, 1, said)
        self.assertIn("FAILED (failures=1)", said)

    def test_the_first_failure_is_enough_with_f(self):
        with mock.patch.dict(os.environ, TEST_JOBS="1"):
            _code, said = self.discover("-f", test_bad=BAD, test_slow=SLOW)
        self.assertIn("Ran 1 test in", said)

    def test_a_long_class_does_not_begin_when_all_others_are_done(self):
        with mock.patch.dict(os.environ, TEST_JOBS="1"):
            _code, said = self.discover("-v", test_long=LONG)
        self.assertEqual(re.findall(r"^test_(\w+) \(", said, re.M), ["alone", "one", "two"], said)

    def test_a_class_that_hangs_is_named(self):
        with mock.patch.dict(os.environ, TEST_LIMIT="0.5"):
            code, said = self.discover(test_slow=SLOW)
        self.assertEqual(code, 1, said)
        self.assertRegex(said, r"ERROR: tests\.test_slow\.ATest")
        self.assertIn("exit code: none after 0.5 seconds", said)

    @unittest.skipIf(os.name == "nt", "process groups and preexec_fn are Unix-specific")
    def test_ctrl_c_starts_no_more_classes(self):
        top, command = self.folder(test_slow=SLOW)
        with mock.patch.dict(os.environ, TEST_JOBS="1"):
            proc = subprocess.Popen(
                command,
                cwd=top,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                # Tests that a script runs in the background ignore Ctrl-C, and
                # so would this command.
                preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
            )
        self.addCleanup(proc.wait)
        limit = time.monotonic() + 10
        while not os.path.exists(os.path.join(top, "ATest")):
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.02)
        os.killpg(proc.pid, signal.SIGINT)
        proc.wait(timeout=10)
        self.assertFalse(os.path.exists(os.path.join(top, "CTest")))

    def test_only_the_chosen_ones_run(self):
        code, said = self.discover("-k", "test_one", "-k", "test_fails", test_good=GOOD, test_bad=BAD)
        self.assertEqual((code, re.findall(r"Ran (\d+) tests", said)), (1, ["2"]), said)
