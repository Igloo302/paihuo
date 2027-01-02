"""Sessions with plugins: what the plugin is told, what it may see, how it ends."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from tests.harness import ROOT, STUB_PLUGIN, PluginCase, ServerCase
from tests.harness import free_port, http_json, is_running

INITIALIZE = (
    '{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": '
    '{"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": false, '
    '"writeTextFile": false}, "terminal": false}, '
    '"clientInfo": {"name": "paihuo", "version": "%s"}}}'
)
NEW = (
    '{"jsonrpc": "2.0", "id": 2, "method": "session/new", '
    '"params": {"cwd": "%s", "mcpServers": []%s}}'
)
PROMPT = (
    '{"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": '
    '{"sessionId": "s", "prompt": [{"type": "text", "text": "hello"}]}}'
)


class SessionCase(PluginCase):
    def entry(self, sid):
        return self.mod.load_registry()["sessions"][sid]

    def outcome(self, target, **extra):
        """(activity, conclusion) of a new session."""
        sid = self.start(target, **extra)
        return self.wait(sid, timeout=30), self.result(sid)["result"]

    def post(self, path, sid, **extra):
        return self.call("POST", path, dict({"sid": sid}, **extra))


class RoundTripTest(SessionCase):
    def test_a_session_from_start_to_stop(self):
        self.add()
        status, payload = self.try_start("echo:loud", run="batch")
        self.assertEqual((status, payload["run"]), (200, "batch"), payload)
        self.assertNotIn("ignored", payload)
        sid = payload["sid"]
        self.assertRegex(sid, r"^acp-[0-9a-f-]{36}$")
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.show(sid)["markdown"], "loud heard: hello\nRESULT: turn 1\n")
        self.assertEqual(self.result(sid)["result"], "turn 1")

        self.assertEqual(self.post("/send", sid, text="again")[0], 200)
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.show(sid)["markdown"], "loud heard: again\nRESULT: turn 2\n")
        run = self.call("GET", "/wait?run=batch&timeout=5")[1]
        self.assertEqual([row["sid"] for row in run["sessions"]], [sid])

        [row] = self.rows()[1]["sessions"]
        wanted = {"target": "echo:loud", "agent": "echo:loud", "kind": "acp"}
        self.assertEqual({key: row[key] for key in wanted}, wanted)
        self.assertEqual((row["result"], row["mine"]), ("turn 2", True))

        client = self.mod.ACP_LIVE[sid]
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.wait(sid), "done")
        self.assertIsNotNone(client.proc.poll())
        self.assertEqual(self.mod.ACP_LIVE, {})
        gone = 410, {"error": "acp session expired"}
        self.assertEqual(self.post("/send", sid, text="more"), gone)

    def test_the_registry_says_which_plugin_it_was(self):
        self.add(version="1.2")
        entry = self.entry(self.start("echo:plain"))
        wanted = {
            "kind": "acp",
            "target": "echo:plain",
            "plugin": "echo 1.2",
            "permission": "work",
        }
        self.assertEqual({key: entry[key] for key in wanted}, wanted)
        self.assertNotIn("plugin", self.entry(self.start("acp:ok")))

    def test_an_update_does_not_disturb_a_session(self):
        self.add()
        sid = self.start("echo:plain")
        self.wait(sid)
        shutil.rmtree(os.path.join(self.dir, "plugins"))
        self.enable()
        self.assertEqual(self.post("/send", sid, text="more")[0], 200)
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.result(sid)["result"], "turn 2")

    def test_the_permission_of_the_user_answers_the_plugin(self):
        self.install(targets=["ask"])
        for permission, answer in (("work", "allow_once"), ("readonly", "reject_once")):
            self.enable("echo", permission=permission)
            wanted = "waiting_for_input", answer
            self.assertEqual(self.outcome("echo:ask"), wanted)

    def test_the_time_limit_of_the_user_counts(self):
        self.add(targets=["hang"], enabled={"timeout": 1})
        activity, result = self.outcome("echo:hang")
        self.assertEqual(activity, "failed")
        self.assertIn("hard timeout after 1s", result)

    def test_garbage_on_stdout_is_skipped(self):
        self.add(targets=["garbage"])
        sid = self.start("echo:garbage")
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.show(sid)["markdown"], "RESULT: still here\n")
        self.assertEqual(self.post("/send", sid, text="more")[0], 200)
        self.assertEqual(self.wait(sid), "waiting_for_input")

    def test_a_stop_asks_the_plugin_to_cancel_first(self):
        self.add(targets=["hang"])
        sid = self.start("echo:hang")
        self.until(lambda: self.show(sid)["items"])
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "stopped early")
        cancel = '{"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s"}}'
        self.assertEqual(self.messages()[-1], cancel)

    def test_archive_ends_the_session_and_keeps_its_log(self):
        self.add(targets=["pid"])
        sid = self.start("echo:pid")
        self.wait(sid)
        pid = int(self.result(sid)["result"])
        self.assertTrue(is_running(pid))
        self.assertEqual(self.post("/archive", sid)[0], 200)
        self.assertFalse(is_running(pid))
        self.assertEqual(self.rows()[1]["sessions"], [])
        self.assertEqual(self.result(sid)["result"], str(pid))
        self.assertEqual(self.post("/send", sid, text="more")[0], 410)

    def test_old_sessions_are_removed_like_all_others(self):
        self.add(targets=["plain"])
        sid = self.start("echo:plain")
        self.wait(sid)
        logs = [self.mod.acp_log_path(sid), self.mod.acp_stderr_path(sid)]
        self.post("/stop", sid)
        for path in logs:
            os.utime(path, (1, 1))
        self.mod.update_registry_session(sid, {"at": "2020-01-01T00:00:00Z"})
        self.mod.remove_old_sessions(3)
        self.assertEqual(self.mod.load_registry()["sessions"], {})
        self.assertEqual([path for path in logs if os.path.exists(path)], [])


class ToldTest(SessionCase):
    """What goes to a plugin, and what stays the same for an ACP agent."""

    def sent(self, meta="", cwd=None):
        cwd = cwd or os.path.join(self.dir, "workspace")
        return [INITIALIZE % self.mod.VERSION, NEW % (cwd, meta), PROMPT]

    def test_an_acp_target_gets_what_it_always_got(self):
        self.install()
        target = {"name": "plain", "cmd": sys.executable, "permission": "work"}
        target["args"] = [STUB_PLUGIN, self.heard]
        with open(self.mod.ACP_TARGETS_PATH, "w") as fh:
            json.dump([target], fh)
        body = {"model": "big", "effort": "high"}
        status, payload = self.try_start("acp:plain", **body)
        self.assertEqual(payload["ignored"], ["model", "effort"])
        self.wait(payload["sid"])
        self.assertEqual(self.messages(), self.sent())

    def test_a_plugin_is_told_its_target_and_its_permission(self):
        for permission in ("work", "readonly"):
            self.add(enabled={"permission": permission})
            self.wait(self.start("echo:loud"))
            told = ', "_meta": {"paihuo": {"target": "loud", "permission": "%s"}}'
            self.assertEqual(self.messages(), self.sent(told % permission))
            os.unlink(self.heard)

    def test_it_is_told_what_it_accepts(self):
        self.add(accepts=["effort", "model"])
        status, payload = self.try_start("echo:plain", model="big", effort="high")
        self.assertEqual(status, 200, payload)
        self.assertNotIn("ignored", payload)
        self.wait(payload["sid"])
        told = '{"target": "plain", "permission": "work", "model": "big", "effort": "high"}'
        self.assertEqual(self.messages(), self.sent(', "_meta": {"paihuo": %s}' % told))

    def test_the_rest_is_listed_as_ignored(self):
        self.add(accepts=["model"])
        extra = {"model": "big", "effort": "high", "folder": "/nonexistent"}
        status, payload = self.try_start("echo:plain", **extra)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["ignored"], ["folder", "effort"])
        self.wait(payload["sid"])
        told = '{"target": "plain", "permission": "work", "model": "big"}'
        self.assertEqual(self.messages(), self.sent(', "_meta": {"paihuo": %s}' % told))

    def test_a_send_changes_what_the_plugin_takes_then(self):
        """From now on: a process that opens the session again is told, too."""
        args = [STUB_PLUGIN, os.path.join(self.dir, "heard.txt"), "resume"]
        self.add(args=args, accepts=["model", "effort"], accepts_on_send=["model"])
        sid = self.start("echo:plain", model="big", effort="high")
        self.wait(sid)

        def heard():
            """_meta of the last message, and of the one before it."""
            self.wait(sid)
            last = [json.loads(line) for line in self.messages()[-2:]]
            return [message["params"].get("_meta") for message in reversed(last)]

        status, payload = self.post("/send", sid, text="x", model="small", effort="low")
        self.assertEqual((status, payload["ignored"]), (200, ["effort"]), payload)
        self.assertEqual(heard()[0], {"paihuo": {"model": "small"}})
        self.assertNotIn("ignored", self.post("/send", sid, text="x")[1])
        self.assertIsNone(heard()[0])
        self.post("/stop", sid)
        payload = self.post("/send", sid, text="x", model="tiny", effort="low")[1]
        self.assertEqual(payload["ignored"], ["effort"])
        opened = {"target": "plain", "permission": "work", "model": "tiny", "effort": "high"}
        self.assertEqual(heard(), [{"paihuo": {"model": "tiny"}}, {"paihuo": opened}])
        entry = self.entry(sid)
        self.assertEqual((entry["model"], entry["effort"]), ("tiny", "high"))
        self.post("/stop", sid)
        self.post("/send", sid, text="x")
        self.assertEqual(heard(), [None, {"paihuo": opened}])

    def test_a_send_corrects_a_wrong_model(self):
        """Also if the plugin refuses it as soon as it opens the session again."""
        args = [STUB_PLUGIN, os.path.join(self.dir, "heard.txt"), "choosy"]
        self.add(args=args, accepts=["model"], accepts_on_send=["model"])
        sid = self.start("echo:plain", model="big")
        self.wait(sid)
        self.assertEqual(self.post("/send", sid, text="x", model="wrong")[0], 200)
        self.assertEqual(self.wait(sid), "failed")
        self.post("/stop", sid)
        status, payload = self.post("/send", sid, text="x")
        self.assertEqual((status, payload["error"]), (502, "acp reopen failed"))
        self.assertIn("unknown model wrong", payload["stderr"])
        self.assertEqual(self.post("/send", sid, text="x", model="small")[0], 200)
        self.assertEqual(self.wait(sid), "waiting_for_input")
        # A wrong one that opens no session changes nothing.
        self.post("/stop", sid)
        self.assertEqual(self.post("/send", sid, text="x", model="wrong")[0], 502)
        self.assertEqual(self.post("/send", sid, text="x")[0], 200)

    def test_a_send_says_what_is_ignored(self):
        self.add(accepts=["model"])
        for target in ("echo:plain", "acp:ok"):
            sid = self.start(target)
            self.wait(sid)
            answer = self.post("/send", sid, text="x", model="big", effort="low")
            self.assertEqual((answer[0], answer[1]["ignored"]), (200, ["model", "effort"]))
            self.wait(sid)
        self.assertNotIn("_meta", self.messages()[-1])
        for field in ("model", "effort"):
            for bad in (5, ""):
                answer = self.post("/send", sid, text="x", **{field: bad})
                self.assertEqual(answer, (400, {"error": field + " must be a string"}))

    def test_a_folder_that_is_accepted_is_checked_and_used(self):
        self.mod.FOLDER_ROOTS = [self.dir]
        work = os.path.join(self.dir, "workspace", "app")
        os.makedirs(work)
        self.add(accepts=["folder"], targets=["where"])
        self.assertEqual(self.outcome("echo:where", folder=work)[1], work)
        told = ', "_meta": {"paihuo": {"target": "where", "permission": "work"}}'
        self.assertEqual(self.messages()[1], NEW % (work, told))
        for folder, status in ((self.dir, 403), ("/", 403), ("app", 400)):
            answer = self.try_start("echo:where", folder=folder)
            self.assertEqual(answer[0], status, answer)
        # Without a folder it runs where an ACP agent would.
        wanted = os.path.join(self.dir, "workspace")
        self.assertEqual(self.outcome("echo:where")[1], wanted)

    def test_bad_fields_are_refused_as_for_other_kinds(self):
        self.add()
        for field in ("model", "effort", "folder", "run"):
            answer = self.try_start("echo:plain", **{field: 5})
            self.assertEqual(answer, (400, {"error": field + " must be a string"}))
        self.assertEqual(self.messages(), [])


class EnvironmentTest(SessionCase):
    """Never compares whole environments: a failure would print them."""

    BASIC = {
        name: "fake " + name
        for name in "PATH HOME USER LOGNAME SHELL LANG LC_ALL LC_TIME TMPDIR TZ".split()
    }
    DESKTOP = {
        name: "fake " + name
        for name in (
            "DISPLAY",
            "WAYLAND_DISPLAY",
            "XAUTHORITY",
            "XDG_RUNTIME_DIR",
            "DBUS_SESSION_BUS_ADDRESS",
        )
    }
    SECRET = {
        name: "fake " + name
        for name in ("BOX_KEY", "HERMES_KEY", "PAIHUO_PORT", "PAIHUO_FOLDERS")
    }

    def setUp(self):
        super().setUp()
        remote = {"name": "x", "url": "http://127.0.0.1:1/"}
        for name, variable in (
            ("a2a-targets.json", "HERMES_KEY"),
            ("nodes.json", "BOX_KEY"),
        ):
            with open(os.path.join(self.dir, name), "w") as fh:
                json.dump([dict(remote, token_env=variable)], fh)

    def test_only_a_short_list_and_what_is_declared(self):
        fake = {"ECHO_TOKEN": "fake token", "OTHER_TOKEN": "x", "SSH_AUTH_SOCK": "x"}
        fake = {**fake, **self.BASIC, **self.DESKTOP, **self.SECRET}
        declared = ["ECHO_TOKEN", "NOT_SET"] + list(self.SECRET)
        with mock.patch.dict(os.environ, fake, clear=True):
            given = self.mod.plugin_env(declared)
        wanted = dict(self.BASIC, **self.DESKTOP, ECHO_TOKEN="fake token")
        self.assertEqual(given, wanted)

    def test_what_a_plugin_really_gets(self):
        fake = {"ECHO_TOKEN": "fake token", "OTHER_TOKEN": "fake other", **self.SECRET}
        self.add(targets=["env"], env=["ECHO_TOKEN"] + list(self.SECRET))
        with mock.patch.dict(os.environ, fake):
            found = self.outcome("echo:env", text=json.dumps(fake))
        self.assertEqual(found, ("waiting_for_input", "ECHO_TOKEN"))

    def test_an_acp_agent_gets_what_it_always_got(self):
        self.install()
        target = {"name": "env", "cmd": sys.executable, "permission": "work"}
        target["args"] = [STUB_PLUGIN, self.heard, "as-env"]
        with open(self.mod.ACP_TARGETS_PATH, "w") as fh:
            json.dump([target], fh)
        fake = {"OTHER_TOKEN": "fake other", "BOX_KEY": "fake", "HERMES_KEY": "fake"}
        with mock.patch.dict(os.environ, fake):
            found = self.outcome("acp:env", text=json.dumps(fake))
        self.assertEqual(found, ("waiting_for_input", "OTHER_TOKEN"))


class FailureTest(SessionCase):
    def test_a_crash_at_the_start(self):
        self.add(concurrent=1)
        self.install(args=[STUB_PLUGIN, self.heard, "crash"], concurrent=1)
        for _ in range(2):  # The slot is free again.
            status, payload = self.try_start("echo:plain")
            self.assertEqual(status, 502, payload)
            self.assertEqual(payload["error"], "acp start failed")
            self.assertIn("exit code 3", payload["stderr"])
            self.assertIn("the app is not installed", payload["stderr"])
        self.assertEqual(self.mod.ACP_LIVE, {})
        self.assertEqual(self.mod.load_registry()["sessions"], {})

    def test_the_slot_is_free_only_when_the_process_is_gone(self):
        """Else two processes of a plugin could fight for the same app."""
        args = [STUB_PLUGIN, os.path.join(self.dir, "heard.txt"), "no-session"]
        self.add(args=args, concurrent=1)
        kill, meanwhile = self.mod.kill_process_group, []

        def slow_kill(proc):
            if not meanwhile:
                meanwhile.append("a start")
                meanwhile.append(self.try_start("echo:plain"))
            return kill(proc)

        self.mod.kill_process_group = slow_kill
        self.assertEqual(self.try_start("echo:plain")[0], 502)
        self.assertEqual(meanwhile[1], ConcurrentTest.FULL)
        self.assertEqual(self.mod.ACP_LIVE, {})

    def test_a_program_that_cannot_be_started(self):
        self.add(cmd="./nothing-here")
        status, payload = self.try_start("echo:plain")
        self.assertEqual(status, 502, payload)
        self.assertIn("nothing-here", payload["stderr"])

    def test_a_crash_in_a_turn(self):
        self.add(targets=["die"])
        activity, result = self.outcome("echo:die")
        self.assertEqual(activity, "failed")
        self.assertRegex(result, "^FAIL .*exit code 5.*it broke")
        self.assertEqual(self.mod.ACP_LIVE, {})


class SingleTurnTest(SessionCase):
    CANNOT = 400, {"error": "acp session cannot send"}

    def test_the_session_ends_with_its_turn(self):
        self.add(targets=["pid"], multi_turn=False)
        sid = self.start("echo:pid")
        self.assertEqual(self.wait(sid), "done")
        self.assertFalse(is_running(int(self.result(sid)["result"])))
        self.assertEqual(self.mod.ACP_LIVE, {})
        self.assertEqual(self.post("/send", sid, text="more"), self.CANNOT)
        entry = self.entry(sid)
        self.assertEqual((entry["activity"], entry["expired"]), ("done", True))
        self.assertIsNotNone(self.call("GET", "/wait?sid=" + sid)[1]["duration_sec"])
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.post("/send", sid, text="more"), self.CANNOT)

    def test_no_message_goes_into_the_running_turn(self):
        self.add(targets=["hang"], multi_turn=False)
        sid = self.start("echo:hang")
        self.assertEqual(self.post("/send", sid, text="more"), self.CANNOT)
        self.assertEqual(self.call("GET", "/wait?timeout=1&sid=" + sid)[1]["timed_out"], True)
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.post("/send", sid, text="more"), self.CANNOT)

    def test_a_turn_that_fails_ends_the_session_as_failed(self):
        self.add(targets=["limit", "die"], multi_turn=False)
        for name, words in (("limit", "rate limited"), ("die", "exit code 5")):
            sid = self.start("echo:" + name)
            self.assertEqual(self.wait(sid), "failed")
            self.assertRegex(self.result(sid)["result"], "^FAIL .*" + words)
            self.assertEqual(self.mod.ACP_LIVE, {})
            self.assertEqual(self.post("/send", sid, text="more"), self.CANNOT)

    def test_a_plugin_may_leave_by_itself(self):
        self.add(targets=["leave"], multi_turn=False)
        for _ in range(3):
            self.assertEqual(self.outcome("echo:leave"), ("done", "turn 1"))

    def test_a_plugin_that_does_not_leave_is_ended_before_the_wait_ends(self):
        args = [STUB_PLUGIN, os.path.join(self.dir, "heard.txt"), "stubborn"]
        self.add(targets=["pid"], multi_turn=False, args=args)
        activity, pid = self.outcome("echo:pid")
        self.assertEqual(activity, "done")
        self.assertFalse(is_running(int(pid)))

    def test_a_stop_while_the_process_ends_does_not_change_the_outcome(self):
        args = [STUB_PLUGIN, os.path.join(self.dir, "heard.txt"), "stubborn"]
        self.add(targets=["mute"], multi_turn=False, args=args)
        sid = self.start("echo:mute")
        client = self.mod.ACP_LIVE.get(sid)
        self.until(lambda: client is None or client.duration is not None)
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "")

    def test_it_makes_room_for_the_next_task(self):
        self.add(multi_turn=False, concurrent=1)
        for _ in range(self.mod.ACP_MAX_CONCURRENT + 1):
            self.assertEqual(self.outcome("echo:plain"), ("done", "turn 1"))


class ConcurrentTest(SessionCase):
    FULL = 429, {"error": "echo concurrency limit"}

    def test_the_limit_of_a_plugin(self):
        self.add(concurrent=2)
        self.install("other")
        self.enable("echo", "other")
        sids = [self.start("echo:plain"), self.start("echo:loud")]
        self.assertEqual(self.try_start("echo:plain"), self.FULL)
        for sid in sids:
            self.wait(sid)
        # An idle session can go on, so it still has its place.
        self.assertEqual(self.try_start("echo:plain"), self.FULL)
        self.start("other:plain")
        self.start("acp:ok")
        self.post("/stop", sids[0])
        self.start("echo:plain")

    def test_the_general_limit_still_holds(self):
        self.add(concurrent=99)
        for _ in range(self.mod.ACP_MAX_CONCURRENT - 1):
            self.start("echo:plain")
        self.start("acp:ok")
        full = 429, {"error": "acp concurrency limit"}
        self.assertEqual(self.try_start("echo:plain"), full)
        self.assertEqual(self.try_start("acp:ok"), full)

    def test_starts_at_the_same_time_cannot_pass_it(self):
        self.add(concurrent=1)
        answers = self.together(4, lambda: self.try_start("echo:plain")[0])
        self.assertEqual(sorted(answers), [200, 429, 429, 429])

    def test_a_session_that_is_ending_makes_room(self):
        """It was idle for too long: no task is at work, so nobody has to try again."""
        args = [STUB_PLUGIN, os.path.join(self.dir, "heard.txt"), "stubborn"]
        begin, exit_codes = self.mod.AcpClient.start_process, []

        def start_process(new):
            exit_codes.append(client.proc.poll())
            return begin(new)

        for own, all_together in ((1, 4), (None, 1)):
            self.add(args=args, concurrent=own)
            sid = self.start("echo:plain")
            self.wait(sid)
            client = self.mod.ACP_LIVE[sid]
            with mock.patch.multiple(
                self.mod, ACP_IDLE_TTL_SEC=0, ACP_MAX_CONCURRENT=all_together
            ), mock.patch.object(self.mod.AcpClient, "start_process", start_process):
                reaper = threading.Thread(target=self.mod.reap_acp_idle)
                reaper.start()
                self.until(lambda: client.closed)
                answers = self.together(2, lambda: self.try_start("echo:plain"))
                reaper.join()
            self.assertEqual(sorted(status for status, _body in answers), [200, 429])
            self.assertEqual(self.entry(sid)["activity"], "done")
            for _status, payload in answers:
                self.post("/stop", payload.get("sid", sid))
        self.assertEqual(len(exit_codes), 2)
        self.assertNotIn(None, exit_codes)  # Never two processes at a time.

    def test_a_failed_session_makes_room_in_its_own_plugin(self):
        self.add(targets=["limit", "plain"], concurrent=1)
        failed = self.start("echo:limit")
        self.assertEqual(self.wait(failed), "failed")
        self.wait(self.start("echo:plain"))
        self.assertEqual(self.post("/send", failed, text="x")[0], 410)
        self.assertEqual(self.try_start("echo:plain"), self.FULL)

    def test_a_full_disk_while_one_makes_room_costs_no_slot(self):
        self.add(targets=["limit", "plain"], concurrent=1)
        self.wait(self.start("echo:limit"))
        full = OSError(28, "No space left on device")
        with mock.patch.object(self.mod, "save_registry", side_effect=full):
            status, payload = self.try_start("echo:plain")
        self.assertEqual(status, 502, payload)
        self.assertIn("No space left", payload["stderr"])
        self.assertEqual(self.mod.ACP_LIVE, {})
        self.wait(self.start("echo:plain"))

    def test_one_failed_session_of_another_kind_does_not_help(self):
        self.add(concurrent=1)
        failed = self.start("acp:wrapped-error")
        self.assertEqual(self.wait(failed), "failed")
        self.start("echo:plain")
        self.assertEqual(self.try_start("echo:plain"), self.FULL)
        self.assertIn(failed, self.mod.ACP_LIVE)

    def test_a_limit_that_became_lower(self):
        self.add(targets=["limit"], concurrent=3)
        sids = [self.start("echo:limit") for _ in range(3)]
        for sid in sids:
            self.wait(sid)
        self.install(targets=["limit"], concurrent=1)
        self.assertEqual(self.try_start("echo:limit"), self.FULL)
        self.assertEqual(sorted(self.mod.ACP_LIVE), sorted(sids))


class OtherMachine(PluginCase):
    def runTest(self):
        """Only for its server."""


class NodeTest(SessionCase):
    def setUp(self):
        super().setUp()
        self.node = OtherMachine()
        self.node.setUp()
        self.addCleanup(self.node.doCleanups)
        self.node.add(accepts=["model"])
        self.node.enable("echo", "bad")
        box = {"name": "box", "url": "http://127.0.0.1:%d/" % self.node.port}
        box["token_file"] = self.node.mod.KEY_PATH
        with open(self.mod.NODES_PATH, "w") as fh:
            json.dump([box], fh)

    def test_a_node_offers_its_plugins(self):
        self.add(targets=["mine"])
        payload, data = self.rows("/targets")
        self.assertEqual(payload["nodes"], {"box": "ok"})
        self.assertEqual(payload["plugins"], {"echo": "ok"})  # Those of this machine.
        ids = [row["id"] for row in data["targets"]]
        self.assertEqual(ids[-2:], ["box/echo:plain", "box/echo:loud"])
        self.assertLess(ids.index("echo:mine"), ids.index("box/acp:mock"))

    def test_a_task_for_a_plugin_there(self):
        status, payload = self.try_start("box/echo:loud", model="big", effort="high")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["ignored"], ["effort"])
        sid = payload["sid"]
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.result(sid)["result"], "turn 1")
        self.assertEqual(self.post("/send", sid, text="more")[0], 200)
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "turn 2")
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.wait(sid), "done")

    def test_the_reason_comes_from_there(self):
        status, payload = self.try_start("box/bad:plain")
        self.assertEqual((status, payload["error"]), (400, "plugin cannot be used"))
        self.assertIn("plugins/bad", payload["stderr"])
        status, payload = self.try_start("box/echo:other")
        self.assertEqual((status, payload["error"]), (400, "unknown echo target"))


class RestartTest(unittest.TestCase):
    """The real program, killed and started again."""

    install, enable = PluginCase.install, PluginCase.enable
    write_manifest, write_enabled = PluginCase.write_manifest, PluginCase.write_enabled

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        from tests.harness import copy_paihuo_sources

        copy_paihuo_sources(self.dir)
        self.port = free_port()

    def boot(self):
        env = dict(os.environ, HOME=self.dir, PAIHUO_PORT=str(self.port))
        proc = subprocess.Popen(
            [sys.executable, os.path.join(self.dir, "paihuo.py")],
            env=env,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(self.end, proc)
        self.assertIn(b"listening", proc.stderr.readline())
        return proc

    @staticmethod
    def end(proc, signum=signal.SIGKILL):
        if proc.poll() is None:
            proc.send_signal(signum)
        proc.wait(timeout=30)
        proc.stderr.close()

    def call(self, method, path, body=None):
        with open(os.path.join(self.dir, "api-key.txt")) as fh:
            return http_json(self.port, method, path, body, fh.read().strip())

    def start(self, target):
        status, payload = self.call("POST", "/start", {"target": target, "text": "x"})
        self.assertEqual(status, 200, payload)
        return payload["sid"]

    def test_sessions_after_a_crash_of_paihuo(self):
        self.install(targets=["plain", "hang"])
        self.install("once", multi_turn=False)
        self.enable("echo", "once")
        proc = self.boot()
        busy, idle, once = map(self.start, ("echo:hang", "echo:plain", "once:plain"))
        for sid in (idle, once):
            self.call("GET", "/wait?timeout=30&sid=" + sid)
        self.end(proc)
        self.boot()
        for sid, activity, result, refusal in (
            (busy, "failed", "FAIL paihuo restarted", "acp session expired"),
            (idle, "done", "turn 1", "acp session expired"),
            (once, "done", "turn 1", "acp session cannot send"),
        ):
            said = self.call("GET", "/wait?timeout=5&sid=" + sid)[1]
            self.assertEqual(said["activity"], activity)
            found = self.call("GET", "/show?extract=result&sid=" + sid)[1]
            self.assertEqual(found["result"], result)
            payload = self.call("POST", "/send", {"sid": sid, "text": "x"})[1]
            self.assertEqual(payload["error"], refusal)

    def test_an_end_of_paihuo_ends_its_plugins(self):
        self.install(targets=["pid"])
        self.enable("echo")
        proc = self.boot()
        sid = self.start("echo:pid")
        self.call("GET", "/wait?timeout=30&sid=" + sid)
        found = self.call("GET", "/show?extract=result&sid=" + sid)[1]
        self.assertTrue(is_running(int(found["result"])))
        self.end(proc, signal.SIGTERM)
        self.assertFalse(is_running(int(found["result"])))


if __name__ == "__main__":
    unittest.main()
