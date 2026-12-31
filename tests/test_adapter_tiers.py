"""Adapter stability tiering and strict fault isolation for experimental bridges."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import paihuo_cli
from tests.harness import PluginCase, ServerCase, free_port, http_json, load_module


class TierConfigTest(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-tier-cfg-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        shutil.copy(os.path.join(os.path.dirname(os.path.dirname(__file__)), "paihuo.py"), self.dir)
        self.mod = load_module(self.dir)

    def test_registries_and_helpers(self):
        for kind in ("island", "acp", "cli", "a2a"):
            self.assertEqual(self.mod.STANDARD_ADAPTERS[kind]["tier"], "standard")
            self.assertEqual(self.mod.adapter_tier(kind), "standard")
        exp_kinds = [spec["kind"] for spec in self.mod.EXPERIMENTAL_ADAPTERS]
        self.assertEqual(exp_kinds, ["gemini"])
        for kind in exp_kinds:
            self.assertEqual(self.mod.adapter_tier(kind), "experimental")
            self.assertEqual(self.mod.EXPERIMENTAL_BY_KIND[kind]["tier"], "experimental")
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
        for tid in ("grokbot:desktop", "gemini:web"):
            self.assertEqual(by_id[tid]["tier"], "experimental", tid)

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


class ExperimentalEnvTest(ServerCase):
    def test_disable_all_skips_broken_bridges_without_faults(self):
        with open(os.path.join(self.dir, "gemini_web.py"), "w", encoding="utf-8") as fh:
            fh.write("raise RuntimeError('should not execute')\n")
        for val in ("0", "false", "off", "none"):
            err = io.StringIO()
            with mock.patch.dict(os.environ, PAIHUO_EXPERIMENTAL=val), contextlib.redirect_stderr(err):
                mod = load_module(self.dir)
                self.assertIsNone(mod.gemini_web)
                exp_rows, exp_faults = mod.collect_experimental_targets()
                self.assertEqual(exp_rows, [])
                self.assertEqual(exp_faults, {})
                health = mod.health_payload()
                self.assertEqual(health["targets"]["gemini"], 0)
                status, payload = mod.exec_start({"target": "gemini:web", "text": "hi"})
                self.assertEqual(status, 400, (val, payload))
            self.assertEqual(err.getvalue(), "", val)

    def test_subset_and_unknown_tokens(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, PAIHUO_EXPERIMENTAL="gemini, unknown_x"), contextlib.redirect_stderr(err):
            mod = load_module(self.dir)
            self.assertIsNotNone(mod.gemini_web)
            mod.gemini_web.missing = lambda: ""
            exp_rows, exp_faults = mod.collect_experimental_targets()
            self.assertEqual([r["id"] for r in exp_rows], ["gemini:web"])
            self.assertEqual(exp_faults, {})
            status, _payload = mod.exec_start({"target": "grokbot:desktop", "text": "hi"})
            self.assertEqual(status, 400)
            # Unknown token warning is deduplicated.
            mod.load_plugins()
            mod.load_plugins()
        self.assertEqual(err.getvalue().count("unknown_x"), 1, err.getvalue())

    def test_empty_and_all_enable_experimental(self):
        for val in ("", "  ", "1", "true", "all"):
            with mock.patch.dict(os.environ, PAIHUO_EXPERIMENTAL=val):
                self.assertTrue(self.mod.experimental_enabled("gemini"))


class PluginExperimentalEnvTest(PluginCase):
    """PAIHUO_EXPERIMENTAL counts for every plugin that calls itself experimental."""

    OFF = "disabled by PAIHUO_EXPERIMENTAL"

    def setUp(self):
        super().setUp()
        self.fake_island("print(json.dumps({'v': 1, 'targets': [], 'sessions': []}))\n")
        self.mod.gemini_web = SimpleNamespace(missing=lambda: "")
        self.install("lab", targets=["plain"], tier="experimental")
        self.install("echo", targets=["plain"])
        self.enable("lab", "echo")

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
        for value, gemini, lab in (
            ("", True, True),
            (" , ", True, True),
            ("1", True, True),
            ("ON", True, True),
            ("all", True, True),
            ("0", False, False),
            ("None", False, False),
            ("gemini", True, False),
            ("LAB", False, True),
            ("gemini, lab", True, True),
            ("echo", False, False),
        ):
            with self.subTest(value=value):
                self.set_env(value)
                answer, data = self.rows("/targets")
                ids = [row["id"] for row in data["targets"]]
                self.assertEqual("gemini:web" in ids, gemini)
                self.assertEqual("lab:plain" in ids, lab)
                self.assertIn("echo:plain", ids)
                wanted = {"lab": "ok" if lab else self.OFF, "echo": "ok"}
                self.assertEqual(answer["plugins"], wanted)
                self.assertNotIn("experimental", answer)  # It is no fault.
                counts = self.call("GET", "/health")[1]["targets"]
                self.assertEqual(counts["plugins"], 1 + lab)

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


class StartupIsolationTest(ServerCase):
    def _load(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            mod = load_module(self.dir)
        return mod, err.getvalue()

    def test_broken_bridge_variants_isolate_only_that_bridge(self):
        cases = (
            ("syntax error", "def broken(:\n"),
            ("import error", "import nonexistent_module_xyz\n"),
            ("runtime error", "raise RuntimeError('init crash')\n"),
            ("system exit", "raise SystemExit(7)\n"),
        )
        orig_path = os.path.join(self.dir, "gemini_web.py")
        with open(orig_path, "r", encoding="utf-8") as fh:
            orig_code = fh.read()
        for label, code in cases:
            with open(orig_path, "w", encoding="utf-8") as fh:
                fh.write(code)
            mod, stderr = self._load()
            self.assertIsNone(mod.gemini_web, label)
            self.assertIn("gemini_web.py is not used", stderr, label)
            self.assertEqual(stderr.count("\n"), 1, (label, stderr))
            _rows, faults = mod.collect_experimental_targets()
            self.assertIn("gemini", faults, label)
            self.assertTrue(faults["gemini"].startswith("load failed: "), faults)
            self.assertEqual(mod.bridge_problem(None, "gemini")[0], 503, label)
        with open(orig_path, "w", encoding="utf-8") as fh:
            fh.write(orig_code)

        # Directory instead of .py
        os.unlink(orig_path)
        os.mkdir(orig_path)
        try:
            mod, stderr = self._load()
            self.assertIsNone(mod.gemini_web)
            self.assertIn("not a regular file", stderr)
            self.assertIn("load failed:", mod.collect_experimental_targets()[1]["gemini"])
        finally:
            os.rmdir(orig_path)

        # Broken symlink
        os.symlink(os.path.join(self.dir, "does-not-exist.py"), orig_path)
        try:
            mod, stderr = self._load()
            self.assertIsNone(mod.gemini_web)
            self.assertIn("not a regular file", stderr)
            self.assertIn("load failed:", mod.collect_experimental_targets()[1]["gemini"])
        finally:
            os.unlink(orig_path)
            with open(orig_path, "w", encoding="utf-8") as fh:
                fh.write(orig_code)

    def test_real_subprocess_boots_with_a_broken_bridge(self):
        with open(os.path.join(self.dir, "gemini_web.py"), "w", encoding="utf-8") as fh:
            fh.write("raise SystemExit('gemini boom')\n")
        port = free_port()
        env = dict(os.environ, PAIHUO_PORT=str(port), HOME=self.dir)
        env.pop("PAIHUO_EXPERIMENTAL", None)
        proc = subprocess.Popen(
            [sys.executable, os.path.join(self.dir, "paihuo.py")],
            cwd=self.dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 10
            health = None
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    self.fail("paihuo exited unexpectedly: " + proc.stderr.read())
                try:
                    status, payload = http_json(port, "GET", "/health")
                    if status == 200:
                        health = payload
                        break
                except OSError:
                    time.sleep(0.05)
            self.assertIsNotNone(health)
            self.assertEqual(set(health.keys()), {"status", "version", "targets", "island", "paused"})
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["targets"]["gemini"], 0)
            self.assertNotIn("boom", json.dumps(health))
            self.assertNotIn("Traceback", json.dumps(health))

            with open(os.path.join(self.dir, "api-key.txt"), encoding="utf-8") as fh:
                key = fh.read().strip()
            status, targets_resp = http_json(port, "GET", "/targets", key=key)
            self.assertEqual(status, 200, targets_resp)
            exp = targets_resp.get("experimental") or {}
            self.assertEqual(exp, {"gemini": "load failed: gemini boom"})
            s_code, s_payload = http_json(port, "POST", "/start", {"target": "gemini:web", "text": "hi"}, key=key)
            self.assertEqual(s_code, 503, s_payload)

            rows = json.loads(targets_resp["stdout"])["targets"]
            ids = [row["id"] for row in rows]
            self.assertIn("acp:mock", ids)
            self.assertIn("cli:echo", ids)
            self.assertTrue(all(row["tier"] == "standard" for row in rows))

            # Standard dispatch still works normally.
            s_code, started = http_json(port, "POST", "/start", {"target": "cli:echo", "text": "hi"}, key=key)
            self.assertEqual(s_code, 200, started)
            w_code, waited = http_json(port, "GET", "/wait?sid=%s&timeout=10" % started["sid"], key=key)
            self.assertEqual(w_code, 200, waited)
            self.assertEqual(waited["activity"], "done")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            for stream in (proc.stdout, proc.stderr):
                if stream:
                    stream.close()


class ProbeIsolationTest(ServerCase):
    def test_probe_exceptions_bad_returns_and_recovery(self):
        orig_missing = self.mod.gemini_web.missing
        cases = (
            ("runtime", lambda: (_ for _ in ()).throw(RuntimeError("boom")), "probe failed: boom"),
            ("oserror", lambda: (_ for _ in ()).throw(OSError("denied")), "probe failed: denied"),
            ("value", lambda: (_ for _ in ()).throw(ValueError("bad")), "probe failed: bad"),
            ("sysexit", lambda: (_ for _ in ()).throw(SystemExit(2)), "probe failed: 2"),
            ("nonstring", lambda: 123, "probe failed: missing() returned int"),
        )
        for label, fn, expected in cases:
            self.mod.gemini_web.missing = fn
            payload, data = self.rows("/targets")
            self.assertEqual(payload.get("experimental"), {"gemini": expected}, label)
            ids = [r["id"] for r in data["targets"]]
            self.assertNotIn("gemini:web", ids, label)
            self.assertIn("acp:mock", ids, label)
            status, health = self.call("GET", "/health")
            self.assertEqual(status, 200)
            self.assertEqual(health["targets"]["gemini"], 0, label)
            self.assertEqual(set(health.keys()), {"status", "version", "targets", "island", "paused"})
            s_code, _s_payload = self.call("POST", "/start", {"target": "gemini:web", "text": "hi"})
            self.assertEqual(s_code, 503, label)

        # Removed missing attribute
        del self.mod.gemini_web.missing
        try:
            payload, _data = self.rows("/targets")
            self.assertEqual(
                payload.get("experimental"),
                {"gemini": "probe failed: missing() is not callable"},
            )
            self.assertEqual(self.call("POST", "/start", {"target": "gemini:web", "text": "hi"})[0], 503)
        finally:
            self.mod.gemini_web.missing = orig_missing

        # Immediate recovery once restored
        payload, data = self.rows("/targets")
        self.assertNotIn("experimental", payload)
        self.assertIn("gemini:web", [r["id"] for r in data["targets"]])
        self.assertEqual(self.call("GET", "/health")[1]["targets"]["gemini"], 1)

        # thread.start() failure clears in-flight entry and isolates the adapter.
        real_start = self.mod.threading.Thread.start

        def fail_probe_start(thread_self):
            if thread_self.name.startswith("paihuo-probe-"):
                raise RuntimeError("no threads")
            return real_start(thread_self)

        with mock.patch.object(self.mod.threading.Thread, "start", fail_probe_start):
            payload, _data = self.rows("/targets")
        self.assertIn("no threads", payload["experimental"]["gemini"])
        self.assertNotIn("gemini", self.mod.EXPERIMENTAL_PROBES)
        payload, _data = self.rows("/targets")
        self.assertNotIn("experimental", payload)

    def test_a_hanging_probe_times_out_and_its_thread_is_reused(self):
        self.mod.EXPERIMENTAL_PROBE_TIMEOUT_SEC = 0.2
        release = threading.Event()
        self.addCleanup(release.set)
        calls = []

        def hang():
            calls.append(1)
            release.wait(10)
            return ""

        self.mod.gemini_web.missing = hang

        began = time.monotonic()
        payload, data = self.rows("/targets")
        elapsed = time.monotonic() - began
        self.assertLess(elapsed, 0.8)
        self.assertEqual(
            payload.get("experimental"),
            {"gemini": "probe timed out after 0.2s"},
        )
        ids = [r["id"] for r in data["targets"]]
        self.assertIn("acp:mock", ids)
        self.assertNotIn("gemini:web", ids)

        # Back-to-back calls return immediately without spawning duplicate threads.
        began = time.monotonic()
        for _ in range(5):
            p, _d = self.rows("/targets")
            self.assertIn("gemini", p["experimental"])
        self.assertLess(time.monotonic() - began, 0.25)
        self.assertEqual(calls, [1])

        # /health also stays fast and leaks no fault details.
        status, health = self.call("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["targets"]["gemini"], 0)
        self.assertEqual(set(health.keys()), {"status", "version", "targets", "island", "paused"})

        # Release and wait briefly for background probe threads to finish, then confirm recovery.
        release.set()
        deadline = time.monotonic() + 2
        while self.mod.EXPERIMENTAL_PROBES and time.monotonic() < deadline:
            time.sleep(0.01)
        payload, data = self.rows("/targets")
        self.assertNotIn("experimental", payload)
        ids = [r["id"] for r in data["targets"]]
        self.assertIn("gemini:web", ids)

    def test_gemini_image_helper_catches_system_exit(self):
        gw = self.mod.gemini_web
        helper_path = os.path.join(self.dir, "gemini_web_images.py")
        with open(helper_path, "w", encoding="utf-8") as fh:
            fh.write("raise SystemExit('helper exit')\n")
        gw._IMAGE_HELPER = None
        gw._IMAGE_HELPER_CHECKED = False
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(gw._load_image_helper())
        self.assertIn("gemini_web_images.py is not used", err.getvalue())


class RuntimeIsolationTest(ServerCase):
    def test_sysexit_empty_error_and_malformed_files(self):
        def exit_turn(*_a, **_kw):
            raise SystemExit(1)

        def empty_err(*_a, **_kw):
            raise RuntimeError()

        self.mod.gemini_web.run_turn = exit_turn
        sid1 = self.start("gemini:web")
        self.assertEqual(self.wait(sid1), "failed")
        self.assertEqual(self.result(sid1)["result"], "FAIL 1")
        self.assertEqual(self.mod.GEMINI_LIVE, {})

        self.mod.gemini_web.run_turn = empty_err
        sid2 = self.start("gemini:web")
        self.assertEqual(self.wait(sid2), "failed")
        self.assertEqual(self.result(sid2)["result"], "FAIL RuntimeError")
        self.assertEqual(self.mod.GEMINI_LIVE, {})

        self.mod.gemini_web.run_turn = lambda *_a, **_kw: {
            "status": "done",
            "text": "RESULT: ok",
            "result": "ok",
            "files": "not-a-list",
        }
        sid3 = self.start("gemini:web")
        self.assertEqual(self.wait(sid3), "done")
        self.assertEqual(self.result(sid3)["result"], "ok")
        self.assertEqual(self.mod.registry_session(sid3).get("files"), [])

    def test_send_guards_disabled_and_missing_run_turn(self):
        self.mod.gemini_web.run_turn = lambda *_a, **_kw: {
            "status": "done",
            "text": "RESULT: ok",
            "result": "ok",
        }
        sid = self.start("gemini:web")
        self.assertEqual(self.wait(sid), "done")

        with mock.patch.dict(os.environ, PAIHUO_EXPERIMENTAL="0"):
            status, payload = self.call("POST", "/send", {"sid": sid, "text": "next"})
            self.assertEqual(status, 400, payload)

        self.mod.gemini_web = SimpleNamespace(missing=lambda: "")
        status, payload = self.call("POST", "/send", {"sid": sid, "text": "next"})
        self.assertEqual(status, 503, payload)


class CliTierTest(unittest.TestCase):
    def test_extract_tiers_errors_and_summary_labels(self):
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
            "experimental": {"doubao": "probe failed: boom", "bad": 123},
        }
        self.assertEqual(
            paihuo_cli.extract_targets_by_tier(wrapped),
            {
                "standard": ["acp:mock", "tokyo/cli:codex"],
                "experimental": ["grokbot:desktop", "tokyo/gemini:web"],
            },
        )
        self.assertEqual(
            paihuo_cli.extract_experimental_errors(wrapped),
            {"doubao": "probe failed: boom"},
        )
        summary = paihuo_cli._format_target_summary(
            {
                "island": "ok",
                "targets": {"island": 1, "acp": 1, "gemini": 1},
            }
        )
        self.assertIn("Island:1", summary)
        self.assertIn("GeminiWeb(实验):1", summary)

    def test_doctor_and_status_report_experimental_faults_as_warnings(self):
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
            "health": {"status": "ok", "island": "missing", "targets": {"acp": 1, "gemini": 0}},
            "health_ok": True,
            "auth_status": 200,
            "targets": {"stdout": json.dumps({"targets": [{"id": "acp:mock", "tier": "standard"}]})},
            "target_ids": ["acp:mock"],
            "targets_by_tier": {"standard": ["acp:mock"], "experimental": []},
            "experimental_errors": {"gemini": "probe timed out after 1.0s"},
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
        self.assertEqual(st_data["experimental"], {"gemini": "probe timed out after 1.0s"})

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
        self.assertEqual(doc_data["experimental"], {"gemini": "probe timed out after 1.0s"})
        exp_checks = [c for c in doc_data["checks"] if c["name"] == "experimental:gemini"]
        self.assertEqual(len(exp_checks), 1)
        self.assertEqual(exp_checks[0]["status"], "warn")


if __name__ == "__main__":
    unittest.main()
