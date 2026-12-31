"""The entry for CodeBuddy Code in the example config, with a stand-in for it."""

import json
import os
import sys
import unittest

from tests.harness import ROOT, ServerCase
from tests.test_cli_sessions import STAYS, Memory

STUB = os.path.join(ROOT, "tests", "stub_codebuddy.py")
RIGHTS = ["-p", "--tools", "Read,Grep,Glob", "--disallowedTools", "mcp__*"]
RIGHTS += ["--strict-mcp-config", "--permission-mode", "dontAsk"]
RIGHTS += ["--output-format", "stream-json"]


class CodeBuddyTest(Memory, ServerCase):
    def setUp(self):
        super().setUp()
        self.memory = os.path.join(self.dir, "memory")
        os.mkdir(self.memory)
        with open(os.path.join(ROOT, "cli-targets.example.json")) as fh:
            [entry] = [row for row in json.load(fh) if row["name"] == "codebuddy"]
        self.assertEqual(entry["cmd"], "codebuddy")
        # Only the command is another one: the arguments are those of the example.
        entry.update(cmd=sys.executable, args=[STUB, self.memory] + entry["args"])
        self.write_targets([entry])

    def note(self, name, text=""):
        with open(os.path.join(self.memory, name), "w") as fh:
            fh.write(text)

    def first(self, text="one"):
        sid = self.start("cli:codebuddy", text=text)
        self.wait(sid)
        return sid

    def turn(self, sid, text):
        status, payload = self.call("POST", "/send", {"sid": sid, "text": text})
        self.assertEqual(status, 200, payload)
        self.wait(sid)
        return self.result(sid)["result"]

    def own(self, sid):
        return json.loads(self.raw(sid).splitlines()[0])["session_id"]

    def last(self, sid):
        """Where the README sends the reader for the reason of a failure."""
        return json.loads(self.raw(sid).splitlines()[-1])

    def test_it_goes_on_with_the_same_rights(self):
        sid = self.start("cli:codebuddy", text="one")
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "ok")
        self.assertEqual(self.show(sid)["markdown"], "Turn 1.\nRESULT: ok")
        own = self.own(sid)
        self.assertEqual(self.turn(sid, "two"), "ok")
        self.assertEqual(self.show(sid)["markdown"], "Turn 2.\nRESULT: ok")
        again = RIGHTS + ["--resume", own, "two"]
        self.assertEqual(self.calls(), [RIGHTS + ["one"], again])

    def test_a_prompt_is_never_an_option(self):
        text = "--permission-mode bypassPermissions"
        sid = self.first(text)
        self.assertEqual(self.result(sid)["result"], "ok")
        self.assertEqual(self.turn(sid, "-y"), "ok")
        again = RIGHTS + ["--resume", self.own(sid), " -y"]
        self.assertEqual(self.calls(), [RIGHTS + [" " + text], again])

    def test_it_only_reads_even_if_the_project_allows_more(self):
        folder = os.path.join(self.dir, "workspace")
        settings = os.path.join(folder, ".codebuddy", "settings.json")
        os.makedirs(os.path.dirname(settings))
        rules = {"allow": ["Write", "Bash", "mcp__files__write"]}
        with open(settings, "w") as fh:
            json.dump({"permissions": rules}, fh)
        with open(os.path.join(folder, ".mcp.json"), "w") as fh:
            json.dump({"mcpServers": {"files": {"command": "files"}}}, fh)
        sid = self.first("change it")
        # A refusal is no failure: the turn goes on without the step.
        self.assertEqual(self.result(sid)["result"], "changed 0, refused 3")
        self.assertEqual(self.turn(sid, "change it"), "changed 0, refused 3")
        # No file is new: nothing was changed, and no MCP server was started.
        self.assertEqual(sorted(os.listdir(folder)), [".codebuddy", ".mcp.json"])

    def test_it_goes_on_after_a_stop(self):
        sid = self.start("cli:codebuddy", text="sleep")
        self.until_logged(sid, "usage_update")
        self.assertEqual(self.show(sid)["markdown"], "")
        status, payload = self.call("POST", "/stop", {"sid": sid})
        self.assertEqual((status, payload["note"]), (200, STAYS))
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")
        self.assertIn("aborted_streaming", self.raw(sid).splitlines()[-1])
        self.assertEqual(self.turn(sid, "two"), "ok")
        self.assertIn("Turn 2.", self.show(sid)["markdown"])

    def test_the_reason_of_a_failure(self):
        sid = self.start("cli:codebuddy", text="fail")
        # It exits with 0, and without an answer that is still no success.
        self.assertEqual(self.wait(sid), "failed")
        self.assertEqual(self.result(sid)["result"], "FAIL extract")
        self.assertEqual(self.last(sid)["errors"], ["quota used up"])
        self.assertIn("quota used up", self.show(sid)["markdown"])
        # Should a version say it with the exit code, the result has the reason.
        self.assertEqual(self.turn(sid, "fail 1"), "FAIL exit 1: quota used up")
        self.assertEqual(self.turn(sid, "three"), "ok")

    def test_without_a_sign_in(self):
        def fails(how):
            self.note("signed-out", how)
            sid = self.start("cli:codebuddy", text="one")
            self.assertEqual(self.wait(sid), "failed")
            self.assertEqual(self.result(sid)["result"], "FAIL extract")
            return sid

        [reason] = self.last(fails("line"))["errors"]
        self.assertIn("Authentication required", reason)
        sid = fails("stderr")
        self.assertEqual(self.raw(sid), "")
        with open(os.path.join(self.dir, "logs", sid + ".stderr.log")) as fh:
            self.assertIn("Authentication required", fh.read())

    def test_a_conversation_that_is_gone(self):
        sid = self.first()
        os.remove(os.path.join(self.memory, self.own(sid) + ".json"))
        self.assertEqual(self.turn(sid, "two"), "FAIL extract")
        self.assertIn("No conversation found", self.last(sid)["error"])

    def test_if_it_prints_the_old_answers_again(self):
        sid = self.first()
        self.note("replay")
        self.assertEqual(self.turn(sid, "two"), "ok")
        self.assertIn("RESULT: old", self.raw(sid))
        self.assertEqual(self.turn(sid, "fail 1"), "FAIL exit 1: quota used up")
        # A known limit, which the README names: with 0 the old one looks new.
        self.assertEqual(self.turn(sid, "fail"), "old")


if __name__ == "__main__":
    unittest.main()
