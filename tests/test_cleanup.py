"""PAIHUO_KEEP_DAYS: removing old finished sessions. File times are set, not waited for."""

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from tests.harness import ServerCase, free_port, http_json, write_state_dir

DAY = 86400
KEEP = 3
OLD = 10


class Store(object):
    """Writes registry entries and logs of a given age into self.dir."""

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def registry(self):
        with open(self.path("registry.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def write_registry(self, data):
        with open(self.path("registry.json"), "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def edit_registry(self, sid, entry, run=None):
        data = {"runs": {}, "sessions": {}}
        if os.path.exists(self.path("registry.json")):
            data = self.registry()
        data["sessions"][sid] = entry
        if run:
            data["runs"].setdefault(run, []).append({"sid": sid, "at": entry["at"]})
        self.write_registry(data)

    def write_file(self, path, days, text="old text\n"):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        self.age(path, days)

    @staticmethod
    def age(path, days):
        when = time.time() - days * DAY
        os.utime(path, (when, when))

    def logs(self, sid):
        return [self.path("logs", sid + end) for end in (".md", ".stderr.log")]

    def add(self, sid, days=OLD, md=OLD, err=OLD, run=None, **fields):
        """A finished session; md and err are the ages of its logs, None for no file."""
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * DAY))
        entry = {
            "target": sid[:3] + ":mock",
            "kind": sid[:3],
            "run": run,
            "at": at,
            "activity": "done",
            "result": "fine",
            "settled": True,
            "expired": True,
        }
        self.edit_registry(sid, dict(entry, **fields), run)
        for path, age in zip(self.logs(sid), (md, err)):
            if age is not None:
                self.write_file(path, age)

    def assertRemoved(self, sid):
        self.assertNotIn(sid, self.registry()["sessions"])
        for path in self.logs(sid):
            self.assertFalse(os.path.lexists(path), path)

    def assertKept(self, sid):
        self.assertIn(sid, self.registry()["sessions"])
        for path in self.logs(sid):
            self.assertTrue(os.path.exists(path), path)


class CleanupTest(Store, ServerCase):
    """One pass at a time, on a private copy of the module."""

    def clean(self):
        """Run one pass next to a session that has to go; return stderr."""
        self.add("cli-control")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.mod.remove_old_sessions(KEEP)
        self.assertRemoved("cli-control")
        return err.getvalue()

    def test_age_is_the_latest_of_the_start_and_both_logs(self):
        self.add("acp-long-running", md=1)
        self.add("acp-late-stderr", err=1)
        self.add("cli-new-start", days=1)
        self.add("cli-just-inside", days=OLD, md=KEEP - 0.01)
        self.add("cli-just-outside", days=OLD, md=KEEP + 0.01)
        self.add("cli-no-logs", md=None, err=None)
        self.clean()
        for sid in ("acp-long-running", "acp-late-stderr", "cli-new-start"):
            self.assertKept(sid)
        self.assertKept("cli-just-inside")
        self.assertRemoved("cli-just-outside")
        self.assertRemoved("cli-no-logs")

    def test_an_unreadable_start_time_counts_as_unknown_not_old(self):
        for n, at in enumerate((None, 5, "", "yesterday")):
            self.add("cli-odd-%d" % n, at=at)
        self.clean()
        for n in range(4):
            self.assertKept("cli-odd-%d" % n)

    def test_live_and_unexpired_sessions_stay(self):
        live = self.start("ok")
        self.wait(live)
        job = self.start("cli:sleep")
        for sid in (live, job):
            self.add(sid)
            self.assertTrue(self.registry()["sessions"][sid]["expired"])
        self.add("acp-unexpired", expired=False)
        self.add("cli-no-flag", expired=None)
        self.clean()
        for sid in (live, job, "acp-unexpired", "cli-no-flag"):
            self.assertKept(sid)

    def test_island_entries_and_foreign_files_stay(self):
        self.add("0f1e2d3c-island", kind=None, target="claude", run="mixed")
        self.add("acp-from-island", kind=None, target="claude")
        foreign = [
            self.path("logs", name)
            for name in ("acp-orphan.stderr.log", "cli-control.md.bak", "notes.txt")
        ]
        for path in foreign:
            self.write_file(path, OLD)
        self.clean()
        self.assertKept("0f1e2d3c-island")
        self.assertKept("acp-from-island")
        for path in foreign:
            self.assertTrue(os.path.exists(path), path)

    def test_a_run_loses_the_removed_sids_and_goes_when_empty(self):
        self.add("cli-gone", run="mixed")
        self.add("cli-stays", days=1, run="mixed")
        self.add("cli-alone", run="finished")
        data = self.registry()
        data["runs"]["plain"] = ["cli-alone", "cli-stays", ["odd"], None]
        data["runs"]["was-empty"] = []
        data["runs"]["broken"] = "cli-alone"
        self.write_registry(data)
        self.clean()
        runs = self.registry()["runs"]
        self.assertEqual([item["sid"] for item in runs.pop("mixed")], ["cli-stays"])
        self.assertEqual(
            runs,
            {
                "plain": ["cli-stays", ["odd"], None],
                "was-empty": [],
                "broken": "cli-alone",
            },
        )

    def test_a_strange_sid_never_reaches_a_file(self):
        os.mkdir(self.path("logs", "acp-"))
        victims = [self.path("victim"), self.path("logs", "victim")]
        for base in victims:
            self.write_file(base + ".md", OLD)
            self.write_file(base + ".stderr.log", OLD)
        strange = [
            "../victim",
            "acp-/../../victim",
            "acp-/../victim",
            self.path("victim"),
            "victim",
            "..",
            "acp-..",
            "",
            "acp-\0",
            "cli-CONTROL",
            "cli-control\n",
        ]
        at = "2020-01-01T00:00:00Z"
        for sid in strange:
            entry = {"target": "acp:mock", "kind": "acp", "at": at, "expired": True}
            self.edit_registry(sid, entry)
        self.assertEqual(self.clean(), "")
        for base in victims:
            self.assertTrue(os.path.exists(base + ".md"), base)
            self.assertTrue(os.path.exists(base + ".stderr.log"), base)
        self.assertEqual(sorted(self.registry()["sessions"]), sorted(strange))

    def test_a_linked_log_is_unlinked_not_followed(self):
        self.add("acp-linked", md=None)
        target = self.path("elsewhere.md")
        self.write_file(target, 0)
        link = self.logs("acp-linked")[0]
        os.symlink(target, link)
        when = time.time() - OLD * DAY
        os.utime(link, (when, when), follow_symlinks=False)
        self.clean()
        self.assertRemoved("acp-linked")
        self.assertTrue(os.path.exists(target))

    def test_an_undeletable_log_keeps_its_entry_and_stops_nothing_else(self):
        self.add("acp-stuck", md=None)
        stuck = self.logs("acp-stuck")[0]
        os.mkdir(stuck)
        self.age(stuck, OLD)
        said = self.clean()
        self.assertIn(stuck, said)
        self.assertEqual(said.count("\n"), 1, said)
        self.assertIn("acp-stuck", self.registry()["sessions"])
        os.rmdir(stuck)
        self.assertEqual(self.clean(), "")
        self.assertRemoved("acp-stuck")

    def test_the_next_pass_finishes_one_that_was_cut_off(self):
        self.add("acp-half", run="half")
        real = self.mod.save_registry

        def full(_data):
            raise OSError("disk full")

        self.mod.save_registry = full
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.mod.remove_old_sessions(KEEP)
        self.mod.save_registry = real
        self.assertIn("disk full", err.getvalue())
        self.assertIn("acp-half", self.registry()["sessions"])
        self.assertEqual([p for p in self.logs("acp-half") if os.path.exists(p)], [])
        self.clean()
        self.assertRemoved("acp-half")
        self.assertEqual(self.registry()["runs"], {})

    def test_the_registry_is_not_rewritten_without_need(self):
        self.add("cli-new", days=1)
        self.clean()
        self.age(self.path("registry.json"), 1)
        before = os.stat(self.path("registry.json"))
        self.mod.remove_old_sessions(KEEP)
        after = os.stat(self.path("registry.json"))
        self.assertEqual(
            (before.st_ino, before.st_mtime), (after.st_ino, after.st_mtime)
        )

    def test_a_request_during_a_pass_gets_404(self):
        """The session goes after the request was accepted."""
        real = self.mod.local_sid_error
        paths = ("/show?sid=%s", "/show?sid=%s&extract=result", "/wait?sid=%s")
        for n, path in enumerate(paths):
            sid = "cli-old-%d" % n
            self.add(sid)

            def accept(asked):
                answer = real(asked)
                self.mod.local_sid_error = real
                self.mod.remove_old_sessions(KEEP)
                return answer

            self.mod.local_sid_error = accept
            status, payload = self.call("GET", path % sid)
            self.assertEqual((status, payload["error"]), (404, "sid not found"), path)
            self.assertRemoved(sid)

    def test_a_log_may_go_while_it_is_shown(self):
        self.add("cli-old")
        real = self.mod.acp_log_path

        def path(sid):
            self.mod.acp_log_path = real
            self.mod.remove_old_sessions(KEEP)
            return real(sid)

        self.mod.acp_log_path = path
        self.assertEqual(self.show("cli-old")["items"], [])
        self.assertRemoved("cli-old")

    def reaper_passes(self, keep_days, hours):
        """Run the reaper loop on a fake clock; return when it cleaned up."""

        class Over(Exception):
            pass

        class Clock(object):
            now = 1000.0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds
                if self.now > 1000 + hours * 3600:
                    raise Over()

        clock, passes = Clock(), []

        def record(days):
            passes.append((days, clock.now - 1000))
            raise OSError("one bad pass")

        real = self.mod.time
        self.mod.time, self.mod.remove_old_sessions = clock, record
        try:
            with self.assertRaises(Over):
                self.mod.acp_reaper_loop(keep_days)
        finally:
            self.mod.time = real
        return passes

    def test_the_reaper_cleans_up_about_once_an_hour(self):
        passes = self.reaper_passes(KEEP, hours=3.5)
        self.assertEqual([days for days, _when in passes], [KEEP] * 3)
        for hour, (_days, when) in enumerate(passes, 1):
            self.assertAlmostEqual(when, hour * 3600, delta=120)

    def test_the_reaper_never_cleans_up_by_default(self):
        self.assertEqual(self.reaper_passes(0, hours=30), [])


class StartTest(Store, unittest.TestCase):
    """Runs the real main() in a child process."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="paihuo-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        write_state_dir(self.dir)
        os.mkdir(self.path("logs"))
        self.port = free_port()

    def boot(self, keep_days, extra=""):
        code = (
            "import paihuo; paihuo.PORT = %d; paihuo.WAIT_POLL_SEC = 0.05; "
            "paihuo.ISLAND = '/nonexistent/island'; %spaihuo.main()"
            % (self.port, extra)
        )
        env = {k: v for k, v in os.environ.items() if k != "PAIHUO_KEEP_DAYS"}
        if keep_days is not None:
            env["PAIHUO_KEEP_DAYS"] = keep_days
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            cwd=self.dir,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(self.end, proc, signal.SIGKILL)
        for _ in range(200):
            if proc.poll() is not None:
                break
            try:
                if http_json(self.port, "GET", "/health")[0] == 200:
                    break
            except OSError:
                time.sleep(0.05)
        return proc

    @staticmethod
    def end(proc, sig=signal.SIGTERM):
        if proc.poll() is None:
            proc.send_signal(sig)
        err = b"" if proc.stderr.closed else proc.communicate(timeout=15)[1]
        return proc.returncode, err.decode("utf-8")

    def call(self, path):
        with open(self.path("api-key.txt")) as fh:
            return http_json(self.port, "GET", path, None, fh.read().strip())

    def test_old_sessions_are_gone_once_it_answers(self):
        self.add("acp-old", run="batch")
        self.add("cli-old", run="batch", archived=True)
        self.add("cli-new", days=1)
        # Never settled, because the previous paihuo was killed.
        self.add("acp-crashed", expired=False, activity="processing")
        proc = self.boot(str(KEEP))
        self.assertIsNone(proc.poll())
        payload = self.call("/sessions")[1]
        rows = json.loads(payload["stdout"])["sessions"]
        self.assertEqual([row["sid"] for row in rows], ["cli-new"])
        self.assertEqual(self.call("/show?sid=acp-old")[0], 404)
        self.assertEqual(self.call("/wait?run=batch&timeout=1")[0], 404)
        for sid in ("acp-old", "cli-old", "acp-crashed"):
            self.assertRemoved(sid)
        self.assertKept("cli-new")

    def test_the_hourly_pass_runs_in_the_real_program(self):
        code = "paihuo.CLEANUP_EVERY_SEC = 0; paihuo.REAP_EVERY_SEC = 0.1; "
        proc = self.boot(str(KEEP), code)
        self.assertIsNone(proc.poll())
        self.add("acp-old")
        for _ in range(100):
            # Its entry goes first and then its log.
            gone = "acp-old" not in self.registry()["sessions"]
            if gone and not os.path.lexists(self.path("logs", "acp-old.md")):
                break
            time.sleep(0.05)
        self.assertRemoved("acp-old")

    def test_nothing_is_removed_unless_asked(self):
        for keep_days in (None, "", "0"):
            with self.subTest(keep_days=keep_days):
                self.add("acp-old", days=4000, md=4000, err=4000, run="batch")
                before = self.registry()
                code, _err = self.end(self.boot(keep_days))
                self.assertEqual(code, 0)
                self.assertKept("acp-old")
                self.assertEqual(self.registry(), before)

    def test_a_bad_value_stops_the_start_with_one_line(self):
        self.add("acp-old")
        before = self.registry()
        for value in ("abc", "-1", "1.5", "3d", " ", "\u0663", "1\n2", "9" * 10, "9" * 400):
            with self.subTest(value=value):
                proc = self.boot(value)
                self.assertIsNotNone(proc.poll(), "it started")
                code, err = self.end(proc)
                self.assertEqual(code, 1)
                self.assertIn("PAIHUO_KEEP_DAYS", err)
                self.assertEqual(len(err.splitlines()), 1, err)
        self.assertEqual(self.registry(), before)
        self.assertKept("acp-old")


if __name__ == "__main__":
    unittest.main()
