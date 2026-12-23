"""The output of a CLI job is on disk, and in /show, while it still runs."""

import errno
import json
import os
import signal
import stat
import sys
import threading
import time
import unittest

from tests.harness import STUB_CLI, ServerCase


class CliProgressTest(ServerCase):
    def setUp(self):
        super().setUp()
        path = os.path.join(self.dir, "cli-targets.json")
        with open(path) as fh:
            targets = json.load(fh)
        for mode in (
            "two-parts",
            "with-child",
            "leave-child",
            "stubborn-child",
            "late-child",
        ):
            targets.append(
                {
                    "name": mode,
                    "cmd": sys.executable,
                    "args": [STUB_CLI, mode, "{prompt}"],
                    "extract": "last-line",
                }
            )
        targets.append(
            {
                "name": "no-such-binary",
                "cmd": "/nonexistent/cli",
                "args": [],
                "extract": "last-line",
            }
        )
        with open(path, "w") as fh:
            json.dump(targets, fh)
        self.gate = os.path.join(self.dir, "gate")

    def start_parts(self, before, after):
        """Start a command that writes `after` only once the gate is open."""
        parts = [self.gate, before.decode("latin-1"), after.decode("latin-1")]
        return self.start("cli:two-parts", text=json.dumps(parts))

    def open_gate(self):
        with open(self.gate, "w"):
            pass

    def until(self, func, message, limit=8):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            value = func()
            if value:
                return value
            time.sleep(0.02)
        self.fail(message)

    def first_output(self, sid):
        """The /show payload as soon as it has any item."""

        def shown():
            data = self.show(sid)
            return data if data["items"] else None

        return self.until(shown, "no output while the command was running")

    def activity(self, sid):
        rows = self.rows()[1]["sessions"]
        return [row["activity"] for row in rows if row["sid"] == sid][0]

    def read_log(self, sid, suffix):
        with open(os.path.join(self.dir, "logs", sid + suffix), "rb") as fh:
            return fh.read()

    def assert_gone(self, pid, limit=8):
        def gone():
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return False

        self.until(gone, "process %d is still running" % pid, limit)

    def assert_slots_free(self):
        self.until(lambda: not self.mod.CLI_LIVE, "the slot was not given back")

    def test_output_can_be_read_while_the_command_runs(self):
        sid = self.start_parts(b"first\nsecond\n", b"the end\n")
        data = self.first_output(sid)
        self.assertEqual([i["text"] for i in data["items"]], ["first", "second"])
        self.assertEqual(self.activity(sid), "processing")
        self.assertEqual(self.read_log(sid, ".stderr.log"), b"stub: warming up\n")
        self.open_gate()
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "the end")
        self.assertEqual(self.show(sid)["markdown"], "first\nsecond\nthe end\n")

    def test_logs_are_private_from_the_start(self):
        sid = self.start_parts(b"first\n", b"")
        self.first_output(sid)
        for suffix in (".md", ".stderr.log"):
            info = os.stat(os.path.join(self.dir, "logs", sid + suffix))
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o600, suffix)

    def test_a_half_written_character_does_not_break_show(self):
        char = "\u4f60".encode("utf-8")
        sid = self.start_parts(b"half " + char[:2], char[2:] + b" whole\n")
        self.assertEqual(self.first_output(sid)["items"][0]["text"], "half \ufffd")
        self.open_gate()
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.show(sid)["items"][0]["text"], "half \u4f60 whole")
        self.assertEqual(self.result(sid)["result"], "half \u4f60 whole")

    def test_a_half_written_result_line_is_not_a_result(self):
        sid = self.start_parts(b"RESULT: al", b"l good\n")
        self.first_output(sid)
        self.assertFalse(self.result(sid)["found"])
        self.open_gate()
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "all good")

    def test_invalid_utf8_is_replaced(self):
        self.open_gate()
        sid = self.start_parts(b"bad \xff\xfe bytes\n", b"tail \xc3\n")
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "tail \ufffd")
        self.assertEqual(self.show(sid)["items"][0]["text"], "bad \ufffd\ufffd bytes")

    def test_stop_ends_the_group_and_keeps_the_output(self):
        sid = self.start("cli:with-child")
        pid = int(self.first_output(sid)["items"][0]["text"])
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assert_gone(pid)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")
        self.assertEqual(self.show(sid)["items"], [{"text": str(pid)}])

    def test_a_stopped_session_ends_after_its_children(self):
        sid = self.start("cli:stubborn-child")
        pid = int(self.first_output(sid)["items"][0]["text"])
        self.addCleanup(self.kill_quietly, pid)
        args = ("POST", "/stop", {"sid": sid})
        stopper = threading.Thread(target=self.call, args=args)
        stopper.start()
        self.assertEqual(self.wait(sid), "done")
        self.assert_gone(pid, limit=0.5)
        stopper.join()

    def test_the_last_line_may_come_from_a_child(self):
        sid = self.start("cli:late-child")
        self.assertEqual(self.wait(sid), "done")
        entry = self.mod.load_registry()["sessions"][sid]
        self.assertEqual(entry["result"], "RESULT: from the child")

    def test_a_removed_stderr_log_does_not_fail_the_session(self):
        sid = self.start_parts(b"first\n", b"the end\n")
        self.first_output(sid)
        os.unlink(os.path.join(self.dir, "logs", sid + ".stderr.log"))
        self.open_gate()
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "the end")

    def test_the_result_is_found_even_if_the_end_was_not_recorded(self):
        sid = self.start_parts(b"RESULT: all good\n", b"")
        self.first_output(sid)
        real = self.mod.save_registry

        def full(_data):
            raise OSError(errno.ENOSPC, "No space left on device")

        self.mod.save_registry = full
        self.open_gate()
        self.assert_slots_free()
        self.mod.save_registry = real
        self.assertEqual(self.result(sid)["result"], "all good")

    def test_a_timeout_ends_the_group_and_keeps_the_output(self):
        self.mod.CLI_TURN_HARD_SEC = 1.5
        sid = self.start("cli:with-child")
        self.assertEqual(self.wait(sid), "failed")
        self.assertEqual(self.result(sid)["result"], "FAIL timeout after 1.5s")
        self.assert_gone(int(self.show(sid)["items"][0]["text"]))
        self.assert_slots_free()

    def test_a_child_left_behind_does_not_hold_the_session(self):
        sid = self.start("cli:leave-child")
        self.assertEqual(self.wait(sid, timeout=8), "done")
        pid = int(self.show(sid)["items"][0]["text"])
        self.addCleanup(self.kill_quietly, pid)
        self.assertEqual(self.result(sid)["result"], "parent done")
        os.kill(pid, 0)
        self.assert_slots_free()

    @staticmethod
    def kill_quietly(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def test_a_command_that_cannot_start_leaves_the_reason_in_the_log(self):
        sid = self.start("cli:no-such-binary")
        self.assertEqual(self.wait(sid), "failed")
        self.assertIn("FAIL cannot start: ", self.result(sid)["result"])
        self.assertIn(b"/nonexistent/cli", self.read_log(sid, ".stderr.log"))
        self.assertEqual(self.show(sid)["items"], [])
        self.assert_slots_free()

    def test_a_log_that_cannot_be_opened_fails_the_session(self):
        real = self.mod.open_private
        for suffix in (".md", ".stderr.log"):

            def full(path, flags, suffix=suffix):
                if path.endswith(suffix):
                    raise OSError(errno.ENOSPC, "No space left on device")
                return real(path, flags)

            self.mod.open_private = full
            sid = self.start("cli:echo")
            self.assertEqual(self.wait(sid), "failed", suffix)
            self.assertIn("No space left on device", self.result(sid)["result"])
            self.assertEqual(self.show(sid)["items"], [], suffix)
            self.assert_slots_free()

    def test_a_job_stopped_before_its_process_starts_never_runs(self):
        real = self.mod.open_private
        opening, resume = threading.Event(), threading.Event()

        def slow(path, flags):
            if path.endswith(".md"):
                opening.set()
                resume.wait(5)
            return real(path, flags)

        self.mod.open_private = slow
        sid = self.start("cli:echo")
        self.assertTrue(opening.wait(5))
        job = self.mod.CLI_LIVE[sid]
        stopper = threading.Thread(
            target=self.call, args=("POST", "/stop", {"sid": sid})
        )
        stopper.start()
        self.until(lambda: job["stopped"], "/stop did not reach the job")
        resume.set()
        stopper.join()
        self.assertIsNone(job["proc"])
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")
        self.assertEqual(self.show(sid)["items"], [])


if __name__ == "__main__":
    unittest.main()
