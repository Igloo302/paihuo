"""How paihuo reads what an ACP agent sends."""

import unittest

from tests.harness import ServerCase


class ProtocolTest(ServerCase):
    def outcome(self, name):
        sid = self.start(name)
        return self.wait(sid), self.result(sid)["result"], sid

    def test_permission_tier_decides_the_answer(self):
        self.assertEqual(self.outcome("permission")[1], "allow_once")
        self.assertEqual(self.outcome("permission-readonly")[1], "reject_once")

    def test_permission_request_with_a_large_body_is_answered(self):
        self.assertEqual(self.outcome("big-permission")[1], "allow_once")

    def test_result_after_a_tool_call_starts_a_new_line(self):
        activity, result, sid = self.outcome("tool-between")
        self.assertEqual((activity, result), ("waiting_for_input", "tests pass"))
        self.assertEqual(self.show(sid)["items"][0]["text"], "Let me run the tests.")

    def test_a_new_message_id_starts_a_new_line(self):
        self.assertEqual(self.outcome("message-ids")[1], "second message")

    def test_a_tool_update_inside_one_message_does_not_split_it(self):
        self.assertEqual(self.outcome("same-message")[1], "12 tests pass")

    def test_a_tool_update_without_message_ids_does_not_split_the_text(self):
        self.assertEqual(self.outcome("update-inside-text")[1], "fixed 3 of 5 bugs")

    def test_a_running_tool_is_not_silence(self):
        self.mod.ACP_TURN_SILENCE_SEC = 0.6
        for name in ("quiet-tool", "quiet-pending-tool"):
            self.assertEqual(self.outcome(name)[1], "built", name)

    def test_real_silence_still_fails_the_turn(self):
        self.mod.ACP_TURN_SILENCE_SEC = 0.6
        activity, result, sid = self.outcome("quiet")
        self.assertEqual(activity, "failed")
        self.assertIn("silence timeout", result)

    def test_the_total_time_limit_applies_to_a_running_tool(self):
        self.mod.ACP_TURN_HARD_SEC = 0.6
        activity, result, sid = self.outcome("quiet-tool")
        self.assertEqual(activity, "failed")
        self.assertIn("hard timeout", result)

    def test_refusal_without_a_result_line_is_reported_as_fail(self):
        activity, result, sid = self.outcome("refusal")
        self.assertEqual((activity, result), ("waiting_for_input", "FAIL refusal"))

    def test_an_agent_error_fails_the_turn_but_keeps_the_session(self):
        activity, result, sid = self.outcome("rpc-error")
        self.assertEqual(activity, "failed")
        self.assertIn("rate limited", result)
        status, payload = self.call("POST", "/send", {"sid": sid, "text": "again"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.result(sid)["result"], "ok 2")

    def test_the_details_of_an_agent_error_are_kept(self):
        activity, result, sid = self.outcome("wrapped-error")
        self.assertEqual(activity, "failed")
        self.assertIn("Internal error", result)
        self.assertIn("余额不足", result)

    def test_an_oversized_message_fails_the_turn_with_a_reason(self):
        self.mod.ACP_LINE_MAX = 2000000
        activity, result, sid = self.outcome("huge-line")
        self.assertEqual(activity, "failed")
        self.assertIn("larger than", result)

    def test_unsupported_protocol_version_is_refused(self):
        body = {"target": "acp:v2", "text": "x"}
        status, payload = self.call("POST", "/start", body)
        self.assertEqual(status, 502)
        self.assertIn("protocol version 2", payload["stderr"])

    def test_missing_login_names_the_ways_to_log_in(self):
        body = {"target": "acp:auth", "text": "x"}
        status, payload = self.call("POST", "/start", body)
        self.assertEqual(status, 502)
        self.assertIn("Authentication required", payload["stderr"])
        self.assertIn("Run stub login", payload["stderr"])


if __name__ == "__main__":
    unittest.main()
