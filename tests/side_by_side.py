"""Runs the test classes side by side, each in a process of its own.

Most tests wait for a process or for a time limit. One after another they take
about ten minutes, which is all that the CI gives them.
"""

import concurrent.futures
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# They use a processor for a fifth of their time, so there may be more of them than
# processors. With many more, the tests with a time limit begin to fail.
JOBS = int(os.environ.get("TEST_JOBS") or min(6, 2 * (os.cpu_count() or 1)))
LIMIT = float(os.environ.get("TEST_LIMIT") or 300)  # Seconds for one class.
KINDS = ("failures", "errors", "skipped", "expectedFailures")


class Name(object):
    """Stands for a test that ran in another process."""

    def __init__(self, text):
        self.text = text

    def __str__(self):
        return self.text

    def id(self):
        return self.text

    def shortDescription(self):
        return None


def flat(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from flat(test)
        else:
            yield test


def run_class(ids, failfast):
    """Returns (what it wrote, its report or None if it did not end well)."""
    with tempfile.TemporaryDirectory() as folder:
        report = os.path.join(folder, "report")
        # Not a pipe: a child that a test leaves behind would keep it open.
        with open(os.path.join(folder, "output"), "w+b") as output:
            command = [sys.executable, "-m", "tests.side_by_side", report]
            command += ["-f"] if failfast else ["-a"]
            try:
                code = subprocess.run(
                    command + ids,
                    cwd=ROOT,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    timeout=LIMIT,
                ).returncode
            except subprocess.TimeoutExpired:
                code = "none after %g seconds" % LIMIT
            output.seek(0)
            said = output.read().decode("utf-8", "replace")
        if code != 0:  # It may also die after its report.
            return "%s\nexit code: %s" % (said, code), None
        try:
            with open(report, encoding="utf-8") as fh:
                return said, json.load(fh)
        except (OSError, ValueError):
            return said, None


class Suite(unittest.TestSuite):
    def run(self, result, debug=False):
        classes, long, here = {}, set(), unittest.TestSuite()
        for test in flat(self):
            kind = type(test)
            made = hasattr(sys.modules[kind.__module__], "load_tests")
            if kind.__module__.startswith("tests.") and not made:
                name = "%s.%s" % (kind.__module__, kind.__qualname__)
                classes.setdefault(name, []).append(test.id())
                if getattr(kind, "LONG", False):
                    long.add(name)
            else:
                # It stands for a file that could not be read, or only its file
                # knows how to make it.
                here.addTest(test)
        here.run(result, debug)
        # At the end, a long one would run alone while processors have nothing to do.
        order = sorted(classes, key=lambda name: (name not in long, -len(classes[name])))
        failfast = getattr(result, "failfast", False)
        pool = concurrent.futures.ThreadPoolExecutor(JOBS)
        try:
            jobs = {pool.submit(run_class, classes[name], failfast): name for name in order}
            for job in concurrent.futures.as_completed(jobs):
                self.add(result, jobs[job], *job.result())
                if failfast and not result.wasSuccessful():
                    break
        finally:
            pool.shutdown(cancel_futures=True)  # Ctrl-C starts no more classes.
        return result

    def add(self, result, name, said, report):
        if report is None:
            result.errors.append((Name(name), "The process did not end well:\n" + said))
            report = {"run": 0}
        result.testsRun += report["run"]
        for kind in KINDS:
            rows = [(Name(test), text) for test, text in report.get(kind, [])]
            getattr(result, kind).extend(rows)
        names = report.get("unexpectedSuccesses", [])
        result.unexpectedSuccesses.extend(Name(test) for test in names)
        if getattr(result, "showAll", False):
            # What comes after it, such as the failures, is said once for all.
            for line in (result.separator1, result.separator2):
                said = said.split("\n" + line)[0]
            result.stream.writeln(said.rstrip())
        elif getattr(result, "dots", False):
            result.stream.writeln("%s: %d" % (name, report["run"]))


def main(path, option, ids):
    suite = unittest.defaultTestLoader.loadTestsFromNames(ids)
    runner = unittest.TextTestRunner(
        verbosity=2, failfast=option == "-f", warnings="default"
    )
    result = runner.run(suite)
    report = {kind: [(str(t), text) for t, text in getattr(result, kind)] for kind in KINDS}
    report["unexpectedSuccesses"] = [str(test) for test in result.unexpectedSuccesses]
    report["run"] = result.testsRun
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3:])
