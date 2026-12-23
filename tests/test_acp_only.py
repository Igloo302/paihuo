"""ACP must be usable on a machine without the Vibe Island CLI."""

import unittest

from tests.harness import ServerCase


class AcpOnlyTest(ServerCase):
    def test_targets_lists_acp_without_island(self):
        payload, data = self.rows("/targets")
        self.assertIn("acp:mock", [t["id"] for t in data["targets"]])
        self.assertEqual(payload["exit_code"], 0)
        self.assertEqual(payload["island"], "missing")

    def test_sessions_and_pending_work_without_island(self):
        sid = self.start("mock")
        self.wait(sid)
        payload, data = self.rows("/sessions")
        self.assertEqual([r["sid"] for r in data["sessions"]], [sid])
        self.assertEqual(payload["exit_code"], 0)
        self.assertEqual(self.rows("/pending")[1]["sessions"], [])

    def test_island_failure_is_reported_next_to_acp_rows(self):
        self.fake_island("sys.stderr.write('island is down')\nsys.exit(7)\n")
        payload, data = self.rows("/targets")
        self.assertIn("acp:mock", [t["id"] for t in data["targets"]])
        self.assertEqual(payload["exit_code"], 7)
        self.assertIn("island is down", payload["stderr"])
        self.assertEqual(payload["island"], "error")

    def test_unusable_island_output_is_passed_on_in_stderr(self):
        self.fake_island("sys.stderr.write('helper v3')\nprint('not running')\nsys.exit(1)\n")
        payload = self.rows("/sessions")[0]
        self.assertEqual((payload["exit_code"], payload["island"]), (1, "error"))
        self.assertIn("helper v3", payload["stderr"])
        self.assertIn("not running", payload["stderr"])

    def test_island_rows_are_merged_with_acp_rows(self):
        self.fake_island(
            "print(json.dumps({'v': 1, 'sessions': [{'sid': 'isl-000001',"
            " 'agent': {'name': 'claude'}, 'attention': 'permission'}]}))\n"
        )
        sid = self.start("mock")
        self.wait(sid)
        data = self.rows("/sessions")[1]
        self.assertEqual([r["sid"] for r in data["sessions"]], [sid, "isl-000001"])
        pending = self.rows("/pending")[1]
        self.assertEqual([r["sid"] for r in pending["sessions"]], ["isl-000001"])


if __name__ == "__main__":
    unittest.main()
