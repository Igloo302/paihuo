"""The stability tiers of the targets, and PAIHUO_EXPERIMENTAL."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import paihuo_cli
from tests.harness import PluginCase, load_module


class TierConfigTest(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-tier-cfg-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        shutil.copy(os.path.join(os.path.dirname(os.path.dirname(__file__)), "paihuo.py"), self.dir)
        self.mod = load_module(self.dir)

    def test_the_tier_that_a_name_tells(self):
        """For a machine whose paihuo is older than the tiers."""
        self.assertEqual(self.mod.target_tier_for_id("cli:codex"), "standard")
        self.assertEqual(self.mod.target_tier_for_id("acp:mock"), "standard")
        self.assertEqual(self.mod.target_tier_for_id("a2a:echo"), "standard")
        self.assertEqual(self.mod.target_tier_for_id("echo:plain"), "standard")
        self.assertEqual(self.mod.target_tier_for_id("claude"), "standard")
        self.assertEqual(self.mod.target_tier_for_id("grokbot:desktop"), "experimental")
        self.assertEqual(self.mod.target_tier_for_id("gemini:web"), "experimental")
        self.assertEqual(self.mod.target_tier_for_id("doubao:desktop"), "experimental")
        self.assertEqual(self.mod.target_tier_for_id(None), "standard")
        self.assertEqual(self.mod.target_tier_for_id(123), "standard")


class TierListingTest(PluginCase):
    def setUp(self):
        super().setUp()
        self.fake_island(
            "print(json.dumps({'v': 1, 'targets': [{'id': 'claude', 'label': 'Claude', 'agent': 'claude', 'agentKey': 'claude', 'folder': None}]}))\n"
        )
        with open(self.mod.A2A_TARGETS_PATH, "w", encoding="utf-8") as fh:
            json.dump([{"name": "demo", "url": "http://127.0.0.1:9/"}], fh)
        self.install("grokbot", targets=["desktop"], tier="experimental")
        self.install("echo", targets=["plain"])
        self.enable("grokbot", "echo")

    def test_targets_tier_ordering_and_mcp_parity(self):
        payload, data = self.rows("/targets")
        self.assertNotIn("experimental", payload)
        rows = data["targets"]
        tiers = [row["tier"] for row in rows]
        self.assertTrue(all(t in ("standard", "experimental") for t in tiers))
        # Standard targets always precede experimental targets locally.
        first_exp = tiers.index("experimental")
        self.assertTrue(all(t == "standard" for t in tiers[:first_exp]))
        self.assertTrue(all(t == "experimental" for t in tiers[first_exp:]))

        by_id = {row["id"]: row for row in rows}
        for tid in ("claude", "acp:mock", "cli:echo", "a2a:demo", "echo:plain"):
            self.assertEqual(by_id[tid]["tier"], "standard", tid)
        self.assertEqual(by_id["grokbot:desktop"]["tier"], "experimental")

        # MCP targets matches HTTP /targets 1:1.
        status, mcp_resp = self.call(
            "POST",
            "/mcp",
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "targets", "arguments": {}}},
        )
        self.assertEqual(status, 200)
        res = mcp_resp["result"]
        self.assertFalse(res["isError"])
        mcp_data = json.loads(res["content"][0]["text"])
        self.assertEqual(mcp_data["targets"], rows)
        self.assertNotIn("experimental", mcp_data)

    def test_node_rows_preserve_or_infer_tier(self):
        node = {"name": "tokyo", "url": "http://127.0.0.1:9/", "token_env": "T"}
        remote_targets = [
            {"id": "cli:a", "label": "a", "agent": "cli", "agentKey": "cli", "folder": None},
            {"id": "gemini:web", "label": "g", "agent": "gemini", "agentKey": "gemini", "folder": None},
            {"id": "grokbot:desktop", "label": "b", "agent": "grokbot", "agentKey": "grokbot", "folder": None},
            {"id": "doubao:own", "label": "o", "agent": "doubao", "agentKey": "doubao", "folder": None, "tier": "standard"},
            {"id": "custom:x", "label": "x", "agent": "custom", "agentKey": "custom", "folder": None, "tier": "experimental"},
            {"id": "cli:b", "label": "b", "agent": "cli", "agentKey": "cli", "folder": None, "tier": "bogus"},
        ]
        reply = (200, {"exit_code": 0, "stdout": json.dumps({"targets": remote_targets}), "stderr": ""})
        with mock.patch.object(self.mod, "ask_node", return_value=reply):
            rows = self.mod.node_rows(node, "/targets")
        by_id = {row["id"]: row["tier"] for row in rows}
        self.assertEqual(
            by_id,
            {
                "tokyo/cli:a": "standard",
                "tokyo/gemini:web": "experimental",
                "tokyo/grokbot:desktop": "experimental",
                "tokyo/doubao:own": "standard",
                "tokyo/custom:x": "experimental",
                "tokyo/cli:b": "standard",
            },
        )


class PluginExperimentalEnvTest(PluginCase):
    """PAIHUO_EXPERIMENTAL counts for every plugin that calls itself experimental."""

    OFF = "disabled by PAIHUO_EXPERIMENTAL"

    def setUp(self):
        super().setUp()
        self.fake_island("print(json.dumps({'v': 1, 'targets': [], 'sessions': []}))\n")
        self.install("lab", targets=["plain"], tier="experimental")
        self.install("room", targets=["plain"], tier="experimental")
        self.install("echo", targets=["plain"])
        self.enable("lab", "room", "echo")

    def set_env(self, value):
        """The variable is read at each request, so a running paihuo sees it."""
        patch = mock.patch.dict(os.environ, PAIHUO_EXPERIMENTAL=value)
        patch.start()
        self.addCleanup(patch.stop)

    def said(self):
        """What paihuo writes to stderr when it looks for plugins, as for each request."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.mod.load_plugins()
        return err.getvalue()

    def test_which_targets_a_value_leaves_on(self):
        for value, room, lab in (
            ("", True, True),
            (" , ", True, True),
            ("1", True, True),
            ("ON", True, True),
            ("all", True, True),
            ("0", False, False),
            ("None", False, False),
            ("room", True, False),
            ("LAB", False, True),
            ("room, lab", True, True),
            ("echo", False, False),
        ):
            with self.subTest(value=value):
                self.set_env(value)
                answer, data = self.rows("/targets")
                ids = [row["id"] for row in data["targets"]]
                self.assertEqual("room:plain" in ids, room)
                self.assertEqual("lab:plain" in ids, lab)
                self.assertIn("echo:plain", ids)
                on = {"lab": lab, "room": room, "echo": True}
                wanted = {name: "ok" if on[name] else self.OFF for name in on}
                self.assertEqual(answer["plugins"], wanted)
                counts = self.call("GET", "/health")[1]["targets"]
                self.assertEqual(counts["plugins"], 1 + lab + room)

    def test_which_reason_is_given(self):
        refused = 400, {"error": "plugin cannot be used", "stderr": self.OFF}
        self.set_env("0")
        self.assertEqual(self.try_start("lab:plain"), refused)
        # Its other faults do not matter then, those of a standard plugin do.
        self.install("lab", tier="experimental", api=2, cmd="")
        self.assertEqual(self.states()["lab"], self.OFF)
        self.install("echo", api=2)
        self.assertIn("api", self.states()["echo"])
        # Nobody knows the tier of a plugin that is not there.
        shutil.rmtree(os.path.join(self.dir, "plugins", "lab"))
        self.assertIn("plugins/lab", self.states()["lab"])

    def test_a_session_goes_on_while_its_plugin_is_switched_off(self):
        sid = self.start("lab:plain")
        self.wait(sid)
        self.set_env("0")
        more = {"sid": sid, "text": "more"}
        self.assertEqual(self.call("POST", "/send", more)[0], 200)
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.result(sid)["result"], "turn 2")
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertNotEqual(self.call("POST", "/send", more)[0], 200)

    def test_only_a_name_that_nobody_has_gives_a_warning(self):
        self.set_env("lab,grokbot,doubao,gemini,echo")
        self.assertEqual(self.said(), "")
        self.set_env("lab,nobody")
        said = self.said()
        self.assertEqual((said.count("nobody"), said.count("\n")), (1, 1), said)
        self.assertEqual(self.said(), "")  # Once is enough.

    def test_a_broken_list_gives_no_warning_about_names(self):
        self.write_enabled('[{"name": "lab"')
        self.set_env("lab")
        said = self.said()
        self.assertIn("plugins.json is not valid JSON", said)
        self.assertEqual(said.count("\n"), 1, said)

    def test_the_check_of_a_plugin_ignores_the_variable(self):
        self.set_env("0")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.mod.check_plugin(os.path.join(self.dir, "plugins", "lab"))
        self.assertEqual(code, 0, out.getvalue())


class CliTierTest(unittest.TestCase):
    def test_the_targets_by_tier(self):
        wrapped = {
            "stdout": json.dumps(
                {
                    "targets": [
                        {"id": "acp:mock", "tier": "standard"},
                        {"id": "grokbot:desktop", "tier": "experimental"},
                        {"id": "tokyo/gemini:web"},
                        {"id": "tokyo/cli:codex"},
                    ]
                }
            ),
        }
        self.assertEqual(
            paihuo_cli.extract_targets_by_tier(wrapped),
            {
                "standard": ["acp:mock", "tokyo/cli:codex"],
                "experimental": ["grokbot:desktop", "tokyo/gemini:web"],
            },
        )

    def test_doctor_and_status_name_them(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-cli-tier-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(os.path.join(tmp, "paihuo.py"), "w", encoding="utf-8") as fh:
            fh.write("# stub\n")
        key_path = os.path.join(tmp, "api-key.txt")
        with open(key_path, "w", encoding="utf-8") as fh:
            fh.write("test-key\n")
        os.chmod(key_path, 0o600)

        fake_probe = {
            "lock_held": True,
            "health_status": 200,
            "health": {"status": "ok", "island": "missing", "targets": {"acp": 1}},
            "health_ok": True,
            "auth_status": 200,
            "targets": {"stdout": json.dumps({"targets": [{"id": "acp:mock", "tier": "standard"}]})},
            "target_ids": ["acp:mock"],
            "targets_by_tier": {"standard": ["acp:mock"], "experimental": []},
            "key_error": "",
            "owned": True,
        }
        args = SimpleNamespace(dir=tmp, port=8999)
        buf = io.StringIO()
        with mock.patch.object(paihuo_cli, "_probe_owned_service", return_value=fake_probe), mock.patch.object(
            paihuo_cli, "JSON_MODE", True
        ), contextlib.redirect_stdout(buf):
            rc_status = paihuo_cli.cmd_status(args)
        self.assertEqual(rc_status, 0)
        st_data = json.loads(buf.getvalue())
        self.assertEqual(st_data["targets_by_tier"], {"standard": ["acp:mock"], "experimental": []})

        buf2 = io.StringIO()
        with mock.patch.object(paihuo_cli, "_probe_owned_service", return_value=fake_probe), mock.patch.object(
            paihuo_cli, "JSON_MODE", True
        ), contextlib.redirect_stdout(buf2):
            rc_doc = paihuo_cli.cmd_doctor(args)
        self.assertEqual(rc_doc, 0)
        doc_data = json.loads(buf2.getvalue())
        self.assertTrue(doc_data["ok"])
        self.assertEqual(doc_data["failures"], 0)
        self.assertEqual(doc_data["targets_by_tier"], {"standard": ["acp:mock"], "experimental": []})


if __name__ == "__main__":
    unittest.main()
