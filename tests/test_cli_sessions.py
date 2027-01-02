"""CLI targets that go on with a conversation: a new process for every turn."""

import fcntl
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
from tests.harness import LEAN, ROOT, A2aCase, ServerCase, is_running

STUB = os.path.join(ROOT, "tests", "stub_cli_memory.py")
STAYS = "the conversation stays: send continues it"
RUNS_ON = "the command still runs since before paihuo restarted; it cannot be stopped here"


def memory_targets(state):
    """One whose id paihuo makes, and one that says its id itself."""
    args = [LEAN, STUB, state, "--rights", "read", "{session}", "{prompt}"]
    base = {"cmd": sys.executable, "args": args, "resume": ["--resume", "{id}"]}
    base.update(extract="json-field:item.text", error="json-field:error.message")
    return [
        dict(base, name="ours", new=["--new", "{id}"]),
        dict(base, name="theirs", session_id="json-field:thread_id"),
    ]


class Memory(object):
    """Adds the two targets to cli-targets.json in self.dir."""

    def write_targets(self, targets):
        with open(os.path.join(self.dir, "cli-targets.json"), "w") as fh:
            json.dump(targets, fh)

    def add_targets(self):
        self.memory = os.path.join(self.dir, "memory")
        os.mkdir(self.memory)
        with open(os.path.join(self.dir, "cli-targets.json")) as fh:
            self.others = json.load(fh)
        self.gate = os.path.join(self.dir, "gate")
        self.repair()

    def break_command(self, name="ours"):
        """Until add_targets' own entries are written again, it cannot start."""
        rows = [row for row in memory_targets(self.memory) if row["name"] == name]
        self.write_targets([dict(rows[0], cmd="/nonexistent/agent")])

    def repair(self):
        self.write_targets(self.others + memory_targets(self.memory))

    def open_gate(self):
        with open(self.gate, "w"):
            pass

    def calls(self):
        """The arguments of every call of the stub, without its state folder."""
        with open(os.path.join(self.memory, "calls.log")) as fh:
            return [json.loads(line) for line in fh]

    def raw(self, sid):
        """The log as it is, not what /show makes of it."""
        try:
            with open(os.path.join(self.dir, "logs", sid + ".md")) as fh:
                return fh.read()
        except FileNotFoundError:
            return ""

    def until_logged(self, sid, word):
        self.until(lambda: word in self.raw(sid))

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

    def send(self, sid, text):
        return self.call("POST", "/send", {"sid": sid, "text": text})

    def turn(self, sid, text):
        """Send a message, wait for the end of the turn, return the result."""
        status, payload = self.send(sid, text)
        self.assertEqual((status, payload.get("sid")), (200, sid), payload)
        self.wait(sid)
        return self.result(sid)["result"]

    def first(self, name="ours", text="one", **extra):
        sid = self.start("cli:" + name, text=text, **extra)
        self.wait(sid)
        return sid

    def stop(self, sid):
        status, payload = self.call("POST", "/stop", {"sid": sid})
        self.assertEqual((status, payload["exit_code"]), (200, 0))
        return payload

    def kept(self, sid):
        """What a refusal must leave as it was."""
        entry = dict(self.mod.load_registry()["sessions"][sid])
        return entry, self.raw(sid), self.result(sid), self.show(sid)


class TurnTest(SessionCase):
    def test_three_turns_with_the_same_rights(self):
        for name, begin in (("ours", ["--new"]), ("theirs", [])):
            with self.subTest(name):
                sid = self.first(name)
                self.assertEqual(self.result(sid)["result"], "1 turns")
                odd = "-x {id} {prompt} {session}"
                self.assertEqual(self.turn(sid, odd), "2 turns")
                self.assertEqual(self.turn(sid, "--resume x"), "3 turns")
                own = self.mod.load_registry()["sessions"][sid]["session"]
                begin = begin and begin + [own]
                self.assertEqual(
                    self.calls()[-3:],
                    [
                        ["--rights", "read"] + begin + ["one"],
                        ["--rights", "read", "--resume", own, " " + odd],
                        ["--rights", "read", "--resume", own, " --resume x"],
                    ],
                )
                self.assertEqual(self.mod.CLI_LIVE, {})

    def test_a_message_says_what_is_not_used(self):
        sid = self.first()
        body = {"sid": sid, "text": "two", "model": "big"}
        self.assertEqual(self.call("POST", "/send", body)[1]["ignored"], ["model"])
        self.wait(sid)
        self.assertNotIn("ignored", self.send(sid, "three")[1])
        self.wait(sid)

    def test_it_goes_on_after_a_stop_and_a_failure(self):
        for name in ("ours", "theirs"):
            with self.subTest(name):
                sid = self.start("cli:" + name, text="sleep")
                line = self.until(lambda: self.raw(sid).splitlines()[1:])
                child = json.loads(line[0])["child"]
                began = time.monotonic()
                self.assertEqual(self.stop(sid)["note"], STAYS)
                # SIGTERM would neither end the command of the agent nor be waited for.
                self.assertLess(time.monotonic() - began, 2)
                self.assertFalse(is_running(child))
                self.assertEqual(self.wait(sid), "done")
                self.assertEqual(self.result(sid)["result"], "FAIL stopped")
                self.assertEqual(self.turn(sid, "fail"), "FAIL exit 1: no credit left")
                # sleep, (interrupted), fail, go on
                self.assertEqual(self.turn(sid, "go on"), "4 turns")
                self.assertEqual(self.stop(sid)["note"], STAYS)
                self.assertEqual(self.turn(sid, "again"), "5 turns")

    def test_it_goes_on_after_a_timeout(self):
        self.mod.CLI_TURN_HARD_SEC = 1
        sid = self.first("theirs", "sleep")
        self.assertEqual(self.result(sid)["result"], "FAIL timeout after 1s")
        self.assertEqual(self.turn(sid, "go on"), "3 turns")

    def test_an_agent_that_goes_on_under_another_id_is_followed(self):
        sid = self.first("theirs")
        self.assertEqual(self.turn(sid, "move"), "2 turns")
        self.assertEqual(self.turn(sid, "three"), "3 turns")
        # Without a new id the last one counts.
        self.assertTrue(self.turn(sid, "mute").startswith("FAIL exit 1"))
        self.assertEqual(self.turn(sid, "five"), "5 turns")

    def test_only_a_first_turn_that_never_began_leaves_no_conversation(self):
        self.break_command()
        sid = self.first()
        self.assertIn("FAIL cannot start", self.result(sid)["result"])
        self.repair()
        self.assertNotIn("note", self.stop(sid))
        self.assertEqual(self.send(sid, "x")[0], 410)
        sid = self.first()
        self.break_command()
        self.assertIn("FAIL cannot start", self.turn(sid, "x"))
        self.repair()
        self.assertEqual(self.stop(sid)["note"], STAYS)
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_a_turn_has_nothing_of_the_one_before(self):
        sid = self.first()
        self.assertEqual(self.mod.registry_session(sid)["process_exit_code"], 0)
        self.send(sid, "sleep now")
        self.until_logged(sid, "child")
        # After a crash of paihuo this would be all that is known of the turn.
        self.assertIsNone(self.mod.registry_session(sid)["process_exit_code"])
        self.assertEqual(self.rows()[1]["sessions"][0]["preview"]["user"], "sleep now")
        self.stop(sid)
        self.assertEqual(self.rows()[1]["sessions"][0]["preview"]["user"], "sleep now")

    def test_the_agent_behind_a_wrapper_has_time_too(self):
        # The wrapper ends at once, the agent needs a moment to save.
        code = (
            "import signal, subprocess, sys; "
            "signal.signal(signal.SIGINT, signal.SIG_DFL); "
            "subprocess.call(sys.argv[1:])"
        )
        target = memory_targets(self.memory)[0]
        target["args"] = ["-c", code, sys.executable] + target["args"]
        self.write_targets([target])
        sid = self.start("cli:ours", text="sleep")
        self.until_logged(sid, "child")
        child = json.loads(self.raw(sid).splitlines()[1])["child"]
        self.stop(sid)
        self.assertFalse(is_running(child))
        self.assertEqual(self.turn(sid, "two"), "3 turns")

    def test_a_turn_without_a_thread_gives_its_slot_back(self):
        sid = self.first()
        problem = RuntimeError("can't start new thread")
        with mock.patch.object(threading.Thread, "start", side_effect=problem):
            self.assertRaises(RuntimeError, self.mod.cli_send, sid, "x")
        self.assertEqual(self.mod.CLI_LIVE, {})
        self.assertEqual(self.result(sid)["result"], "FAIL cannot start: %s" % problem)
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_of_several_messages_only_one_wins(self):
        sid = self.first()
        got = self.together(4, lambda: self.send(sid, "gate " + self.gate))
        self.assertEqual(sorted(status for status, _payload in got), [200] + [409] * 3)
        errors = {payload.get("error") for _status, payload in got}
        self.assertEqual(errors, {None, "cli turn in progress"})
        self.open_gate()
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "2 turns")

    def test_somebody_may_look_at_the_lock_as_a_turn_begins(self):
        sid = self.first()
        pos = self.mod.pos
        real = pos.flock

        def flock(fd, how):
            if how & pos.LOCK_EX:
                look = open(self.mod.acp_log_path(sid), "rb")
                real(look, pos.LOCK_SH)
                threading.Timer(0.1, look.close).start()
            return real(fd, how)

        with mock.patch.object(pos, "flock", flock):
            self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_a_child_left_behind_does_not_write_into_the_next_turn(self):
        self.mod.CLI_CHILD_WAIT_SEC = 0
        sid = self.first(text="leave " + self.gate)
        self.assertEqual(self.turn(sid, "two"), "2 turns")
        before = self.raw(sid)
        self.open_gate()
        self.until(lambda: os.path.exists(self.gate + ".said"))
        self.assertEqual(self.raw(sid), before)
        self.assertEqual(self.mod.read_cli_stderr(sid), "")

    def test_the_tool_of_mcp_says_that_the_conversation_stays(self):
        sid = self.first()
        status, payload = self.mod.exec_stop({"sid": sid})
        self.assertEqual((status, payload["note"]), (200, STAYS))
        tools = {tool["name"]: tool["description"] for tool in self.mod.MCP_TOOLS}
        self.assertIn("note", tools["stop"])


class RefusalTest(SessionCase):
    def refused(self, sid, status, error):
        before = self.kept(sid)
        got = self.send(sid, "x")
        self.assertEqual((got[0], got[1]["error"]), (status, error))
        self.assertEqual(self.kept(sid), before)
        self.assertNotIn(sid, self.mod.CLI_LIVE)

    def test_a_refusal_leaves_the_last_turn_as_it_was(self):
        sid = self.first()
        jobs = [self.start("cli:sleep") for _ in range(4)]
        self.refused(sid, 429, "cli concurrency limit")
        for job in jobs:
            self.stop(job)
        targets = memory_targets(self.memory)
        without = {k: v for k, v in targets[0].items() if k != "resume"}
        for left in ([targets[1]], [without]):
            self.write_targets(left)
            self.refused(sid, 400, "cli session cannot send")
            self.assertNotIn("note", self.stop(sid))
        self.write_targets(targets)
        self.assertEqual(self.turn(sid, "two"), "2 turns")
        self.mod.STOPPING.set()
        self.refused(sid, 503, "paihuo is stopping")
        self.mod.STOPPING.clear()
        self.call("POST", "/archive", {"sid": sid})
        self.refused(sid, 410, "cli session expired")
        self.assertNotIn("note", self.stop(sid))

    def test_archived_at_the_last_moment(self):
        sid = self.first()
        real = self.mod.begin_cli_turn

        def begin(sid, first=None, **more):
            self.mod.update_registry_session(sid, {"archived": True})
            return real(sid, first, **more)

        self.mod.begin_cli_turn = begin
        before = self.raw(sid)
        self.assertEqual(self.send(sid, "x")[0], 410)
        self.assertEqual((self.raw(sid), self.mod.CLI_LIVE), (before, {}))

    def test_a_message_and_the_archive_at_the_same_moment(self):
        """The message is refused, or its turn is ended with the session."""
        sid, real = self.first(), self.mod.update_registry_session

        def after_a_send(*args):
            self.mod.update_registry_session = real
            self.assertEqual(self.send(sid, "sleep")[0], 200)
            self.until_logged(sid, "child")
            return real(*args)

        self.mod.update_registry_session = after_a_send
        self.assertEqual(self.call("POST", "/archive", {"sid": sid})[0], 200)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")
        self.assertTrue(self.mod.registry_session(sid)["archived"])

    def test_a_message_and_the_cleanup_at_the_same_moment(self):
        """Either the message is sent and nothing is removed, or it is refused."""
        when = time.time() - 10 * 86400
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))
        for name, status in (
            ("last_activity", 200),  # The cleanup has not decided yet.
            ("remove_logs", 404),
            ("forget_sessions", 404),
        ):
            sid, real, replies = self.first(), getattr(self.mod, name), []
            self.mod.update_registry_session(sid, {"at": at})
            for end in (".md", ".stderr.log"):
                os.utime(os.path.join(self.dir, "logs", sid + end), (when, when))

            def after_a_send(*args):
                setattr(self.mod, name, real)
                replies.append(self.send(sid, "two"))
                return real(*args)

            setattr(self.mod, name, after_a_send)
            self.mod.remove_old_sessions(3)
            self.assertEqual([reply[0] for reply in replies], [status], name)
            if status == 200:
                self.wait(sid)
                self.assertEqual(self.result(sid)["result"], "2 turns")
                self.mod.forget_sessions([sid])
            else:
                self.assertEqual(replies[0][1], {"error": "sid not found"})
                self.assertEqual(self.mod.load_registry()["sessions"], {})
                self.assertEqual(self.raw(sid), "")

    def test_without_an_id_there_is_nothing_to_go_on_with(self):
        sid = self.first("theirs", "mute")
        self.refused(sid, 410, "cli session expired")
        self.assertNotIn("note", self.stop(sid))

    def test_the_folder_is_checked_again(self):
        # Not in the workspace, which is allowed whatever is set.
        root = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-test-root-"))
        self.addCleanup(shutil.rmtree, root, True)
        home = os.path.join(root, "app")
        os.makedirs(home)
        self.mod.FOLDER_ROOTS = [root]
        sid = self.first(folder=home)
        self.assertEqual(self.turn(sid, "two"), "2 turns")
        self.mod.FOLDER_ROOTS = []
        before = self.raw(sid)
        status, payload = self.send(sid, "x")
        self.assertEqual(status, 403)
        self.assertIn("folder is not allowed", payload["error"])
        self.mod.FOLDER_ROOTS = [root]
        shutil.rmtree(home)
        self.refused(sid, 400, "folder must be an existing directory")
        self.assertEqual(self.raw(sid), before)

    def test_a_full_disk_does_not_lose_the_conversation(self):
        def full(_data):
            raise OSError("disk full")

        sid = self.first("theirs")
        real, self.mod.save_registry = self.mod.save_registry, full
        before = self.raw(sid)
        self.assertEqual(self.send(sid, "x")[0], 500)
        self.mod.save_registry = real
        self.assertEqual((self.raw(sid), self.mod.CLI_LIVE), (before, {}))
        self.assertEqual(self.turn(sid, "two"), "2 turns")

    def test_a_target_without_resume_is_as_before(self):
        sid = self.start("cli:echo")
        self.wait(sid)
        self.refused(sid, 400, "cli session cannot send")
        self.assertEqual(self.stop(sid), {"exit_code": 0, "stdout": "", "stderr": ""})
        self.assertNotIn("session", self.mod.load_registry()["sessions"][sid])

    def test_a_session_from_before_the_target_could_go_on(self):
        """Its entry has no id, but the output may say it."""
        both = memory_targets(self.memory)
        old = ("name", "cmd", "args", "extract")
        rows = [{key: target[key] for key in old} for target in both]
        for row in rows:
            row["args"] = [arg for arg in row["args"] if arg != "{session}"]
        self.write_targets(rows)
        ours, theirs = self.first("ours"), self.first("theirs")
        self.write_targets(both)
        self.refused(ours, 410, "cli session expired")
        self.assertEqual(self.turn(theirs, "two"), "2 turns")


class ShowTest(SessionCase):
    def lines(self, sid, query=""):
        return [item["text"] for item in self.show(sid, query)["items"]]

    def test_show_has_the_words_and_the_log_the_json(self):
        sid = self.start("cli:ours", text="gate " + self.gate)
        self.until(lambda: self.lines(sid))
        self.assertEqual(self.lines(sid), ["I look", "at it"])
        self.open_gate()
        self.wait(sid)
        said = ["I look", "at it", "I know: gate " + self.gate, "RESULT: 1 turns"]
        self.assertEqual(self.lines(sid), said)
        self.assertEqual(self.show(sid)["markdown"], "\n".join(said))
        self.assertEqual(self.lines(sid, "&limit=2&offset=1"), said[1:3])
        self.assertEqual(json.loads(self.raw(sid).splitlines()[0])["type"], "started")
        [row] = self.rows()[1]["sessions"]
        self.assertEqual(row["preview"]["user"], "\n".join(said)[:80])

    def test_without_words_it_shows_the_output_once_it_is_over(self):
        sid = self.start("cli:theirs", text="sleep")
        self.until(lambda: self.raw(sid))
        shown = self.show(sid)
        self.assertEqual((shown["items"], shown["markdown"]), ([], ""))
        self.stop(sid)
        self.assertEqual(self.show(sid)["markdown"], self.raw(sid))

    def test_a_target_without_resume_shows_its_json(self):
        sid = self.start("cli:json")
        self.wait(sid)
        self.assertEqual(self.lines(sid), ['{"out": [{"text": "from json"}]}'])


class FieldTest(SessionCase):
    def test_the_last_line_that_has_the_field_counts(self):
        target = {"extract_kind": "json-field", "extract_path": "a.b"}
        for text, found in (
            ('{"a": {"b": "one"}}\n{"a": {"b": " two "}}\n{"usage": 1}\n5\n', "two"),
            ('{"a": {"b": "one"}}\n{"a": {"b": null}}\nnoise', "one"),
            ('{\n  "a": {\n    "b": "indented"\n  }\n}\n', "indented"),
            # JSON may hold this character as it is; splitlines() would split there.
            ('{"a": {"b": "two\u2028parts"}}\n{"usage": 1}\n', "two\u2028parts"),
            ('{"a": {"b": ""}}', None),
            ('{"a": 1}\nnoise', None),
            ("[" * 200000, None),
            ("", None),
        ):
            got = self.mod.extract_cli_conclusion(text, target)
            self.assertEqual(got, found, text[:60])

    def test_words_that_the_closing_line_repeats_are_given_once(self):
        for texts, words in (
            (["I try", "I try", "RESULT: ok"], "I try\nI try\nRESULT: ok"),
            ([3, 0, 0, 7], "3\n0\n0\n7"),
            (["I think", "one", "one\n"], "I think\none"),
            (["I think", "cut o", "cut off"], "I think\ncut off"),
            (["one", "", "two"], "one\ntwo"),
            (["one"], "one"),
            ([], ""),
        ):
            log = "\n".join(json.dumps({"a": text}) for text in texts)
            self.assertEqual(self.mod.json_field_words(log, "a"), words)

    def test_a_permission_rule_is_not_a_path(self):
        rules = [
            "Bash(./run-tests.sh)",
            "Edit(src/**)",
            "Read,Bash(npm test),Bash(./x.sh)",
            "Read Edit(src/**)",
            "--allowedTools=Edit(src/**)",
            "Edit,Bash,mcp__*,Read(./.env)",
            "mcp__my-server__get,Edit(src/**)",
        ]
        self.write_targets([dict(memory_targets("x")[0], args=rules + ["{session}"])])
        [target] = self.mod.load_cli_targets()
        self.assertEqual(target["args"], rules + ["{session}"])
        path = os.path.join(self.dir, "a", "run.sh")
        self.assertEqual(self.mod.resolve_cli_exec_path("a/run.sh"), path)

    def test_an_id_is_data(self):
        find = self.mod.cli_session_id
        bad = ("--yolo", "-c", "", " x", "a b", "../x", "/etc/x", "a\nb", "{prompt}")
        for value in bad + ("x" * 201, "x\n", "\u4f60", None, ["x"]):
            self.assertIsNone(find(json.dumps({"id": value}), "id"), value)
        lines = [json.dumps({"id": v}) for v in ("--bad", "2026_a.b:c-d", "second")]
        self.assertEqual(find("noise\n[]\n" + "\n".join(lines), "id"), "2026_a.b:c-d")
        indented = json.dumps({"meta": {"id": 7}}, indent=2)
        self.assertEqual(find(indented, "meta.id"), "7")

    def test_bad_entries_are_skipped(self):
        ours, theirs = memory_targets(self.memory)
        bad = [
            dict(ours, args=["{prompt}"]),
            dict(ours, args=["{session}", "{session}", "{prompt}"]),
            dict(ours, args=["{session}", "--id={session}", "{prompt}"]),
            dict(ours, args=["--id={session}", "{prompt}"]),
            dict(ours, resume=["--resume"]),
            dict(ours, resume="--resume {id}"),
            dict(ours, resume=["{id}", 5]),
            dict(ours, new=["--new"]),
            dict(ours, new="{id}"),
            dict(ours, session_id="json-field:a"),
            dict(ours, error="last-line"),
            dict(theirs, session_id="last-line"),
            dict(theirs, session_id=None),
            dict(theirs, session_id="json-field:"),
        ]
        rows = [dict(row, name="bad-%d" % n) for n, row in enumerate(bad)]
        # Without resume the other fields mean nothing, as before.
        old = {"name": "old", "cmd": "x", "args": ["{session}"], "extract": "last-line"}
        old.update(new=5, session_id=5, error=5)
        self.write_targets(rows + [ours, theirs, old])
        names = [target["name"] for target in self.mod.load_cli_targets()]
        self.assertEqual(names, ["ours", "theirs", "old"])


class A2aTest(Memory, A2aCase):
    def setUp(self):
        super().setUp()
        self.add_targets()

    def test_a_context_goes_on(self):
        for name in ("ours", "theirs"):
            with self.subTest(name):
                target = "cli:" + name
                first = self.send(target, "one", contextId="c")
                second = self.send(target, "two", contextId="c")
                self.assertEqual(second["id"], first["id"] + ".2")
                self.assertNotIn("note", second["metadata"]["paihuo"])
                self.assertEqual(self.text(second), "I know: one, two\nRESULT: 2 turns")
                self.assertEqual(self.task(target, first["id"]), first)
                self.assertEqual(self.text(first), "I know: one\nRESULT: 1 turns")

    def test_the_state_is_that_of_the_latest_turn(self):
        target = dict(memory_targets(self.memory)[0], name="words", extract="last-line")
        script = "import sys; print(sys.argv[-1])"
        target["args"] = ["-c", script, "{session}", "{prompt}"]
        self.write_targets([target])
        states = [
            self.state_of("cli:words", text)
            for text in ("RESULT: FAIL two bugs", "FAIL: 0", "RESULT: FAIL again")
        ]
        self.assertEqual(states, ["FAILED", "COMPLETED", "FAILED"])

    def state_of(self, target, text):
        return self.state(self.send(target, text, contextId="c"))

    def test_a_canceled_task_does_not_end_the_conversation(self):
        first = self.send("cli:ours", "sleep", at_once=True, contextId="c")
        self.until_logged(first["id"], "child")
        task = self.ok("cli:ours", "CancelTask", {"id": first["id"]})
        self.assertEqual(self.state(task), "CANCELED")
        second = self.send("cli:ours", "two", contextId="c")
        self.assertEqual(second["id"], first["id"] + ".2")
        self.assertIn("RESULT: 3 turns", self.text(second))

    def test_a_cancel_that_comes_too_late_spares_the_next_turn(self):
        first = self.send("cli:ours", "one", contextId="c")
        sid, real = first["id"], self.mod.find_a2a_task
        job = self.mod.new_cli_job({"resume": []})
        job["done"].set()
        self.mod.CLI_LIVE[sid] = job  # The turn before, which is just ending.

        def late(target, task_id):
            self.mod.find_a2a_task = real
            self.mod.CLI_LIVE.pop(sid)
            text = "gate " + self.gate
            self.assertEqual(self.mod.cli_send(sid, text)[0], 200)
            return sid, 1, self.working(sid)

        self.mod.find_a2a_task = late
        self.rpc("cli:ours", "CancelTask", {"id": sid})
        self.open_gate()
        self.finished("cli:ours", sid + ".2")
        self.assertEqual(self.mod.registry_session(sid)["result"], "2 turns")

    def working(self, sid):
        """The entry as it was while the first turn ran."""
        entry = json.loads(json.dumps(self.mod.registry_session(sid)))
        entry["inbound"]["turns"][0]["state"] = "working"
        return entry

    def test_a_context_whose_first_turn_never_began_starts_anew(self):
        self.break_command()
        self.assertEqual(self.state_of("cli:ours", "one"), "FAILED")
        self.repair()
        second = self.send("cli:ours", "two", contextId="c")
        self.assertIn("does not remember", second["metadata"]["paihuo"]["note"])
        third = self.send("cli:ours", "three", contextId="c")
        self.assertEqual(third["id"], second["id"] + ".2")
        self.assertIn("RESULT: 2 turns", self.text(third))

    def test_a_finished_task_keeps_its_text_when_the_entry_changes(self):
        first = self.send("cli:ours", "one", contextId="c")
        target = dict(memory_targets(self.memory)[0], extract="last-line")
        self.write_targets([target])
        second = self.send("cli:ours", "two", contextId="c")
        self.assertIn('"usage": 1', self.text(second))
        self.assertEqual(self.task("cli:ours", first["id"]), first)

    def test_a_stop_just_before_a_turn_stops_that_turn(self):
        sid = self.send("cli:ours", "one", contextId="c")["id"]
        real = self.mod.stop_cli_job

        def late(*args):
            self.mod.stop_cli_job = real
            self.assertFalse(real(*args))
            self.assertEqual(self.mod.cli_send(sid, "sleep")[0], 200)
            self.until_logged(sid, "child")
            return False

        self.mod.stop_cli_job = late
        self.mod.cli_stop(sid)
        self.assertEqual(self.state(self.task("cli:ours", sid + ".2")), "CANCELED")

    def test_a_full_paihuo_does_not_forget_the_conversation(self):
        first = self.send("cli:ours", "one", contextId="c")
        real = self.mod.cli_next_turn
        # Full only for this moment: a new session, without memory, could start.
        self.mod.cli_next_turn = lambda *_args: self.mod.no_slot("cli") + (0,)
        message = self.message("two", contextId="c")
        reason = self.fails(-32603, "cli:ours", "SendMessage", {"message": message})
        self.assertEqual(reason, "cli concurrency limit")
        self.mod.cli_next_turn = real
        second = self.send("cli:ours", "two", contextId="c")
        self.assertEqual(second["id"], first["id"] + ".2")

    def test_the_card_says_which_target_remembers(self):
        cards = [self.mod.a2a_card("cli:" + name, "x") for name in ("ours", "echo")]
        said = [card["skills"][0]["description"] for card in cards]
        self.assertIn("same contextId", said[0])
        self.assertIn("without memory", said[1])


class CleanupTest(SessionCase):
    def make_old(self, sid):
        self.mod.update_registry_session(sid, {"at": "2020-01-01T00:00:00Z"})
        for path in (self.mod.acp_log_path(sid), self.mod.acp_stderr_path(sid)):
            os.utime(path, (0, 0))

    def test_an_old_session_goes_unless_it_has_just_got_a_message(self):
        sid = self.first()
        self.make_old(sid)
        real = self.mod.claim_conversations

        def after_a_message(sids, oldest):
            self.assertEqual(sids, {sid})
            self.assertEqual(self.send(sid, "gate " + self.gate)[0], 200)
            self.until_logged(sid, "I look")
            self.make_old(sid)  # Now only the running turn speaks for it.
            return real(sids, oldest)

        self.mod.claim_conversations = after_a_message
        self.mod.remove_old_sessions(3)
        self.mod.claim_conversations = real
        self.open_gate()
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "2 turns")
        self.make_old(sid)
        self.mod.remove_old_sessions(3)
        self.assertEqual(self.send(sid, "x")[0], 404)
        self.assertEqual(self.mod.load_registry()["sessions"], {})


class CliRestartTest(Memory, unittest.TestCase):
    """The real main() in a child process, as in test_restart.py."""

    boot, call = test_restart.RestartTest.boot, test_restart.RestartTest.call
    end = staticmethod(test_restart.RestartTest.end)

    def setUp(self):
        test_restart.RestartTest.setUp(self)
        self.add_targets()

    def begin(self, name, text):
        body = {"target": "cli:" + name, "text": text}
        return self.call("POST", "/start", body)[1]["sid"]

    def send(self, sid, text):
        return self.call("POST", "/send", {"sid": sid, "text": text})

    def outcome(self, sid):
        self.call("GET", "/wait?sid=%s&timeout=10" % sid)
        return self.call("GET", "/show?sid=%s&extract=result" % sid)[1]["result"]

    def test_a_conversation_goes_on_after_a_restart(self):
        # As from a script with "&". What paihuo starts must not ignore SIGINT too.
        proc = self.boot(sigint="SIG_IGN")
        idle = self.begin("theirs", "one")
        self.outcome(idle)
        busy = self.begin("ours", "sleep by-default")
        self.until_logged(busy, "child")
        self.assertEqual(self.end(proc, signal.SIGTERM), 0)
        self.boot()
        self.assertEqual(self.outcome(busy), "FAIL paihuo stopped")
        for sid, result in ((idle, "2 turns"), (busy, "3 turns")):
            self.assertEqual(self.send(sid, "two")[0], 200)
            self.assertEqual(self.outcome(sid), result)

    def test_a_command_that_outlives_a_crash_comes_first(self):
        proc = self.boot()
        other, sid = [self.begin("theirs", "gate " + self.gate) for _ in range(2)]
        for each in (other, sid):
            self.until_logged(each, "I look")
        self.end(proc, signal.SIGKILL)
        self.boot()
        self.assertEqual(self.outcome(sid), "FAIL paihuo restarted")
        status, payload = self.send(sid, "two")
        self.assertEqual((status, payload["error"]), (409, "cli turn in progress"))
        # Nobody may think that it has been stopped.
        status, payload = self.call("POST", "/stop", {"sid": sid})
        self.assertEqual((status, payload), (409, {"error": RUNS_ON}))
        status, payload = self.call("POST", "/archive", {"sid": other})
        self.assertEqual((status, payload["note"]), (200, RUNS_ON))
        self.assertEqual(self.outcome(sid), "FAIL paihuo restarted")
        self.open_gate()
        self.until(lambda: self.send(sid, "two")[0] == 200)
        self.assertEqual(self.outcome(sid), "2 turns")


if __name__ == "__main__":
    unittest.main()
