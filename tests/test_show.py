"""/show must always return parseable JSON and the right RESULT line."""

import json
import unittest

from tests.harness import ServerCase


class ShowTest(ServerCase):
    def test_long_reply_stays_valid_json_and_keeps_the_newest_lines(self):
        sid = self.start("long")
        self.wait(sid)
        data = self.show(sid, "&limit=400")
        self.assertEqual(data["items"][-1]["text"], "RESULT: long ok")
        self.assertTrue(data["truncated"])

    def test_limit_and_offset_page_through_a_long_reply(self):
        sid = self.start("long")
        self.wait(sid)
        data = self.show(sid, "&limit=3&offset=1")
        self.assertEqual(
            [i["text"][:9] for i in data["items"]],
            ["line 0397", "line 0398", "line 0399"],
        )
        self.assertNotIn("truncated", data)

    def test_one_very_long_line_is_shortened_not_broken(self):
        sid = self.start("wide")
        self.wait(sid)
        data = self.show(sid)
        self.assertTrue(data["truncated"])
        self.assertTrue(data["items"][0]["text"].startswith("www"))

    def test_limit_zero_returns_no_items(self):
        sid = self.start("mock")
        self.wait(sid)
        self.assertEqual(self.show(sid, "&limit=0")["items"], [])

    def test_long_island_show_stays_valid_json(self):
        self.fake_island(
            "items = [{'text': 'row %03d ' % n + 'y' * 90} for n in range(200)]\n"
            "print(json.dumps({'sid': 'isl-000001', 'items': items}))\n"
        )
        for query in ("", "&limit=200&offset=1"):
            data = self.show("isl-000001", query)
            self.assertTrue(data["truncated"], query)
        self.assertEqual(data["items"][-1]["text"][:7], "row 198")

    def test_clipped_island_output_is_flagged(self):
        self.fake_island("print(json.dumps({'rows': ['z' * 9000]}))\n")
        payload = self.call("GET", "/usage")[1]
        self.assertEqual(len(payload["stdout"]), self.mod.MAX_CHARS)
        self.assertTrue(payload["truncated"])

    def test_result_is_not_carried_over_from_an_earlier_turn(self):
        sid = self.start("first-only")
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "first")
        self.call("POST", "/send", {"sid": sid, "text": "again"})
        self.wait(sid)
        self.assertEqual(self.result(sid), {
            "exit_code": 0, "found": False, "result": "", "stderr": "",
        })

    def test_emoji_split_across_chunks_is_joined(self):
        sid = self.start("emoji")
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.show(sid)["items"][0]["text"], "hi \U0001f600 done")
        self.assertEqual(self.result(sid)["result"], "emoji ok")

    def test_lone_surrogate_does_not_hang_the_turn(self):
        sid = self.start("lone")
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.show(sid)["items"][0]["text"], "bad \ufffdtail")

    def test_lone_surrogate_in_a_request_is_accepted(self):
        raw = json.dumps({"target": "acp:mock", "text": "x\ud83d"}).encode("ascii")
        status, payload = self.call("POST", "/start", raw=raw)
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.wait(payload["sid"]), "waiting_for_input")


if __name__ == "__main__":
    unittest.main()
