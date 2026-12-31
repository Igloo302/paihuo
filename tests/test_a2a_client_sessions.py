"""a2a: targets: /send, /stop, limits, restart and cleanup of a conversation."""

import contextlib
import errno
import http.client
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests.harness import ServerCase, free_port, http_json, write_state_dir
from tests.stub_a2a import Fault, Raw, RemoteCase, StubAgent, a_message, a_task

NOT_SURE = "[paihuo: the remote agent did not confirm that it stopped]"
WORKING = a_task("working")


class SessionTest(RemoteCase):
    def send(self, sid, text="more"):
        return self.call("POST", "/send", {"sid": sid, "text": text})

    def stop(self, sid, path="/stop"):
        """End the session; it must not take long."""
        began = time.monotonic()
        self.assertEqual(self.call("POST", path, {"sid": sid})[0], 200)
        self.assertLess(time.monotonic() - began, 3)

    def messages(self, stub):
        """(contextId, taskId) of every message."""
        method = "message/send" if stub.old else "SendMessage"
        sent = [params["message"] for params in stub.calls(method)]
        return [(message.get("contextId"), message.get("taskId")) for message in sent]


class ShownTest(SessionTest):
    def test_the_row_of_a_session(self):
        stub = self.agent()
        gate = threading.Event()
        self.addCleanup(gate.set)

        def later(_params):
            gate.wait(10)
            return a_task("completed", "It works.\nRESULT: fine")

        stub.script("GetTask", a_task("working", "It "), later)
        sid = self.dispatch(stub, WORKING, run="nightly")
        self.until(lambda: self.show(sid)["markdown"] == "It ")
        row = self.row(sid)
        self.assertGreaterEqual(row.pop("duration_sec"), 0)
        expected = {
            "sid": sid,
            "agent": "a2a:far",
            "activity": "processing",
            "attention": "",
            "project": "",
            "preview": {"user": "hello"},
            "createdAt": self.entry(sid)["at"],
            "mine": True,
            "kind": "a2a",
            "target": "a2a:far",
            "result": "",
            "process_exit_code": None,
        }
        self.assertEqual(row, expected)
        self.assertFalse(self.result(sid)["found"])
        gate.set()
        self.assertEqual(self.ends(sid)[:2], ("waiting_for_input", "fine"))
        row = self.row(sid)
        duration = row.pop("duration_sec")
        self.assertEqual(self.entry(sid)["duration_sec"], duration)
        expected.update(activity="waiting_for_input", result="fine")
        expected["preview"] = {"user": "It works.\nRESULT: fine"}
        self.assertEqual(row, expected)
        self.assertEqual(self.mod.run_sids("nightly"), [sid])

    def test_a_sid_can_be_shortened_and_an_unknown_one_is_404(self):
        self.agent()
        sid = self.start("a2a:far")
        self.assertEqual(self.wait(sid[:12]), "waiting_for_input")
        self.assertEqual(self.result(sid[:12])["result"], "done")
        for path in ("/wait?sid=a2a-00000000", "/show?sid=a2a-00000000"):
            self.assertEqual(self.call("GET", path)[0], 404, path)
        self.assertEqual(self.send("a2a-00000000")[0], 404)

    def test_the_time_of_a_turn_starts_after_the_card(self):
        stub = self.agent()
        card = stub.card("1.0")

        class Slow(dict):
            def get(self, *args):
                time.sleep(0.6)
                return dict.get(self, *args)

        stub.cards = Slow({path: card for path in stub.cards})
        sid = self.start("a2a:far")
        self.wait(sid)
        self.assertLess(self.entry(sid)["duration_sec"], 0.5)

    def test_a_run_with_every_kind_of_target(self):
        stub = self.agent()
        stub.script("GetTask", WORKING, a_task("completed", "RESULT: far"))
        sids = [self.start(name, run="mix") for name in ("acp:ok", "cli:echo")]
        sids.append(self.dispatch(stub, WORKING, run="mix"))
        status, payload = self.call("GET", "/wait?run=mix&timeout=10")
        self.assertEqual((status, payload["timed_out"]), (200, False))
        rows = [(row["sid"], row["activity"]) for row in payload["sessions"]]
        ends = ("waiting_for_input", "done", "waiting_for_input")
        self.assertEqual(rows, list(zip(sids, ends)))


class SendTest(SessionTest):
    def test_a_message_says_what_is_not_used(self):
        stub = self.agent()
        answers = [a_task("completed", "RESULT: %d" % n) for n in (1, 2)]
        sid = self.dispatch(stub, *answers)
        self.ends(sid)
        body = {"sid": sid, "text": "two", "effort": "high"}
        self.assertEqual(self.call("POST", "/send", body)[1]["ignored"], ["effort"])
        self.ends(sid)

    def test_the_next_turn_continues_the_conversation(self):
        for version in ("1.0", "0.3"):
            stub = self.agent(version)
            answers = [
                a_task("completed", text, old=stub.old) for text in ("RESULT: 1", "two")
            ]
            sid = self.dispatch(stub, *answers)
            self.assertEqual(self.ends(sid)[1], "1")
            self.assertEqual(self.send(sid)[1]["sid"], sid)
            self.assertEqual(self.ends(sid), ("waiting_for_input", None, "two"))
            first, second = self.messages(stub)
            self.assertTrue(first[0])
            self.assertEqual(second, (first[0], None))
            # The card is read only once.
            self.assertEqual(len([r for r in stub.requests if r[0] == "GET"]), 1)

    def test_the_context_that_the_agent_chose_is_used(self):
        stub = self.agent()
        for answer in (a_task("completed", "x"), a_message("x")):
            sid = self.dispatch(stub, dict(answer, contextId="its-own"))
            self.wait(sid)
            self.send(sid)
            self.wait(sid)
            self.assertEqual(self.messages(stub)[-1], ("its-own", None))

    def test_a_failed_turn_does_not_end_the_conversation(self):
        stub = self.agent()
        sid = self.dispatch(
            stub, Fault(-32603, "busy"), a_task("completed", "RESULT: ok")
        )
        self.assertEqual(self.ends(sid)[1], "FAIL busy (-32603)")
        self.assertEqual(self.send(sid)[0], 200)
        self.assertEqual(self.ends(sid)[1], "ok")

    def test_a_turn_clears_what_the_last_one_left(self):
        # Also while the agent has not even answered the message.
        stub = self.agent()
        sid = self.dispatch(stub, a_task("completed", "old text\nRESULT: old"))
        self.wait(sid)
        held = threading.Event()
        self.addCleanup(held.set)
        stub.script("SendMessage", lambda _params: held.wait(8) and WORKING)
        self.send(sid)
        self.until(lambda: len(stub.calls("SendMessage")) > 1)
        self.assertEqual(self.show(sid)["markdown"], "")
        row = self.row(sid)
        self.assertEqual((row["activity"], row["result"]), ("processing", ""))
        self.assertFalse(self.entry(sid)["settled"])
        self.stop(sid)

    def test_only_one_turn_at_a_time(self):
        stub = self.agent()
        stub.script("GetTask", WORKING)
        sid = self.dispatch(stub, WORKING)
        reply = self.send(sid)
        self.assertEqual(reply, (409, {"error": "a2a turn in progress"}))
        self.stop(sid)
        sid = self.start_and_wait(stub)
        stub.script("SendMessage", WORKING)
        replies = self.together(6, lambda: self.send(sid)[0])
        self.assertEqual(sorted(replies), [200] + [409] * 5)
        self.stop(sid)

    def start_and_wait(self, stub):
        sid = self.dispatch(stub, a_task("completed", "x"))
        self.wait(sid)
        return sid

    def test_a_question_waits_in_pending_until_it_is_answered(self):
        for version in ("1.0", "0.3"):
            stub = self.agent(version)
            old = stub.old
            question = a_task("input-required", note="Which branch?", old=old)
            done = a_task("completed", "RESULT: merged", old=old)
            stub.script(
                "tasks/get" if old else "GetTask", a_task("working", old=old), done
            )
            sid = self.dispatch(stub, question, a_task("working", old=old), done)
            self.assertEqual(
                self.ends(sid), ("waiting_for_input", None, "Which branch?")
            )
            self.assertEqual(self.row(sid, "/pending")["attention"], "input-required")
            self.assertEqual(self.row(sid)["attention"], "input-required")
            self.assertEqual(self.send(sid, "main")[0], 200)
            self.assertIsNone(self.row(sid, "/pending"))
            self.assertEqual(
                self.ends(sid), ("waiting_for_input", "merged", "RESULT: merged")
            )
            self.assertIsNone(self.row(sid, "/pending"))
            self.send(sid)
            self.wait(sid)
            context = self.messages(stub)[0][0]
            tasks = [(context, None), (context, "task-1"), (context, None)]
            self.assertEqual(self.messages(stub), tasks)

    def test_the_answer_to_a_question_is_not_hidden_by_older_output(self):
        stub = self.agent()
        plan = "PLAN: delete the branch"
        kept = "I kept it.\nRESULT: nothing deleted"
        sid = self.dispatch(
            stub,
            a_task("input-required", plan, note="Go ahead?"),
            a_task("completed", plan, note=kept),
        )
        self.assertEqual(self.ends(sid)[2], "Go ahead?\n\n" + plan)
        self.send(sid, "no, keep it")
        found = ("waiting_for_input", "nothing deleted", plan + "\n\n" + kept)
        self.assertEqual(self.ends(sid), found)

    def asked(self, stub):
        """A session whose agent waits for an answer."""
        sid = self.dispatch(stub, a_task("input-required", note="Which branch?"))
        self.assertEqual(self.wait(sid), "waiting_for_input")
        return sid

    def still_asked(self, stub, sid, reason):
        """The answer did not arrive, so that the user can give it again."""
        self.assertEqual(self.ends(sid), ("failed", "FAIL " + reason, "Which branch?"))
        row = self.row(sid, "/pending")
        self.assertEqual(row["attention"], "input-required")
        self.assertEqual(row["preview"], {"user": "Which branch?"})
        stub.script("SendMessage", a_task("completed", "RESULT: merged"))
        self.assertEqual(self.send(sid, "main")[0], 200)
        self.assertEqual(
            self.ends(sid), ("waiting_for_input", "merged", "RESULT: merged")
        )
        self.assertEqual(self.messages(stub)[-1][1], "task-1")
        self.assertIsNone(self.row(sid, "/pending"))

    def test_a_question_stays_open_if_the_answer_is_turned_away(self):
        moved = "redirect to another address is not followed (HTTP 302)"
        for answer, reason in (
            (Raw(503), "HTTP 503"),
            (Raw(429), "HTTP 429"),
            (Raw(401), "auth rejected (HTTP 401)"),
            (Raw(404), "HTTP 404"),
            (Raw(302, b"", Location="/x"), moved),
            (Fault(-32000, "busy", status=503), "busy (-32000)"),
        ):
            stub = self.agent()
            sid = self.asked(stub)
            stub.script("SendMessage", answer)
            self.send(sid, "main")
            self.still_asked(stub, sid, reason)

    def test_a_question_stays_open_while_the_agent_is_away(self):
        stub = self.agent()
        sid = self.asked(stub)
        stub.close()
        self.send(sid, "main")
        self.wait(sid)
        again = StubAgent(port=int(stub.origin.rpartition(":")[2]))
        self.addCleanup(again.close)
        self.still_asked(again, sid, "cannot connect: Connection refused")

    def test_a_question_stays_open_if_the_time_runs_out_before_it_is_sent(self):
        stub = self.agent(timeout=1)
        sid = self.asked(stub)
        port = int(stub.origin.rpartition(":")[2])
        real = http.client.HTTPConnection.connect

        def silent(conn):
            if conn.port != port:
                return real(conn)
            time.sleep(conn.timeout)
            raise socket.timeout("timed out")

        with mock.patch.object(http.client.HTTPConnection, "connect", silent):
            self.send(sid, "main")
            self.wait(sid)
        self.assertEqual(stub.calls("CancelTask"), [])
        self.still_asked(stub, sid, "timeout after 1s")

    def test_a_question_that_could_not_be_recorded_can_still_be_answered(self):
        stub = self.agent()
        sid, real = self.asked(stub), self.mod.save_registry

        def full(_data):
            raise OSError(errno.ENOSPC, "No space left on device")

        def turned_away(_params):
            self.mod.save_registry = full
            return Raw(503)

        stub.script("SendMessage", turned_away, a_task("completed", "x"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.send(sid, "main")
            self.until(lambda: not self.mod.REMOTE_LIVE)
        self.mod.save_registry = real
        self.send(sid, "main")
        self.wait(sid)
        self.assertEqual([task for _c, task in self.messages(stub)[1:]], ["task-1"] * 2)

    def test_a_question_that_is_still_open_can_be_withdrawn(self):
        stub = self.agent()
        sid = self.asked(stub)
        stub.script("SendMessage", Raw(503))
        stub.script("CancelTask", a_task("canceled"))
        self.send(sid, "main")
        self.wait(sid)
        self.stop(sid)
        self.assertEqual(stub.calls("CancelTask"), [{"id": "task-1"}])
        self.assertEqual(self.ends(sid), ("failed", "FAIL HTTP 503", "Which branch?"))
        self.assertIsNone(self.row(sid, "/pending"))

    def test_a_question_is_over_once_the_agent_may_have_the_answer(self):
        for answer, polls, reason in (
            (Raw(), [], "no answer: "),
            (Raw(500), [], "HTTP 500"),
            (Raw(502), [], "HTTP 502"),
            (WORKING, [Raw(503)], "HTTP 503"),
            (Fault(-32001, "Task not found", status=404), [], "Task not found"),
        ):
            stub = self.agent()
            sid = self.asked(stub)
            stub.script("SendMessage", answer)
            stub.script("GetTask", *polls)
            self.send(sid, "main")
            activity, result, text = self.ends(sid)
            self.assertEqual((activity, text), ("failed", ""))
            self.assertIn(reason, result)
            self.assertIsNone(self.row(sid, "/pending"))
            stub.script("SendMessage", a_task("completed", "x"))
            self.send(sid)
            self.wait(sid)
            self.assertIsNone(self.messages(stub)[-1][1])

    def test_an_answer_that_comes_too_late_is_not_sent_elsewhere(self):
        stub = self.agent()
        question, gone = (
            a_task("input-required", note="?"),
            Fault(-32001, "Task not found"),
        )
        sid = self.dispatch(stub, question, gone, a_task("completed", "x"))
        self.wait(sid)
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], ("failed", "FAIL Task not found (-32001)"))
        self.assertEqual(len(self.messages(stub)), 2)
        self.send(sid)
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertIsNone(self.messages(stub)[2][1])

    def test_a_target_that_is_gone_or_has_moved(self):
        stub = self.agent()
        sid = self.start_and_wait(stub)
        gone = (410, {"error": "a2a target is gone"})
        port = stub.origin.rpartition(":")[2]
        self.targets()
        self.assertEqual(self.send(sid), gone)
        for origin in (
            "https://127.0.0.1:" + port,
            "http://localhost:" + port,
            "http://127.0.0.1:9",
        ):
            self.targets({"name": "far", "url": origin + "/"})
            self.assertEqual(self.send(sid), gone, origin)
        self.assertEqual(len(self.messages(stub)), 1)
        self.targets({"name": "far", "url": stub.origin + "/other/path"})
        self.assertEqual(self.send(sid)[0], 200)
        self.wait(sid)

    def test_a_turn_that_ends_just_before_the_next_one(self):
        """The next one has to go on from there."""
        stub = self.agent()
        sid = self.start_and_wait(stub)
        real = self.mod.admit_remote

        def after_another_turn(turn):
            remote = dict(self.entry(sid)["remote"], context="new-context")
            self.mod.update_registry_session(sid, {"remote": remote})
            return real(turn)

        self.mod.admit_remote = after_another_turn
        self.send(sid)
        self.wait(sid)
        self.assertEqual(self.messages(stub)[-1], ("new-context", None))

    def test_a_token_that_is_missing_now(self):
        stub = self.agent()
        sid = self.start_and_wait(stub)
        before = self.entry(sid)
        config = {"name": "far", "url": stub.url, "token_env": "PAIHUO_TEST_NO_TOKEN"}
        self.targets(config)
        status, payload = self.send(sid)
        self.assertEqual((status, payload["error"]), (502, "a2a send failed"))
        self.assertIn("token_env", payload["stderr"])
        self.assertEqual(self.entry(sid), before)
        self.assertEqual(self.mod.REMOTE_LIVE, {})

    def test_a_send_that_cannot_be_recorded_changes_nothing(self):
        stub = self.agent()
        sid = self.start_and_wait(stub)
        real = self.mod.save_registry

        def full(_data):
            raise OSError("disk full")

        self.mod.save_registry = full
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.send(sid)[0], 500)
        self.mod.save_registry = real
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.mod.REMOTE_LIVE, {})
        self.assertEqual(len(self.messages(stub)), 1)

    def test_resume_and_restart_are_refused(self):
        self.agent()
        sid = self.start("a2a:far")
        for path in ("/resume", "/restart"):
            reply = self.call("POST", path, {"sid": sid})
            error = "a2a session cannot resume or restart"
            self.assertEqual(reply, (400, {"error": error}))


class StopTest(SessionTest):
    def test_a_running_task_is_canceled(self):
        for version, method in (("1.0", "CancelTask"), ("0.3", "tasks/cancel")):
            stub = self.agent(version)
            running = a_task("working", "half", old=stub.old)
            stub.script("tasks/get" if stub.old else "GetTask", running)
            stub.script(method, a_task("canceled", old=stub.old))
            sid = self.dispatch(stub, running)
            self.until(lambda: self.show(sid)["markdown"])
            self.stop(sid)
            self.assertEqual(stub.calls(method), [{"id": "task-1"}])
            self.assertEqual(self.ends(sid), ("done", "FAIL stopped", "half"))
            self.assertEqual(self.send(sid), (410, {"error": "a2a session expired"}))
            self.assertEqual(self.mod.REMOTE_LIVE, {})

    def test_an_agent_that_does_not_cancel(self):
        self.mod.REMOTE_CANCEL_SEC = 0.5
        for answer in (
            Fault(-32002, "no"),
            Fault(-32004, "no"),
            Raw(),
            lambda _p: time.sleep(2),
        ):
            stub = self.agent()
            stub.script("GetTask", a_task("working", "half"))
            stub.script("CancelTask", answer)
            sid = self.dispatch(stub, WORKING)
            self.until(lambda: self.show(sid)["markdown"])
            self.stop(sid)
            found = self.ends(sid)
            self.assertEqual(found, ("done", "FAIL stopped", "half\n%s\n" % NOT_SURE))

    def held(self, version="1.0", **config):
        """A session whose agent keeps the first request open."""
        stub = self.agent(version, **config)
        stub.gate = threading.Event()
        self.addCleanup(stub.gate.set)

        def later(_params):
            stub.gate.wait(10)
            return a_task("completed", "RESULT: late", old=stub.old)

        sid = self.dispatch(stub, later)
        self.until(stub.calls)
        return stub, sid

    def test_an_agent_that_holds_the_request_until_it_is_done(self):
        stub, sid = self.held()
        self.assertEqual(self.row(sid)["activity"], "processing")
        stub.gate.set()
        self.assertEqual(self.ends(sid), ("waiting_for_input", "late", "RESULT: late"))

    def test_the_task_is_looked_up_while_the_request_is_held(self):
        stub, sid = self.held()
        [(context, _task)] = self.messages(stub)
        rows = [
            a_task("working", id="mine", contextId=context),
            a_task("submitted", id="mine-too", contextId=context),
            a_task("completed", id="over", contextId=context),
            a_task("working", id="of-somebody-else", contextId="other"),
        ]
        stub.script("ListTasks", {"tasks": rows})
        stub.script("CancelTask", a_task("canceled"))
        self.stop(sid)
        self.assertEqual(stub.calls("ListTasks"), [{"contextId": context}])
        self.assertEqual(stub.calls("CancelTask"), [{"id": "mine"}, {"id": "mine-too"}])
        self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))
        stub.gate.set()
        time.sleep(0.2)
        self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))

    def test_a_held_request_of_an_agent_that_cannot_list(self):
        for version in ("1.0", "0.3"):
            stub, sid = self.held(version)
            self.stop(sid)
            self.assertNotIn("tasks/list", stub.calls())
            self.assertEqual(self.ends(sid), ("done", "FAIL stopped", NOT_SURE + "\n"))

    def test_a_stop_that_overtakes_the_answer_to_the_message(self):
        """The answer has the id of the task, so it is worth a short wait."""
        self.mod.REMOTE_SETTLE_SEC = 2
        for ended in (False, True):
            stub = self.agent()
            stub.script("CancelTask", a_task("canceled"))
            answer = a_task("completed", "RESULT: x") if ended else WORKING
            sid = self.dispatch(stub, lambda _params: time.sleep(0.4) or answer)
            self.stop(sid)
            expected = [] if ended else [{"id": "task-1"}]
            self.assertEqual(stub.calls("CancelTask"), expected)
            text = "RESULT: x" if ended else ""
            self.assertEqual(self.ends(sid), ("done", "FAIL stopped", text))

    def test_a_stop_at_the_moment_when_the_task_ends(self):
        """What is over is not canceled; an agent would only refuse that."""
        done = a_task("completed", "RESULT: x", contextId="its-own")
        for first in (done, WORKING):
            stub = self.agent()
            stub.script("GetTask", done)
            real, entered = self.mod.update_registry_session, threading.Event()

            def slowly(sid, fields):
                if fields.get("remote", {}).get("context") == "its-own":
                    entered.set()
                    time.sleep(0.3)
                return real(sid, fields)

            self.mod.update_registry_session = slowly
            sid = self.dispatch(stub, first)
            self.assertTrue(entered.wait(5))
            self.stop(sid)
            self.mod.update_registry_session = real
            self.assertEqual(stub.calls("CancelTask"), [])
            # Nor does the answer get lost that has arrived.
            self.assertEqual(self.ends(sid), ("done", "FAIL stopped", "RESULT: x"))

    def test_a_task_that_ends_while_it_is_canceled(self):
        stub = self.agent()
        stub.script("GetTask", WORKING)

        def too_late(_params):
            stub.script("GetTask", a_task("completed", "RESULT: x", contextId="new"))
            time.sleep(0.3)
            return Fault(-32002, "Task is over")

        stub.script("CancelTask", too_late)
        real = self.mod.update_registry_session

        def slowly(sid, fields):
            if list(fields) == ["remote"]:
                time.sleep(0.6)  # The refusal comes in between.
            return real(sid, fields)

        self.mod.update_registry_session = slowly
        sid = self.dispatch(stub, WORKING)
        self.until(lambda: stub.calls("GetTask"))
        self.stop(sid)
        activity, result, text = self.ends(sid)
        self.assertEqual((activity, result), ("done", "FAIL stopped"))
        self.assertNotIn(NOT_SURE, text)

    def test_a_request_that_fails_during_a_stop(self):
        """The stop still has to look for the task, and to say what it knows."""
        self.mod.REMOTE_SETTLE_SEC = 0.6
        for known in (True, False):
            stub = self.agent()
            sid = self.dispatch(stub, lambda _params: time.sleep(0.2) or Raw())
            context = self.entry(sid)["remote"]["context"]
            tasks = [a_task("working", contextId=context)] if known else []
            stub.script("ListTasks", {"tasks": tasks})
            stub.script("CancelTask", a_task("canceled"))
            self.stop(sid)
            self.assertEqual(len(stub.calls("CancelTask")), len(tasks))
            text = "" if known else NOT_SURE + "\n"
            self.assertEqual(self.ends(sid), ("done", "FAIL stopped", text))

    def test_the_connection_is_closed(self):
        stub, sid = self.held()
        [turn] = self.mod.REMOTE_LIVE.values()
        self.assertEqual(len(turn.socks), 1)
        self.stop(sid)
        self.until(lambda: not turn.socks, limit=2)
        self.assertFalse(stub.gate.is_set())

    def test_without_a_context_no_list_is_asked_for(self):
        """The list would hold the tasks of everybody."""
        stub, sid = self.held()
        [turn] = self.mod.REMOTE_LIVE.values()
        turn.remote["context"] = ""
        stub.script(
            "ListTasks", {"tasks": [a_task("working", id="other", contextId="")]}
        )
        self.stop(sid)
        self.assertEqual(stub.calls(), ["SendMessage"])

    def test_stopping_an_idle_session(self):
        stub = self.agent()
        sid = self.start("a2a:far")
        self.wait(sid)
        self.stop(sid)
        self.assertEqual(self.ends(sid)[:2], ("done", "done"))
        self.assertEqual(self.send(sid)[0], 410)
        self.assertEqual(stub.calls("CancelTask"), [])
        sid = self.dispatch(stub, Raw(500))
        self.wait(sid)
        self.stop(sid)
        self.assertEqual(self.ends(sid)[:2], ("failed", "FAIL HTTP 500"))

    def test_a_question_is_withdrawn(self):
        for path in ("/stop", "/archive"):
            stub = self.agent()
            stub.script("CancelTask", a_task("canceled"))
            sid = self.dispatch(stub, a_task("input-required", note="?"))
            self.wait(sid)
            self.stop(sid, path)
            self.assertEqual(stub.calls("CancelTask"), [{"id": "task-1"}])
            self.assertIsNone(self.row(sid, "/pending"))
            self.stop(sid, path)
            self.assertEqual(len(stub.calls("CancelTask")), 1)

    def test_a_question_that_is_not_surely_withdrawn(self):
        text = "Which one?\n%s\n" % NOT_SURE
        self.mod.REMOTE_CANCEL_SEC = 0.5
        for path in ("/stop", "/archive"):
            for answer in (Raw(503), Fault(-32002, "no"), lambda _p: time.sleep(2)):
                stub = self.agent()
                stub.script("CancelTask", answer)
                sid = self.dispatch(stub, a_task("input-required", note="Which one?"))
                self.wait(sid)
                self.stop(sid, path)
                self.assertEqual(self.ends(sid), ("done", None, text))
        # Nobody can be asked any more.
        for config in ([], [{"name": "far", "url": stub.url, "token_env": "NO_SUCH"}]):
            stub = self.agent()
            sid = self.dispatch(stub, a_task("input-required", note="Which one?"))
            self.wait(sid)
            self.targets(*config)
            self.stop(sid)
            self.assertEqual(self.ends(sid), ("done", None, text))
            self.assertEqual(stub.calls("CancelTask"), [])

    def test_archive_ends_and_hides_the_session(self):
        stub = self.agent()
        stub.script("GetTask", WORKING)
        stub.script("CancelTask", a_task("canceled"))
        sid = self.dispatch(stub, WORKING)
        self.until(lambda: stub.calls("GetTask"))
        self.stop(sid, "/archive")
        self.assertEqual(len(stub.calls("CancelTask")), 1)
        self.assertIsNone(self.row(sid))
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")
        self.assertEqual(self.send(sid)[0], 410)

    def test_the_end_of_the_task_does_not_hide_the_stop(self):
        stub = self.agent()
        stub.script("GetTask", WORKING)
        sid = self.dispatch(stub, WORKING)

        def cancel(_params):
            stub.script("GetTask", a_task("canceled"))
            time.sleep(0.3)
            return a_task("canceled")

        stub.script("CancelTask", cancel)
        self.until(lambda: stub.calls("GetTask"))
        self.stop(sid)
        self.assertEqual(self.ends(sid)[:2], ("done", "FAIL stopped"))

    def test_a_send_at_the_moment_of_the_stop_does_not_survive_it(self):
        stub = self.agent()
        sid = self.start("a2a:far")
        self.wait(sid)
        stub.script("SendMessage", WORKING)
        stub.script("GetTask", WORKING)
        settle = self.mod.settle_entry

        def after_a_send(*args, **fields):
            self.mod.settle_entry = settle
            self.assertEqual(self.send(sid)[0], 200)
            return settle(*args, **fields)

        self.mod.settle_entry = after_a_send
        self.stop(sid)
        self.assertEqual(self.ends(sid)[0], "done")
        self.assertEqual(self.mod.REMOTE_LIVE, {})
        self.assertEqual(self.send(sid)[0], 410)


class LimitTest(SessionTest):
    def test_the_time_limit_of_a_turn(self):
        stub = self.agent(timeout=1)
        stub.script("GetTask", a_task("working", "half"))
        stub.script("CancelTask", a_task("canceled"))
        sid = self.dispatch(stub, WORKING)
        self.assertEqual(self.ends(sid), ("failed", "FAIL timeout after 1s", "half"))
        self.assertEqual(stub.calls("CancelTask"), [{"id": "task-1"}])
        self.assertGreaterEqual(self.entry(sid)["duration_sec"], 1)

    def test_the_time_limit_of_a_request_that_is_held(self):
        stub = self.agent(timeout=1)
        sid = self.dispatch(stub, lambda _params: time.sleep(3) or WORKING)
        found = self.ends(sid)
        self.assertEqual(found, ("failed", "FAIL timeout after 1s", NOT_SURE + "\n"))

    def test_an_agent_that_is_slow_to_tell_about_its_task(self):
        """It may be busy with that very task; only the time limit counts."""
        self.mod.REMOTE_CALL_SEC = 0.1
        self.mod.REMOTE_RETRIES = 1
        stub = self.agent(timeout=2)
        slow = [lambda _params: time.sleep(4)] * 3
        stub.script("GetTask", *slow + [a_task("completed", "RESULT: x")])
        found = self.ends(self.dispatch(stub, WORKING))
        self.assertEqual(found, ("waiting_for_input", "x", "RESULT: x"))
        self.assertEqual(len(stub.calls("GetTask")), 4)
        stub.script("GetTask", *slow[:1])
        stub.script("CancelTask", a_task("canceled"))
        found = self.ends(self.dispatch(stub, WORKING))
        self.assertEqual(found, ("failed", "FAIL timeout after 2s", ""))
        self.assertEqual(stub.calls("CancelTask"), [{"id": "task-1"}])
        # Each one waits longer than the last, so that they do not pile up.
        self.assertLess(len(stub.calls("GetTask")), 4 + 7)

    def test_an_answer_that_comes_one_byte_at_a_time(self):
        """Each byte is in time, the whole answer is not."""
        self.mod.REMOTE_CALL_SEC = 0.5

        class Drip(bytes):
            def __len__(self):
                return 500

        stub = self.agent()
        handler = stub.httpd.RequestHandlerClass
        reply = handler.reply

        def slowly(request, answer):
            if not isinstance(answer, Raw) or not isinstance(answer.body, Drip):
                return reply(request, answer)
            try:
                for _ in range(100):
                    request.wfile.write(b"HTTP/1.0 200 OK\r\nX: "[:1])
                    time.sleep(0.05)
            except OSError:
                pass

        handler.reply = slowly
        stub.script("GetTask", Raw(200, Drip(b"x")), a_task("completed", "RESULT: x"))
        began = time.monotonic()
        sid = self.dispatch(stub, WORKING)
        self.assertEqual(self.ends(sid)[1], "x")
        self.assertLess(time.monotonic() - began, 3)

    def test_four_turns_at_once_and_idle_ones_cost_nothing(self):
        stub = self.agent()
        idle = self.start("a2a:far")
        self.wait(idle)
        stub.script("GetTask", WORKING)
        busy = [self.dispatch(stub, WORKING) for _ in range(4)]
        body = {"target": "a2a:far", "text": "x"}
        limit = (429, {"error": "a2a concurrency limit"})
        self.assertEqual(self.call("POST", "/start", body), limit)
        self.assertEqual(self.send(idle), limit)
        self.stop(busy[0])
        self.assertEqual(self.send(idle)[0], 200)
        for sid in busy[1:] + [idle]:
            self.stop(sid)

    def test_paihuo_stops_side_by_side_with_every_agent(self):
        self.mod.REMOTE_CANCEL_SEC = 0.5
        stub = self.agent()
        stub.script("GetTask", WORKING)
        stub.script("CancelTask", lambda _params: time.sleep(2))
        sids = [self.dispatch(stub, WORKING) for _ in range(3)]
        idle = self.dispatch(stub, a_task("completed", "RESULT: ok"))
        self.wait(idle)
        began = time.monotonic()
        self.mod.stop_all("paihuo stopped")
        self.assertLess(time.monotonic() - began, 1.2)
        for sid in sids:
            self.assertEqual(self.ends(sid)[:2], ("failed", "FAIL paihuo stopped"))
        self.assertEqual(self.ends(idle)[:2], ("waiting_for_input", "ok"))
        body = {"target": "a2a:far", "text": "x"}
        stopping = (503, {"error": "paihuo is stopping"})
        self.assertEqual(self.call("POST", "/start", body), stopping)
        self.assertEqual(self.send(idle), stopping)

    def test_a_start_that_is_cut_off_by_the_end_of_paihuo(self):
        stub = self.agent()
        gate = threading.Event()
        self.addCleanup(gate.set)

        class Slow(dict):
            def get(self, *args):
                gate.wait(5)
                return dict.get(self, *args)

        stub.cards = Slow(stub.cards)
        out, body = [], {"target": "a2a:far", "text": "x"}
        starter = threading.Thread(target=lambda: out.append(self.call("POST", "/start", body)))
        real, asked = self.mod.remote_failure, []

        def slow(*args):
            asked.append(threading.current_thread())
            time.sleep(0.5)
            return real(*args)

        self.mod.remote_failure, self.mod.A2A_LAST_ANSWER_SEC = slow, 20
        starter.start()
        self.until(lambda: stub.requests)
        self.mod.stop_all("paihuo stopped")
        # paihuo exits now, so the answer has to be out.
        self.assertEqual([thread.is_alive() for thread in asked], [False])
        starter.join(20)
        self.assertEqual(out, [(503, {"error": "paihuo is stopping"})])
        self.assertEqual(self.mod.load_registry()["sessions"], {})
        self.assertEqual(os.listdir(os.path.join(self.dir, "logs")), [])

    def test_a_log_that_cannot_be_written_ends_the_turn(self):
        real = self.mod.record_dispatch

        def and_block_the_log(sid, *args, **options):
            os.mkdir(self.mod.acp_log_path(sid))
            return real(sid, *args, **options)

        self.mod.record_dispatch = and_block_the_log
        for answer, canceled in ((WORKING, 1), (a_task("completed", "x"), 0)):
            stub = self.agent()
            stub.script("CancelTask", a_task("canceled"))
            sid = self.dispatch(stub, answer)
            self.assertEqual(self.wait(sid), "failed")
            self.assertRegex(self.entry(sid)["result"], "^FAIL .*directory")
            self.assertEqual(self.mod.REMOTE_LIVE, {})
            self.assertEqual(len(stub.calls("CancelTask")), canceled)
            self.assertEqual(len(stub.calls("ListTasks")), 0)

    def test_the_end_of_a_turn_is_recorded_later_if_the_disk_is_full(self):
        stub = self.agent()
        gate = threading.Event()
        self.addCleanup(gate.set)
        done = a_task("completed", "RESULT: x")
        stub.script("GetTask", lambda _params: gate.wait(8) and done)
        sid = self.dispatch(stub, WORKING)
        self.until(lambda: stub.calls("GetTask"))
        real = self.mod.save_registry

        def full(_data):
            raise OSError(errno.ENOSPC, "No space left on device")

        self.mod.save_registry = full
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            gate.set()
            self.until(lambda: not self.mod.REMOTE_LIVE)
        self.assertIn("cannot record %s: " % sid, err.getvalue())
        self.mod.save_registry = real
        self.mod.record_ends()  # It is called every few seconds.
        self.assertEqual(self.ends(sid), ("waiting_for_input", "x", "RESULT: x"))


class CleanupTest(SessionTest):
    def age(self, *sids):
        """Make them ten days old."""
        when = time.time() - 10 * 86400

        def mutate(data):
            at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))
            for sid in sids:
                data["sessions"][sid]["at"] = at

        self.mod.with_registry(mutate)
        for sid in sids:
            os.utime(self.mod.acp_log_path(sid), (when, when))

    def idle(self):
        sid = self.start("a2a:far")
        self.wait(sid)
        self.age(sid)
        return sid

    def test_old_conversations_are_removed(self):
        stub = self.agent()
        old, new = self.idle(), self.start("a2a:far")
        self.wait(new)
        stub.script("GetTask", WORKING)
        busy = self.dispatch(stub, WORKING)
        self.until(lambda: stub.calls("GetTask"))
        self.age(busy)
        self.mod.remove_old_sessions(3)
        self.assertEqual(
            sorted(self.mod.load_registry()["sessions"]), sorted([new, busy])
        )
        self.assertFalse(os.path.exists(self.mod.acp_log_path(old)))
        self.assertTrue(os.path.exists(self.mod.acp_log_path(new)))
        self.stop(busy)

    def test_a_message_and_the_cleanup_at_the_same_moment(self):
        """Either the message is sent and nothing is removed, or it is refused."""
        expired = (410, {"error": "a2a session expired"})
        for name, sent in (
            ("last_activity", True),  # The cleanup has not decided yet.
            ("remove_logs", False),
            ("forget_sessions", False),
        ):
            stub = self.agent()
            sid, real, replies = self.idle(), getattr(self.mod, name), []

            def after_a_send(*args):
                setattr(self.mod, name, real)
                replies.append(self.send(sid))
                return real(*args)

            setattr(self.mod, name, after_a_send)
            self.mod.remove_old_sessions(3)
            if sent:
                self.assertEqual(replies[0][0], 200)
                self.assertEqual(self.wait(sid), "waiting_for_input")
            else:
                self.assertEqual(replies, [expired], name)
                self.assertEqual(self.mod.load_registry()["sessions"], {})
                self.assertFalse(os.path.exists(self.mod.acp_log_path(sid)))
            self.assertEqual(len(self.messages(stub)), 2 if sent else 1, name)
            self.mod.forget_sessions([sid])

    def test_a_message_after_the_cleanup_has_made_its_list(self):
        """It looks again before it removes anything: the turn runs, or is over."""
        for running in (True, False):
            stub = self.agent()
            sid, real = self.idle(), self.mod.claim_conversations

            def after_a_turn(*args):
                if running:
                    stub.script("SendMessage", WORKING)
                    stub.script("GetTask", WORKING)
                self.assertEqual(self.send(sid)[0], 200)
                if running:
                    self.until(lambda: stub.calls("GetTask"))
                    self.age(sid)
                else:
                    self.wait(sid)
                return real(*args)

            with mock.patch.object(self.mod, "claim_conversations", after_a_turn):
                self.mod.remove_old_sessions(3)
            self.assertFalse(self.entry(sid)["expired"], running)
            self.assertTrue(os.path.exists(self.mod.acp_log_path(sid)), running)
            self.stop(sid)
            self.mod.forget_sessions([sid])

    def test_a_cleanup_or_a_stop_just_before_a_message_is_recorded(self):
        for end in (
            lambda sid: self.mod.settle_entry(sid),
            lambda sid: self.mod.forget_sessions([sid]),
        ):
            stub = self.agent()
            sid, real = self.idle(), self.mod.remote_target

            def after_the_end(entry):
                end(sid)
                return real(entry)

            self.mod.remote_target = after_the_end
            reply = self.send(sid)
            self.mod.remote_target = real
            self.assertEqual(reply, (410, {"error": "a2a session expired"}))
            self.assertEqual(len(self.messages(stub)), 1)
            self.assertEqual(self.mod.REMOTE_LIVE, {})

    def test_a_question_is_withdrawn_during_a_cleanup(self):
        """Nobody would ever find a log that is written after the entry is gone."""
        for path in ("/stop", "/archive"):
            stub = self.agent()
            stub.script("CancelTask", lambda _p: self.mod.remove_old_sessions(3) or Raw(503))
            sid = self.dispatch(stub, a_task("input-required", note="Which one?"))
            self.wait(sid)
            self.age(sid)
            self.assertEqual(self.call("POST", path, {"sid": sid})[0], 200)
            self.assertEqual(self.mod.load_registry()["sessions"], {}, path)
            self.assertEqual(os.listdir(self.mod.LOGS_DIR), [], path)

    def test_a_message_to_a_session_that_was_just_removed(self):
        """It is unknown now, and not a matter for Island."""
        self.agent()
        sid, real = self.idle(), self.mod.remote_send

        def after_the_cleanup(*args):
            self.mod.remove_old_sessions(3)
            return real(*args)

        self.mod.remote_send = after_the_cleanup
        self.assertEqual(self.send(sid), (404, {"error": "sid not found"}))

    def test_many_messages_during_a_cleanup(self):
        stub = self.agent()
        sids = [self.idle() for _ in range(4)]
        jobs = [lambda: self.mod.remove_old_sessions(3)]
        accepted = []
        for sid in sids:
            jobs.append(
                lambda sid=sid: self.send(sid)[0] == 200 and accepted.append(sid)
            )
        self.together(len(jobs), lambda: jobs.pop()())
        for sid in accepted:
            self.assertEqual(self.ends(sid)[1], "done")
        self.assertEqual(len(self.messages(stub)), len(sids) + len(accepted))
        left = self.mod.load_registry()["sessions"]
        self.assertEqual(sorted(left), sorted(accepted))


class RestartTest(unittest.TestCase):
    """The real main() in a child process, with an agent that outlives it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="paihuo-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        write_state_dir(self.dir)
        self.stub = StubAgent()
        self.addCleanup(self.stub.close)
        with open(os.path.join(self.dir, "a2a-targets.json"), "w") as fh:
            json.dump([{"name": "far", "url": self.stub.url}], fh)
        self.port = free_port()

    def boot(self):
        code = "import paihuo; paihuo.ISLAND = '/none'; paihuo.WAIT_POLL_SEC = 0.05"
        env = dict(os.environ, PAIHUO_PORT=str(self.port))
        env.pop("PAIHUO_KEEP_DAYS", None)
        proc = subprocess.Popen(
            [sys.executable, "-c", code + "; paihuo.main()"],
            cwd=self.dir,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(self.end, proc, signal.SIGKILL)
        for _ in range(100):
            try:
                if http_json(self.port, "GET", "/health")[0] == 200:
                    return proc
            except OSError:
                time.sleep(0.05)
        self.fail("server did not start")

    @staticmethod
    def end(proc, signum):
        if proc.poll() is None:
            proc.send_signal(signum)
        return proc.wait(timeout=15)

    def call(self, method, path, body=None):
        with open(os.path.join(self.dir, "api-key.txt")) as fh:
            return http_json(self.port, method, path, body, fh.read().strip())

    def start(self, answer):
        self.stub.script("SendMessage", answer)
        body = {"target": "a2a:far", "text": "x"}
        return self.call("POST", "/start", body)[1]["sid"]

    def found(self, sid):
        activity = self.call("GET", "/wait?sid=%s&timeout=5" % sid)[1]["activity"]
        result = self.call("GET", "/show?sid=%s&extract=result" % sid)[1]["result"]
        return activity, result

    def check(self, signum, result):
        proc = self.boot()
        done = self.start(a_task("completed", "RESULT: ok"))
        self.found(done)
        asked = self.start(a_task("input-required", note="?"))
        self.found(asked)
        self.stub.script("GetTask", WORKING)
        self.stub.script("CancelTask", a_task("canceled"))
        busy = self.start(dict(WORKING, contextId="its-own"))
        deadline = time.monotonic() + 8
        while not self.stub.calls("GetTask") and time.monotonic() < deadline:
            time.sleep(0.02)
        self.end(proc, signum)
        self.boot()
        self.assertEqual(self.found(done), ("waiting_for_input", "ok"))
        self.assertEqual(self.found(busy), ("failed", result))
        rows = json.loads(self.call("GET", "/pending")[1]["stdout"])["sessions"]
        self.assertEqual([row["sid"] for row in rows], [asked])
        self.stub.script("SendMessage", a_task("completed", "RESULT: again"))
        for sid in (done, asked, busy):
            self.assertEqual(
                self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 200
            )
            self.assertEqual(self.found(sid), ("waiting_for_input", "again"))
        sent = [params["message"] for params in self.stub.calls("SendMessage")]
        contexts = [message["contextId"] for message in sent]
        self.assertEqual(contexts[3:], contexts[:2] + ["its-own"])
        tasks = [message.get("taskId") for message in sent[3:]]
        self.assertEqual(tasks, [None, "task-1", None])

    def test_conversations_go_on_after_a_crash(self):
        self.check(signal.SIGKILL, "FAIL paihuo restarted")

    def test_conversations_go_on_after_a_shutdown(self):
        self.check(signal.SIGTERM, "FAIL paihuo stopped")
        self.assertEqual(self.stub.calls("CancelTask"), [{"id": "task-1"}])


class RoundTripTest(ServerCase):
    """paihuo as its own remote agent: both halves of A2A at once."""

    def setUp(self):
        super().setUp()
        self.mod.REMOTE_POLL_SEC = 0.05
        entries = [
            {
                "name": name,
                "url": "http://127.0.0.1:%d/a2a/%s/" % (self.port, target),
                "token_file": "api-key.txt",
            }
            for name, target in (
                ("self", "acp:mock"),
                ("again", "acp:slow-second"),
                ("hang", "acp:hang"),
                ("fail", "cli:fail"),
            )
        ]
        with open(os.path.join(self.dir, "a2a-targets.json"), "w") as fh:
            json.dump(entries, fh)

    def test_there_and_back(self):
        sid = self.start("a2a:self", text="ping")
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.result(sid)["result"], "mock acp ok")
        text = "mock acp received: ping\nRESULT: mock acp ok"
        self.assertEqual(self.show(sid)["markdown"], text)
        kinds = [row["kind"] for row in self.rows()[1]["sessions"]]
        self.assertEqual(sorted(kinds), ["a2a", "acp"])

    def tool(self, name, **arguments):
        params = {"name": name, "arguments": arguments}
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        found = self.call("POST", "/mcp", call)[1]["result"]
        self.assertFalse(found["isError"], found)
        return json.loads(found["content"][0]["text"])

    def test_from_mcp_to_a2a(self):
        rows = self.tool("targets")["targets"]
        self.assertIn("a2a:self", [row["id"] for row in rows])
        began = self.tool("start", target="a2a:self", text="ping", folder=self.dir)
        self.assertEqual(began["ignored"], ["folder"])
        sid = began["sid"]
        found = self.tool("wait", sid=sid, timeout=20)
        self.assertEqual(found["activity"], "waiting_for_input")
        found = self.tool("show", sid=sid, extract="result")
        self.assertEqual(found["result"], "mock acp ok")

    def test_the_agent_remembers(self):
        sid = self.start("a2a:again")
        self.wait(sid)
        self.call("POST", "/send", {"sid": sid, "text": "more"})
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.result(sid)["result"], "ok 2")
        self.assertEqual(len(self.rows()[1]["sessions"]), 2)

    def test_a_failure_keeps_its_reason(self):
        sid = self.start("a2a:fail")
        self.assertEqual(self.wait(sid), "failed")
        self.assertEqual(
            self.result(sid)["result"], "FAIL exit 4: stub: no credit left"
        )

    def test_a_stop_reaches_the_agent(self):
        sid = self.start("a2a:hang")
        deadline = time.monotonic() + 8
        while len(self.rows()[1]["sessions"]) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.call("POST", "/stop", {"sid": sid})
        rows = self.rows()[1]["sessions"]
        self.assertEqual([row["activity"] for row in rows], ["done", "done"])
        self.assertEqual([row["result"] for row in rows], ["FAIL stopped"] * 2)
        # The last words of the agent may still come before the end.
        self.assertIn(self.show(sid)["markdown"], ("", self.mod.A2A_CANCELED))


if __name__ == "__main__":
    unittest.main()
