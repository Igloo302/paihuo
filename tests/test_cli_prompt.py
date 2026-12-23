"""CLI targets: prompts that look like options, and what a failure reports."""

import json
import os
import sys
import time
import unittest

from tests.harness import STUB_CLI, ServerCase

LIST_PROMPT = "- reply with ok\n- then stop"
RESULT_MAX = 300


def target(name, args, cmd=sys.executable, extract="last-line"):
    return {"name": name, "cmd": cmd, "args": args, "extract": extract}


TARGETS = [
    target("argv", [STUB_CLI, "argv", "-p", "{prompt}"]),
    target("joined", [STUB_CLI, "argv", "--prompt={prompt}", "-x{prompt}"]),
    target("leading", [STUB_CLI, "argv", "{prompt} please"]),
    target("bare", [STUB_CLI, "argv", "--fixed"]),
    target("scripted", [STUB_CLI, "scripted", "{prompt}"]),
    target("field", [STUB_CLI, "scripted", "{prompt}"], extract="json-field:text"),
    target("no-such-binary", ["{prompt}"], cmd="/nonexistent/cli"),
]


class CliPromptCase(ServerCase):
    def setUp(self):
        super().setUp()
        with open(os.path.join(self.dir, "cli-targets.json"), "w") as fh:
            json.dump(TARGETS, fh)


class DashPromptTest(CliPromptCase):
    def argv(self, name, text):
        sid = self.start("cli:" + name, text=text)
        self.assertEqual(self.wait(sid), "done")
        return json.loads(self.result(sid)["result"])

    def test_a_prompt_argument_gets_a_space_in_front_of_a_dash(self):
        self.assertEqual(self.argv("argv", LIST_PROMPT), ["-p", " " + LIST_PROMPT])
        self.assertEqual(self.argv("argv", "--help"), ["-p", " --help"])
        self.assertEqual(self.argv("leading", "-a"), [" -a please"])

    def test_a_prompt_without_a_placeholder_is_covered_too(self):
        self.assertEqual(self.argv("bare", "-a"), ["--fixed", " -a"])

    def test_an_argument_that_starts_with_its_own_dash_is_unchanged(self):
        self.assertEqual(self.argv("joined", "-a"), ["--prompt=-a", "-x-a"])

    def test_other_prompts_are_unchanged(self):
        for text in ("plain - text", "\n- item", " -a"):
            self.assertEqual(self.argv("argv", text), ["-p", text])


class FailureResultTest(CliPromptCase):
    def outcome(self, name="scripted", **script):
        sid = self.start("cli:" + name, text=json.dumps(script))
        return self.wait(sid), self.result(sid)["result"]

    def failure(self, name="scripted", **script):
        activity, result = self.outcome(name, **script)
        self.assertEqual(activity, "failed")
        return result

    def test_a_conclusion_is_not_mistaken_for_success(self):
        self.assertEqual(
            self.failure(code=1, out="Credit balance is too low\n", err="other\n"),
            "FAIL exit 1: Credit balance is too low",
        )

    def test_a_result_line_does_not_hide_what_went_wrong(self):
        self.assertEqual(
            self.failure(code=1, out="RESULT: all good\nCredit balance is too low\n"),
            "FAIL exit 1: Credit balance is too low",
        )
        self.assertEqual(
            self.failure(code=3, out="RESULT: all good\n"), "FAIL exit 3: all good"
        )

    def test_a_stopped_command_is_not_reported_as_a_success(self):
        script = json.dumps({"code": 0, "out": "RESULT: all good\n", "sleep": 30})
        sid = self.start("cli:scripted", text=script)
        time.sleep(0.5)
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")

    def test_failures_recorded_by_an_older_version_still_read_as_failures(self):
        sid = self.start("cli:scripted", text=json.dumps({"code": 1, "out": "x\n"}))
        self.wait(sid)
        with open(self.mod.acp_log_path(sid), "w") as fh:
            fh.write("RESULT: FAIL no tests\nbye\n")
        self.mod.update_registry_session(sid, {"result": "bye", "settled": False})
        self.assertEqual(self.result(sid)["result"], "FAIL no tests")

    def test_a_conclusion_that_says_fail_is_kept(self):
        self.assertEqual(self.failure(code=1, out="FAIL no tests\n"), "FAIL no tests")
        for out in ("x\nRESULT: FAIL no tests\n", "RESULT: FAIL no tests\nbye\n"):
            self.assertEqual(self.failure(code=1, out=out), "FAIL no tests")

    def test_the_last_stderr_line_is_the_reason_without_a_conclusion(self):
        err = "loading\nNot inside a trusted directory\n \n\n"
        expected = "FAIL exit 1: Not inside a trusted directory"
        self.assertEqual(self.failure(code=1, err=err), expected)
        self.assertEqual(self.failure(code=1, out="\n \n", err=err), expected)
        self.assertEqual(self.failure("field", code=1, out="{}", err=err), expected)

    def test_a_silent_failure_gives_the_code_only(self):
        self.assertEqual(self.failure(code=7), "FAIL exit 7")
        self.assertEqual(self.failure(code=7, err=" \n"), "FAIL exit 7")

    def test_the_reason_is_one_short_line(self):
        out = json.dumps({"text": "first\n\n  second\r\nthird"})
        self.assertEqual(
            self.failure("field", code=2, out=out), "FAIL exit 2: first second third"
        )
        for text in ("x" * 5000, "FAIL " + "x" * 5000):
            result = self.failure(code=2, out=text)
            self.assertEqual(len(result), RESULT_MAX)
            self.assertTrue(result.startswith("FAIL "), result)
        self.assertEqual(len(self.failure(code=2, err="x" * 5000)), RESULT_MAX)

    def test_a_timeout_is_not_hidden_by_a_result_line(self):
        self.mod.CLI_TURN_HARD_SEC = 1
        self.assertEqual(
            self.failure(code=0, out="RESULT: all good\n", sleep=30),
            "FAIL timeout after 1s",
        )

    def test_a_command_that_cannot_start_says_why(self):
        result = self.failure("no-such-binary")
        self.assertTrue(result.startswith("FAIL cannot start: "), result)
        self.assertIn("No such file or directory", result)
        self.assertIn("/nonexistent/cli", result)

    def test_a_result_line_wins_over_a_last_line_that_looks_like_a_failure(self):
        out = "RESULT: all good\nFAIL: 0, PASS: 12\n"
        self.assertEqual(self.outcome(code=0, out=out), ("done", "all good"))

    def test_exit_code_zero_reports_as_before(self):
        self.assertEqual(self.outcome(code=0, out="a\nb\n", err="w\n"), ("done", "b"))
        long = "x" * 5000
        self.assertEqual(self.outcome(code=0, out=long), ("done", long))
        self.assertEqual(self.outcome(code=0, err="w\n"), ("failed", "FAIL extract"))
        self.assertEqual(
            self.outcome("field", code=0, out="RESULT: ok\n"), ("failed", "ok")
        )


if __name__ == "__main__":
    unittest.main()
