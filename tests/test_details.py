"""duration_sec and process_exit_code in /wait and /show."""

import json
import os
import signal
import sys
import threading
import time
import unittest

from tests.harness import STUB_CLI, ServerCase

KEYS = ("duration_sec", "process_exit_code")
NOTHING = (None, None)


class DetailsCase(ServerCase):
    def details(self, path):
        status, payload = self.call("GET", path)
        self.assertEqual(status, 200, payload)
        for key in KEYS:
            self.assertIn(key, payload, path)
        return tuple(payload[key] for key in KEYS)

    def finished(self, sid, timeout=10):
        """(duration, exit code) of a session that is over, the same everywhere."""
        found = self.details("/wait?sid=%s&timeout=%d" % (sid, timeout))
        self.assertEqual(self.details("/show?sid=" + sid), found)
        self.assertEqual(self.details("/show?extract=result&sid=" + sid), found)
        self.assertEqual(tuple(self.entry(sid)[key] for key in KEYS), found)
        return found

    def entry(self, sid):
        return self.mod.load_registry()["sessions"][sid]

    def until(self, func, limit=8):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if func():
                return
            time.sleep(0.02)
        self.fail("it did not happen")

    def stop(self, sid):
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)


class CliDetailsTest(DetailsCase):
    def setUp(self):
        super().setUp()
        path = os.path.join(self.dir, "cli-targets.json")
        with open(path) as fh:
            targets = json.load(fh)
        for mode in ("scripted", "leave-child"):
            args = [STUB_CLI, mode, "{prompt}"]
            targets.append({"name": mode, "cmd": sys.executable, "args": args})
        targets.append({"name": "no-such-binary", "cmd": "/nonexistent/cli"})
        with open(path, "w") as fh:
            json.dump([dict({"extract": "last-line"}, **t) for t in targets], fh)

    def script(self, **script):
        return self.start("cli:scripted", text=json.dumps(script))

    def test_a_job_that_fails_during_the_request_is_no_success(self):
        script = {"out": "RESULT: all good\n", "sleep": 0.5, "code": 3}
        sid = self.start("cli:scripted", text=json.dumps(script))
        self.until(lambda: self.show(sid)["markdown"])
        local_state = self.mod.local_state

        def and_then_it_ends(sid, entry):
            state = local_state(sid, entry)
            self.until(lambda: self.mod.live_state(sid) is None)
            return state

        self.mod.local_state = and_then_it_ends
        self.assertFalse(self.result(sid)["found"])
        self.mod.local_state = local_state
        self.assertEqual(self.result(sid)["result"], "FAIL exit 3: all good")

    def test_the_time_and_the_exit_code_of_a_command(self):
        duration, code = self.finished(self.script(code=0, out="ok\n", sleep=0.7))
        self.assertEqual(code, 0)
        self.assertGreaterEqual(duration, 0.7)
        self.assertLess(duration, 5)
        self.assertEqual(duration, round(duration, 1))
        self.assertEqual(self.finished(self.start("cli:fail"))[1], 4)

    def test_the_time_so_far_while_it_runs(self):
        sid = self.start("cli:sleep")
        first, code = self.details("/wait?timeout=1&sid=" + sid)
        self.assertGreaterEqual(first, 0.5)
        self.assertIsNone(code)
        later, code = self.details("/show?sid=" + sid)
        self.assertGreaterEqual(later, first)
        self.assertIsNone(code)
        self.assertEqual(self.details("/show?extract=result&sid=" + sid)[1], None)
        self.stop(sid)
        duration, code = self.finished(sid)
        self.assertGreaterEqual(duration, later)
        self.assertEqual(code, -signal.SIGTERM)

    def test_a_timeout_keeps_the_exit_code_of_the_process(self):
        self.mod.CLI_TURN_HARD_SEC = 1
        duration, code = self.finished(self.start("cli:sleep"))
        self.assertGreaterEqual(duration, 1)
        self.assertEqual(code, -signal.SIGTERM)

    def test_the_wait_for_child_processes_is_not_counted(self):
        self.mod.CLI_CHILD_WAIT_SEC = 4
        sid = self.start("cli:leave-child")
        self.until(lambda: self.show(sid)["items"][1:])
        pid = int(self.show(sid)["items"][0]["text"])
        self.addCleanup(os.kill, pid, signal.SIGKILL)
        time.sleep(1)
        so_far, code = self.details("/wait?timeout=1&sid=" + sid)
        self.assertIsNone(code)
        duration, code = self.finished(sid)
        self.assertEqual((duration, code), (so_far, 0))
        self.assertLess(duration, 3)

    def test_a_command_that_never_ran_has_neither(self):
        self.assertEqual(self.finished(self.start("cli:no-such-binary")), NOTHING)
        real = self.mod.open_private
        opening, resume = threading.Event(), threading.Event()

        def slow(path, flags):
            if path.endswith(".md"):
                opening.set()
                resume.wait(5)
            return real(path, flags)

        self.mod.open_private = slow
        sid = self.start("cli:echo")
        self.assertTrue(opening.wait(5))
        self.assertEqual(self.details("/show?sid=" + sid), (0, None))
        job = self.mod.CLI_LIVE[sid]
        stopper = threading.Thread(target=self.stop, args=(sid,))
        stopper.start()
        self.until(lambda: job["stopped"])
        resume.set()
        stopper.join()
        self.assertEqual(self.finished(sid), NOTHING)

    def test_a_job_that_ends_while_its_row_is_built_is_shown_as_ended(self):
        sid = self.start("cli:fail")
        stale = self.entry(sid)
        self.assertEqual(stale["activity"], "processing")
        duration, code = self.finished(sid)
        row = self.mod.local_row(sid, stale)
        self.assertEqual(row["activity"], "failed")
        self.assertEqual((row["duration_sec"], row["process_exit_code"]), (duration, 4))


class AcpDetailsTest(DetailsCase):
    def test_each_turn_has_its_own_time(self):
        sid = self.start("slow-second")
        first, code = self.finished(sid)
        self.assertIsNone(code)
        self.assertLess(first, 0.6)
        time.sleep(2)
        self.assertEqual(self.finished(sid), (first, None))
        self.call("POST", "/send", {"sid": sid, "text": "again"})
        self.assertLess(self.details("/show?sid=" + sid)[0], 0.6)
        self.assertIsNone(self.entry(sid)["duration_sec"])
        second, code = self.finished(sid)
        self.assertGreaterEqual(second, 0.6)
        self.assertLess(second, 2.6)
        self.assertIsNone(code)

    def test_the_start_of_the_agent_is_not_counted(self):
        self.assertLess(self.finished(self.start("slow-start"))[0], 0.5)

    def test_the_time_so_far_while_a_turn_runs(self):
        sid = self.start("hang")
        so_far, code = self.details("/wait?timeout=1&sid=" + sid)
        self.assertGreaterEqual(so_far, 0.5)
        self.assertIsNone(code)
        self.stop(sid)
        duration, code = self.finished(sid)
        self.assertGreaterEqual(duration, so_far)
        self.assertLess(duration, 8)
        self.assertIsNone(code)

    def test_the_exit_code_of_an_agent_that_ends_by_itself(self):
        for name, expected in (("crash-in-turn", 5), ("crash-with-child", 3)):
            duration, code = self.finished(self.start(name))
            self.assertEqual(code, expected, name)
            self.assertIsNotNone(duration)

    def test_an_agent_that_exits_after_its_turn(self):
        for name, expected in (("exit-after", 0), ("exit-slowly", 6)):
            sid = self.start(name)
            self.until(lambda: self.wait(sid) == "done")
            duration, code = self.finished(sid)
            self.assertEqual(code, expected, name)
            self.assertIsNotNone(duration)

    def test_an_agent_that_is_gone_takes_no_new_turn(self):
        """The first result must survive a /send right after /wait."""
        turn_fields = self.mod.AcpClient._turn_fields

        def once_the_output_has_ended(client, result):
            self.until(lambda: client.eof)
            return turn_fields(client, result)

        self.mod.AcpClient._turn_fields = once_the_output_has_ended
        sid = self.start("exit-slowly")
        self.wait(sid)
        first = self.result(sid)["result"]
        self.assertTrue(first)
        status, payload = self.call("POST", "/send", {"sid": sid, "text": "more"})
        self.assertEqual((status, payload), (410, {"error": "acp session expired"}))
        self.until(lambda: self.wait(sid) == "done")
        self.assertEqual(self.result(sid)["result"], first)

    def test_a_log_that_cannot_be_read_does_not_get_in_the_way(self):
        sid = self.start("hang")
        path = self.mod.acp_log_path(sid)
        if os.path.exists(path):
            os.unlink(path)
        os.mkdir(path)
        self.stop(sid)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.entry(sid)["result"], "FAIL stopped")
        self.assertEqual(self.rows()[1]["sessions"][0]["result"], "FAIL stopped")

    def test_an_agent_that_paihuo_ends_has_no_exit_code(self):
        for name in ("hang", "exit-on-cancel"):
            sid = self.start(name)
            self.stop(sid)
            self.assertIsNone(self.finished(sid)[1], name)
        self.mod.ACP_TURN_SILENCE_SEC = 0.5
        for name in ("hang", "exit-on-cancel"):
            duration, code = self.finished(self.start(name))
            self.assertGreaterEqual(duration, 0.5)
            self.assertIsNone(code, name)
        sid = self.start("ok")
        before = self.finished(sid)
        self.mod.ACP_IDLE_TTL_SEC = 0
        self.mod.reap_acp_idle()
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.finished(sid), before)

    def test_stopping_an_idle_session_keeps_the_time_of_its_turn(self):
        sid = self.start("ok")
        before = self.finished(sid)
        time.sleep(0.3)
        self.stop(sid)
        self.assertEqual(self.finished(sid), before)

    def test_a_turn_that_ends_while_its_row_is_built_is_shown_as_ended(self):
        sid = self.start("ok")
        stale = dict(self.entry(sid), activity="processing", duration_sec=None)
        duration = self.finished(sid)[0]
        row = self.mod.local_row(sid, stale)
        self.assertEqual(row["activity"], "waiting_for_input")
        self.assertEqual(row["duration_sec"], duration)

    def test_a_send_that_fails_leaves_the_last_turn_as_it_was(self):
        sid = self.start("ok")
        before = self.finished(sid), self.show(sid)
        real = self.mod.save_registry

        def full(_data):
            raise OSError("disk full")

        self.mod.save_registry = full
        self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 500)
        self.mod.save_registry = real
        time.sleep(0.2)
        self.assertEqual((self.finished(sid), self.show(sid)), before)


class EveryTargetTest(DetailsCase):
    def test_the_numbers_are_recorded_before_the_end_is_visible(self):
        real, seen = self.mod.save_registry, []

        def spy(data):
            for sid, entry in data["sessions"].items():
                if entry["activity"] != "processing":
                    self.assertIsNotNone(entry["duration_sec"])
                    seen.append(self.details("/wait?timeout=1&sid=" + sid)[1])
                    seen.append(self.call("GET", "/wait?timeout=1&sid=" + sid)[1])
            real(data)

        for target in ("acp:crash-in-turn", "cli:fail"):
            self.mod.save_registry = spy
            sid = self.start(target)
            self.assertEqual(self.wait(sid), "failed")
            self.mod.save_registry = real
            self.assertIsNone(seen[0], target)
            self.assertEqual(seen[1]["activity"], "processing", target)
            self.assertIsNotNone(seen[1]["duration_sec"], target)
            self.mod.forget_sessions([sid])
            del seen[:]

    def test_every_row_of_a_run_has_them(self):
        self.fake_island(
            "print(json.dumps({'sessions': [{'sid': 'isl-000001',"
            " 'activity': 'done'}]}))\n"
        )
        self.mod.WAIT_MISSING_SEC = 0.1
        sids = [self.start(name, run="mix") for name in ("cli:fail", "crash-in-turn")]
        for sid in ("isl-000001", "isl-gone"):
            self.mod.record_dispatch(sid, "claude", "mix")
        payload = self.call("GET", "/wait?run=mix&timeout=10")[1]
        self.assertFalse(payload["timed_out"], payload)
        rows = {row["sid"]: tuple(row[key] for key in KEYS) for row in payload["sessions"]}
        self.assertEqual(rows[sids[0]], self.finished(sids[0]))
        self.assertEqual([rows[sid][1] for sid in sids], [4, 5])
        self.assertEqual((rows["isl-000001"], rows["isl-gone"]), (NOTHING, NOTHING))

    def test_island_sessions_have_the_keys_without_a_value(self):
        self.fake_island(
            "rows = [{'sid': 'isl-000001', 'activity': 'done'}]\n"
            "show = {'sid': 'isl-000001', 'items': [{'text': 'RESULT: fine'}]}\n"
            "print(json.dumps(show if args[0] == 'show' else {'sessions': rows}))\n"
        )
        for path in ("/wait?sid=", "/show?sid=", "/show?extract=result&sid="):
            self.assertEqual(self.details(path + "isl-000001"), NOTHING, path)
        self.fake_island("print('not json')\nsys.exit(3)\n")
        for path in ("/show?sid=", "/show?extract=result&sid="):
            self.assertEqual(self.details(path + "isl-000001"), NOTHING, path)
        payload = self.call("GET", "/show?sid=isl-000001")[1]
        self.assertEqual(payload["exit_code"], 3)

    def test_show_keeps_the_numbers_out_of_the_content(self):
        sid = self.start("cli:fail")
        self.wait(sid)
        payload = self.call("GET", "/show?sid=" + sid)[1]
        self.assertEqual((payload["exit_code"], payload["process_exit_code"]), (0, 4))
        self.assertEqual(sorted(self.show(sid)), ["items", "markdown", "sid"])

    def test_entries_of_an_older_version_have_neither(self):
        for sid in ("acp-old-00001", "cli-old-00001"):
            fields = {"activity": "done", "result": "fine", "expired": True}
            self.mod.record_dispatch(sid, sid[:3] + ":mock", "old", fields)
            for path in ("/wait?sid=", "/show?sid=", "/show?extract=result&sid="):
                self.assertEqual(self.details(path + sid), NOTHING, path)
        rows = self.call("GET", "/wait?run=old&timeout=1")[1]["sessions"]
        self.assertEqual([tuple(row[key] for key in KEYS) for row in rows], [NOTHING] * 2)


if __name__ == "__main__":
    unittest.main()
