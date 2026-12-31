"""Start, send, stop, archive and the concurrency limit."""

import os
import threading
import time
import unittest
from unittest import mock

from tests.harness import ServerCase


class LifecycleTest(ServerCase):
    def test_mock_round_trip(self):
        sid = self.start("mock", report=True)
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.result(sid)["result"], "mock acp ok")

    def test_a_new_turn_has_begun_when_send_returns(self):
        sid = self.start("ok")
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "ok 1")
        gate = threading.Event()
        self.addCleanup(gate.set)
        run_prompt = self.mod.AcpClient.run_prompt

        def held(client, text):
            gate.wait(10)
            run_prompt(client, text)

        self.mod.AcpClient.run_prompt = held
        body = {"sid": sid, "text": "again"}
        self.assertEqual(self.call("POST", "/send", body)[0], 200)
        payload = self.call("GET", "/wait?sid=%s&timeout=1" % sid)[1]
        self.assertTrue(payload["timed_out"], payload)
        self.assertEqual(self.call("POST", "/send", body)[0], 409)
        gate.set()
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "ok 2")

    def test_only_one_of_many_simultaneous_sends_is_accepted(self):
        sid = self.start("slow-second")
        self.wait(sid)
        codes = self.together(
            6, lambda: self.call("POST", "/send", {"sid": sid, "text": "x"})[0]
        )
        self.assertEqual(sorted(codes), [200] + [409] * 5)

    def test_ending_a_failed_session_does_not_turn_it_into_a_success(self):
        for path in ("/stop", "/archive"):
            sid = self.start("result-then-error")
            self.assertEqual(self.wait(sid), "failed")
            for _ in range(2):
                self.assertEqual(self.call("POST", path, {"sid": sid})[0], 200)
            self.assertEqual(self.wait(sid), "failed", path)
            self.assertIn("FAIL", self.result(sid)["result"], path)
            self.assertIn("rate limited", self.result(sid)["result"], path)

    def test_stop_returns_once_the_agent_acknowledges(self):
        self.mod.ACP_CANCEL_WAIT_SEC = 20
        sid = self.start("cancellable")
        began = time.monotonic()
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "stopped early")

    def test_stopping_an_unresponsive_agent_ends_as_done(self):
        sid = self.start("hang")
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")
        self.assertEqual(
            self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 410
        )

    def test_a_session_that_is_being_stopped_takes_no_more_requests(self):
        self.mod.ACP_CANCEL_WAIT_SEC = 1.5
        sid = self.start("hang")
        stops = []

        def stop():
            stops.append(self.call("POST", "/stop", {"sid": sid})[0])

        threads = [threading.Thread(target=stop) for _ in range(2)]
        for thread in threads:
            thread.start()
            time.sleep(0.3)
        self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 410)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")
        for thread in threads:
            thread.join()
        self.assertEqual(stops, [200, 200])
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")

    def test_a_timed_out_session_has_left_its_slot_when_wait_returns(self):
        self.mod.ACP_MAX_CONCURRENT = 1
        self.mod.ACP_TURN_SILENCE_SEC = 0.5
        self.mod.ACP_CANCEL_WAIT_SEC = 1.5
        self.assertEqual(self.wait(self.start("hang")), "failed")
        self.assertEqual(self.mod.ACP_LIVE, {})
        self.mod.ACP_TURN_SILENCE_SEC = 60
        self.start("ok")

    def test_nothing_starts_while_paihuo_is_stopping(self):
        self.mod.stop_all("test")
        for target in ("acp:ok", "cli:echo"):
            status, payload = self.call("POST", "/start", {"target": target, "text": "x"})
            self.assertEqual((status, payload["error"]), (503, "paihuo is stopping"))

    def test_an_error_with_broken_text_is_recorded(self):
        sid = self.start("bad-text-error")
        self.assertEqual(self.wait(sid), "failed")
        entry = self.mod.load_registry()["sessions"][sid]
        self.assertEqual(entry["activity"], "failed")
        self.assertIn("cut off", self.result(sid)["result"])

    def test_stopping_an_idle_session_does_not_wait_for_a_turn(self):
        self.mod.ACP_CANCEL_WAIT_SEC = 20
        sid = self.start("ok")
        self.wait(sid)
        began = time.monotonic()
        self.call("POST", "/stop", {"sid": sid})
        self.assertLess(time.monotonic() - began, 10)

    def test_concurrent_starts_respect_the_limit(self):
        codes = self.together(
            8,
            lambda: self.call(
                "POST", "/start", {"target": "acp:slow-start", "text": "x"}
            )[0],
        )
        self.assertEqual(sorted(codes), [200] * 4 + [429] * 4)

    def test_a_failed_session_makes_room_for_a_new_one(self):
        self.mod.ACP_MAX_CONCURRENT = 2
        first, second = self.start("wrapped-error"), self.start("wrapped-error")
        self.assertEqual([self.wait(first), self.wait(second)], ["failed"] * 2)
        self.start("cancellable")
        self.assertEqual(self.call("POST", "/send", {"sid": first, "text": "x"})[0], 410)
        status, payload = self.call("POST", "/send", {"sid": second, "text": "x"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.wait(second), "failed")
        self.assertIn("余额不足", self.result(first)["result"])

    def test_sessions_that_did_not_fail_keep_their_slot(self):
        self.mod.ACP_MAX_CONCURRENT = 1
        self.wait(self.start("mock"))
        body = {"target": "acp:mock", "text": "x"}
        self.assertEqual(self.call("POST", "/start", body)[0], 429)

    def test_a_crash_is_noticed_while_a_child_holds_the_output_open(self):
        sid = self.start("crash-with-child")
        self.assertEqual(self.wait(sid, timeout=4), "failed")
        self.assertIn("exit code 3", self.result(sid)["result"])

    def test_failed_starts_give_their_slot_back_and_say_why(self):
        for _ in range(5):
            status, payload = self.call(
                "POST", "/start", {"target": "acp:crash", "text": "x"}
            )
            self.assertEqual(status, 502)
            self.assertIn("missing credentials", payload["stderr"])
        status, payload = self.call(
            "POST", "/start", {"target": "acp:no-such-binary", "text": "x"}
        )
        self.assertEqual(status, 502)
        self.assertIn("/nonexistent/agent", payload["stderr"])
        self.start("ok")

    def test_archive_ends_and_hides_an_acp_session(self):
        sid = self.start("ok")
        self.wait(sid)
        proc = self.mod.ACP_LIVE[sid].proc
        status, payload = self.call("POST", "/archive", {"sid": sid})
        self.assertEqual((status, payload["exit_code"]), (200, 0))
        self.assertIsNotNone(proc.poll())
        self.assertEqual(self.rows("/sessions")[1]["sessions"], [])
        self.assertEqual(self.result(sid)["result"], "ok 1")

    def test_a_session_whose_agent_exits_gives_its_slot_back(self):
        sids = [self.start("exit-after") for _ in range(4)]
        for sid in sids:
            self.wait(sid)
        deadline = time.monotonic() + 5
        while self.mod.ACP_LIVE and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.mod.ACP_LIVE, {})
        self.assertEqual({self.wait(sid) for sid in sids}, {"done"})
        self.assertEqual(self.result(sids[0])["result"], "ok 1")
        self.start("ok")

    def test_an_agent_that_stops_reading_cannot_block_the_turn(self):
        self.mod.ACP_WRITE_SEC = 0.5
        sid = self.start("deaf", text="x" * 300000)
        self.assertEqual(self.wait(sid), "failed")
        self.assertIn("not reading", self.result(sid)["result"])

    def test_stop_works_while_a_write_is_blocked(self):
        sid = self.start("deaf", text="x" * 300000)
        began = time.monotonic()
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertLess(time.monotonic() - began, 8)
        self.assertEqual(self.wait(sid), "done")

    def test_stop_also_ends_children_that_ignore_sigterm(self):
        sid = self.start("stubborn-child")
        self.wait(sid, timeout=30)
        pid = int(self.result(sid)["result"])
        os.kill(pid, 0)
        self.call("POST", "/stop", {"sid": sid})
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        self.fail("child %d survived /stop" % pid)

    def test_agents_do_not_start_next_to_the_key_file(self):
        sid = self.start("cwd")
        self.wait(sid)
        cwd = self.result(sid)["result"]
        self.assertNotIn("api-key.txt", os.listdir(cwd))

    def test_a_failing_disk_does_not_leak_agents_or_slots(self):
        sid = self.start("ok")
        self.wait(sid)
        real = self.mod.save_registry

        def full(_data):
            raise OSError("disk full")

        self.mod.save_registry = full
        self.assertEqual(
            self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 500
        )
        status, payload = self.call(
            "POST", "/start", {"target": "acp:ok", "text": "x"}
        )
        self.assertEqual(status, 502)
        self.assertIn("disk full", payload["stderr"])
        self.assertEqual(list(self.mod.ACP_LIVE), [sid])
        proc = self.mod.ACP_LIVE[sid].proc
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 500)
        self.assertIsNotNone(proc.poll())
        self.assertEqual(self.mod.ACP_LIVE, {})
        self.mod.save_registry = real

    def test_run_wait_still_counts_archived_sessions(self):
        sid = self.start("ok", run="old")
        self.wait(sid)
        self.call("POST", "/archive", {"sid": sid})
        payload = self.call("GET", "/wait?run=old&timeout=2")[1]
        self.assertFalse(payload["timed_out"], payload)

    def test_stopping_during_startup_leaves_no_half_record(self):
        answers, body = [], {"target": "acp:slow-start", "text": "x"}
        gate = threading.Thread(target=lambda: answers.append(self.call("POST", "/start", body)))
        gate.start()
        while not self.mod.ACP_LIVE:
            time.sleep(0.01)
        self.mod.stop_all("test")
        gate.join()
        # The agent has not failed, and whoever hands out the task may do so again.
        self.assertEqual(answers, [(503, {"error": "paihuo is stopping"})])
        self.assertEqual(self.mod.load_registry()["sessions"], {})

    def test_a_session_ends_at_once_after_a_message_that_the_disk_has_refused(self):
        """No turn has begun, so there is no outcome to wait for."""
        sid = self.start("ok")
        self.wait(sid)
        with mock.patch.object(self.mod, "save_registry", side_effect=OSError("disk full")):
            self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 500)
        with mock.patch.object(self.mod, "ACP_CANCEL_WAIT_SEC", 60):  # call() gives up before that.
            self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertEqual((self.wait(sid), self.result(sid)["result"]), ("done", "ok 1"))

    def test_a_turn_whose_end_is_being_recorded_is_not_cut_off(self):
        self.mod.ACP_CANCEL_WAIT_SEC = 20  # The disk may be slow.
        real, ending, go_on = self.mod.record_end, threading.Event(), threading.Event()
        self.addCleanup(go_on.set)

        def held(sid, fields):
            ending.set()
            go_on.wait(20)
            real(sid, fields)

        self.mod.record_end = held
        sid = self.start("ok")
        self.assertTrue(ending.wait(10))
        done = self.mod.ACP_LIVE[sid].turn_done
        wait = done.wait
        # Whoever ends the session looks at the turn first, and only then it is over.
        done.wait = lambda *limit: go_on.set() or wait(*limit)
        self.mod.stop_all("paihuo stopped")
        self.assertEqual((self.wait(sid), self.result(sid)["result"]), ("done", "ok 1"))

    def test_an_idle_session_expires(self):
        sid = self.start("ok")
        self.wait(sid)
        self.mod.reap_acp_idle()
        self.assertIn(sid, self.mod.ACP_LIVE)
        self.mod.ACP_IDLE_TTL_SEC = 0
        self.mod.reap_acp_idle()
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 410)

    def test_run_wait_covers_every_session_in_the_batch(self):
        sids = [self.start("ok", run="batch") for _ in range(2)]
        payload = self.call("GET", "/wait?run=batch&timeout=10")[1]
        self.assertFalse(payload["timed_out"])
        self.assertEqual([r["sid"] for r in payload["sessions"]], sids)


if __name__ == "__main__":
    unittest.main()
