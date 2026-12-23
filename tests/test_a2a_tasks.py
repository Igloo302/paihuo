"""A2A: what becomes of a message, from the first answer to the cleanup."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from tests.harness import STUB_CLI, A2aCase, free_port, http_json, write_state_dir

HERMES = {
    "jsonrpc": "2.0",
    "id": "task-5f0c1b2a3d4e5f60",
    "method": "SendMessage",
    "params": {
        "message": {
            "role": "ROLE_USER",
            "parts": [{"text": "Run the tests.", "mediaType": "text/plain"}],
            "messageId": "0c4e1f5a7b3d4e2f9a8b7c6d5e4f3a2b",
            "contextId": "ctx-1a2b3c4d5e6f7a8b",
        }
    },
}
OPENCLAW = {
    "jsonrpc": "2.0",
    "id": "1",
    "method": "SendMessage",
    "params": {
        "message": {
            "messageId": "9b2d7f0e",
            "contextId": "openclaw",
            "role": "ROLE_USER",
            "parts": [{"text": "hi"}],
        },
        "configuration": {"returnImmediately": True},
    },
}
OLD = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "message/send",
    "params": {
        "message": {
            "kind": "message",
            "messageId": "9b2d7f0e-7f39-4d0c-9a53-2f5ad0c2a1c4",
            "role": "user",
            "parts": [{"kind": "text", "text": "Fix the test."}],
        },
        "configuration": {"blocking": True, "acceptedOutputModes": ["text/plain"]},
    },
}


class TasksCase(A2aCase):
    def setUp(self):
        super().setUp()
        path = os.path.join(self.dir, "cli-targets.json")
        with open(path) as fh:
            targets = json.load(fh)
        for name, mode, extract in (
            ("scripted", "scripted", "last-line"),
            ("field", "scripted", "json-field:text"),
            ("late", "late-output", "last-line"),
            ("late-field", "late-output", "json-field:text"),
        ):
            args = [STUB_CLI, mode, "{prompt}"]
            entry = {"name": name, "cmd": sys.executable, "args": args}
            targets.append(dict(entry, extract=extract))
        with open(path, "w") as fh:
            json.dump(targets, fh)

    def entry(self, sid):
        return self.mod.load_registry()["sessions"][sid]

    def script(self, target="cli:scripted", **script):
        return self.send(target, json.dumps(dict({"code": 0}, **script)))

    def until(self, func, limit=8):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if func():
                return
            time.sleep(0.02)
        self.fail("it did not happen")

    def slow_end_of_turn(self):
        """Stretch the moment between the record of an outcome and an idle agent."""
        real = self.mod.record_end

        def slow(sid, fields):
            real(sid, fields)
            time.sleep(0.3)

        self.mod.record_end = slow

    def full_disk(self):
        """No outcome can be written until the returned function is called."""

        def over(data):
            return [e for e in data["sessions"].values() if e["activity"] != "processing"]

        real, before = self.mod.save_registry, len(over(self.mod.load_registry()))

        def full(data):
            if len(over(data)) > before:
                raise OSError("disk full")
            real(data)

        self.mod.save_registry = full
        return lambda: setattr(self.mod, "save_registry", real)

    def ids(self, target, **params):
        return [task["id"] for task in self.ok(target, "ListTasks", params)["tasks"]]


class FormatTest(TasksCase):
    """Requests as real clients send them, and the exact shape of the answers."""

    def test_a_request_as_hermes_sends_it(self):
        headers = {"Content-Type": "application/json", "A2A-Version": "1.0"}
        reply = self.post("acp:mock", json.dumps(HERMES), headers)
        self.assertEqual(reply["id"], HERMES["id"])
        [task] = reply["result"].values()
        self.assertEqual(sorted(task), ["artifacts", "contextId", "id", "metadata", "status"])
        self.assertEqual(task["contextId"], "ctx-1a2b3c4d5e6f7a8b")
        self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")
        self.assertRegex(
            task["status"]["timestamp"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$"
        )
        text = "mock acp received: Run the tests.\nRESULT: mock acp ok"
        [artifact] = task["artifacts"]
        self.assertTrue(artifact["artifactId"])
        self.assertEqual(artifact["parts"], [{"text": text}])
        self.assertEqual(
            task["metadata"], {"paihuo": {"sid": task["id"], "result": "mock acp ok"}}
        )

    def test_a_request_as_openclaw_sends_it(self):
        reply = self.post("acp:hang", json.dumps(OPENCLAW))
        self.assertEqual(self.state(reply["result"]["task"]), "WORKING")
        fallback = dict(OPENCLAW, method="message/send")
        fallback["params"] = {"message": dict(OPENCLAW["params"]["message"])}
        task = self.post("acp:ok", json.dumps(fallback))["result"]
        self.assertEqual(task["status"]["state"], "completed")

    def test_a_request_in_the_old_format_gets_the_old_format(self):
        task = self.post("acp:mock", json.dumps(OLD), {"A2A-Version": "0.3"})["result"]
        self.assertEqual((task["kind"], task["status"]["state"]), ("task", "completed"))
        [artifact] = task["artifacts"]
        text = "mock acp received: Fix the test.\nRESULT: mock acp ok"
        self.assertEqual(artifact["parts"], [{"kind": "text", "text": text}])
        self.assertTrue(task["contextId"])
        same = self.ok("acp:mock", "tasks/get", {"id": task["id"]})
        self.assertEqual(same, task)

    def test_the_old_format_of_a_failure(self):
        params = json.loads(json.dumps(OLD))["params"]
        del params["configuration"]
        task = self.ok("cli:fail", "message/send", params)
        self.assertEqual(task["status"]["state"], "failed")
        message = task["status"]["message"]
        self.assertEqual((message["kind"], message["role"]), ("message", "agent"))
        [part] = message["parts"]
        self.assertEqual(part, {"kind": "text", "text": "FAIL exit 4: stub: no credit left"})

    def test_the_old_way_to_ask_for_an_answer_at_once(self):
        params = dict(OLD["params"], configuration={"blocking": False})
        task = self.ok("acp:hang", "message/send", params)
        self.assertEqual((task["kind"], task["status"]["state"]), ("task", "working"))
        task = self.ok("acp:hang", "tasks/cancel", {"id": task["id"]})
        self.assertEqual((task["kind"], task["status"]["state"]), ("task", "canceled"))

    def test_the_new_format_of_a_failure(self):
        task = self.send("cli:fail", contextId="c")
        message = task["status"]["message"]
        self.assertTrue(message.pop("messageId"))
        self.assertEqual(
            message,
            {
                "taskId": task["id"],
                "contextId": "c",
                "role": "ROLE_AGENT",
                "parts": [{"text": "FAIL exit 4: stub: no credit left"}],
            },
        )

    def test_text_survives_in_both_directions(self):
        text = "\u6d3e\u6d3b \U0001f600 \"quoted\"\\n"
        self.assertEqual(self.text(self.send("acp:echo", text)), text)
        raw = json.dumps(HERMES).replace("Run the tests.", "a\\ud83d b")
        task = self.post("acp:echo", raw)["result"]["task"]
        self.assertEqual(self.text(task), "a\ufffd b")

    def test_several_parts_become_one_prompt(self):
        parts = [{"text": "one"}, {"kind": "text", "text": "two"}]
        self.assertEqual(self.text(self.send("acp:echo", parts=parts)), "one\ntwo")

    def test_unknown_fields_are_ignored(self):
        params = {"message": self.message(extensions=["x"], metadata={"a": 1}, new=2)}
        params.update(tenant="t", metadata={"other": {"folder": 5}}, new=[1])
        params["configuration"] = {"acceptedOutputModes": ["image/png"], "new": {}}
        self.assertEqual(self.state(self.ok("acp:ok", "SendMessage", params)["task"]), "COMPLETED")


class SendTest(TasksCase):
    def test_a_send_waits_for_the_end_unless_told_otherwise(self):
        for target, text in (("acp:quiet-tool", "RESULT: built"), ("cli:echo", None)):
            task = self.send(target)
            self.assertEqual(self.state(task), "COMPLETED")
            self.assertEqual(self.text(task), text or "working\nanswer to hello")
        task = self.send("acp:quiet-tool", at_once=True)
        self.assertEqual(self.state(task), "WORKING")
        self.assertNotIn("artifacts", task)
        self.assertNotIn("message", task["status"])
        self.assertEqual(self.text(self.finished("acp:quiet-tool", task["id"])), "RESULT: built")

    def test_a_client_that_gives_up_on_silence_gets_its_answer(self):
        call = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage"}
        call["params"] = {"message": self.message()}
        # The turn takes 1.2 seconds; so may the start of an agent.
        with self.assertRaises(OSError):
            self.mod.A2A_KEEP_ALIVE_SEC = 30
            self.post("acp:quiet-tool", json.dumps(call), timeout=0.6)
        self.mod.A2A_KEEP_ALIVE_SEC = 0.1
        reply = self.post("acp:quiet-tool", json.dumps(call), timeout=0.8)
        self.assertEqual(self.text(reply["result"]["task"]), "RESULT: built")
        call["params"]["configuration"] = {"returnImmediately": True}
        reply = self.post("acp:slow-start", json.dumps(call), timeout=0.4)
        self.assertEqual(self.state(reply["result"]["task"]), "WORKING")

    def test_a_late_error_is_an_answer_too(self):
        call = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage"}
        call["params"] = {"message": self.message()}

        def boom(*_args):
            time.sleep(1)
            raise RuntimeError("private detail")

        self.mod.start_acp_session = boom
        reply = self.post("acp:ok", json.dumps(call), timeout=0.8)
        self.assertEqual(reply["error"], {"code": -32603, "message": "Internal error"})

    def test_the_task_goes_on_when_the_client_leaves(self):
        with self.assertRaises(OSError):
            self.mod.A2A_KEEP_ALIVE_SEC = 0.5
            self.post("acp:quiet-tool", json.dumps(HERMES), timeout=0.2)
        self.until(lambda: self.ids("acp:quiet-tool"))
        [task_id] = self.ids("acp:quiet-tool")
        self.assertEqual(self.state(self.finished("acp:quiet-tool", task_id)), "COMPLETED")

    def test_the_options_of_start(self):
        folder = os.path.join(self.dir, "project")
        os.mkdir(folder)
        self.mod.FOLDER_ROOTS = [self.dir]
        self.mod.exposes_paihuo = lambda path: False
        extra = {"folder": folder, "run": " nightly ", "report": True}
        for target in ("acp:cwd", "cli:cwd"):
            task = self.send(target, extra=extra)
            self.assertIn(folder, self.text(task))
            self.assertEqual(self.mod.run_sids("nightly")[-1], task["id"])
        text = self.text(self.send("acp:echo", "do it", extra={"report": True}))
        self.assertEqual(text, "do it\n\n" + self.mod.REPORT_SUFFIX)
        text = self.text(self.send("acp:echo", "do it", extra={"new": 1}))
        self.assertEqual(text, "do it")

    def test_a_folder_that_is_not_allowed(self):
        params = {"message": self.message(), "metadata": {"paihuo": {"folder": "/etc"}}}
        self.assertIn("PAIHUO_FOLDERS", self.fails(-32602, "acp:ok", "SendMessage", params))

    def test_a_start_that_fails_makes_no_task(self):
        params = {"message": self.message(contextId="c")}
        for target, reason in (
            ("acp:crash", "acp start failed: acp process exited (exit code 3) stub: missing"),
            ("acp:no-such-binary", "acp start failed: "),
        ):
            self.assertIn(reason, self.fails(-32603, target, "SendMessage", params))
            self.assertEqual(self.ids(target), [])
        self.assertEqual(self.mod.ACP_LIVE, {})
        # The context is free again.
        self.assertIn("exit code 3", self.fails(-32603, "acp:crash", "SendMessage", params))
        self.mod.STOPPING.set()
        for target in ("acp:ok", "cli:echo"):
            found = self.fails(-32603, target, "SendMessage", params)
            self.assertEqual(found, "paihuo is stopping")

    def test_the_same_message_twice_is_two_tasks(self):
        first, second = self.send("acp:ok"), self.send("acp:ok")
        self.assertNotEqual(first["id"], second["id"])
        self.assertNotEqual(first["contextId"], second["contextId"])


class ContextTest(TasksCase):
    def test_a_follow_up_is_a_new_task_of_the_same_agent(self):
        first = self.send("acp:first-only", contextId="c")
        second = self.send("acp:first-only", contextId="c")
        third = self.send("acp:first-only", contextId="c")
        ids = [first["id"], first["id"] + ".2", first["id"] + ".3"]
        self.assertEqual([t["id"] for t in (first, second, third)], ids)
        self.assertEqual({t["contextId"] for t in (first, second, third)}, {"c"})
        self.assertEqual(self.text(first), "RESULT: first")
        self.assertEqual(self.text(second), "no result line here")
        self.assertEqual(second["metadata"]["paihuo"], {"sid": first["id"], "result": ""})
        for task in (first, second, third):
            self.assertEqual(self.task("acp:first-only", task["id"]), task)
        self.assertEqual(len(self.mod.ACP_LIVE), 1)

    def test_a_running_follow_up_leaves_the_finished_task_alone(self):
        first = self.send("acp:slow-second", contextId="c")
        second = self.send("acp:slow-second", contextId="c", at_once=True)
        self.assertEqual(self.state(second), "WORKING")
        self.assertEqual(self.task("acp:slow-second", first["id"]), first)
        self.assertEqual(self.ids("acp:slow-second"), [second["id"], first["id"]])
        done = self.finished("acp:slow-second", second["id"])
        self.assertEqual(self.text(done), "RESULT: ok 2")

    def test_a_finished_task_is_never_seen_working_or_without_its_text(self):
        first = self.send("acp:ok", contextId="c")
        over = threading.Event()
        seen = []

        def watch():
            while not over.is_set():
                entry = self.mod.find_a2a_task("acp:ok", first["id"])
                seen.append(self.mod.a2a_task(*entry) == first)

        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            for _ in range(15):
                self.send("acp:ok", contextId="c")
        finally:
            over.set()
            watcher.join()
        self.assertGreater(len(seen), 15)
        self.assertNotIn(False, seen)

    def test_a_turn_that_begins_during_a_look_does_not_change_the_answer(self):
        first = self.send("acp:echo", "one", contextId="c")
        real, looks = self.mod.read_acp_log, []

        def slow(sid, *args):
            looks.append(sid)
            if len(looks) == 1:
                self.send("acp:echo", "two", contextId="c")
            return real(sid, *args)

        self.mod.read_acp_log = slow
        self.assertEqual(self.task("acp:echo", first["id"]), first)
        self.assertGreater(len(looks), 1)

    def test_a_turn_without_text_does_not_get_the_text_of_the_next(self):
        first = self.send("acp:silent", contextId="c")
        self.assertEqual(self.state(first), "COMPLETED")
        self.assertEqual(self.reason(first), "The agent finished without any text.")
        self.assertEqual(self.text(self.send("acp:silent", "two", contextId="c")), "two")
        self.assertEqual(self.task("acp:silent", first["id"]), first)

    def test_a_follow_up_right_after_the_task_is_seen_finished(self):
        self.slow_end_of_turn()
        first = self.send("acp:ok", contextId="c", at_once=True)
        self.finished("acp:ok", first["id"])
        second = self.send("acp:ok", contextId="c")
        self.assertEqual(second["id"], first["id"] + ".2")

    def test_a_lost_registry_entry_does_not_block_the_session(self):
        sid = self.send("acp:ok")["id"]
        client = self.mod.ACP_LIVE[sid]
        self.mod.forget_sessions([sid])
        self.assertTrue(client.begin_turn())

    def test_a_native_send_continues_the_conversation(self):
        first = self.send("acp:ok")
        body = {"sid": first["id"], "text": "x"}
        self.assertEqual(self.call("POST", "/send", body)[0], 200)
        self.wait(first["id"])
        self.assertEqual(self.ids("acp:ok"), [first["id"] + ".2", first["id"]])
        self.assertEqual(self.text(self.task("acp:ok", first["id"] + ".2")), "RESULT: ok 2")
        self.assertEqual(self.task("acp:ok", first["id"]), first)

    def send_in_between(self, name, sid, wait=True, before=True):
        """A native /send just before or after the call of this function."""
        real = getattr(self.mod, name)

        def func(*args):
            result = None if before else real(*args)
            if len(args) == 2:  # Not the wait for the end of the new task.
                setattr(self.mod, name, real)
                if not before:
                    self.wait(sid)
                body = {"sid": sid, "text": "native"}
                self.assertEqual(self.call("POST", "/send", body)[0], 200)
                if wait:
                    self.wait(sid)
            return real(*args) if before else result

        setattr(self.mod, name, func)

    def test_a_native_send_in_between_is_not_taken_for_the_follow_up(self):
        for before, number in ((True, ".3"), (False, ".2")):
            sid = self.send("acp:echo", "one", contextId="c" + number)["id"]
            name = "a2a_wait" if before else "acp_next_turn"
            self.send_in_between(name, sid, before=before)
            task = self.send("acp:echo", "mine", contextId="c" + number)
            self.assertEqual((task["id"], self.text(task)), (sid + number, "mine"))
            other = self.task("acp:echo", sid + (".2" if before else ".3"))
            self.assertEqual(self.text(other), "native")

    def test_a_refusal_names_the_task_that_is_running(self):
        sid = self.send("acp:slow-second", contextId="c")["id"]
        self.mod.A2A_SETTLE_SEC = 0
        self.send_in_between("a2a_wait", sid, wait=False)
        params = {"message": self.message(contextId="c")}
        found = self.fails(-32004, "acp:slow-second", "SendMessage", params)
        self.assertTrue(found.endswith(": " + sid + ".2"), found)

    def test_one_context_id_on_two_targets_is_two_conversations(self):
        first, second = (self.send(t, contextId="c") for t in ("acp:ok", "acp:echo"))
        self.assertNotEqual(first["id"], second["id"])
        self.assertNotIn("note", second["metadata"]["paihuo"])

    def test_one_context_id_on_two_targets_at_once(self):
        targets = ["acp:slow-start", "acp:ok"]
        params = {"message": self.message(contextId="c")}
        replies = self.together(2, lambda: self.rpc(targets.pop(), "SendMessage", params))
        for reply in replies:
            self.assertEqual(self.state(reply["result"]["task"]), "COMPLETED")

    def test_two_first_messages_at_once_make_one_session(self):
        params = {"message": self.message(contextId="c")}
        replies = self.together(2, lambda: self.rpc("acp:slow-start", "SendMessage", params))
        [error] = [reply["error"] for reply in replies if "error" in reply]
        self.assertEqual(error["code"], -32004)
        self.assertEqual(len(self.ids("acp:slow-start")), 1)
        self.send("acp:slow-start", contextId="c")

    def test_a_message_to_a_busy_context_is_refused(self):
        for target in ("acp:hang", "cli:sleep"):
            task = self.send(target, contextId="c", at_once=True)
            params = {"message": self.message(contextId="c")}
            found = self.fails(-32004, target, "SendMessage", params)
            self.assertIn(task["id"], found)
            params = {"message": self.message(taskId=task["id"])}
            found = self.fails(-32004, target, "SendMessage", params)
            self.assertIn("still running", found)
            self.assertEqual(self.ids(target), [task["id"]])

    def test_a_task_id_in_a_message(self):
        task = self.send("acp:ok", contextId="c")
        for fields in ({}, {"contextId": "c"}, {"contextId": ""}):
            params = {"message": self.message(taskId=task["id"], **fields)}
            found = self.fails(-32004, "acp:ok", "SendMessage", params)
            self.assertIn("finished", found)
            self.assertIn("context c", found)
        params = {"message": self.message(taskId=task["id"], contextId="d")}
        self.fails(-32602, "acp:ok", "SendMessage", params)
        params = {"message": self.message(taskId="acp-unknown", contextId="c")}
        self.fails(-32001, "acp:ok", "SendMessage", params)
        self.send("acp:ok", contextId="c", taskId="")

    def test_a_new_session_says_that_it_remembers_nothing(self):
        first = self.send("acp:ok", contextId="c")
        self.mod.ACP_IDLE_TTL_SEC = 0
        self.mod.reap_acp_idle()
        self.assertEqual(self.task("acp:ok", first["id"]), first)
        second = self.send("acp:ok", contextId="c")
        self.assertNotIn(first["id"], second["id"])
        self.assertEqual(second["contextId"], "c")
        self.assertEqual(self.text(second), "RESULT: ok 1")
        self.assertIn("new session", second["metadata"]["paihuo"]["note"])
        third = self.send("acp:ok", contextId="c")
        self.assertEqual(third["id"], second["id"] + ".2")
        self.assertNotIn("note", third["metadata"]["paihuo"])
        jobs = [self.send("cli:echo", contextId="c") for _ in range(2)]
        notes = ["note" in job["metadata"]["paihuo"] for job in jobs]
        self.assertEqual(notes, [False, True])

    def test_a_session_that_ends_just_before_the_message_is_replaced(self):
        first = self.send("acp:ok", contextId="c")
        real = self.mod.acp_next_turn

        def too_late(sid, text):
            self.mod.acp_stop(sid)
            return real(sid, text)

        self.mod.acp_next_turn = too_late
        second = self.send("acp:ok", contextId="c")
        self.assertEqual(self.state(second), "COMPLETED")
        self.assertNotIn(first["id"], second["id"])

    def test_a_failed_turn_does_not_end_the_conversation(self):
        first = self.send("acp:rpc-error", contextId="c")
        self.assertEqual(self.state(first), "FAILED")
        second = self.send("acp:rpc-error", contextId="c")
        self.assertEqual(second["id"], first["id"] + ".2")
        self.assertEqual(self.text(second), "RESULT: ok 2")


class OutcomeTest(TasksCase):
    def test_what_counts_as_failed(self):
        self.mod.CLI_TURN_HARD_SEC = 1
        for target, text, reason in (
            ("acp:echo", "I tried.\nRESULT: FAIL no access", "FAIL no access"),
            ("acp:refusal", "x", "FAIL refusal"),
            ("acp:rpc-error", "x", "FAIL acp error -32603: rate limited"),
            ("acp:crash-in-turn", "x", "FAIL acp process exited (exit code 5)"),
            ("cli:fail", "x", "FAIL exit 4: stub: no credit left"),
            ("cli:sleep", "x", "FAIL timeout after 1s"),
        ):
            task = self.send(target, text)
            self.assertEqual(self.state(task), "FAILED", target)
            self.assertEqual(self.reason(task).splitlines()[0], reason)
            self.assertEqual(task["metadata"]["paihuo"]["result"], reason)

    def test_the_reason_comes_before_what_the_agent_wrote(self):
        task = self.send("acp:refusal")
        self.assertEqual(self.reason(task), "FAIL refusal\n\nI will not do that.")

    def test_a_command_may_end_with_the_word_fail(self):
        task = self.script(out="ran 5\nFAIL: 0\n")
        self.assertEqual(self.state(task), "COMPLETED")
        self.assertEqual(self.text(task), "ran 5\nFAIL: 0")
        for out in ("RESULT: FAIL two bugs\n", "RESULT: FAIL two bugs\nbye\n"):
            task = self.script(out=out)
            self.assertEqual(self.state(task), "FAILED", out)
            self.assertIn("FAIL two bugs", self.reason(task))

    def test_a_json_field_is_the_text_not_the_json(self):
        self.assertEqual(self.text(self.send("cli:json")), "from json")
        long = "line\n" * 2000 + "RESULT: ok"
        task = self.script("cli:field", out=json.dumps({"text": long}))
        self.assertEqual(self.text(task), long)
        self.assertEqual(task["metadata"]["paihuo"]["result"], "ok")
        for text, state in (("RESULT: FAIL x", "FAILED"), ("FAIL: 0", "COMPLETED")):
            task = self.script("cli:field", out=json.dumps({"text": text}))
            self.assertEqual(self.state(task), state, text)
        task = self.script("cli:field", out="not json")
        self.assertEqual(self.reason(task), "FAIL extract\n\nnot json")

    def test_an_agent_that_cancels_its_turn(self):
        task = self.send("acp:gives-up")
        self.assertEqual(self.state(task), "CANCELED")
        self.assertIn("canceled", self.reason(task))
        self.assertIn("RESULT: ok 1", self.reason(task))

    def test_an_idle_session_that_ends_keeps_the_state_of_its_task(self):
        task = self.send("acp:ok")
        self.call("POST", "/stop", {"sid": task["id"]})
        self.assertEqual(self.entry(task["id"])["activity"], "done")
        self.assertEqual(self.task("acp:ok", task["id"]), task)

    def test_a_stop_that_comes_too_late_changes_nothing(self):
        self.slow_end_of_turn()
        sid = self.send("acp:ok", at_once=True)["id"]
        task = self.finished("acp:ok", sid)
        self.assertEqual(self.mod.live_state(sid)["activity"], "processing")
        self.call("POST", "/stop", {"sid": sid})
        self.assertEqual(self.entry(sid)["activity"], "done")
        self.assertEqual(self.task("acp:ok", sid), task)

    def test_output_after_the_end_does_not_belong_to_the_task(self):
        self.mod.CLI_CHILD_WAIT_SEC = 0
        gate = os.path.join(self.dir, "gate")
        for target, before, after in (
            ("cli:late", "the answer", "server ready"),
            ("cli:late", "the answer", "x" * 150000),
            ("cli:late-field", '{"text": "the answer"}', '{"text": "listening"}'),
            ("cli:late", "the answer \u6d3b", "\u6d3b"),
            ("cli:late", "", "server ready"),
        ):
            task = self.send(target, json.dumps([gate, before]))
            if before:
                self.assertIn("the answer", self.text(task))
            else:
                self.assertEqual(self.reason(task), "FAIL extract")
            # In a file: Linux allows no argument of more than 128 KB.
            with open(gate + ".new", "w", encoding="utf-8") as fh:
                fh.write(after + "\n")
            os.rename(gate + ".new", gate)
            log = self.mod.acp_log_path(task["id"])
            size = len((before + after).encode()) + 2
            self.until(lambda: os.path.getsize(log) == size)
            self.assertEqual(self.task(target, task["id"]), task)
            self.assertEqual(self.finished(target, task["id"]), task)
            os.unlink(gate)

    def test_words_after_the_turn_do_not_belong_to_the_task(self):
        task = self.send("acp:late-words", contextId="c")
        self.assertEqual(self.text(task), "RESULT: ok 1")
        self.until(lambda: "late" in self.mod.read_acp_log(task["id"]))
        self.assertEqual(self.task("acp:late-words", task["id"]), task)
        self.send("acp:late-words", contextId="c")
        self.assertEqual(self.task("acp:late-words", task["id"]), task)

    def test_a_long_text_keeps_its_end(self):
        text = "x" * 150000 + "\nRESULT: all good"
        found = self.text(self.send("acp:echo", text))
        first, rest = found.split("\n", 1)
        cut = len(text) - self.mod.A2A_TEXT_MAX
        self.assertEqual(first, "[paihuo: the first %d characters were cut]" % cut)
        self.assertEqual(rest, text[-self.mod.A2A_TEXT_MAX :])
        exact = "y" * self.mod.A2A_TEXT_MAX
        self.assertEqual(self.text(self.send("acp:echo", exact)), exact)


class LookupTest(TasksCase):
    def test_only_the_exact_id_of_a_task_of_this_target_is_known(self):
        task = self.send("acp:ok")
        sid = task["id"]
        native = self.start("acp:ok")
        self.wait(native)
        for name in (
            sid[:-1],
            sid[:12],
            sid + ".1",
            sid + ".0",
            sid + ".2",
            sid + ".",
            sid + ".01",
            sid.upper(),
            " " + sid,
            native,
            "../" + sid,
            "x",
        ):
            for method in ("GetTask", "CancelTask", "tasks/get"):
                self.fails(-32001, "acp:ok", method, {"id": name})
        for method in ("GetTask", "CancelTask"):
            self.fails(-32001, "acp:echo", method, {"id": sid})
            self.fails(-32001, "cli:echo", method, {"id": sid})
        params = {"message": self.message(taskId=sid)}
        self.fails(-32001, "acp:echo", "SendMessage", params)

    def test_the_list(self):
        self.assertEqual(
            self.ok("acp:ok", "ListTasks"),
            {"tasks": [], "nextPageToken": "", "pageSize": 50, "totalSize": 0},
        )
        a1 = self.send("acp:ok", contextId="a")
        b1 = self.send("acp:ok", contextId="b")
        a2 = self.send("acp:ok", contextId="a")
        self.send("acp:echo", contextId="a")
        self.wait(self.start("acp:ok"))
        self.assertEqual(self.ids("acp:ok"), [a2["id"], b1["id"], a1["id"]])
        self.assertEqual(self.ids("acp:ok", contextId="a"), [a2["id"], a1["id"]])
        empty = {"contextId": "", "pageToken": "", "status": ""}
        self.assertEqual(self.ids("acp:ok", **empty), self.ids("acp:ok"))
        self.assertEqual(self.ids("acp:ok", status="TASK_STATE_WORKING"), [])
        self.assertEqual(len(self.ids("acp:ok", status="TASK_STATE_COMPLETED")), 3)
        self.assertEqual(self.ids("acp:ok", status="TASK_STATE_REJECTED"), [])
        since = b1["status"]["timestamp"]
        found = self.ids("acp:ok", statusTimestampAfter=since)
        self.assertEqual(found, [a2["id"], b1["id"]])
        [first, *_rest] = self.ok("acp:ok", "ListTasks")["tasks"]
        self.assertNotIn("artifacts", first)
        self.assertNotIn("message", first["status"])
        [first, *_rest] = self.ok("acp:ok", "ListTasks", {"includeArtifacts": True})["tasks"]
        self.assertEqual(first, a2)

    def test_the_list_names_the_reason_of_a_failure_only(self):
        self.send("acp:refusal")
        [task] = self.ok("acp:refusal", "ListTasks")["tasks"]
        self.assertEqual(self.reason(task), "FAIL refusal")

    def test_the_list_in_pages(self):
        ids = [self.send("cli:echo")["id"] for _ in range(5)][::-1]
        for size in (1, 2, 5, 100):
            found, token = [], ""
            for _ in ids:
                params = {"pageSize": size, "pageToken": token}
                page = self.ok("cli:echo", "ListTasks", params)
                self.assertEqual((page["pageSize"], page["totalSize"]), (size, 5))
                self.assertLessEqual(len(page["tasks"]), size)
                found += [task["id"] for task in page["tasks"]]
                token = page["nextPageToken"]
                if not token:
                    break
            self.assertEqual(found, ids, size)

    def test_an_archived_task_is_not_listed_but_still_known(self):
        task = self.send("acp:ok")
        self.call("POST", "/archive", {"sid": task["id"]})
        self.assertEqual(self.ids("acp:ok"), [])
        self.assertEqual(self.task("acp:ok", task["id"]), task)

    def test_the_sessions_of_the_other_api(self):
        task = self.send("acp:ok")
        [row] = self.rows()[1]["sessions"]
        self.assertEqual((row["sid"], row["result"]), (task["id"], "ok 1"))


class CancelTest(TasksCase):
    def test_a_running_task(self):
        for target in ("acp:hang", "cli:sleep", "acp:cancellable"):
            task = self.send(target, at_once=True)
            done = self.ok(target, "CancelTask", {"id": task["id"]})
            self.assertEqual(self.state(done), "CANCELED", target)
            self.assertIn("canceled", self.reason(done))
            self.assertEqual(self.task(target, task["id"]), done)
            self.fails(-32002, target, "CancelTask", {"id": task["id"]})
            self.assertIsNone(self.mod.live_state(task["id"]))

    def test_the_sender_that_waits_hears_of_it(self):
        replies = []
        params = {"message": self.message()}
        waiting = threading.Thread(
            target=lambda: replies.append(self.ok("acp:hang", "SendMessage", params))
        )
        waiting.start()
        self.until(lambda: self.ids("acp:hang"))
        self.ok("acp:hang", "CancelTask", {"id": self.ids("acp:hang")[0]})
        waiting.join(10)
        self.assertEqual(self.state(replies[0]["task"]), "CANCELED")

    def test_a_finished_task_is_refused_and_its_session_goes_on(self):
        first = self.send("acp:ok", contextId="c")
        self.fails(-32002, "acp:ok", "CancelTask", {"id": first["id"]})
        second = self.send("acp:ok", contextId="c")
        self.assertEqual(second["id"], first["id"] + ".2")
        self.assertEqual(self.text(second), "RESULT: ok 2")

    def test_a_finished_task_is_refused_while_a_later_one_runs(self):
        first = self.send("acp:slow-second", contextId="c")
        second = self.send("acp:slow-second", contextId="c", at_once=True)
        self.fails(-32002, "acp:slow-second", "CancelTask", {"id": first["id"]})
        done = self.finished("acp:slow-second", second["id"])
        self.assertEqual(self.state(done), "COMPLETED")

    def test_a_task_whose_thread_did_not_start(self):
        real = threading.Thread.start

        def start(thread):
            if getattr(thread._target, "__name__", "") == "run_prompt":
                raise RuntimeError("can't start new thread")
            real(thread)

        threading.Thread.start = start
        self.addCleanup(setattr, threading.Thread, "start", real)
        self.fails(-32603, "acp:ok", "SendMessage", {"message": self.message()})
        threading.Thread.start = real
        [sid] = self.ids("acp:ok")
        got = []

        def cancel():
            got.append(self.ok("acp:ok", "CancelTask", {"id": sid}))

        threading.Thread(target=cancel, daemon=True).start()
        self.until(lambda: got)
        self.assertEqual(self.state(got[0]), "CANCELED")

    def before_the_stop(self, func):
        """Call func after a cancel has seen that the task is running."""
        real = self.mod.find_a2a_task

        def find(*args):
            found = real(*args)
            self.mod.find_a2a_task = real
            func()
            return found

        self.mod.find_a2a_task = find

    def test_a_task_that_ends_first_is_not_canceled(self):
        task = self.send("acp:quiet-tool", contextId="c", at_once=True)

        def end():
            self.finished("acp:quiet-tool", task["id"])
            self.wait(task["id"])

        self.before_the_stop(end)
        self.fails(-32002, "acp:quiet-tool", "CancelTask", {"id": task["id"]})
        self.assertEqual(self.state(self.task("acp:quiet-tool", task["id"])), "COMPLETED")
        # Nor does its session end.
        second = self.send("acp:quiet-tool", contextId="c")
        self.assertEqual(second["id"], task["id"] + ".2")

    def test_the_next_task_is_not_canceled_instead(self):
        first = self.send("acp:slow-second", contextId="c")
        second = self.send("acp:slow-second", contextId="c", at_once=True)
        tasks = []

        def go_on():
            self.finished("acp:slow-second", second["id"])
            self.wait(first["id"])
            tasks.append(self.send("acp:slow-second", contextId="c", at_once=True))

        self.before_the_stop(go_on)
        self.fails(-32002, "acp:slow-second", "CancelTask", {"id": second["id"]})
        self.assertEqual(self.state(tasks[0]), "WORKING")
        done = self.finished("acp:slow-second", tasks[0]["id"])
        self.assertEqual(self.text(done), "RESULT: ok 3")

    def test_a_task_whose_end_is_being_recorded_is_not_canceled(self):
        real, ending = self.mod.record_end, threading.Event()

        def slow(sid, fields):
            ending.set()
            time.sleep(0.4)
            real(sid, fields)

        self.mod.record_end = slow
        task = self.send("acp:ok", contextId="c", at_once=True)
        self.assertTrue(ending.wait(5))
        self.fails(-32002, "acp:ok", "CancelTask", {"id": task["id"]})
        self.assertEqual(self.state(self.task("acp:ok", task["id"])), "COMPLETED")
        self.assertEqual(self.send("acp:ok", contextId="c")["id"], task["id"] + ".2")

    def test_a_conversation_goes_on_in_a_new_session(self):
        first = self.send("acp:cancellable", contextId="c", at_once=True)
        self.ok("acp:cancellable", "CancelTask", {"id": first["id"]})
        second = self.send("acp:cancellable", contextId="c", at_once=True)
        self.assertNotIn(first["id"], second["id"])
        self.assertIn("note", second["metadata"]["paihuo"])


class ShutdownTest(TasksCase):
    def test_the_last_answers_go_out_before_the_end(self):
        params = {"message": self.message()}
        replies = []
        waiting = threading.Thread(
            target=lambda: replies.append(self.ok("acp:hang", "SendMessage", params))
        )
        waiting.start()
        self.until(lambda: self.ids("acp:hang"))
        real = self.mod.a2a_task

        def slow(*args, **options):
            time.sleep(0.5)
            return real(*args, **options)

        self.mod.a2a_task = slow
        self.mod.stop_all("paihuo stopped")
        self.assertEqual(self.mod.A2A_CALLS, set())
        waiting.join(10)
        self.assertEqual(self.reason(replies[0]["task"]), "FAIL paihuo stopped")


class SlotTest(TasksCase):
    def test_finished_a2a_sessions_make_room(self):
        tasks = [self.send("acp:ok") for _ in range(6)]
        self.assertEqual(list(self.mod.ACP_LIVE), [t["id"] for t in tasks[2:]])
        for task in tasks:
            self.assertEqual(self.task("acp:ok", task["id"]), task)
        native = self.start("acp:ok")
        self.wait(native)
        self.assertIn(native, self.mod.ACP_LIVE)
        self.assertEqual(len(self.mod.ACP_LIVE), 4)

    def test_running_and_native_sessions_do_not(self):
        native = [self.start("acp:ok") for _ in range(3)]
        for sid in native:
            self.wait(sid)
        busy = self.send("acp:hang", at_once=True)
        params = {"message": self.message()}
        found = self.fails(-32603, "acp:ok", "SendMessage", params)
        self.assertEqual(found, "acp concurrency limit")
        body = {"target": "acp:ok", "text": "x"}
        self.assertEqual(self.call("POST", "/start", body)[0], 429)
        self.assertEqual(list(self.mod.ACP_LIVE), native + [busy["id"]])


class CleanupTest(TasksCase):
    def test_every_log_of_a_conversation_is_removed(self):
        for _ in range(3):
            task = self.send("acp:echo", "secret", contextId="c")
        sid = task["id"].partition(".")[0]
        other = self.send("acp:echo")
        logs = os.path.join(self.dir, "logs")
        mine = [name for name in os.listdir(logs) if name.startswith(sid)]
        ends = [".1.md", ".2.md", ".md", ".stderr.log"]
        self.assertEqual(sorted(mine), [sid + end for end in ends])
        self.mod.acp_stop(sid)
        self.mod.update_registry_session(sid, {"at": "2020-01-01T00:00:00Z"})
        for name in mine:
            os.utime(os.path.join(logs, name), (1e9, 1e9))
        self.mod.remove_old_sessions(1)
        self.assertEqual(
            sorted(os.listdir(logs)), [other["id"] + ".md", other["id"] + ".stderr.log"]
        )
        self.fails(-32001, "acp:echo", "GetTask", {"id": sid})
        self.assertEqual(self.ids("acp:echo"), [other["id"]])

    def test_the_logs_of_earlier_turns_are_private(self):
        first = self.send("acp:echo", contextId="c")
        self.send("acp:echo", contextId="c")
        path = self.mod.acp_log_path(first["id"] + ".1")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_a_turn_that_could_not_be_recorded_does_not_lose_the_last_text(self):
        first = self.send("acp:echo", "one", contextId="c")
        real = self.mod.save_registry

        def full(_data):
            raise OSError("disk full")

        self.mod.save_registry = full
        params = {"message": self.message("two", contextId="c")}
        self.fails(-32603, "acp:echo", "SendMessage", params)
        self.fails(-32603, "acp:echo", "SendMessage", params)
        self.mod.save_registry = real
        self.assertEqual(self.task("acp:echo", first["id"]), first)
        second = self.send("acp:echo", "two", contextId="c")
        self.assertEqual(second["id"], first["id"] + ".2")
        self.assertEqual(self.task("acp:echo", first["id"]), first)


class UnrecordedEndTest(TasksCase):
    """registry.json could not be written when a turn ended."""

    def lost(self, target, text="hello"):
        """A task that is over but not on record, and a way to repair the disk."""
        repair = self.full_disk()
        task = self.send(target, text, contextId="c")
        self.assertEqual(self.state(task), "WORKING")
        self.until(lambda: self.mod.UNRECORDED)
        return task["id"], repair

    def test_it_is_recorded_as_soon_as_that_works(self):
        for target, state in (
            ("acp:ok", "COMPLETED"),
            ("acp:crash-in-turn", "FAILED"),
            ("cli:echo", "COMPLETED"),
            ("cli:fail", "FAILED"),
        ):
            sid, repair = self.lost(target)
            with self.assertRaises(OSError):
                self.mod.record_ends()
            self.assertEqual(self.state(self.task(target, sid)), "WORKING")
            repair()
            self.mod.record_ends()
            self.assertEqual(self.state(self.task(target, sid)), state)
            self.assertEqual(self.mod.UNRECORDED, [])

    def test_the_regular_check_does_it(self):
        sid, repair = self.lost("cli:echo")
        repair()
        self.mod.REAP_EVERY_SEC = 0.05
        self.addCleanup(setattr, self.mod, "REAP_EVERY_SEC", 3600)
        self.mod.start_acp_reaper(0)
        task = self.finished("cli:echo", sid)
        self.assertEqual(self.text(task), "working\nanswer to hello")

    def test_what_happens_next_to_the_session_comes_second(self):
        def cancel(target, sid):
            self.fails(-32002, target, "CancelTask", {"id": sid})

        def stop(_target, sid):
            self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)

        def idle(_target, _sid):
            self.mod.ACP_IDLE_TTL_SEC = 0
            self.mod.reap_acp_idle()

        def go_on(target, sid):
            body = {"sid": sid, "text": "x"}
            self.assertEqual(self.call("POST", "/send", body)[0], 200)
            second = self.finished(target, sid + ".2")
            self.assertEqual(self.text(second), "RESULT: ok 2")

        for target, text, then in (
            ("acp:ok", "RESULT: ok 1", cancel),
            ("acp:ok", "RESULT: ok 1", stop),
            ("acp:ok", "RESULT: ok 1", go_on),
            ("acp:ok", "RESULT: ok 1", idle),
            ("cli:echo", "working\nanswer to hello", cancel),
            ("cli:echo", "working\nanswer to hello", stop),
        ):
            sid, repair = self.lost(target)
            repair()
            then(target, sid)
            task = self.task(target, sid)
            self.assertEqual((self.state(task), self.text(task)), ("COMPLETED", text), then)
            self.mod.acp_stop(sid)
            self.mod.forget_sessions([sid])

    def test_a_canceled_task_that_was_over_keeps_its_conversation(self):
        sid, repair = self.lost("acp:ok")
        # Nothing true can be said yet; at least it does not say "working".
        self.fails(-32603, "acp:ok", "CancelTask", {"id": sid})
        repair()
        self.fails(-32002, "acp:ok", "CancelTask", {"id": sid})
        self.assertEqual(self.send("acp:ok", contextId="c")["id"], sid + ".2")

    def test_a_failure_stays_one(self):
        for how in ("/stop", "/archive"):
            sid, repair = self.lost("cli:fail")
            repair()
            self.assertEqual(self.call("POST", how, {"sid": sid})[0], 200)
            self.assertEqual(self.entry(sid)["activity"], "failed")
            self.assertEqual(self.state(self.task("cli:fail", sid)), "FAILED")

    def test_a_session_that_is_over_has_no_working_task(self):
        for target, state in (("acp:ok", "CANCELED"), ("cli:echo", "COMPLETED")):
            sid, repair = self.lost(target)
            repair()
            self.mod.UNRECORDED.clear()  # Whatever else may lose it.
            self.call("POST", "/stop", {"sid": sid})
            self.assertEqual(self.state(self.task(target, sid)), state)
            self.assertNotIn(sid, self.send(target, contextId="c")["id"])


class RestartTest(unittest.TestCase):
    """Runs the real main() in a child process."""

    until = TasksCase.until

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="paihuo-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        write_state_dir(self.dir)
        self.port = free_port()

    def boot(self):
        code = (
            "import paihuo; paihuo.PORT = %d; paihuo.A2A_KEEP_ALIVE_SEC = 0.2; "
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

    def rpc(self, target, method, params):
        with open(os.path.join(self.dir, "api-key.txt")) as fh:
            key = fh.read().strip()
        call = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        return http_json(self.port, "POST", "/a2a/%s/" % target, call, key)[1]["result"]

    def send(self, target, at_once=False):
        message = A2aCase.message(contextId="c")
        config = {"returnImmediately": at_once}
        params = {"message": message, "configuration": config}
        return self.rpc(target, "SendMessage", params)["task"]

    def test_a_restart(self):
        proc = self.boot()
        first, second = self.send("acp:ok"), self.send("acp:ok")
        cut_off = [(t, self.send(t, at_once=True)) for t in ("acp:hang", "cli:sleep")]
        self.end(proc)
        self.boot()
        for task in (first, second):
            self.assertEqual(self.rpc("acp:ok", "GetTask", {"id": task["id"]}), task)
        for target, task in cut_off:
            task = self.rpc(target, "GetTask", {"id": task["id"]})
            self.assertEqual(task["status"]["state"], "TASK_STATE_FAILED")
            [part] = task["status"]["message"]["parts"]
            self.assertEqual(part["text"].splitlines()[0], "FAIL paihuo restarted")
        self.assertIn("note", self.send("acp:ok")["metadata"]["paihuo"])

    def test_a_stop_still_answers_who_is_waiting(self):
        proc = self.boot()
        tasks = []
        threads = [
            threading.Thread(target=lambda t=target: tasks.append(self.send(t)))
            for target in ("acp:hang", "cli:sleep", "acp:deaf")
        ]
        for thread in threads:
            thread.start()
        for target in ("acp:hang", "cli:sleep", "acp:deaf"):
            self.until(lambda: self.rpc(target, "ListTasks", {})["tasks"])
        self.assertEqual(self.end(proc, signal.SIGTERM), 0)
        for thread in threads:
            thread.join(10)
        self.assertEqual(len(tasks), 3)
        for task in tasks:
            [part] = task["status"]["message"]["parts"]
            self.assertEqual(part["text"].splitlines()[0], "FAIL paihuo stopped")


if __name__ == "__main__":
    unittest.main()
