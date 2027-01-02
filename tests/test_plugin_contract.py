"""Automated checks for the thin plugin contract (ACP v1 subset in docs/plugins.md).

Uses stdlib unittest, examples/plugin-echo, and tests/stub_plugin.py only—no real agents.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

from tests.harness import ROOT, STUB_PLUGIN, load_module
from tests.test_plugin_check import EXAMPLE, run_check
from tests.test_plugin_sessions import SessionCase

AGENT_DOC = os.path.join(ROOT, "CONTRIBUTING_AGENT.md")
DOCS = os.path.join(ROOT, "docs", "plugins.md")


class AgentGuideTest(unittest.TestCase):
    """CONTRIBUTING_AGENT.md states adapter boundaries and points at docs/plugins.md."""

    def setUp(self):
        with open(AGENT_DOC, encoding="utf-8") as fh:
            self.text = fh.read()

    def test_it_links_the_plugin_spec(self):
        self.assertIn("docs/plugins.md", self.text)
        self.assertIn("ACP v1", self.text)

    def test_red_lines_for_coding_agents(self):
        for phrase in (
            "Do not modify",
            "paihuo.py",
            "api-key.txt",
            "~/.config/<your-plugin>",
            "implicit LLM",
            "found: false",
            "session/new` and `session/resume",
            "readonly",
            "127.0.0.1",
            "session/request_permission",
        ):
            self.assertIn(phrase, self.text, phrase)

    def test_it_names_the_contract_test_command(self):
        self.assertIn("tests.test_plugin_contract", self.text)


class ManifestContractTest(unittest.TestCase):
    """plugin.json rules match manifest_problems() in paihuo.py."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_module(ROOT)

    def problems(self, data, called=None):
        return self.mod.manifest_problems(data, called)

    def test_api_one_and_reserved_names(self):
        base = dict(
            api=1,
            name="echo",
            version="1",
            cmd="python3",
            targets=["a"],
        )
        self.assertEqual(self.problems(base), [])
        bad = dict(base, api=2, name="paihuo")
        words = " ".join(self.problems(bad))
        self.assertIn("api is 2", words)
        self.assertIn("reserved", words)

    def test_folder_name_must_match_when_known(self):
        data = dict(api=1, name="echo", version="1", cmd="x", targets=["a"])
        self.assertIn("folder is called", " ".join(self.problems(data, called="other")))

    def test_targets_must_be_nonempty_unique(self):
        data = dict(api=1, name="echo", version="1", cmd="x", targets=[])
        self.assertRegex(" ".join(self.problems(data)), "targets must")
        dup = dict(api=1, name="echo", version="1", cmd="x", targets=["plain", "plain"])
        self.assertIn("all different", " ".join(self.problems(dup)))


class ResultLineContractTest(unittest.TestCase):
    """RESULT: extraction matches /wait behaviour."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_module(ROOT)

    def test_last_result_line_wins(self):
        text = "noise\nRESULT: first\nmore\nRESULT: last\n"
        self.assertEqual(self.mod.extract_result_from_text(text), "last")

    def test_fail_prefix_is_kept(self):
        text = "RESULT: FAIL timeout\n"
        self.assertEqual(self.mod.extract_result_from_text(text), "FAIL timeout")

    def test_missing_line_returns_none(self):
        self.assertIsNone(self.mod.extract_result_from_text("hello"))


class PermissionContractTest(unittest.TestCase):
    """readonly vs work auto-answers for session/request_permission."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_module(ROOT)
        cls.options = [
            {"optionId": "yes", "name": "Allow", "kind": "allow_once"},
            {"optionId": "no", "name": "Reject", "kind": "reject_once"},
        ]

    def test_work_selects_allow(self):
        self.assertEqual(
            self.mod.pick_permission_option(self.options, "work"), "yes"
        )

    def test_readonly_selects_reject(self):
        self.assertEqual(
            self.mod.pick_permission_option(self.options, "readonly"), "no"
        )

    def test_check_plugin_uses_readonly_and_reports_reject(self):
        """--check-plugin answers permission asks with reject_* (see docs/plugins.md)."""
        folder = tempfile.mkdtemp(prefix="paihuo-contract-check-")
        self.addCleanup(shutil.rmtree, folder, True)
        shutil.copy(os.path.join(ROOT, "paihuo.py"), folder)
        heard = os.path.join(folder, "heard.txt")
        plugin = os.path.join(folder, "perm")
        os.makedirs(plugin)
        manifest = {
            "api": 1,
            "name": "perm",
            "version": "1",
            "cmd": sys.executable,
            "args": [STUB_PLUGIN, heard, "ask"],
            "targets": ["ask"],
        }
        with open(os.path.join(plugin, "plugin.json"), "w") as fh:
            json.dump(manifest, fh)
        code, out, err = run_check(folder, "--check-plugin", plugin, "--prompt", "hi")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("reject_once", out)
        self.assertIn("note  it asks for a permission", out)


class EchoCheckContractTest(unittest.TestCase):
    """examples/plugin-echo satisfies initialize / session/new / session/prompt via --check-plugin."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="paihuo-contract-echo-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        shutil.copy(os.path.join(ROOT, "paihuo.py"), self.dir)

    def test_smoke_check_plugin_prompt(self):
        code, out, err = run_check(
            self.dir, "--check-plugin", EXAMPLE, "--target", "plain", "--prompt", "hello"
        )
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn('initialize: {"protocolVersion": 1}', out)
        self.assertIn('session/new: {"sessionId": "echo-1"}', out)
        self.assertIn("ok    RESULT: words sent back: 1", out)
        self.assertIn('"end_turn"', out)
        self.assertIn("ended when it was told to stop", out)


class WireLifecycleContractTest(SessionCase):
    """Cancel, error, and timeout semantics on the stub (same code path as real plugins)."""

    def test_readonly_permission_answers_reject_once(self):
        self.install(targets=["ask"])
        self.enable("echo", permission="readonly")
        sid = self.start("echo:ask")
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.result(sid)["result"], "reject_once")

    def test_start_failure_surfaces_as_502(self):
        self.add(concurrent=1)
        self.install(args=[STUB_PLUGIN, self.heard, "crash"], concurrent=1)
        status, payload = self.try_start("echo:plain")
        self.assertEqual(status, 502, payload)
        self.assertEqual(payload["error"], "acp start failed")
        self.assertIn("exit code 3", payload["stderr"])

    def test_turn_error_yields_fail_conclusion(self):
        self.install(targets=["limit"])
        self.enable("echo")
        sid = self.start("echo:limit")
        self.assertEqual(self.wait(sid), "failed")
        self.assertIn("rate limited", self.result(sid)["result"])

    def test_cancel_ends_with_cancelled_stop_reason(self):
        self.install(targets=["hang"])
        self.enable("echo")
        sid = self.start("echo:hang")
        self.until(lambda: self.show(sid)["items"])
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "stopped early")
        cancel = (
            '{"jsonrpc": "2.0", "method": "session/cancel", '
            '"params": {"sessionId": "s"}}'
        )
        self.assertEqual(self.messages()[-1], cancel)

    def test_turn_timeout_marks_failure(self):
        self.install(targets=["hang"])
        self.enable("echo", timeout=1)
        sid = self.start("echo:hang")
        self.assertEqual(self.wait(sid), "failed")
        self.assertIn("hard timeout", self.result(sid)["result"])


class PluginsDocContractTest(unittest.TestCase):
    """docs/plugins.md documents the contract test entrypoint."""

    def test_plugins_doc_points_agents_at_contributing_agent(self):
        with open(DOCS, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("CONTRIBUTING_AGENT.md", text)
        self.assertIn("test_plugin_contract", text)


if __name__ == "__main__":
    unittest.main()