"""Start, send, stop, archive and the concurrency limit."""

import os
import threading
import time
import unittest

from tests.harness import ServerCase


class LifecycleTest(ServerCase):
    def test_mock_round_trip(self):
        sid = self.start("mock", report=True)
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.result(sid)["result"], "mock acp ok")

    def test_wait_right_after_send_waits_for_the_new_turn(self):
        sid = self.start("slow-second")
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "ok 1")
        self.call("POST", "/send", {"sid": sid, "text": "again"})
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "ok 2")

    def test_only_one_of_two_simultaneous_sends_is_accepted(self):
        sid = self.start("slow-second")
        self.wait(sid)
        codes = self.together(
            2, lambda: self.call("POST", "/send", {"sid": sid, "text": "x"})[0]
        )
        self.assertEqual(sorted(codes), [200, 409])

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

    def test_stopping_an_idle_session_does_not_wait_for_a_turn(self):
        sid = self.start("ok")
        self.wait(sid)
        began = time.monotonic()
        self.call("POST", "/stop", {"sid": sid})
        self.assertLess(time.monotonic() - began, 2)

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
        self.wait(sid)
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
        sid = self.start("cwd", folder=self.dir)
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], self.dir)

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
        gate = threading.Thread(
            target=self.call, args=("POST", "/start", {"target": "acp:slow-start", "text": "x"})
        )
        gate.start()
        while not self.mod.ACP_LIVE:
            time.sleep(0.01)
        self.mod.stop_all("test")
        gate.join()
        self.assertEqual(self.mod.load_registry()["sessions"], {})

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
