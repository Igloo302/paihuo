"""The entry for DeepSeek Harness in the example config, with a stand-in for it."""

import json
import os
import sys
import unittest

from tests.harness import ROOT, ServerCase
from tests.test_cli_sessions import STAYS, Memory

STUB = os.path.join(ROOT, "tests", "stub_dsh.py")
RIGHTS = ["headless", "--json", "--permission-mode", "read-only"]
RIGHTS += ["--approval-policy", "never"]


class DshTest(Memory, ServerCase):
    def setUp(self):
        super().setUp()
        self.memory = os.path.join(self.dir, "memory")
        os.mkdir(self.memory)
        with open(os.path.join(ROOT, "cli-targets.example.json")) as fh:
            [entry] = [row for row in json.load(fh) if row["name"] == "dsh"]
        # Only the command is another one: the arguments are those of the example.
        entry.update(cmd=sys.executable, args=[STUB, self.memory] + entry["args"])
        self.write_targets([entry])

    def turn(self, sid, text):
        status, payload = self.call("POST", "/send", {"sid": sid, "text": text})
        self.assertEqual(status, 200, payload)
        self.wait(sid)
        return self.result(sid)["result"]

    def test_it_goes_on_and_only_reads_in_every_turn(self):
        sid = self.start("cli:dsh", text="one")
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "read-only")
        own = json.loads(self.raw(sid).splitlines()[0])["sessionId"]
        self.assertEqual(self.turn(sid, "--permission-mode x"), "read-only")
        again = RIGHTS + ["--session-id", own, " --permission-mode x"]
        self.assertEqual(self.calls(), [RIGHTS + ["one"], again])

    def test_show_has_its_words_once(self):
        sid = self.start("cli:dsh", text="one")
        self.wait(sid)
        words = "I think\nTurn 1.\nRESULT: read-only"
        self.assertEqual(self.show(sid)["markdown"], words)

    def test_show_has_a_long_answer_once(self):
        sid = self.start("cli:dsh", text="long")
        self.wait(sid)
        words = "I think\n%s\nTurn 1.\nRESULT: read-only" % ("\u5b57" * 2800)
        self.assertEqual(self.show(sid)["markdown"], words)

    def test_it_goes_on_after_a_stop(self):
        sid = self.start("cli:dsh", text="sleep")
        self.until_logged(sid, "I wait")
        status, payload = self.call("POST", "/stop", {"sid": sid})
        self.assertEqual((status, payload["note"]), (200, STAYS))
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")
        self.assertEqual(json.loads(self.raw(sid).splitlines()[-1])["type"], "final")
        self.assertEqual(self.show(sid)["markdown"], "I wait")
        self.assertEqual(self.turn(sid, "two"), "read-only")
        self.assertIn("Turn 2.", self.show(sid)["markdown"])

    def test_the_reason_of_a_failure(self):
        sid = self.start("cli:dsh", text="no key")
        self.assertEqual(self.wait(sid), "failed")
        self.assertEqual(self.result(sid)["result"], "FAIL exit 1: no API key")
        # Without a turn there is no last line, only what is on stderr.
        own = json.loads(self.raw(sid).splitlines()[0])["sessionId"]
        os.remove(os.path.join(self.memory, own + ".json"))
        gone = 'FAIL exit 1: dsh: session "%s" does not exist' % own
        self.assertEqual(self.turn(sid, "two"), gone)


if __name__ == "__main__":
    unittest.main()
