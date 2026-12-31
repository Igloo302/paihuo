"""What happens to sessions when paihuo itself stops or restarts."""

import http.client
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from tests import outside
from tests.harness import STUB_CLI, free_port, http_json, write_state_dir


class RestartTest(unittest.TestCase):
    """Runs the real main() in a child process."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="paihuo-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        write_state_dir(self.dir)
        self.port = free_port()

    def boot(self, sigint="default_int_handler", stderr=subprocess.DEVNULL, **limits):
        """`limits` are other values for constants of paihuo.py."""
        code = (
            # nohup and a shell with "&" start the tests with these ignored.
            "import signal; signal.signal(signal.SIGHUP, signal.SIG_DFL); "
            "signal.signal(signal.SIGINT, signal.%s); "
            "import paihuo; paihuo.PORT = %d; paihuo.WAIT_POLL_SEC = 0.05; "
            "paihuo.ISLAND = '/nonexistent/island'; vars(paihuo).update(%r); paihuo.main()" % (sigint, self.port, limits)
        )
        command, env = [sys.executable, "-c", code], None
        if outside.command():
            command = outside.as_started("SIG_IGN" if sigint == "SIG_IGN" else "SIG_DFL")
            env = dict(os.environ, HOME=self.dir, PAIHUO_PORT=str(self.port))
        proc = subprocess.Popen(
            command, cwd=self.dir, env=env, stdout=subprocess.DEVNULL, stderr=stderr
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

    def shown(self, sid):
        payload = self.call("GET", "/show?sid=" + sid)[1]
        return json.loads(payload["stdout"])["items"]

    def test_a_half_written_result_is_not_a_result_after_a_crash(self):
        target = {"name": "half", "cmd": sys.executable, "extract": "last-line"}
        target["args"] = [STUB_CLI, "scripted", "{prompt}"]
        with open(os.path.join(self.dir, "cli-targets.json"), "w") as fh:
            json.dump([target], fh)
        proc = self.boot()
        text = json.dumps({"out": "RESULT: al", "sleep": 4, "code": 0})
        body = {"target": "cli:half", "text": text}
        sid = self.call("POST", "/start", body)[1]["sid"]
        for _ in range(100):
            if self.shown(sid):
                break
            time.sleep(0.05)
        self.end(proc)
        self.boot()
        found = self.call("GET", "/show?sid=%s&extract=result" % sid)[1]
        self.assertEqual(found["result"], "FAIL paihuo restarted")
        self.assertEqual(self.shown(sid), [{"text": "RESULT: al"}])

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

    def test_it_goes_on_although_stderr_takes_no_more_lines(self):
        """The service writes them to a file, and the disk of that may be full."""
        reader, writer = os.pipe()
        try:
            proc = self.boot(stderr=writer)
        finally:
            os.close(writer)
            os.close(reader)
        self.assertEqual(self.call("GET", "/health")[0], 200)
        self.assertEqual(self.call("GET", "/none")[0], 404)
        sid = self.start("cli:echo")
        self.assertEqual(self.call("GET", "/wait?sid=%s&timeout=10" % sid)[1]["activity"], "done")
        self.assertEqual(self.end(proc, signal.SIGTERM), 0)

    def details(self, sid):
        payload = self.call("GET", "/wait?sid=%s&timeout=5" % sid)[1]
        return payload["duration_sec"], payload["process_exit_code"]

    def test_the_time_and_the_exit_code_survive_a_restart(self):
        proc = self.boot()
        sids = [self.start(name) for name in ("cli:fail", "acp:ok", "acp:crash-in-turn")]
        before = [self.details(sid) for sid in sids]
        self.assertEqual([code for _duration, code in before], [4, None, 5])
        self.assertNotIn(None, [duration for duration, _code in before])
        second = self.start("acp:slow-second")
        self.details(second)
        cut_off = [second, self.start("acp:hang"), self.start("cli:sleep")]
        self.call("POST", "/send", {"sid": second, "text": "x"})
        self.end(proc)
        self.boot()
        self.assertEqual([self.details(sid) for sid in sids], before)
        self.assertEqual([self.details(sid) for sid in cut_off], [(None, None)] * 3)

    @staticmethod
    def children(pid):
        """The agents: on Linux the TypeScript version also has the program flock there for a moment."""
        rows = subprocess.check_output(["ps", "-axww", "-o", "pid=,ppid=,command="], text=True)
        found = [row.split(None, 2) for row in rows.splitlines()]
        return [int(child) for child, parent, *command in found if int(parent) == pid and "stub_" in str(command)]

    def test_a_signal_ends_the_agents_and_paihuo_exits_cleanly(self):
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            with self.subTest(signum):
                # One of the agents does not listen. Once it gets as long as it does for a user.
                self.check_exit(signum, **({} if signum == signal.SIGTERM else {"ACP_CANCEL_WAIT_SEC": 0.5}))

    def test_a_signal_is_not_lost_while_a_request_comes_in(self):
        """Python drops an exception that is raised where an object is cleaned up."""
        code = (
            "import os, paihuo, signal, socketserver, weakref\n"
            "paihuo.PORT = %d\n"
            "paihuo.ISLAND = '/nonexistent/island'\n"
            "accept = socketserver.ThreadingMixIn.process_request\n"
            "class Thing: pass\n"
            "def process_request(self, request, address):\n"
            "    thing = Thing()\n"
            "    end = lambda _: os.kill(os.getpid(), signal.SIGTERM)\n"
            "    ref = weakref.ref(thing, end)\n"
            "    del thing\n"
            "    accept(self, request, address)\n"
            "socketserver.ThreadingMixIn.process_request = process_request\n"
            "paihuo.main()\n" % self.port
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code], cwd=self.dir, stderr=subprocess.DEVNULL
        )
        self.addCleanup(self.end, proc)
        for _ in range(200):
            try:
                http_json(self.port, "GET", "/health")
                break
            except (OSError, http.client.HTTPException):  # Its end may cut the answer off.
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
        self.assertEqual(proc.wait(timeout=15), 0)

    def test_the_end_does_not_go_through_the_one_of_python(self):
        """There, Python 3.9 can crash if a request is just starting a thread."""
        code = (
            "import atexit, os, paihuo, signal, threading\n"
            "paihuo.PORT = %d\n"
            "paihuo.ISLAND = '/nonexistent/island'\n"
            "atexit.register(print, 'the end of Python')\n"
            "print('ready', flush=True)\n"
            "end = threading.Timer(0.2, os.kill, (os.getpid(), signal.SIGTERM))\n"
            "serve = paihuo.Server.serve_forever\n"
            "paihuo.Server.serve_forever = lambda self: (end.start(), serve(self))\n"
            "paihuo.main()\n" % self.port
        )
        done = subprocess.run(
            [sys.executable, "-c", code],
            cwd=self.dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=30,
        )
        self.assertEqual((done.returncode, done.stdout), (0, "ready\n"), done.stderr)
        self.assertIn("paihuo listening on", done.stderr)

    def check_exit(self, signum, **limits):
        proc = self.boot(**limits)
        # Neither of them ends by itself when paihuo goes away.
        sids = [self.start("acp:deaf"), self.start("cli:sleep")]
        deadline = time.monotonic() + 15
        agents = self.children(proc.pid)
        while len(agents) < 2 and time.monotonic() < deadline:  # /start answers before they run.
            time.sleep(0.05)
            agents = self.children(proc.pid)
        self.assertEqual(len(agents), 2)
        self.assertEqual(self.end(proc, signum), 0)
        for pid in agents:
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        with open(os.path.join(self.dir, "registry.json")) as fh:
            sessions = json.load(fh)["sessions"]
        for sid in sids:
            self.assertEqual(sessions[sid]["activity"], "failed")
            self.assertEqual(sessions[sid]["result"], "FAIL paihuo stopped")
            self.assertIsNotNone(sessions[sid]["duration_sec"])
        codes = [sessions[sid]["process_exit_code"] for sid in sids]
        self.assertEqual(codes, [None, -signal.SIGTERM])

    def test_a_second_instance_leaves_the_first_ones_sessions_alone(self):
        self.boot()
        busy, idle = self.start("acp:hang"), self.start("acp:ok")
        self.call("GET", "/wait?sid=%s&timeout=5" % idle)
        code = "import paihuo; paihuo.PORT = %d; paihuo.main()"
        for port in (self.port, free_port()):
            second = subprocess.run(
                [sys.executable, "-c", code % port],
                cwd=self.dir,
                stderr=subprocess.PIPE,
                timeout=15,
            )
            self.assertEqual(second.returncode, 1)
            line = "another paihuo is already running in %s\n" % self.dir
            self.assertEqual(second.stderr.decode(), line)
        payload = self.call("GET", "/wait?sid=%s&timeout=1" % busy)[1]
        self.assertEqual(payload["activity"], "processing")
        status, payload = self.call("POST", "/send", {"sid": idle, "text": "x"})
        self.assertEqual(status, 200, payload)


if __name__ == "__main__":
    unittest.main()
