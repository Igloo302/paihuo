"""examples/antigravity: tasks of paihuo in the Antigravity app, with a stand-in for it."""

import json
import os
import re
import socket
import threading
import time
import unittest
import uuid
from unittest import mock

from tests.harness import is_running
from tests.stub_antigravity import IDLE, RUNNING, STOP, SidecarCase, StubApp

NOT_SURE = "did not confirm that it stopped"
NOTE = (
    "This task runs in the Antigravity app. Answer its questions there. "
    "If /stop is not confirmed, stop it there."
)
WAITING = "Antigravity is waiting for you: answer its question in the app."


class TaskTest(SidecarCase):
    def test_a_task_begins_a_conversation_and_ends_with_its_result(self):
        sid, cid = self.begin("say plum", report=True)
        [args] = self.app.sent()
        self.assertEqual(args[:2], ["new-conversation", "--"])
        self.assertTrue(args[2].startswith("say plum\n"))
        self.assertIn("RESULT:", args[2])
        self.assertEqual(list(self.app.states), [cid])
        self.app.says(cid, "Here it is.\nRESULT: plum")
        ended = "waiting_for_input", "plum", "Here it is.\nRESULT: plum"
        self.assertEqual(self.ends(sid), ended)
        self.assertEqual(len(self.app.sent()), 1)
        self.assertEqual(self.app.asked("CreateConversation"), [])

    def test_send_goes_on_in_the_same_conversation(self):
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: one")
        self.assertEqual(self.ends(sid)[1], "one")
        said = {"again": "again", "-x \u674e\n\"q\" $HOME": " -x \u674e\n\"q\" $HOME"}
        for number, (text, sent) in enumerate(said.items()):
            self.send(sid, text)
            self.assertEqual(self.app.sent()[-1], ["send-message", cid, sent])
            # Idle again, but nothing new was said: the old answer does not count.
            self.app.states[cid] = IDLE
            self.goes_on(sid)
            self.app.says(cid, "RESULT: %d" % number)
            self.assertEqual(self.ends(sid)[1:], (str(number), "RESULT: %d" % number))
        self.assertEqual(len(self.app.states), 1)

    def test_a_restart_of_either_side_does_not_end_the_conversation(self):
        sid, cid = self.begin()
        self.restart_sidecar()  # In the middle of a turn, as with the app.
        self.app.says(cid, "RESULT: one")
        self.assertEqual(self.ends(sid)[1], "one")
        self.restart_paihuo()
        self.send(sid)
        self.app.says(cid, "RESULT: two")
        self.assertEqual(self.ends(sid)[1], "two")
        self.restart_sidecar()
        self.send(sid)
        self.app.says(cid, "RESULT: three")
        self.assertEqual(self.ends(sid)[1], "three")
        self.assertEqual([args[0] for args in self.app.sent()[1:]], ["send-message"] * 2)

    def test_show_tells_the_latest_and_where_the_task_runs(self):
        sid, cid = self.begin()
        self.until(lambda: self.markdown(sid) == NOTE)
        self.app.says(cid, "I look.", RUNNING, tool_calls=[{"name": "ls"}])
        self.until(lambda: self.markdown(sid) == NOTE + "\n\nI look.")
        self.app.step(cid, "RUN_COMMAND", "a private file")
        self.app.says(cid, "RESULT: two files")
        self.assertEqual(self.ends(sid)[2], "RESULT: two files")

    def test_a_question_of_the_app_keeps_the_task_running(self):
        for state in (RUNNING, IDLE):
            with self.subTest(state=state):
                self.side.GIVE_UP_SEC = 0.2
                sid, cid = self.begin()
                self.app.says(cid, "May I?", RUNNING, tool_calls=[{"name": "curl"}])
                self.app.step(cid, "RUN_COMMAND", "curl", "WAITING")
                self.app.states[cid] = state
                text = "%s\n%s\n\nMay I?" % (WAITING, NOTE)
                self.until(lambda: self.markdown(sid) == text)
                self.goes_on(sid)
                self.assertIsNone(self.row(sid, "/pending"))
                self.app.states[cid] = RUNNING
                self.app.step(cid, "RUN_COMMAND", "output")
                self.until(lambda: WAITING not in self.markdown(sid))
                self.app.says(cid, "RESULT: ok")
                self.assertEqual(self.ends(sid)[1], "ok")

    def test_an_open_tool_call_is_not_the_end(self):
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: not yet", tool_calls=[{"name": "ls"}])
        self.goes_on(sid)
        self.app.says(cid, "RESULT: now")
        self.assertEqual(self.ends(sid)[1], "now")

    def test_an_answer_counts_only_after_a_quiet_time(self):
        self.side.QUIET_SEC = 2
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: first")
        self.goes_on(sid)
        self.app.says(cid, "RESULT: second")
        self.assertEqual(self.ends(sid)[1], "second")

    def test_the_user_goes_on_in_the_app(self):
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: first", RUNNING)
        self.app.step(cid, "USER_INPUT", "no, the other one")
        self.app.states[cid] = IDLE
        self.goes_on(sid)
        self.app.says(cid, "RESULT: second")
        self.assertEqual(self.ends(sid)[1], "second")

    def test_the_user_stops_it_in_the_app(self):
        sid, cid = self.begin()
        self.app.says(cid, "I look.", RUNNING, tool_calls=[{"name": "ls"}])
        self.app.says(cid, "", status="CANCELED")
        result = "FAIL canceled by the remote agent: stopped in the app"
        self.assertEqual(self.ends(sid), ("failed", result, "stopped in the app\n\nI look."))

    def test_an_error_of_the_app(self):
        self.side.RETRY_SEC = 3
        sid, cid = self.begin()
        self.app.step(cid, "ERROR_MESSAGE", "", error="overloaded")
        self.app.states[cid] = IDLE
        self.goes_on(sid)
        self.app.says(cid, "RESULT: the second try")  # The app does that by itself.
        self.assertEqual(self.ends(sid)[1], "the second try")
        self.side.RETRY_SEC = 0.2
        self.send(sid)
        reason = "no\n%s at %s %s" % (self.app.token, self.app.address, "x" * 300)
        self.app.step(cid, "ERROR_MESSAGE", "", error=reason)
        self.app.states[cid] = IDLE
        result = self.fails(sid)
        self.assertRegex(result, r"^FAIL no \[token\] at \[app\] x+$")
        self.assertEqual(len(result), len("FAIL ") + 200)

    def test_a_long_silence_does_not_count_before_the_app_is_idle(self):
        """Such as a command that writes nothing for minutes, or a second try."""
        call = {"tool_calls": [{"name": "run"}]}
        steps = {"PLANNER_RESPONSE": call, "ERROR_MESSAGE": {"error": "overloaded"}}
        for kind, fields in steps.items():
            for restart in (False, True):
                with self.subTest(kind=kind, restart=restart):
                    sid, cid = self.begin()
                    self.app.step(cid, kind, "I look.", **fields)
                    self.age(cid, 200)
                    self.goes_on(sid, 0.2)
                    self.app.states[cid] = IDLE  # The last step comes a moment later.
                    if restart:
                        self.restart_sidecar()
                    self.goes_on(sid)
                    self.app.says(cid, "RESULT: ok")
                    self.assertEqual(self.ends(sid)[1], "ok")

    def test_send_after_a_turn_that_failed_long_ago(self):
        sid, cid = self.begin()
        self.side.RETRY_SEC = 0.1
        self.app.step(cid, "ERROR_MESSAGE", "", error="overloaded")
        self.app.states[cid] = IDLE
        self.assertEqual(self.fails(sid), "FAIL overloaded")
        self.age(cid, 200)
        self.restart_sidecar()
        self.app.late = True
        self.send(sid)
        self.assertEqual(self.app.sent()[-1], ["send-message", cid, "more"])
        self.side.IDLE_SINCE[cid] = time.monotonic() - 200
        self.goes_on(sid)  # The new turn has its own time.

    def test_four_at_once(self):
        pairs = self.together(4, self.begin)
        self.assertEqual(self.call("POST", "/start", {
            "target": "a2a:antigravity", "text": "one too many"})[0], 429)
        for _sid, cid in pairs:
            self.app.says(cid, "RESULT: " + cid)
        for sid, cid in pairs:
            self.assertEqual(self.ends(sid)[1], cid)
        self.assertEqual(len(self.app.sent()), 4)

    def test_only_one_message_at_a_time(self):
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: one")
        self.ends(sid)
        send = self.app.agentapi
        self.app.agentapi = lambda *args: send(*args)[:2] + (0.5,)
        got = self.together(2, lambda: self.rpc("SendMessage", self.message("x", cid)))
        [refusal] = [value for value in got if "code" in value]
        busy = "the conversation is busy in Antigravity"
        self.assertEqual(refusal, {"code": -32004, "message": busy})
        self.assertEqual(len(self.app.sent()), 2)

    def test_a_message_while_the_user_works_in_the_app(self):
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: one")
        self.ends(sid)
        self.app.begin(cid, "USER_INPUT", "something else")
        self.send(sid)
        busy = "FAIL the conversation is busy in Antigravity (-32004)"
        self.assertEqual(self.fails(sid), busy)
        self.assertEqual(len(self.app.sent()), 1)
        self.app.says(cid, "There.")
        time.sleep(0.2)
        self.send(sid)
        self.assertEqual(len(self.app.sent()), 2)

    def test_the_app_is_away_for_a_moment(self):
        sid, cid = self.begin()
        self.app.fault("GetConversation", 503, times=2)
        self.until(lambda: not self.app.faults["GetConversation"])
        self.side.CALL_SEC = 0.1
        self.app.fault("GetConversation", delay=0.5)
        self.until(lambda: not self.app.faults["GetConversation"])
        self.side.CALL_SEC = 10
        self.app.says(cid, "RESULT: ok")
        self.assertEqual(self.ends(sid)[1], "ok")

    def test_the_app_stays_away(self):
        sid, _cid = self.begin()
        self.app.fault("GetConversation", 503, times=99)
        away = "Antigravity does not answer; the task may still be running in the app"
        self.assertEqual(self.fails(sid), "FAIL %s (-32603)" % away)

    def test_the_conversation_is_gone(self):
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: one")
        self.ends(sid)
        state = self.app.states.pop(cid)
        self.send(sid)
        gone = "FAIL the conversation is no longer in Antigravity (-32001)"
        self.assertEqual(self.fails(sid), gone)
        self.app.states[cid] = state
        turn = {"turn": 1, "start": 0, "at": 0.0, "canceled": False}
        other = json.dumps({"../" + cid: turn})
        for text in (None, "{", '{"%s": {"turn": "1"}}' % cid, "[]", other):
            with self.subTest(table=text):
                path = os.path.join(self.app.data, "conversations.json")
                os.unlink(path)
                if text is not None:
                    with open(path, "w") as fh:
                        fh.write(text)
                self.restart_sidecar()
                self.assertEqual(self.side.TABLE, {})
                self.send(sid)
                self.assertEqual(self.fails(sid), "FAIL unknown conversation (-32602)")
                self.side.keep(cid, turn)
        self.assertEqual(len(self.app.sent()), 1)


class StopTest(SidecarCase):
    def test_stop(self):
        sid, cid = self.begin()
        self.app.says(cid, "I look.", RUNNING, tool_calls=[{"name": "ls"}])
        self.until(lambda: "I look." in self.markdown(sid))
        # With the note, unless paihuo's own question was faster than the stop.
        self.assertIn(self.stop(sid), ("I look.", NOTE + "\n\nI look."))
        self.assertEqual(self.app.asked(STOP), [{"cascadeId": cid}])
        self.assertEqual(self.app.states[cid], IDLE)
        self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 410)
        task = self.rpc("GetTask", {"id": cid + ":1"})
        self.assertEqual(task["status"], {"state": "TASK_STATE_CANCELED"})
        self.assertEqual(task["artifacts"][0]["parts"], [{"text": "I look."}])

    def test_the_stop_call_does_not_work(self):
        old = "this version of Antigravity does not know the stop call"
        other = "Antigravity did not take the stop call"
        cases = [(404, "404 page not found", old), (501, "{}", old),
                 (400, '{"code": "unimplemented"}', old), (500, "", other)]
        for status, body, reason in cases:
            with self.subTest(status=status):
                sid, cid = self.begin()
                self.app.fault("CancelCascadeInvocation", status, body, times=2)
                self.assertRegex(self.stop(sid), "^%s\n.*%s" % (re.escape(NOTE), NOT_SURE))
                error = self.rpc("CancelTask", {"id": cid + ":1"})
                message = reason + "; stop the task in the app"
                self.assertEqual(error, {"code": -32002, "message": message})
                self.assertEqual(self.app.states[cid], RUNNING)

    def test_the_stop_call_has_no_effect(self):
        self.app.stops = False
        sid, cid = self.begin()
        text = self.stop(sid)
        self.assertIn(NOTE, text)
        self.assertIn(NOT_SURE, text)
        self.assertEqual(len(self.app.asked(STOP)), 1)
        self.app.says(cid, "RESULT: done")
        self.until(lambda: self.rpc("GetTask", {"id": cid + ":1"})["artifacts"])

    def test_the_turn_ended_just_before(self):
        self.mod.REMOTE_POLL_SEC = self.mod.REMOTE_POLL_MAX_SEC = 30
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: done")
        time.sleep(0.3)
        self.assertNotIn(NOT_SURE, self.stop(sid))
        self.assertEqual(self.app.asked(STOP), [])

    def test_the_turn_had_not_begun(self):
        """The stop call then does nothing, and the app would still begin."""
        self.side.CANCEL_SEC = 1
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: one")
        self.ends(sid)
        self.app.tells = [(0, "{}", 0)]
        self.send(sid)
        self.assertIn(NOT_SURE, self.stop(sid))

    def test_a_stop_before_the_app_works_on_the_message(self):
        """Idle then means that it has not begun, so it has to be stopped once more."""
        self.app.late = True
        for logs in (self.app.logs, []):  # With the message in the transcript or not.
            with self.subTest(logs=logs):
                self.app.logs, before = logs, len(self.app.asked(STOP))
                sid, cid = self.begin()
                stop = threading.Thread(target=self.call, args=("POST", "/stop", {"sid": sid}))
                stop.start()
                self.until(lambda: len(self.app.asked(STOP)) > before)
                time.sleep(0.3)
                self.app.states[cid] = RUNNING
                stop.join()
                self.assertNotIn(NOT_SURE, self.markdown(sid))
                self.assertEqual(len(self.app.asked(STOP)), before + 2)
                self.assertEqual(self.app.states[cid], IDLE)

    def test_a_question_that_outlives_the_stop(self):
        self.side.CANCEL_SEC = 1
        self.app.stops = False
        sid, cid = self.begin()
        self.app.step(cid, "RUN_COMMAND", "rm", "WAITING")
        self.app.states[cid] = IDLE
        self.assertIn(NOT_SURE, self.stop(sid))
        self.assertEqual(len(self.app.asked(STOP)), 1)

    def test_a_stop_while_the_app_is_slow(self):
        self.mod.REMOTE_POLL_SEC = self.mod.REMOTE_POLL_MAX_SEC = 30
        self.side.CANCEL_ASK_SEC = 0.2
        for fault in ({"status": 503}, {"delay": 0.5}):
            with self.subTest(fault=fault):
                sid, cid = self.begin()
                self.app.fault("GetConversation", **fault)
                self.assertNotIn(NOT_SURE, self.stop(sid))
                self.assertEqual(self.app.states[cid], IDLE)

    def test_a_stop_before_the_message_is_out(self):
        idle = {"state": {"runState": IDLE}}
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: one")
        self.ends(sid)
        for method, begin in (
            ("ListConversations", lambda: self.start("a2a:antigravity")),
            ("GetConversation", lambda: self.call("POST", "/send", {"sid": sid, "text": "x"})),
        ):
            with self.subTest(method=method):
                before = len(self.app.asked(method))
                self.app.fault(method, body=idle, delay=1.5)
                begin()
                self.until(lambda: len(self.app.asked(method)) > before)
                [turn] = self.mod.REMOTE_LIVE
                self.assertIn(NOT_SURE, self.stop(turn))
                time.sleep(1.8)
                self.assertEqual(len(self.app.sent()), 1)

    def test_a_stop_while_the_message_goes_out(self):
        """paihuo does not wait for the id then, so the sidecar has to stop the task."""
        agentapi = self.app.agentapi
        for again in (False, True):
            with self.subTest(again=again):
                before = len(self.app.asked(STOP))
                if again:
                    sid, cid = self.begin()
                    self.app.says(cid, "RESULT: one")
                    self.ends(sid)
                sent = len(self.app.sent())
                self.app.agentapi = lambda *args: agentapi(*args)[:2] + (1.5,)
                if again:
                    self.call("POST", "/send", {"sid": sid, "text": "x"})
                else:
                    sid = self.start("a2a:antigravity")
                self.until(lambda: len(self.app.sent()) > sent)
                self.assertIn(NOT_SURE, self.stop(sid))
                self.app.agentapi = agentapi
                self.until(lambda: set(self.app.states.values()) == {IDLE})
                self.assertEqual(len(self.app.asked(STOP)), before + 1)

    def test_a_stop_does_not_wait_for_a_message(self):
        sid, cid = self.begin()
        self.app.tells = [(0, "{}", 3)]
        start = threading.Thread(target=self.rpc, args=("SendMessage", self.message("x")))
        start.start()
        self.addCleanup(start.join)
        self.until(lambda: len(self.app.sent()) == 2)
        began = time.monotonic()
        self.assertNotIn(NOT_SURE, self.stop(sid))
        self.assertLess(time.monotonic() - began, 2)

    def test_the_time_limit_stops_the_task(self):
        self.targets(self.config(timeout=1))
        sid, cid = self.begin()
        self.assertEqual(self.fails(sid), "FAIL timeout after 1s")
        self.assertEqual(self.app.states[cid], IDLE)
        self.send(sid)
        self.assertEqual(self.app.sent()[-1], ["send-message", cid, "more"])


class TranscriptTest(SidecarCase):
    def test_the_transcript_got_shorter(self):
        sid, cid = self.begin("a long text " * 20)
        self.app.says(cid, "RESULT: one")
        self.ends(sid)
        self.send(sid)
        for name in self.app.logs:
            os.truncate(os.path.join(self.app.folder(cid), name), 10)
        self.app.states[cid] = IDLE
        changed = "the conversation was changed in the app; read the answer there"
        self.assertEqual(self.fails(sid), "FAIL " + changed)

    def test_only_the_older_name(self):
        self.app.logs = ["transcript.jsonl"]
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: ok")
        self.assertEqual(self.ends(sid)[1], "ok")

    def test_lines_that_are_no_steps(self):
        sid, cid = self.begin()
        self.app.write(cid, '[1]\n\n"x"\n%s\n{"type": 5, "content": {}}\n' % ("[" * 9999))
        self.app.states[cid] = IDLE
        self.app.write(cid, '{"type": "PLANNER_RESPONSE", "content": "RESULT: ')
        self.goes_on(sid)
        self.app.write(cid, 'whole \\ud83d"}\n')
        self.assertEqual(self.ends(sid)[1], "whole \ufffd")

    def test_a_very_long_transcript(self):
        self.side.READ_MAX = 1000
        sid, cid = self.begin("x" * 5000)
        self.app.says(cid, "RESULT: ok")
        self.assertEqual(self.ends(sid)[1], "ok")

    def test_run_states_that_nobody_knows(self):
        self.app.wraps = True
        self.side.GIVE_UP_SEC = 0.5
        self.side.UNSURE_SEC = 0.1
        for state, shown in (("RUN_STATE_NEW", "RUN_STATE_NEW"), (None, "?"), ("a b", "?")):
            with self.subTest(state=state):
                sid, cid = self.begin()
                self.app.says(cid, "RESULT: ok", state)
                self.assertEqual(self.ends(sid)[1], "ok")
                self.send(sid)
                self.app.says(cid, "I look.", state, tool_calls=[{"name": "ls"}])
                reason = "Antigravity is silent (%s) without a final answer; " % shown
                activity, result, text = self.ends(sid)
                self.assertEqual(result, "FAIL %sthe task may still be running in the app" % reason)
                self.assertTrue(text.endswith("\n\nI look."), text)

    def test_a_text_in_the_middle_of_the_work(self):
        """An app that does not say that it is idle may go on after it."""
        for state in ("RUN_STATE_NEW", None):
            with self.subTest(state=state):
                self.side.UNSURE_SEC = 30
                sid, cid = self.begin()
                self.app.says(cid, "I will run the tests now.", state)
                self.goes_on(sid)
                self.app.step(cid, "RUN_COMMAND", "make test", "RUNNING")
                self.side.UNSURE_SEC = 0.1
                self.goes_on(sid, 0.2)
                self.app.says(cid, "RESULT: ok", state)
                self.assertEqual(self.ends(sid)[1], "ok")

    def test_so_far_running_transitions(self):
        so_far = self.side.so_far
        planner = {"type": "PLANNER_RESPONSE", "status": "RUNNING", "content": "working"}
        self.assertEqual(so_far([planner]), ("working", "open", ""))
        final = {"type": "PLANNER_RESPONSE", "status": "DONE", "content": "I will run."}
        running = {"type": "RUN_COMMAND", "status": "RUNNING", "content": "ls"}
        self.assertEqual(so_far([final, running]), ("I will run.", "open", ""))
        canceled = {"type": "PLANNER_RESPONSE", "status": "CANCELED", "content": ""}
        self.assertEqual(so_far([canceled, running]), ("", "canceled", ""))
        errored = {"type": "ERROR_MESSAGE", "status": "DONE", "error": "boom"}
        self.assertEqual(so_far([errored, running]), ("", "error", "boom"))

    def test_an_app_without_a_run_state(self):
        """The transcript decides then; the task is in the app already."""
        self.side.UNSURE_SEC = 0.1
        cases = [(404, "404 page not found"), (501, "{}"), (400, "{}"), (401, "{}"),
                 (200, "<html>")]
        for status, body in cases:
            with self.subTest(status=status):
                sid, cid = self.begin()
                self.app.fault("GetConversation", status, body, times=9999)
                self.goes_on(sid)
                self.app.says(cid, "RESULT: ok")
                self.assertEqual(self.ends(sid)[1], "ok")
                before = len(self.app.sent())
                self.send(sid)  # But this can still be left alone.
                self.assertIn("; nothing was sent (-32603)", self.fails(sid))
                self.assertEqual(len(self.app.sent()), before)
                self.app.faults.clear()

    def test_no_transcript(self):
        self.side.GIVE_UP_SEC = 0.3
        self.app.logs = []
        sid, cid = self.begin()
        self.goes_on(sid)
        self.app.states[cid] = IDLE
        reason = "the turn is over, but its transcript was not found; read the answer in the app"
        self.assertEqual(self.fails(sid), "FAIL " + reason)


class NoFitTest(SidecarCase):
    """What a version of the app that differs leads to."""

    def nothing_started(self, reason, **env):
        with self.subTest(reason=reason), mock.patch.dict(os.environ, env):
            result = "FAIL %s; nothing was started (-32603)" % reason
            self.assertEqual(self.fails(), result)
            self.assertEqual(self.app.sent(), [])

    def test_what_the_app_gives_is_not_enough(self):
        no_address = "Antigravity gave the sidecar no local address"
        for address in ("", "192.0.2.1:80", "127.0.0.1:80@192.0.2.1:80", "127.0.0.1"):
            self.nothing_started(no_address, ANTIGRAVITY_LS_ADDRESS=address)
        no_token = "Antigravity gave the sidecar no token"
        self.nothing_started(no_token, ANTIGRAVITY_CSRF_TOKEN="")
        self.nothing_started("agentapi was not found", PATH="/nonexistent")
        self.assertEqual(self.app.asked("ListConversations"), [])

    def test_the_service_of_the_app_differs(self):
        token = "Antigravity refused the token it gave the sidecar (HTTP %d); " \
                "switch the plugin off and on"
        old = "this version of Antigravity does not know ListConversations"
        odd = "Antigravity gave no usable answer to ListConversations"
        cases = [(401, "{}", token % 401), (403, "{}", token % 403),
                 (404, "404 page not found", old), (501, '{"code": "unimplemented"}', old),
                 (200, "<html>", odd), (200, "[]", odd), (400, "{}", odd),
                 (503, "", "Antigravity does not answer")]
        for status, body, reason in cases:
            self.app.fault("ListConversations", status, body)
            self.nothing_started(reason)
        os.unlink(os.path.join(self.app.tools, "agentapi"))
        self.nothing_started("agentapi was not found")

    def test_an_answer_without_end(self):
        self.app.fault("ListConversations", body='{"x": "%s"}' % ("x" * 5_000_000))
        self.nothing_started("Antigravity gave no usable answer to ListConversations")
        self.side.CALL_SEC = 0.5
        door = socket.create_server(("127.0.0.1", 0))
        door.settimeout(5)
        self.addCleanup(door.close)

        def drip():
            conn, _address = door.accept()
            with conn:
                conn.recv(65536)
                try:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n")
                    for _ in range(30):
                        conn.sendall(b" ")
                        time.sleep(0.1)
                except OSError:
                    pass  # The sidecar has hung up.

        thread = threading.Thread(target=drip)
        thread.start()
        self.addCleanup(thread.join)
        began = time.monotonic()
        address = "127.0.0.1:%d" % door.getsockname()[1]
        with mock.patch.dict(os.environ, ANTIGRAVITY_LS_ADDRESS=address):
            self.assertIn("; nothing was started", self.fails())
        self.assertLess(time.monotonic() - began, 2)

    def test_a_redirect_is_not_followed_and_no_proxy_is_used(self):
        other = StubApp(os.path.join(self.dir, "other"))
        self.addCleanup(other.close)
        place = "http://%s/product.v1.ConversationService/ListConversations" % other.address
        self.app.fault("ListConversations", 307, headers={"Location": place})
        self.nothing_started("Antigravity gave no usable answer to ListConversations")
        self.assertEqual(other.calls, [])
        self.set_env(http_proxy="http://" + other.address, no_proxy="")
        _sid, cid = self.begin()
        self.assertEqual((list(self.app.states), other.calls), ([cid], []))

    def test_new_conversation(self):
        look = "look in the app before you start it again"
        unnamed = "Antigravity took the task but named no conversation; " + look
        doubt = "; the task may be running, " + look
        late = "agentapi did not end in 2 s" + doubt
        failed = "agentapi new-conversation failed"
        ids = [str(uuid.uuid4()) for _ in range(2)]
        dial = "no %s at %s" % (self.app.token, self.app.address)
        cases = [
            ((1, '{"error": "deadline\\n exceeded"}', 0), failed + ": deadline exceeded" + doubt),
            ((0, '{"response": {}, "error": "%s"}' % dial, 0),
             failed + ": no [token] at [app]" + doubt),
            ((1, '{"error": {"message": "x"}}', 0), failed + ": x" + doubt),
            ((3, "", 0), failed + " (exit code 3)" + doubt),
            ((0, "", 0), unnamed),
            ((0, "{", 0), unnamed),
            ((0, " ".join(ids), 0), unnamed),
            ((0, "", 20), late),
        ]
        for tell, reason in cases:
            with self.subTest(tell=tell):
                self.side.AGENTAPI_SEC = 2 if tell[2] else 60
                self.app.tells, before = [tell], len(self.app.sent())
                self.assertEqual(self.fails(), "FAIL %s (-32603)" % reason)
                self.assertEqual(len(self.app.sent()), before + 1)
        self.until(lambda: not is_running(self.app.pid))  # The late one was ended.

    def test_an_id_in_plain_text_is_enough(self):
        cid = str(uuid.uuid4())
        self.app.tells = [(0, "Created conversation %s\n" % cid, 0)]
        self.app.begin(cid, "USER_INPUT", "x")
        sid, found = self.begin()
        self.assertEqual(found, cid)
        self.app.says(cid, "RESULT: ok")
        self.assertEqual(self.ends(sid)[1], "ok")

    def test_an_id_in_the_text_of_the_task_is_not_taken(self):
        other = str(uuid.uuid4())
        _sid, cid = self.begin("look at " + other)
        self.assertEqual(list(self.app.states), [cid])
        self.app.begin(other, "USER_INPUT", "of the user")
        self.app.says(other, "RESULT: of the user")
        said = {"newConversation": {"id": "c-1", "prompt": "look at %s\n" % other}}
        self.app.tells = [(0, json.dumps({"response": said}), 0)]
        sid = self.start("a2a:antigravity", text="look at " + other)
        self.assertIn("named no conversation", self.fails(sid))

    def test_send_message(self):
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: one")
        self.ends(sid)
        failed = "agentapi send-message failed"
        doubt = "; the message may have arrived, look in the app before you send it again"
        cases = [((1, '{"error": "no"}', 0), failed + ": no" + doubt),
                 ((3, "", 0), failed + " (exit code 3)" + doubt),
                 ((0, "", 20), "agentapi did not end in 2 s" + doubt)]
        for tell, reason in cases:
            with self.subTest(tell=tell):
                self.side.AGENTAPI_SEC = 2 if tell[2] else 60
                self.app.tells, before = [tell], len(self.app.sent())
                self.send(sid)
                self.assertEqual(self.fails(sid), "FAIL %s (-32603)" % reason)
                self.assertEqual(len(self.app.sent()), before + 1)
        self.app.tells = [(0, "", 0)]  # What it prints then does not matter.
        self.send(sid)
        self.goes_on(sid)
        os.unlink(os.path.join(self.app.tools, "agentapi"))
        self.app.says(cid, "RESULT: two")
        self.ends(sid)
        self.send(sid)
        missing = "FAIL agentapi was not found; nothing was sent (-32603)"
        self.assertEqual(self.fails(sid), missing)

    def test_an_agentapi_that_cannot_run(self):
        with open(os.path.join(self.app.tools, "agentapi"), "w") as fh:
            fh.write("#!/nonexistent\n")
        failed = "agentapi new-conversation failed: No such file or directory"
        self.assertEqual(self.fails(), "FAIL %s; nothing was started (-32603)" % failed)

    def test_texts_that_cannot_be_sent(self):
        long = "the text is too long for agentapi; put it into a file and name the file"
        odd = "the text has characters that agentapi cannot take"
        cases = {"\u674e" * 33334: long, "a\0b": odd, "a\ud800b": odd, " \n": "no text"}
        _sid, cid = self.begin("\u674e" * 33000)
        self.app.says(cid, "ok")
        time.sleep(0.2)
        for text, reason in cases.items():
            for where in (None, cid):
                error = self.rpc("SendMessage", self.message(text, where))
                self.assertEqual(error, {"code": -32004, "message": reason})
        for parts in (None, [], "x", [{"data": 1}, 5, {"text": 5}]):
            error = self.rpc("SendMessage", {"message": {"parts": parts}})
            self.assertEqual(error["message"], "no text")
        self.assertEqual(len(self.app.sent()), 1)


if __name__ == "__main__":
    unittest.main()
