"""/open: the conversation of a CLI session goes on in the app of its agent.

Only stubs: nothing here may ever start a real app or follow a real link.
"""

import errno
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests import test_restart  # Not its class: that would run here too.
from tests.harness import ROOT, A2aCase, ServerCase, is_running
from tests.test_cli_sessions import STAYS, Memory, SessionCase, memory_targets
from tests.test_nodes import Later, NodeCase, said

STUB_OPEN = os.path.join(ROOT, "tests", "stub_open.py")
DONE = {"exit_code": 0, "stdout": "", "stderr": ""}
OPENED = "opened in the app of the agent: go on there"
BUSY = "cli turn in progress"


def open_targets(state):
    """The two targets that remember, each with the stub as its `open`."""
    opener = [sys.executable, STUB_OPEN, state, "{id}"]
    return [dict(row, open=opener) for row in memory_targets(state)]


class Opens(Memory):
    def repair(self):
        closed = dict(memory_targets(self.memory)[0], name="closed")
        self.write_targets(self.others + open_targets(self.memory) + [closed])

    def how(self, word):
        with open(os.path.join(self.memory, "open-how"), "w") as fh:
            fh.write(word)

    def opened(self):
        """Every call of the stub that opens the app."""
        try:
            with open(os.path.join(self.memory, "opened.log")) as fh:
                return [json.loads(line) for line in fh]
        except FileNotFoundError:
            return []

    def left(self):
        """The process that the stub left behind, once it says so."""
        try:
            with open(os.path.join(self.memory, "left.pid")) as fh:
                return int(fh.read() or 0)
        except FileNotFoundError:
            return 0

    def open(self, sid):
        return self.call("POST", "/open", {"sid": sid})


class OpenTest(Opens, SessionCase):
    def meanwhile(self, name, func):
        """What func() returns when the bridge has come to its function `name`."""
        real, got = getattr(self.mod, name), []

        def run(*args, **options):
            got.append(func())
            return real(*args, **options)

        setattr(self.mod, name, run)
        return got

    def test_it_opens_the_conversation_by_the_id_of_the_agent(self):
        folder = os.path.join(self.dir, "workspace", "app")
        os.makedirs(folder)
        self.mod.FOLDER_ROOTS = [self.dir]
        for name in ("ours", "theirs"):
            with self.subTest(name):
                sid = self.first(name, folder=folder)
                before = self.kept(sid)[1:]
                self.assertEqual(self.open(sid), (200, DONE))
                call = self.opened()[-1]
                self.assertEqual(call["cwd"], folder)
                # The first line of the agent says which conversation it is.
                said_first = json.loads(self.raw(sid).splitlines()[0])
                self.assertEqual(call["id"], said_first["thread_id"])
                self.assertEqual(self.send(sid, "two"), (410, {"error": OPENED}))
                self.assertEqual(self.kept(sid)[1:], before)
                self.assertEqual(self.open(sid), (200, DONE))  # It may be asked again.
                self.assertEqual(self.opened()[-1], call)

    def test_after_it_stop_does_not_promise_that_send_goes_on(self):
        sid = self.first()
        self.assertEqual(self.stop(sid)["note"], STAYS)
        self.open(sid)
        self.assertNotIn("note", self.stop(sid))

    def test_a_failure_says_why_and_leaves_the_session_as_it_was(self):
        sid = self.first()
        before = self.kept(sid)
        self.how("fail")
        status, payload = self.open(sid)
        self.assertEqual((status, payload["exit_code"]), (200, 1), payload)
        own = self.opened()[-1]["id"]
        said_why = "No conversation found\nwith session ID: %s\n" % own
        self.assertEqual((payload["stdout"], payload["stderr"]), ("", said_why))
        self.assertEqual(self.kept(sid), before)
        self.assertEqual(self.turn(sid, "two"), "2 turns")
        # But what is open in the app stays there if a second try fails.
        self.how("")
        self.assertEqual(self.open(sid), (200, DONE))
        self.how("fail")
        self.assertEqual(self.open(sid)[1]["exit_code"], 1)
        self.assertEqual(self.send(sid, "three"), (410, {"error": OPENED}))

    def test_a_failure_without_a_word_tells_the_exit_code(self):
        opener = [sys.executable, "-c", "print(); raise SystemExit(3)", "{id}"]
        self.write_targets([dict(memory_targets(self.memory)[0], open=opener)])
        why = "`open` ended with exit code 3 and said nothing"
        failed = {"exit_code": 3, "stdout": "", "stderr": why}
        self.assertEqual(self.open(self.first()), (200, failed))

    def test_a_command_that_is_not_there(self):
        """As the one of the example for codex, on a computer that is no Mac."""
        opener = ["/nonexistent/open", "-b", "app", "agent://threads/{id}"]
        self.write_targets([dict(memory_targets(self.memory)[0], open=opener)])
        sid = self.first()
        before = self.kept(sid)
        status, payload = self.open(sid)
        self.assertEqual((status, payload["exit_code"]), (200, 127), payload)
        self.assertIn("`open` in cli-targets.json", payload["stderr"])
        self.assertIn("No such file or directory: '/nonexistent/open'", payload["stderr"])
        self.assertEqual(self.kept(sid), before)
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_a_command_that_hangs_is_ended(self):
        """It may ask something that nobody sees: the answer has to say so."""
        self.mod.CLI_OPEN_SEC = 3
        sid = self.first()
        self.how("hang")
        asked = {"exit_code": 124, "stdout": "", "stderr": "Download the app? [y/n] "}
        self.assertEqual(self.open(sid), (504, dict(asked, error="timeout")))
        # Perhaps the app has it by now.
        self.assertEqual(self.send(sid, "two"), (410, {"error": OPENED}))
        self.how("")
        self.assertEqual(self.open(sid), (200, DONE))

    def test_the_app_it_leaves_behind_is_not_waited_for(self):
        sid = self.first()
        self.how("app")
        began = time.monotonic()
        self.assertEqual(self.open(sid), (200, DONE))
        self.assertLess(time.monotonic() - began, 15)
        self.addCleanup(os.kill, self.left(), signal.SIGKILL)
        self.assertTrue(is_running(self.left()))
        # It goes on, although the terminal that it writes to was that of the command.
        lives = os.path.join(self.memory, "app-lives")
        self.until(lambda: os.path.exists(lives))
        size = os.path.getsize(lives)
        self.until(lambda: os.path.getsize(lives) > size + 50)

    def test_paihuo_that_stops_opens_nothing(self):
        sid = self.first()
        self.mod.STOPPING.set()
        self.assertEqual(self.open(sid), (503, {"error": "paihuo is stopping"}))
        self.assertEqual(self.opened(), [])

    def test_refusals(self):
        self.assertEqual(self.open("cli-nobody"), (404, {"error": "sid not found"}))
        self.assertEqual(self.open(" "), (400, {"error": "sid required"}))
        for sid in (self.start("acp:mock"), "isl-000001"):
            self.assertEqual(self.open(sid), (400, {"error": "only cli sessions can open"}))
        for name in ("closed", "echo"):
            sid = self.first(name)
            self.assertEqual(self.open(sid), (400, {"error": "cli target has no open"}))
        sid = self.first("theirs", "mute")  # It never said its id.
        self.assertEqual(self.open(sid), (410, {"error": "cli session expired"}))
        sid = self.start("cli:ours", text="sleep")
        self.until_logged(sid, "child")
        self.assertEqual(self.open(sid), (409, {"error": BUSY}))
        self.stop(sid)
        self.call("POST", "/archive", {"sid": sid})
        self.assertEqual(self.open(sid), (410, {"error": "cli session expired"}))
        self.assertEqual(self.opened(), [])
        self.assertNotIn("opened", json.dumps(self.mod.load_registry()))

    def test_the_line_may_be_added_later(self):
        self.write_targets(memory_targets(self.memory))
        for name in ("ours", "theirs"):
            sid = self.first(name)
            self.assertEqual(self.open(sid)[0], 400)
            self.repair()
            self.assertEqual(self.open(sid), (200, DONE))
            self.write_targets(memory_targets(self.memory))

    def test_the_folder_is_checked_again(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = os.path.realpath(temp.name)
        folder = os.path.join(root, "app")
        os.makedirs(folder)
        self.mod.FOLDER_ROOTS = [root]
        sid = self.first(folder=folder)
        self.mod.FOLDER_ROOTS = []
        self.assertEqual(self.open(sid)[0], 403)
        self.mod.FOLDER_ROOTS = [root]
        os.rmdir(folder)
        self.assertEqual(self.open(sid)[0], 400)
        self.assertEqual(self.opened(), [])

    def test_a_full_disk_opens_nothing(self):
        def full(_data):
            raise OSError("disk full")

        sid = self.first()
        real, self.mod.save_registry = self.mod.save_registry, full
        self.assertEqual(self.open(sid)[0], 500)
        self.mod.save_registry = real
        self.assertEqual(self.opened(), [])
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_of_send_and_open_at_once_one_wins(self):
        for _ in range(5):
            sid = self.first()
            asks = [lambda: self.send(sid, "gate " + self.gate), lambda: self.open(sid)]
            got = dict(self.together(2, lambda: self.asked(asks)))
            self.assertIn(sorted(got), ([200, 409], [200, 410]), got)
            opened = [call["id"] for call in self.opened()]
            own = self.mod.registry_session(sid)["session"]
            self.assertEqual(own in opened, "sid" not in got[200], got)
            self.open_gate()
            self.wait(sid)
            os.unlink(self.gate)

    @staticmethod
    def asked(asks):
        return asks.pop()()

    def test_a_message_while_it_opens_is_told_to_come_again(self):
        """Not that the app has it: nobody knows that yet."""
        sid = self.first()
        got = self.meanwhile(
            "run_in_terminal", lambda: (self.send(sid, "two"), self.open(sid))
        )
        self.how("fail")
        self.assertEqual(self.open(sid)[1]["exit_code"], 1)
        self.assertEqual(got, [((409, {"error": BUSY}), (409, {"error": BUSY}))])
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_a_turn_whose_command_has_not_started_yet_comes_first(self):
        sid = self.first()
        got = self.meanwhile("cli_turn_args", lambda: self.open(sid))
        self.assertEqual(self.turn(sid, "two"), "2 turns")
        self.assertEqual(got, [(409, {"error": BUSY})])
        self.assertEqual(self.opened(), [])

    def test_a_session_that_a_batch_still_has(self):
        """The task is over with its turn: the batch goes on, and its row stays."""
        texts = {"a": "one", "b": "gate " + self.gate}
        tasks = [{"id": i, "target": "cli:ours", "text": texts[i]} for i in "ab"]
        batch = {"run": "both", "tasks": tasks, "task_timeout": 60}
        self.assertEqual(self.call("POST", "/start", batch)[0], 200)
        rows = self.until(lambda: self.over("both", "ok", "running"))
        first, second = (row["sid"] for row in rows)
        self.assertEqual(self.open(second), (409, {"error": BUSY}))
        self.assertEqual(self.open(first), (200, DONE))
        self.assertEqual(self.over("both", "ok", "running")[0], rows[0])
        self.open_gate()
        both = self.until(lambda: self.over("both", "ok", "ok"))
        self.assertEqual(both[0], rows[0])
        self.assertEqual(self.send(first, "two"), (410, {"error": OPENED}))
        # And a wait for the sids still has the last turn that paihuo ran.
        path = "/wait?summary=true&timeout=5&sids=%s,%s" % (first, second)
        _status, waited = self.call("GET", path)
        self.assertEqual((waited["timed_out"], waited["counts"]["ok"]), (False, 2))
        self.assertEqual(waited["sessions"][0], {k: rows[0][k] for k in waited["sessions"][0]})

    def over(self, run, *states):
        """The rows of a batch once they have these states."""
        rows = self.call("GET", "/wait?timeout=1&run=" + run)[1]["sessions"]
        return tuple(row["status"] for row in rows) == states and rows

    def test_bad_entries_are_skipped(self):
        base = memory_targets(self.memory)[0]
        for opener in ("app {id}", [], ["app"], ["{id}"], ["app", 1, "{id}"], None):
            self.write_targets([dict(base, open=opener)])
            self.assertEqual(self.mod.load_cli_targets(), [], opener)
        # Only the command may be a path. A link would look like one.
        self.write_targets([dict(base, open=["./app.sh", "codex://threads/{id}"])])
        [target] = self.mod.load_cli_targets()
        path = os.path.join(self.dir, "app.sh")
        self.assertEqual(target["open"], [path, "codex://threads/{id}"])
        # Without resume it means nothing, as the other fields.
        self.write_targets([{"name": "old", "cmd": "x", "extract": "last-line", "open": 5}])
        [target] = self.mod.load_cli_targets()
        self.assertNotIn("open", target)

    def test_the_tool(self):
        sid = self.first()
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
        call["params"] = {"name": "open", "arguments": {"sid": sid}}
        for how, failed in (("fail", True), ("", False)):
            self.how(how)
            result = self.call("POST", "/mcp", call)[1]["result"]
            self.assertIs(result["isError"], failed, result)
        self.assertEqual(len(self.opened()), 2)
        [tool] = [tool for tool in self.mod.MCP_TOOLS if tool["name"] == "open"]
        self.assertIn("Only when the user asks", tool["description"])


class TerminalTest(ServerCase):
    """run_in_terminal() alone."""

    def run_code(self, code, timeout=15):
        return self.mod.run_in_terminal([sys.executable, "-c", code], timeout)

    def test_the_last_words_and_the_exit_code(self):
        code = "import sys; print('x' * 20000); sys.exit('the \\u4f60 end')"
        for _ in range(5):
            status, text = self.run_code(code)
            self.assertEqual((status, text[-11:]), (1, "xx\nthe \u4f60 end\n"[-11:]))
            self.assertLessEqual(len(text), self.mod.MAX_CHARS)

    def test_what_only_a_terminal_can_show_is_left_out(self):
        code = "print('\\x1b[?25l\\x1b[1;31mnot\\x1b[0m found\\x1b[K')"
        self.assertEqual(self.run_code(code), (0, "not found\n"))
        # A title, two ways to end it, a saved cursor and a character set.
        code = "print('\\x1b]0;Agent\\x07\\x1b]2;Agent\\x1b\\\\\\x1b7\\x1b(Bnot found')"
        self.assertEqual(self.run_code(code), (0, "not found\n"))
        # One that does not end takes nothing with it.
        code = "print('\\x1b]0;not found')"
        self.assertEqual(self.run_code(code), (0, "0;not found\n"))

    def test_one_that_never_stops_writing_is_ended_too(self):
        code = "while True: print('x' * 99)"
        began = time.monotonic()
        self.assertRaises(subprocess.TimeoutExpired, self.run_code, code, 0.5)
        self.assertLess(time.monotonic() - began, 10)

    def test_one_that_closes_the_terminal_is_waited_for(self):
        code = "import os, time\nfor fd in range(3): os.close(fd)\n"
        code += "time.sleep(0.3)\nos._exit(7)"
        self.assertEqual(self.run_code(code), (7, ""))

    @unittest.skipIf(os.name == "nt", "PTY hangup is Unix-specific")
    def test_pty_hangup_oserror_returns_exit_code(self):
        real_openpty = os.openpty
        real_read = os.read
        ours_fds = []
        reads = []

        def tracked_openpty():
            ours, its = real_openpty()
            ours_fds.append(ours)
            return ours, its

        def fake_read(fd, n):
            if fd in ours_fds:
                reads.append(1)
                if len(reads) == 1:
                    return b"done\n"
                raise OSError(errno.EIO, "Input/output error")
            return real_read(fd, n)

        code = "import time; time.sleep(0.05)"
        with mock.patch.object(self.mod.os, "openpty", side_effect=tracked_openpty):
            with mock.patch.object(self.mod.os, "read", side_effect=fake_read):
                self.assertEqual(self.run_code(code), (0, "done\n"))


class OpenA2aTest(Opens, A2aCase):
    def setUp(self):
        super().setUp()
        self.add_targets()

    def test_a_context_that_goes_on_in_the_app_starts_anew(self):
        first = self.send("cli:ours", "one", contextId="c")
        self.assertEqual(self.open(first["id"]), (200, DONE))
        second = self.send("cli:ours", "two", contextId="c")
        self.assertNotEqual(second["id"].partition(".")[0], first["id"])
        self.assertIn("does not remember", second["metadata"]["paihuo"]["note"])
        self.assertIn("RESULT: 1 turns", self.text(second))
        self.assertEqual(self.task("cli:ours", first["id"]), first)

    def test_a_remote_caller_cannot_open_an_app(self):
        sid = self.send("cli:ours", "one", contextId="c")["id"]
        for method in ("open", "Open", "OpenTask", "tasks/open", "/open"):
            self.fails(-32601, "cli:ours", method, {"id": sid, "sid": sid})
        self.send("cli:ours", "two", contextId="c", extra={"open": True, "sid": sid})
        self.assertEqual(self.opened(), [])


class OpenRestartTest(Opens, unittest.TestCase):
    """The real main() in a child process, as in test_restart.py."""

    boot, call = test_restart.RestartTest.boot, test_restart.RestartTest.call
    end = staticmethod(test_restart.RestartTest.end)

    def setUp(self):
        test_restart.RestartTest.setUp(self)
        self.add_targets()

    def begin(self):
        body = {"target": "cli:ours", "text": "one"}
        sid = self.call("POST", "/start", body)[1]["sid"]
        self.call("GET", "/wait?sid=%s&timeout=10" % sid)
        return sid

    def send(self, sid):
        return self.call("POST", "/send", {"sid": sid, "text": "two"})

    def test_what_is_open_in_the_app_stays_there(self):
        proc = self.boot()
        sid, other = self.begin(), self.begin()
        self.assertEqual(self.open(sid), (200, DONE))
        self.assertEqual(self.end(proc, signal.SIGTERM), 0)
        self.boot()
        self.assertEqual(self.send(sid), (410, {"error": OPENED}))
        self.assertEqual(self.open(sid), (200, DONE))
        self.assertEqual(self.send(other)[0], 200)

    def test_a_crash_while_it_opens(self):
        """Perhaps the app has it by now, and nobody can say."""
        proc = self.boot()
        sid = self.begin()
        self.how("hang")
        Later(lambda: self.open(sid))
        self.addCleanup(os.kill, self.until(self.left), signal.SIGKILL)
        self.end(proc, signal.SIGKILL)
        self.boot()
        self.assertEqual(self.send(sid), (410, {"error": OPENED}))

    def is_closed(self):
        try:
            self.call("GET", "/health")
            return False
        except OSError:
            return True

    def test_a_failure_while_paihuo_stops(self):
        """After it, nobody could say any more that the app does not have it."""
        proc = self.boot()
        sid = self.begin()
        self.how("wait")
        Later(lambda: self.open(sid))
        self.until(self.opened)
        proc.send_signal(signal.SIGTERM)
        self.until(self.is_closed)
        self.how("fail")
        self.assertEqual(proc.wait(timeout=15), 0)
        self.boot()
        self.assertEqual(self.send(sid)[0], 200)

    def test_a_command_that_hangs_ends_with_paihuo(self):
        proc = self.boot()
        sid = self.begin()
        self.how("hang")
        Later(lambda: self.open(sid))
        pid = self.until(self.left)
        self.assertEqual(self.end(proc, signal.SIGTERM), 0)
        self.assertFalse(is_running(pid))
        self.boot()
        self.assertEqual(self.send(sid), (410, {"error": OPENED}))

    def test_a_turn_that_outlives_a_crash_comes_first(self):
        proc = self.boot()
        body = {"target": "cli:ours", "text": "gate " + self.gate}
        sid = self.call("POST", "/start", body)[1]["sid"]
        self.until_logged(sid, "I look")
        self.end(proc, signal.SIGKILL)
        self.boot()
        self.assertEqual(self.open(sid), (409, {"error": BUSY}))
        self.open_gate()
        self.until(lambda: self.open(sid)[0] == 200)
        self.assertEqual(len(self.opened()), 1)


class OpenNodeTest(Opens, NodeCase):
    """The session is in tokyo, so the app opens there."""

    def setUp(self):
        super().setUp()
        self.dir, self.others = self.tokyo.dir, []
        self.memory = os.path.join(self.tokyo.base, "memory")
        os.makedirs(self.memory, exist_ok=True)
        self.repair()
        self.call = self.mac.call

    def test_the_node_opens_it(self):
        sid = self.start("tokyo/cli:ours")
        self.wait(sid)
        self.assertEqual(self.open(sid), (200, DONE))
        own = self.tokyo.read("registry.json")
        self.assertIn(self.opened()[-1]["id"], own)
        self.assertIn('"opened": true', own)
        self.assertNotIn("opened", self.mac.read("registry.json"))
        gone = (410, {"error": OPENED, "node": "tokyo"})
        self.assertEqual(self.ask(("POST", "/send"), sid), gone)
        failed, payload = self.tool("open", sid=sid)
        self.assertEqual((failed, payload), (False, DONE))

    def test_a_node_that_is_too_old(self):
        # What a paihuo says about a route that it does not have.
        unknown = self.tokyo.call("POST", "/no-such-route", {})
        self.assertEqual(unknown, (404, {"error": "not found"}))
        stub = self.box()
        sid = self.start("box/cli:stub")
        stub.script["/open"] = [said(unknown[0], **unknown[1])]
        error = "node has no /open: update paihuo there"
        old = {"error": error, "node": "box"}
        self.assertEqual(self.open(sid), (404, old))
        self.assertEqual(self.tool("open", sid=sid), (True, old))
        # Another 404 is about the session.
        nobody = (404, {"error": "sid not found", "node": "box"})
        stub.script["/open"] = [None]
        self.assertEqual(self.open("box/cli-000000"), nobody)


if __name__ == "__main__":
    unittest.main()
