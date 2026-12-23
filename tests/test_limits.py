"""The per-target time limit and the port setting."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from tests.harness import ServerCase, free_port, http_json, write_state_dir

BAD_TIMEOUTS = (0, -1, 86401, 1.5, 60.0, "60", "", True, [60], {})
BAD_PORTS = ("0", "65536", "-1", "80.5", "abc", "", " 9000", "9000\n9001", "99999999999")


class TimeoutTest(ServerCase):
    def configure(self, target, **fields):
        kind, name = target.split(":")
        path = os.path.join(self.dir, kind + "-targets.json")
        with open(path) as fh:
            entries = json.load(fh)
        entries = [dict(e, **fields) if e["name"] == name else e for e in entries]
        with open(path, "w") as fh:
            json.dump(entries, fh)

    def outcome(self, target, **extra):
        sid = self.start(target, **extra)
        return self.wait(sid), self.result(sid)["result"]

    def limits(self, target):
        """The limit of each configured target with this name: one or none."""
        kind, name = target.split(":")
        entries = getattr(self.mod, "load_%s_targets" % kind)()
        return [e["timeout"] for e in entries if e["name"] == name]

    def test_a_cli_target_can_have_a_shorter_limit(self):
        self.configure("cli:sleep", timeout=1)
        self.assertEqual(
            self.outcome("cli:sleep"), ("failed", "FAIL timeout after 1s")
        )

    def test_a_cli_target_can_have_a_longer_limit(self):
        self.mod.CLI_TURN_HARD_SEC = 0.2
        code = "import time; time.sleep(0.6); print('late')"
        self.configure("cli:echo", args=["-c", code], timeout=20)
        self.assertEqual(self.outcome("cli:echo"), ("done", "late"))

    def test_an_acp_target_can_have_a_shorter_limit(self):
        self.configure("acp:hang", timeout=1)
        self.assertEqual(
            self.outcome("acp:hang"),
            ("failed", "FAIL acp turn hard timeout after 1s"),
        )

    def test_an_acp_target_can_have_a_longer_limit(self):
        self.mod.ACP_TURN_HARD_SEC = 0.2
        self.configure("acp:quiet-tool", timeout=20)
        self.assertEqual(
            self.outcome("acp:quiet-tool"), ("waiting_for_input", "built")
        )

    def test_the_default_and_the_range(self):
        for target in ("acp:ok", "cli:echo"):
            self.assertEqual(self.limits(target), [600], target)
            for value, limit in ((1, 1), (86400, 86400), (None, 600)):
                self.configure(target, timeout=value)
                self.assertEqual(self.limits(target), [limit], (target, value))

    def test_an_entry_with_a_bad_timeout_is_skipped(self):
        for target, other in (("acp:ok", "acp:mock"), ("cli:echo", "cli:json")):
            for value in BAD_TIMEOUTS:
                self.configure(target, timeout=value)
                ids = [t["id"] for t in self.rows("/targets")[1]["targets"]]
                self.assertNotIn(target, ids, value)
                self.assertIn(other, ids, value)
            body = {"target": target, "text": "x"}
            self.assertEqual(self.call("POST", "/start", body)[0], 400, target)

    def test_a_long_limit_does_not_change_the_silence_rule(self):
        self.mod.ACP_TURN_SILENCE_SEC = 0.6
        self.configure("acp:quiet", timeout=86400)
        activity, result = self.outcome("acp:quiet")
        self.assertEqual(activity, "failed")
        self.assertIn("silence timeout", result)

    def test_a_short_limit_also_covers_a_blocked_write(self):
        self.configure("acp:deaf", timeout=1)
        activity, result = self.outcome("acp:deaf", text="x" * 300000)
        self.assertEqual(activity, "failed")
        self.assertIn("not reading", result)

    def test_a_turn_longer_than_the_idle_limit_is_not_reaped(self):
        self.mod.ACP_IDLE_TTL_SEC = 0
        self.configure("acp:hang", timeout=86400)
        sid = self.start("acp:hang")
        self.mod.reap_acp_idle()
        self.assertEqual(self.mod.ACP_LIVE[sid].activity, "processing")

    def test_a_long_limit_does_not_keep_a_stopped_job(self):
        helper = "[sys.executable, '-c', 'import time; time.sleep(8)']"
        code = (
            "import subprocess, sys, time; "
            "subprocess.Popen(%s, start_new_session=True); "
            "print('up', flush=True); time.sleep(20)" % helper
        )
        self.configure("cli:echo", args=["-c", code], timeout=86400)
        sid = self.start("cli:echo")
        while not self.show(sid)["items"]:
            time.sleep(0.02)
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertEqual(self.wait(sid, timeout=2), "done")
        self.assertEqual(self.mod.CLI_LIVE, {})

    def test_a_long_limit_does_not_delay_the_shutdown(self):
        for target in ("acp:hang", "cli:sleep"):
            self.configure(target, timeout=86400)
        sids = [self.start("acp:hang"), self.start("cli:sleep")]
        began = time.monotonic()
        self.mod.stop_all("paihuo stopped")
        self.assertLess(time.monotonic() - began, 8)
        for sid in sids:
            self.assertEqual(self.wait(sid), "failed")
            self.assertEqual(self.result(sid)["result"], "FAIL paihuo stopped")


class PortTest(unittest.TestCase):
    """Runs the real main() in a child process, never on the default port."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="paihuo-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        write_state_dir(self.dir)

    def boot(self, value):
        """Start with PAIHUO_PORT=value. Returns (process, first stderr line)."""
        code = (
            "import paihuo; paihuo.PORT = %d; "
            "paihuo.ISLAND = '/nonexistent/island'; paihuo.main()" % free_port()
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            cwd=self.dir,
            env=dict(os.environ, PAIHUO_PORT=value),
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

    def test_the_port_comes_from_the_environment(self):
        port = free_port()
        _proc, line = self.boot(str(port))
        self.assertEqual(line, "paihuo listening on http://127.0.0.1:%d\n" % port)
        self.assertEqual(http_json(port, "GET", "/health")[0], 200)

    def test_a_port_in_use_stops_the_start_with_one_line(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            port = sock.getsockname()[1]
            proc, line = self.boot(str(port))
            self.assertIn("cannot listen on 127.0.0.1:%d: " % port, line)
            self.assertEqual(proc.stderr.read(), "")
            self.assertEqual(proc.wait(timeout=15), 1)

    def test_a_bad_port_stops_the_start_with_one_line(self):
        for value in BAD_PORTS:
            proc, line = self.boot(value)
            self.assertIn("PAIHUO_PORT must be", line, repr(value))
            self.assertIn(repr(value), line)
            self.assertEqual(proc.stderr.read(), "", repr(value))
            self.assertEqual(proc.wait(timeout=15), 1, repr(value))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "registry.json")))


if __name__ == "__main__":
    unittest.main()
