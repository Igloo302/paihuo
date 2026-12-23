"""What happens to sessions when paihuo itself stops or restarts."""

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from tests.harness import http_json, write_state_dir


class RestartTest(unittest.TestCase):
    """Runs the real main() in a child process."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="paihuo-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        write_state_dir(self.dir)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]

    def boot(self):
        code = (
            "import paihuo; paihuo.PORT = %d; paihuo.WAIT_POLL_SEC = 0.05; "
            "paihuo.ISLAND = '/nonexistent/island'; paihuo.main()" % self.port
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            cwd=self.dir,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(self.end, proc)
        for _ in range(100):
            try:
                if http_json(self.port, "GET", "/health")[0] == 200:
                    return proc
            except OSError:
                time.sleep(0.05)
        self.fail("server did not start")

    @staticmethod
    def end(proc, sig=signal.SIGKILL):
        if proc.poll() is None:
            proc.send_signal(sig)
        return proc.wait(timeout=15)

    def call(self, method, path, body=None):
        with open(os.path.join(self.dir, "api-key.txt")) as fh:
            return http_json(self.port, method, path, body, fh.read().strip())

    def start(self, target):
        body = {"target": target, "text": "x"}
        return self.call("POST", "/start", body)[1]["sid"]

    def test_unfinished_sessions_do_not_stay_processing_after_a_crash(self):
        proc = self.boot()
        busy, idle = self.start("acp:hang"), self.start("acp:ok")
        job = self.start("cli:sleep")
        self.call("GET", "/wait?sid=%s&timeout=5" % idle)
        self.end(proc)
        self.boot()
        for sid in (busy, job):
            payload = self.call("GET", "/wait?sid=%s&timeout=2" % sid)[1]
            self.assertEqual(payload["activity"], "failed")
            found = self.call("GET", "/show?sid=%s&extract=result" % sid)[1]
            self.assertEqual(found["result"], "FAIL paihuo restarted")
        payload = self.call("GET", "/wait?sid=%s&timeout=2" % idle)[1]
        self.assertEqual(payload["activity"], "done")
        found = self.call("GET", "/show?sid=%s&extract=result" % idle)[1]
        self.assertEqual(found["result"], "ok 1")

    def test_sigterm_ends_the_agents_and_exits_cleanly(self):
        proc = self.boot()
        sids = [self.start("acp:hang"), self.start("cli:sleep")]
        self.assertEqual(self.end(proc, signal.SIGTERM), 0)
        with open(os.path.join(self.dir, "registry.json")) as fh:
            sessions = json.load(fh)["sessions"]
        for sid in sids:
            self.assertEqual(sessions[sid]["activity"], "failed")
            self.assertEqual(sessions[sid]["result"], "FAIL paihuo stopped")

    def test_a_second_instance_leaves_the_first_ones_sessions_alone(self):
        self.boot()
        sid = self.start("acp:hang")
        code = "import paihuo; paihuo.PORT = %d; paihuo.main()" % self.port
        second = subprocess.run(
            [sys.executable, "-c", code], cwd=self.dir, capture_output=True, timeout=15
        )
        self.assertNotEqual(second.returncode, 0)
        payload = self.call("GET", "/wait?sid=%s&timeout=1" % sid)[1]
        self.assertEqual(payload["activity"], "processing")


if __name__ == "__main__":
    unittest.main()
