"""One-shot CLI targets."""

import json
import os
import sys
import time
import unittest

from tests.harness import ServerCase


class CliTest(ServerCase):
    def test_the_conclusion_is_extracted(self):
        sid = self.start("cli:echo", text="-x 'quoted' $HOME")
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "answer to  -x 'quoted' $HOME")
        self.assertEqual(self.show(sid)["items"][0]["text"], "working")
        sid = self.start("cli:json")
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "from json")

    def test_a_failing_command_is_reported(self):
        sid = self.start("cli:fail")
        self.assertEqual(self.wait(sid), "failed")
        self.assertEqual(
            self.result(sid)["result"], "FAIL exit 4: stub: no credit left"
        )

    def test_odd_json_ends_the_session(self):
        script = "import sys; print(eval(sys.argv[1]))"
        target = {"name": "odd", "cmd": sys.executable, "extract": "json-field:out"}
        target["args"] = ["-c", script, "{prompt}"]
        with open(os.path.join(self.dir, "cli-targets.json"), "w") as fh:
            json.dump([target], fh)
        sid = self.start("cli:odd", text="r'{\"out\": \"ok \\ud83d\"}'")
        self.assertEqual(self.wait(sid, timeout=5), "done")
        self.assertEqual(self.result(sid)["result"], "ok \ufffd")
        sid = self.start("cli:odd", text="'[' * 200000")
        self.assertEqual(self.wait(sid, timeout=5), "failed")
        self.assertEqual(self.result(sid)["result"], "FAIL extract")

    def test_a_timeout_ends_the_command_and_keeps_its_output(self):
        self.mod.CLI_TURN_HARD_SEC = 3
        sid = self.start("cli:sleep")
        self.assertEqual(self.wait(sid), "failed")
        self.assertIn("FAIL timeout", self.result(sid)["result"])
        self.assertEqual(self.show(sid)["items"][0]["text"], "started")

    def test_send_and_resume_are_refused(self):
        sid = self.start("cli:echo")
        self.wait(sid)
        for path in ("/send", "/resume", "/restart"):
            body = {"sid": sid, "text": "x"}
            self.assertEqual(self.call("POST", path, body)[0], 400, path)

    def test_targets_and_sessions_work_without_island(self):
        ids = [t["id"] for t in self.rows("/targets")[1]["targets"]]
        self.assertIn("cli:echo", ids)
        sid = self.start("cli:echo")
        self.wait(sid)
        self.assertEqual([r["sid"] for r in self.rows()[1]["sessions"]], [sid])

    def test_long_output_stays_valid_json(self):
        sid = self.start("cli:long")
        self.wait(sid)
        data = self.show(sid, "&limit=400")
        self.assertTrue(data["truncated"])
        self.assertEqual(data["items"][-1]["text"][:9], "line 0399")

    def test_concurrent_starts_respect_the_limit(self):
        body = {"target": "cli:sleep", "text": "x"}
        codes = self.together(8, lambda: self.call("POST", "/start", body)[0])
        self.assertEqual(sorted(codes), [200] * 4 + [429] * 4)

    def test_stop_has_taken_effect_when_it_returns(self):
        sid = self.start("cli:sleep")
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertEqual(self.mod.CLI_LIVE, {})
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")

    def test_archive_ends_and_hides_a_job(self):
        sid = self.start("cli:sleep")
        status, payload = self.call("POST", "/archive", {"sid": sid})
        self.assertEqual((status, payload["exit_code"]), (200, 0))
        self.assertEqual(self.mod.CLI_LIVE, {})
        self.assertEqual(self.rows()[1]["sessions"], [])

    def test_archive_ends_a_job_although_the_disk_is_full(self):
        def full(*_args):
            raise OSError("disk full")

        sid = self.start("cli:sleep")
        self.mod.save_registry = full
        self.assertEqual(self.call("POST", "/archive", {"sid": sid})[0], 500)
        self.assertEqual(self.mod.CLI_LIVE, {})

    def test_commands_do_not_run_next_to_the_key_file(self):
        sid = self.start("cli:cwd")
        self.wait(sid)
        self.assertNotIn("api-key.txt", os.listdir(self.result(sid)["result"]))

    def test_a_failing_disk_does_not_leak_slots(self):
        def full(*_args):
            raise OSError("disk full")

        job = self.mod.CLI_LIVE[self.start("cli:sleep")]
        while job["proc"] is None:
            time.sleep(0.01)
        self.mod.save_registry = full
        self.assertEqual(
            self.call("POST", "/start", {"target": "cli:echo", "text": "x"})[0], 500
        )
        self.mod.kill_process_group(job["proc"])
        deadline = time.monotonic() + 5
        while self.mod.CLI_LIVE and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.mod.CLI_LIVE, {})


if __name__ == "__main__":
    unittest.main()
