"""ACP sessions that go on after their agent has ended: /send opens them again."""

import json
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests import test_restart  # Not its class: that would run here too.
from tests.harness import LEAN, ROOT, A2aCase, PluginCase, ServerCase, is_running

STUB = os.path.join(ROOT, "tests", "stub_acp_memory.py")
STAYS = "the conversation stays: send continues it"
RUNS_ON = "the command still runs since before paihuo restarted; it cannot be stopped here"
WAYS = {
    "both": "resume,load",
    "resumes": "resume",
    "loads": "load",
    "falls-back": "missing,load",
    "boasts": "missing",
    "forgets": "none",
}
# An agent that answers every call, also the first one, with an error.
REFUSES = """
import json, sys
for line in sys.stdin:
    error = {"code": int(sys.argv[1]), "message": "update me"}
    print(json.dumps({"id": json.loads(line)["id"], "error": error}), flush=True)
"""
GONE = 410, {"error": "acp session expired"}
BUSY = 409, {"error": "acp turn in progress"}


class Memory(object):
    """Adds a target for each kind of agent to acp-targets.json in self.dir."""

    def add_targets(self):
        self.memory = os.path.join(self.dir, "memory")
        os.mkdir(self.memory)
        self.gate = os.path.join(self.dir, "gate")
        with open(os.path.join(self.dir, "acp-targets.json")) as fh:
            self.others = json.load(fh)
        self.configure()

    def configure(self, leave_out=(), **fields):
        rows = [
            dict(name=name, cmd=sys.executable, args=[LEAN, STUB, self.memory, ways], permission="work")
            for name, ways in WAYS.items()
            if name not in leave_out
        ]
        with open(os.path.join(self.dir, "acp-targets.json"), "w") as fh:
            json.dump(self.others + [dict(row, **fields) for row in rows], fh)

    def next_time(self, **how):
        """What the agent does when it opens an old session."""
        with open(os.path.join(self.memory, "next.json"), "w") as fh:
            json.dump(how, fh)

    def open_gate(self):
        with open(self.gate, "w"):
            pass

    def calls(self):
        """[method, parameters] of every call that an agent got."""
        with open(os.path.join(self.memory, "calls.log")) as fh:
            return [json.loads(line) for line in fh]

    def methods(self):
        return [method for method, *_rest in self.calls()]

    def in_background(self, func, *args):
        """Call func in a thread; returns a function that waits for its result."""
        out = []
        # A daemon, so that a call that never returns does not keep the run alive.
        thread = threading.Thread(target=lambda: out.append(func(*args)), daemon=True)
        thread.start()

        def result():
            thread.join(15)
            self.assertTrue(out, "it did not return")
            return out[0]

        return result

    def until(self, func, limit=10):
        deadline = time.monotonic() + limit
        while True:
            value = func()
            if value:
                return value
            self.assertLess(time.monotonic(), deadline, "it did not happen")
            time.sleep(0.02)


class SessionCase(Memory, ServerCase):
    def setUp(self):
        super().setUp()
        self.add_targets()

    def entry(self, sid):
        return self.mod.load_registry()["sessions"][sid]

    def send(self, sid, text="x"):
        return self.call("POST", "/send", {"sid": sid, "text": text})

    def turn(self, sid, text):
        """Send a message, wait for the end of the turn, return the result."""
        status, payload = self.send(sid, text)
        self.assertEqual((status, payload.get("sid")), (200, sid), payload)
        self.wait(sid)
        return self.result(sid)["result"]

    def first(self, name="both", text="one", **extra):
        sid = self.start(name, text=text, **extra)
        self.wait(sid)
        return sid

    def end_idle(self):
        with mock.patch.object(self.mod, "ACP_IDLE_TTL_SEC", 0):
            self.mod.reap_acp_idle()
        self.assertEqual(self.mod.ACP_LIVE, {})

    def ended(self, name="both", text="one", **extra):
        """A session that was idle for too long."""
        sid = self.first(name, text, **extra)
        self.end_idle()
        return sid

    def stop(self, sid):
        status, payload = self.call("POST", "/stop", {"sid": sid})
        self.assertEqual((status, payload["exit_code"]), (200, 0))
        return payload

    def raw(self, sid):
        return self.mod.read_acp_log(sid)

    def kept(self, sid):
        """What a refusal must leave as it was."""
        return self.entry(sid), self.raw(sid), self.result(sid), self.show(sid)

    def opening(self, sid, text="two", **how):
        """/send to a session whose agent takes its time to open it."""
        self.next_time(gate=self.gate, **how)
        answer = self.in_background(self.send, sid, text)
        self.until(lambda: set(self.methods()) & {"session/load", "session/resume"})
        return answer


class TurnTest(SessionCase):
    def test_it_goes_on_after_every_end_but_archive(self):
        for name, opened in (
            ("both", ["session/resume"]),
            ("resumes", ["session/resume"]),
            ("loads", ["session/load"]),
            ("falls-back", ["session/resume", "session/load"]),
        ):
            with self.subTest(name):
                sid = self.ended(name)
                self.assertEqual(self.wait(sid), "done")
                own = self.entry(sid)["session"]
                before = len(self.calls())
                self.assertEqual(self.turn(sid, "two"), "2 turns")
                self.assertEqual(self.wait(sid), "waiting_for_input")
                calls = self.calls()[before:]
                wanted = ["initialize"] + opened + ["session/prompt"]
                self.assertEqual([call[0] for call in calls], wanted)
                cwd = os.path.join(self.dir, "workspace")
                wanted = {"cwd": cwd, "mcpServers": [], "sessionId": own}
                self.assertEqual(calls[1][1], wanted)
                # It is open now, so the next turn needs nothing of that.
                self.assertEqual(self.turn(sid, "three"), "3 turns")
                self.assertEqual(self.methods()[-2:], ["session/prompt"] * 2)
                self.assertTrue(self.turn(sid, "die").startswith("FAIL acp process exited"))
                self.assertEqual(self.wait(sid), "failed")
                self.assertEqual(self.entry(sid)["process_exit_code"], 9)
                self.assertEqual(self.turn(sid, "five"), "5 turns")
                self.assertIsNone(self.result(sid)["process_exit_code"])
                self.assertEqual(self.entry(sid)["session"], own)
                self.assertEqual(self.stop(sid)["note"], STAYS)
                self.assertEqual(self.turn(sid, "six"), "6 turns")
                self.assertEqual(self.call("POST", "/archive", {"sid": sid})[0], 200)
                self.assertEqual(self.send(sid), GONE)
                self.assertNotIn("note", self.stop(sid))
                self.assertEqual(self.mod.ACP_LIVE, {})

    def test_it_goes_on_after_a_stop_in_mid_turn_and_a_timeout(self):
        sid = self.start("both", text="hang")
        self.until(lambda: "on it" in self.raw(sid))
        self.assertEqual(self.stop(sid)["note"], STAYS)
        self.assertEqual((self.wait(sid), self.result(sid)["result"]), ("done", "FAIL stopped"))
        self.assertEqual(self.turn(sid, "two"), "2 turns")
        self.configure(timeout=1)
        self.end_idle()
        self.assertIn("hard timeout", self.turn(sid, "hang"))
        self.assertEqual(self.turn(sid, "four"), "4 turns")
        self.assertIn("exit code 9", self.turn(sid, "die"))
        self.assertEqual(self.send(sid, "gate " + self.gate)[0], 200)
        # paihuo could crash now, and that code is not of this turn.
        self.assertIsNone(self.entry(sid)["process_exit_code"])
        self.open_gate()
        self.wait(sid)

    def test_an_idle_agent_that_died_unseen(self):
        sid = self.first(text="leave")
        client = self.mod.ACP_LIVE[sid]
        self.until(lambda: client.proc.poll() is not None)
        self.assertFalse(client.eof)
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_a_program_that_the_agent_leaves_behind(self):
        sid = self.first(text="daemon")
        [pid] = [pid for what, pid in self.calls() if what == "daemon"]
        self.addCleanup(os.kill, pid, signal.SIGKILL)
        self.stop(sid)
        self.assertTrue(is_running(pid))
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_a_stop_in_the_moment_in_which_the_agent_starts(self):
        target = self.mod.find_acp_target("both")
        client = self.mod.AcpClient("acp-x", target, self.dir)
        # start_process() calls this between the process and its readers.
        kill = mock.patch.object(os, "set_blocking", lambda *_args: client.kill())
        with kill, mock.patch.object(threading, "excepthook") as failed:
            client.start_process()
            client.err_reader.join(10)
        failed.assert_not_called()

    def test_a_message_during_a_stop_comes_after_it(self):
        sid = self.start("both", text="gate " + self.gate)
        self.until(lambda: "I look" in self.raw(sid))
        client = self.mod.ACP_LIVE[sid]
        stopped = self.in_background(self.stop, sid)
        self.until(lambda: client.closed)
        self.assertEqual(self.turn(sid, "two"), "2 turns")
        self.assertEqual(stopped()["note"], STAYS)
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.result(sid)["result"], "2 turns")

    def test_a_message_that_the_end_of_a_session_keeps_waiting(self):
        self.mod.ACP_LEAVE_SEC = 0.1
        sid = self.first()
        self.assertTrue(self.mod.ACP_LIVE[sid].close_for_new_work())
        self.assertEqual(self.send(sid), BUSY)

    def test_the_log_of_the_errors_stays_small(self):
        self.mod.ACP_STDERR_MAX = 100
        self.next_time(said="e" * 80)
        sid = self.ended()
        for _ in range(3):
            self.turn(sid, "more")
            self.end_idle()
        self.assertLess(os.path.getsize(self.mod.acp_stderr_path(sid)), 200)

    def test_a_session_on_a_node(self):
        """The node is this same server, asked as if it were another machine."""
        key = os.path.join(self.dir, "node.key")
        with open(key, "w") as fh:
            fh.write(self.mod.API_KEY)
        url = "http://127.0.0.1:%d" % self.port
        with open(self.mod.NODES_PATH, "w") as fh:
            json.dump([{"name": "tokyo", "url": url, "token_file": key}], fh)
        sid = self.first("tokyo/acp:both", run="far")
        self.assertRegex(sid, "^tokyo/acp-")
        self.assertEqual(self.stop(sid)["note"], STAYS)
        self.assertEqual(self.send(sid, "two")[0], 200)
        run = self.call("GET", "/wait?run=far&timeout=10")[1]
        self.assertFalse(run["timed_out"], run)
        self.assertEqual(self.result(sid)["result"], "2 turns")
        self.stop(sid)
        self.next_time(error={"code": -32603, "message": "no credit left"})
        status, payload = self.send(sid)
        self.assertEqual((status, payload["error"]), (502, "acp reopen failed"))
        self.assertIn("no credit left", payload["stderr"])

    def test_the_tools_of_mcp(self):
        sid = self.first()
        status, payload = self.mod.exec_stop({"sid": sid})
        self.assertEqual((status, payload["note"]), (200, STAYS))
        self.assertEqual(self.mod.exec_send({"sid": sid, "text": "two"})[0], 200)
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "2 turns")


class ReplayTest(SessionCase):
    """What an agent still says of the old conversation when it opens it."""

    def test_nothing_of_the_old_conversation_gets_into_the_new_turn(self):
        real = self.mod.AcpClient._prompt_with_timeouts

        def later(client, text):
            time.sleep(0.3)  # Something of the old conversation still comes.
            return real(client, text)

        self.mod.AcpClient._prompt_with_timeouts = later
        self.next_time(late=True, ask=True)
        for name in ("loads", "both"):
            with self.subTest(name):
                sid = self.ended(name)
                self.send(sid, "two")
                self.wait(sid)
                said = "I know: one, two\nRESULT: 2 turns\n"
                self.assertEqual((self.raw(sid), self.show(sid)["markdown"]), (said, said))
                # Nobody has asked for anything yet that could be allowed.
                self.assertIn(["answer", "cancelled"], self.calls())
                self.end_idle()
                self.assertEqual(self.turn(sid, "quiet"), "")
                self.assertEqual((self.result(sid)["found"], self.raw(sid)), (False, ""))
                [row] = [row for row in self.rows()[1]["sessions"] if row["sid"] == sid]
                self.assertEqual((row["attention"], row["result"]), ("", ""))
                self.assertNotIn("files", self.show(sid))

    def test_a_replay_that_goes_on_after_the_answer(self):
        """Some agents answer first and send the old conversation after that."""
        self.mod.ACP_REPLAY_QUIET_SEC = 2  # A slow machine makes long pauses between two of them.
        self.next_time(trail=20)
        for name in ("loads", "both"):
            with self.subTest(name):
                sid = self.ended(name)
                self.assertEqual(self.turn(sid, "quiet"), "")
                self.assertEqual((self.result(sid)["found"], self.raw(sid)), (False, ""))

    def test_a_tool_of_the_old_conversation_does_not_count_as_running(self):
        sid = self.ended("loads")
        self.mod.ACP_TURN_SILENCE_SEC = 0.5
        self.assertIn("silence timeout", self.turn(sid, "hang"))


class SameAsBeforeTest(SessionCase):
    """Agents that can do neither, and sessions that began before this."""

    def test_an_agent_that_cannot_open_old_sessions(self):
        sid = self.ended("forgets")
        self.assertNotIn("session", self.entry(sid))
        before = self.kept(sid)
        self.assertEqual(self.send(sid), GONE)
        self.assertEqual(self.kept(sid), before)
        self.assertEqual(self.stop(sid), {"exit_code": 0, "stdout": "", "stderr": ""})
        self.assertNotIn("session/load", self.methods())
        self.assertEqual(self.methods().count("initialize"), 1)
        self.mod.ACP_MAX_CONCURRENT = 1
        self.first("forgets")
        status, payload = self.call("POST", "/start", {"target": "acp:forgets", "text": "x"})
        self.assertEqual((status, payload), (429, {"error": "acp concurrency limit"}))

    def test_a_session_from_before(self):
        sid = self.ended()

        def forget(data):
            del data["sessions"][sid]["session"]

        self.mod.with_registry(forget)
        self.assertEqual(self.send(sid), GONE)
        self.assertNotIn("note", self.stop(sid))

    def test_a_program_that_can_do_it_no_longer(self):
        sid = self.ended()
        with mock.patch.dict(WAYS, both="none"):
            self.configure()
        before = self.kept(sid)
        self.assertEqual(self.send(sid), GONE)
        self.assertEqual((self.kept(sid), self.mod.ACP_LIVE), (before, {}))
        self.assertEqual(self.methods()[-1], "initialize")


class RefusalTest(SessionCase):
    def refused(self, sid, status, error):
        before = self.kept(sid)
        got = self.send(sid)
        self.assertEqual((got[0], got[1]["error"]), (status, error))
        self.assertEqual(self.kept(sid), before)
        self.assertNotIn(sid, self.mod.ACP_LIVE)
        return got[1]

    def test_what_the_agent_says(self):
        sid = self.ended()
        self.next_time(error={"code": -32603, "message": "no credit left"})
        self.assertIn("no credit left", self.refused(sid, 502, "acp reopen failed")["stderr"])
        # The other way is only for an agent that does not know the first one.
        self.assertNotIn("session/load", self.methods())
        self.next_time(exit=5, said="cannot open the store\n")
        said = self.refused(sid, 502, "acp reopen failed")["stderr"]
        self.assertIn("exit code 5", said)
        self.assertIn("cannot open the store", said)
        self.configure(cmd="/nonexistent/agent")
        said = self.refused(sid, 502, "acp reopen failed")["stderr"]
        self.assertIn("/nonexistent/agent", said)
        self.configure()
        # What agents say when they do not have the conversation any more.
        for code, message in ((-32002, "Resource not found"), (-32602, "Unknown sessionId")):
            self.next_time(error={"code": code, "message": message})
            self.refused(sid, *GONE[:1], GONE[1]["error"])
        self.next_time()
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_an_agent_that_was_never_asked_for_the_conversation(self):
        """The same codes in answer to initialize do not mean that it is lost."""
        sid = self.ended()
        for code in (-32002, -32601, -32602):
            self.configure(args=["-c", REFUSES, str(code)])
            said = self.refused(sid, 502, "acp reopen failed")["stderr"]
            self.assertIn("update me", said)
        self.configure()
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_an_agent_that_does_not_know_what_it_named(self):
        sid = self.ended("boasts")
        self.refused(sid, *GONE[:1], GONE[1]["error"])
        self.assertEqual(self.methods()[-1], "session/resume")

    def test_an_agent_that_takes_too_long(self):
        for name in ("both", "falls-back"):
            with self.subTest(name):
                sid = self.ended(name)
                self.next_time(gate=self.gate)
                with mock.patch.object(self.mod, "ACP_REOPEN_SEC", 0.3):
                    said = self.refused(sid, 502, "acp reopen failed")["stderr"]
                self.assertIn("timed out", said)
        sid = self.ended("loads")
        self.next_time(trail=500)
        with mock.patch.object(self.mod, "ACP_REOPEN_SEC", 1):
            said = self.refused(sid, 502, "acp reopen failed")["stderr"]
        self.assertIn("does not come to an end", said)

    def test_the_answer_comes_before_a_node_gives_up(self):
        """Both limits, and what it takes to end two agents."""
        limit = self.mod.ACP_INIT_TIMEOUT_SEC + self.mod.ACP_REOPEN_SEC
        self.assertLess(limit + 10, self.mod.NODE_CALL_SEC)
        self.mod.ACP_INIT_TIMEOUT_SEC, self.mod.ACP_LEAVE_SEC = 0.5, 1
        self.mod.ACP_REOPEN_SEC = 2
        # What went into the waiting is not there for the opening.
        sid = self.ended()
        self.next_time(gate=self.gate)
        real = self.mod.admit_live_acp

        def slow(client):
            time.sleep(2.3)
            return real(client)

        self.mod.admit_live_acp = slow
        began = time.monotonic()
        self.refused(sid, 502, "acp reopen failed")
        self.assertLess(time.monotonic() - began, 4)

    def test_the_config_as_it_is_now_counts(self):
        sid = self.first(text="ask")
        self.assertEqual(self.result(sid)["result"], "allow_once")
        self.configure(permission="readonly")
        self.end_idle()
        self.assertEqual(self.turn(sid, "ask"), "reject_once")
        self.assertEqual(self.entry(sid)["permission"], "readonly")
        self.end_idle()
        self.configure(leave_out=["both"])
        self.refused(sid, 410, "acp target is gone")
        self.assertNotIn("note", self.stop(sid))
        self.configure()
        self.assertEqual(self.turn(sid, "ask"), "allow_once")

    def test_the_folder_is_checked_again(self):
        # Not in the workspace, which is allowed whatever is set.
        root = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-test-root-"))
        self.addCleanup(shutil.rmtree, root, True)
        home = os.path.join(root, "app")
        os.makedirs(home)
        self.mod.FOLDER_ROOTS = [root]
        sid = self.ended(folder=home)
        self.assertEqual(self.turn(sid, "two"), "2 turns")
        self.assertEqual(self.calls()[-2][1]["cwd"], home)
        self.end_idle()
        self.mod.FOLDER_ROOTS = []
        calls = self.calls()
        status, payload = self.send(sid)
        self.assertEqual(status, 403)
        self.assertIn("folder is not allowed", payload["error"])
        self.mod.FOLDER_ROOTS = [root]
        shutil.rmtree(home)
        self.refused(sid, 400, "folder must be an existing directory")
        self.assertEqual(self.calls(), calls)

    def test_no_slot(self):
        sid = self.ended()
        busy = [self.start("hang") for _ in range(4)]
        self.refused(sid, 429, "acp concurrency limit")
        for each in busy:
            self.stop(each)
        self.mod.STOPPING.set()
        self.refused(sid, 503, "paihuo is stopping")
        self.mod.STOPPING.clear()
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_a_full_disk_does_not_lose_the_log(self):
        def full(_data):
            raise OSError("disk full")

        sid = self.ended()
        before = self.raw(sid)
        with mock.patch.object(self.mod, "save_registry", full):
            self.assertEqual(self.send(sid)[0], 500)
        self.assertEqual((self.raw(sid), self.mod.ACP_LIVE), (before, {}))
        self.assertEqual(self.turn(sid, "two"), "2 turns")


class RaceTest(SessionCase):
    def test_of_several_messages_only_one_wins(self):
        sid = self.ended()
        real, barrier = self.mod.admit_live_acp, threading.Barrier(4)

        def at_once(client):
            barrier.wait(10)
            return real(client)

        for turns, admit in ((2, real), (3, at_once)):
            with self.subTest(admit.__name__):
                self.mod.admit_live_acp = admit
                got = self.together(4, lambda: self.send(sid, "gate " + self.gate))
                self.assertEqual(sorted(status for status, _ in got), [200] + [409] * 3)
                self.assertEqual([answer for answer in got if answer[0] == 409], [BUSY] * 3)
                self.open_gate()
                self.wait(sid)
                self.assertEqual(self.result(sid)["result"], "%d turns" % turns)
                self.assertEqual(self.methods().count("session/resume"), turns - 1)
                self.end_idle()
                os.remove(self.gate)

    def test_while_it_opens_the_session_is_at_work(self):
        sid = self.ended(run="batch")
        old = self.result(sid)["result"]
        answer = self.opening(sid)
        self.assertEqual(self.send(sid), BUSY)
        # Also if the end of the last turn did not get into the registry.
        self.mod.update_registry_session(sid, {"expired": False})
        self.assertEqual(self.send(sid), BUSY)
        for query in ("sid=" + sid, "run=batch"):
            self.assertTrue(self.call("GET", "/wait?%s&timeout=1" % query)[1]["timed_out"])
        self.assertEqual(self.rows()[1]["sessions"][0]["activity"], "processing")
        self.assertEqual(self.result(sid)["result"], old)
        # It is no idle session, and no old one.
        with mock.patch.object(self.mod, "ACP_IDLE_TTL_SEC", 0):
            self.mod.reap_acp_idle()
        self.mod.remove_old_sessions(0)
        self.open_gate()
        self.assertEqual(answer()[0], 200)
        run = self.call("GET", "/wait?run=batch&timeout=10")[1]
        self.assertFalse(run["timed_out"], run)
        self.assertEqual(self.result(sid)["result"], "2 turns")

    def end_while_it_opens(self, end):
        """(answer to the /send, what `end` returned) when that comes in between."""
        sid = self.ended()
        before = self.entry(sid), self.raw(sid)
        answer = self.opening(sid)
        client = self.mod.ACP_LIVE[sid]
        proc = client.proc
        returned = end(sid)
        self.assertIsNotNone(proc.poll())
        self.assertEqual(self.mod.ACP_LIVE, {})
        self.assertTrue(client.turn_done.is_set())  # Nobody waits for ever.
        entry = dict(self.entry(sid))
        entry.pop("archived", None)
        self.assertEqual((entry, self.raw(sid)), before)
        self.open_gate()
        return sid, answer(), returned

    def test_a_stop_while_it_opens(self):
        sid, answer, payload = self.end_while_it_opens(self.stop)
        self.assertEqual(answer, (409, {"error": "acp session was stopped"}))
        self.assertEqual(payload["note"], STAYS)
        self.assertEqual((self.wait(sid), self.result(sid)["result"]), ("done", "1 turns"))
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_an_archive_while_it_opens(self):
        def archive(sid):
            return self.call("POST", "/archive", {"sid": sid})[0]

        sid, answer, status = self.end_while_it_opens(archive)
        self.assertEqual((status, answer), (200, GONE))
        self.assertEqual(self.send(sid), GONE)

    def test_the_end_of_paihuo_while_it_opens(self):
        end = self.mod.stop_all
        sid, answer, _none = self.end_while_it_opens(lambda _sid: end("paihuo stopped"))
        self.assertEqual(answer, (503, {"error": "paihuo is stopping"}))
        self.assertEqual(self.result(sid)["result"], "1 turns")

    def test_archived_or_removed_just_before_it_has_the_slot(self):
        real, unknown = self.mod.admit_live_acp, (404, {"error": "sid not found"})
        later = time.time() + 60
        for change, wanted in (
            (lambda sid: self.call("POST", "/archive", {"sid": sid}), GONE),
            # The two steps of the clean-up.
            (lambda sid: self.mod.claim_conversations([sid], later), unknown),
            (lambda sid: self.mod.forget_sessions([sid]), unknown),
        ):
            sid = self.ended()

            def admit(client):
                self.mod.admit_live_acp = real
                change(sid)
                return real(client)

            self.mod.admit_live_acp = admit
            self.assertEqual(self.send(sid), wanted)
            self.assertEqual(self.mod.ACP_LIVE, {})
        self.assertNotIn("session/resume", self.methods())

    def test_the_late_end_of_an_earlier_process_changes_nothing(self):
        sid = self.first()
        old = self.mod.ACP_LIVE[sid]
        self.end_idle()
        self.assertEqual(self.send(sid, "gate " + self.gate)[0], 200)
        self.until(lambda: "I look" in self.raw(sid))
        before = self.entry(sid), self.raw(sid)
        update = {"sessionUpdate": "agent_message_chunk", "content": {"text": "late"}}
        old._dispatch({"method": "session/update", "params": {"update": update}})
        old._finish_turn({"activity": "failed", "result": "FAIL old"}, True)
        old.retire()
        old.stop()
        self.mod.record_ends()
        self.assertIsNot(self.mod.ACP_LIVE[sid], old)
        self.assertEqual((self.entry(sid), self.raw(sid)), before)
        self.assertEqual(self.send(sid), BUSY)
        self.open_gate()
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "2 turns")

    def test_a_stop_just_before_a_turn_stops_that_turn(self):
        sid = self.ended()
        for step in ("settle_entry", "acp_runs_on"):
            real = getattr(self.mod, step)

            def late(*args, **fields):
                setattr(self.mod, step, real)
                self.assertEqual(self.send(sid, "hang")[0], 200)
                self.until(lambda: "on it" in self.raw(sid))
                return real(*args, **fields)

            with self.subTest(step):
                setattr(self.mod, step, late)
                began = time.monotonic()
                self.assertEqual(self.stop(sid)["note"], STAYS)
                # It does not wait for the agent as for one of an earlier paihuo.
                self.assertLess(time.monotonic() - began, 8)
                self.assertEqual(self.wait(sid), "done")
                self.assertEqual(self.result(sid)["result"], "FAIL stopped")


class SlotTest(SessionCase):
    def test_an_idle_session_gives_way_and_comes_back(self):
        self.mod.ACP_MAX_CONCURRENT = 2
        failed = self.start("wrapped-error")
        self.wait(failed)
        idle = self.first()
        busy = self.start("hang")
        # The other one would have lost its memory.
        self.assertEqual(sorted(self.mod.ACP_LIVE), sorted([failed, busy]))
        self.assertEqual((self.wait(idle), self.result(idle)["result"]), ("done", "1 turns"))
        self.assertEqual(self.turn(idle, "two"), "2 turns")
        self.assertEqual(sorted(self.mod.ACP_LIVE), sorted([idle, busy]))
        self.assertEqual(self.wait(failed), "failed")

    def test_a_message_to_a_session_that_is_giving_way(self):
        """Its process has to be gone before the next one opens the conversation."""
        self.mod.ACP_MAX_CONCURRENT = 2
        idle = self.first()
        proc = self.mod.ACP_LIVE[idle].proc
        self.start("hang")
        real, killing = self.mod.kill_process_group, threading.Event()

        def slow(which):
            killing.set()
            time.sleep(0.4)
            return real(which)

        self.mod.kill_process_group = slow
        begun = self.in_background(self.start, "quiet-tool")
        self.assertTrue(killing.wait(5))
        self.mod.ACP_MAX_CONCURRENT = 3
        self.assertEqual(self.send(idle, "two")[0], 200)
        self.assertFalse(is_running(proc.pid))
        self.wait(idle)
        self.assertEqual(self.result(idle)["result"], "2 turns")
        self.assertEqual(self.wait(begun()), "waiting_for_input")


class CleanupTest(SessionCase):
    def make_old(self, sid):
        self.mod.update_registry_session(sid, {"at": "2020-01-01T00:00:00Z"})
        for path in (self.mod.acp_log_path(sid), self.mod.acp_stderr_path(sid)):
            os.utime(path, (0, 0))

    def test_an_old_session_goes_unless_it_has_just_got_a_message(self):
        sid = self.ended()
        self.make_old(sid)
        real = self.mod.claim_conversations

        def after_a_message(sids, oldest):
            self.assertEqual(sids, {sid})
            self.assertEqual(self.send(sid, "gate " + self.gate)[0], 200)
            self.until(lambda: "I look" in self.raw(sid))
            self.make_old(sid)  # Now only the running turn speaks for it.
            return real(sids, oldest)

        self.mod.claim_conversations = after_a_message
        self.mod.remove_old_sessions(3)
        self.mod.claim_conversations = real
        self.open_gate()
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "2 turns")
        self.end_idle()
        self.make_old(sid)
        self.mod.remove_old_sessions(3)
        self.assertEqual(self.send(sid)[0], 404)
        self.assertEqual(self.mod.load_registry()["sessions"], {})


    def test_a_message_while_the_clean_up_takes_the_session(self):
        real, remove = self.mod.save_registry, self.mod.remove_logs
        for faster in ("message", "clean-up"):
            with self.subTest(faster):
                sid = self.ended()
                self.make_old(sid)
                self.next_time(gate=self.gate)
                opened = self.methods().count("session/resume")
                claiming, answered = threading.Event(), threading.Event()

                def slow(data):
                    # The mark is not on disk yet, and the agent opens the session.
                    self.mod.save_registry = real
                    claiming.set()
                    self.until(lambda: self.methods().count("session/resume") > opened)
                    return real(data)

                def later(*args):
                    self.assertTrue(faster == "clean-up" or answered.wait(10))
                    return remove(*args)

                self.mod.save_registry, self.mod.remove_logs = slow, later
                cleaned = self.in_background(self.mod.remove_old_sessions, 3)
                self.assertTrue(claiming.wait(5))
                answer = self.in_background(self.send, sid, "two")
                if faster == "clean-up":
                    cleaned()
                self.open_gate()
                self.assertEqual(answer(), (404, {"error": "sid not found"}))
                answered.set()
                cleaned()
                os.remove(self.gate)
                self.assertEqual(self.mod.ACP_LIVE, {})
                self.assertNotIn(sid, self.mod.load_registry()["sessions"])
        self.assertEqual(self.methods().count("session/prompt"), 2)


class A2aTest(Memory, A2aCase):
    def setUp(self):
        super().setUp()
        self.add_targets()

    def end_idle(self):
        with mock.patch.object(self.mod, "ACP_IDLE_TTL_SEC", 0):
            self.mod.reap_acp_idle()

    def test_a_context_goes_on(self):
        for name in ("both", "loads"):
            with self.subTest(name):
                target = "acp:" + name
                first = self.send(target, "one", contextId="c")
                self.end_idle()
                second = self.send(target, "two", contextId="c")
                self.assertEqual(second["id"], first["id"] + ".2")
                self.assertNotIn("note", second["metadata"]["paihuo"])
                self.assertEqual(self.text(second), "I know: one, two\nRESULT: 2 turns")
                self.assertEqual(self.task(target, first["id"]), first)

    def test_a_canceled_task_does_not_end_the_conversation(self):
        first = self.send("acp:both", "hang", at_once=True, contextId="c")
        sid = first["id"]
        self.until(lambda: "on it" in self.mod.read_acp_log(sid))
        for number, before in ((2, sid), (3, sid + ".2")):
            task = self.ok("acp:both", "CancelTask", {"id": before})
            self.assertEqual(self.state(task), "CANCELED")
            task = self.send("acp:both", "hang", at_once=True, contextId="c")
            self.assertEqual(task["id"], "%s.%d" % (sid, number))
            self.until(lambda: "on it" in self.mod.read_acp_log(sid))
        self.ok("acp:both", "CancelTask", {"id": sid + ".3"})
        last = self.send("acp:both", "four", contextId="c")
        self.assertIn("RESULT: 4 turns", self.text(last))

    def test_a_cancel_while_the_turn_begins(self):
        """It has seen the agent open the session, and then finds the task at work."""
        sid = self.send("acp:both", "one", contextId="c")["id"]
        self.end_idle()
        self.next_time(gate=self.gate)
        body = {"sid": sid, "text": "hang"}
        answer = self.in_background(self.call, "POST", "/send", body)
        self.until(lambda: "session/resume" in self.methods())
        real = self.mod.find_a2a_task

        def late(*args):
            self.mod.find_a2a_task = real
            self.open_gate()
            self.until(lambda: "on it" in self.mod.read_acp_log(sid))
            return real(*args)

        self.mod.find_a2a_task = late
        cancel = {"id": sid + ".2"}
        task = self.in_background(self.ok, "acp:both", "CancelTask", cancel)()
        self.assertEqual(self.state(task), "CANCELED")
        self.assertEqual(answer()[0], 200)
        last = self.send("acp:both", "three", contextId="c")
        self.assertIn("RESULT: 3 turns", self.text(last))

    def refused(self, reason):
        params = {"message": self.message("x", contextId="c")}
        self.assertIn(reason, self.fails(-32603, "acp:both", "SendMessage", params))

    def test_only_an_agent_that_has_lost_the_session_begins_anew(self):
        first = self.send("acp:both", "one", contextId="c")
        self.end_idle()
        busy = [self.start("hang") for _ in range(4)]
        self.refused("acp concurrency limit")
        for sid in busy:
            self.call("POST", "/stop", {"sid": sid})
        self.next_time(error={"code": -32603, "message": "no credit left"})
        self.refused("acp reopen failed: acp error -32603: no credit left")
        self.next_time()
        second = self.send("acp:both", "two", contextId="c")
        self.assertEqual(second["id"], first["id"] + ".2")
        self.end_idle()
        self.next_time(error={"code": -32002, "message": "Resource not found"})
        third = self.send("acp:both", "three", contextId="c")
        self.assertIn("does not remember", third["metadata"]["paihuo"]["note"])
        self.assertIn("RESULT: 1 turns", self.text(third))
        # Nor does one go on that names a way and then does not know it.
        for turn in range(2):
            task = self.send("acp:boasts", "one", contextId="c")
            self.assertEqual("note" in task["metadata"]["paihuo"], turn > 0)
            self.end_idle()

    def test_a_message_that_was_not_sent_names_no_running_task(self):
        sid = self.send("acp:both", "one", contextId="c")["id"]
        self.end_idle()
        self.next_time(gate=self.gate)
        send = "acp:both", "SendMessage", {"message": self.message("two", contextId="c")}
        answer = self.in_background(self.fails, -32004, *send)
        self.until(lambda: "session/resume" in self.methods())
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertIn("acp session was stopped", answer())
        # Now /send is opening it, and no turn has begun.
        answer = self.in_background(self.call, "POST", "/send", {"sid": sid, "text": "hang"})
        self.until(lambda: self.methods().count("session/resume") == 2)
        self.assertIn("acp turn in progress", self.fails(-32004, *send))
        self.open_gate()
        self.assertEqual(answer()[0], 200)
        self.assertIn("still running in this context: %s.2" % sid, self.fails(-32004, *send))
        self.ok("acp:both", "CancelTask", {"id": sid + ".2"})
        # And now it has begun one just before this message.
        real = self.mod.a2a_wait

        def late(*_args):
            self.mod.a2a_wait = real
            status, _payload = self.call("POST", "/send", {"sid": sid, "text": "hang"})
            self.assertEqual(status, 200)

        self.mod.a2a_wait = late
        self.assertIn("still running in this context: %s.3" % sid, self.fails(-32004, *send))


class PluginTest(Memory, PluginCase):
    def setUp(self):
        super().setUp()
        self.memory = os.path.join(self.dir, "memory")
        os.mkdir(self.memory)

    def add(self, **fields):
        args = [STUB, self.memory, "resume,load"]
        return super().add(args=args, accepts=["folder", "model", "effort"], **fields)

    def first(self, **extra):
        sid = self.start("echo:plain", text="one", **extra)
        self.wait(sid)
        self.call("POST", "/stop", {"sid": sid})
        return sid

    def send(self, sid):
        return self.call("POST", "/send", {"sid": sid, "text": "two"})

    def test_it_gets_what_it_got_at_the_start(self):
        self.add(version="1")
        sid = self.first(model="big", effort="high")
        self.add(version="2", concurrent=1)
        self.assertEqual(self.send(sid)[0], 200)
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "2 turns")
        meta = {"target": "plain", "permission": "work", "model": "big", "effort": "high"}
        meta = {"paihuo": meta}
        by_name = dict(self.calls())
        self.assertEqual(by_name["session/new"]["_meta"], meta)
        self.assertEqual(by_name["session/resume"]["_meta"], meta)
        self.assertEqual(self.mod.registry_session(sid)["plugin"], "echo 2")

    def test_it_is_told_the_permission_that_counts_now(self):
        self.add()
        sid = self.first()
        self.add(enabled={"permission": "readonly"})
        self.assertEqual(self.send(sid)[0], 200)
        self.wait(sid)
        told = [
            (name, params["_meta"]["paihuo"]["permission"])
            for name, params in self.calls()
            if name in ("session/new", "session/resume")
        ]
        self.assertEqual(told, [("session/new", "work"), ("session/resume", "readonly")])

    def test_what_the_user_or_the_author_has_changed_counts(self):
        self.add()
        sid = self.first()
        cannot = 400, {"error": "acp session cannot send"}
        self.add(multi_turn=False)
        self.assertEqual(self.send(sid), cannot)
        self.add(api=7)
        status, payload = self.send(sid)
        self.assertEqual((status, payload["error"]), (400, "plugin cannot be used"))
        self.assertIn("api is 7", payload["stderr"])
        gone = 410, {"error": "acp target is gone"}
        self.add(targets=["loud"])
        self.assertEqual(self.send(sid), gone)
        self.enable()
        self.assertEqual(self.send(sid), gone)
        self.assertNotIn("note", self.call("POST", "/stop", {"sid": sid})[1])
        self.add()
        self.assertEqual(self.send(sid)[0], 200)

    def test_one_turn_stays_one_turn(self):
        self.add(multi_turn=False)
        sid = self.first()
        self.assertNotIn("session", self.mod.registry_session(sid))
        self.assertEqual(self.send(sid), (400, {"error": "acp session cannot send"}))
        self.assertNotIn("note", self.call("POST", "/stop", {"sid": sid})[1])


class AcpRestartTest(Memory, unittest.TestCase):
    """The real main() in a child process, as in test_restart.py."""

    boot, call = test_restart.RestartTest.boot, test_restart.RestartTest.call
    end = staticmethod(test_restart.RestartTest.end)

    def setUp(self):
        test_restart.RestartTest.setUp(self)
        self.add_targets()

    def begin(self, name, text):
        body = {"target": "acp:" + name, "text": text}
        return self.call("POST", "/start", body)[1]["sid"]

    def outcome(self, sid):
        self.call("GET", "/wait?sid=%s&timeout=10" % sid)
        return self.call("GET", "/show?sid=%s&extract=result" % sid)[1]["result"]

    def test_a_conversation_goes_on_after_a_restart_and_a_crash(self):
        proc = self.boot()
        idle, busy = self.begin("loads", "one"), self.begin("both", "hang")
        self.assertEqual(self.outcome(idle), "1 turns")
        turns = 2
        for signum, reason in (
            (signal.SIGTERM, "FAIL paihuo stopped"),
            (signal.SIGKILL, "FAIL paihuo restarted"),
        ):
            self.until(lambda: self.methods().count("session/prompt") == 2 * turns - 2)
            self.end(proc, signum)
            proc = self.boot()
            self.assertEqual(self.outcome(busy), reason)
            for sid, text in ((idle, "next"), (busy, "hang")):
                body = {"sid": sid, "text": text}
                self.assertEqual(self.call("POST", "/send", body)[0], 200)
            self.assertEqual(self.outcome(idle), "%d turns" % turns)
            turns += 1

    def test_an_agent_that_outlives_a_crash_comes_first(self):
        """It works on its turn and does not see that nobody listens any more."""

        def send(sid):
            return self.call("POST", "/send", {"sid": sid, "text": "two"})

        proc = self.boot()
        names = "both", "both", "forgets"
        sids = [self.begin(name, "gate " + self.gate) for name in names]
        other, sid, forgetful = sids
        for each in sids:
            log = os.path.join(self.dir, "logs", each + ".md")
            self.until(lambda: os.path.exists(log) and os.path.getsize(log))
        self.end(proc, signal.SIGKILL)
        self.boot(ACP_LEAVE_SEC=4)
        self.assertEqual(self.outcome(sid), "FAIL paihuo restarted")
        began = time.monotonic()
        sent = self.in_background(send, sid)
        stopped = self.in_background(self.call, "POST", "/stop", {"sid": sid})
        status, payload = self.call("POST", "/archive", {"sid": other})
        self.assertEqual((status, payload["note"]), (200, RUNS_ON))
        # To wait for a turn would not help: /wait says that it is over.
        self.assertEqual(sent(), (409, {"error": RUNS_ON}))
        # Nobody may think that it has been stopped.
        self.assertEqual(stopped(), (409, {"error": RUNS_ON}))
        self.assertLess(time.monotonic() - began, 7)
        # One that cannot go on anyway answers as it always did.
        self.assertEqual(send(forgetful), GONE)
        for path in ("/stop", "/archive"):
            status, payload = self.call("POST", path, {"sid": forgetful})
            self.assertEqual((status, payload), (200, {"exit_code": 0, "stdout": "", "stderr": ""}))
        # An agent may need a moment to exit, and then the message goes on.
        sent = self.in_background(send, sid)
        time.sleep(0.5)
        self.assertNotIn("session/resume", self.methods())
        self.open_gate()
        self.assertEqual(sent()[0], 200)
        self.assertEqual(self.outcome(sid), "2 turns")


if __name__ == "__main__":
    unittest.main()
