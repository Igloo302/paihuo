"""Agent-friendly CLI tests: unified --json, exit codes, scan/doctor, and mcp-config."""

from __future__ import annotations

import contextlib
import io
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import paihuo_cli
from tests.harness import ROOT, free_port


def _make_exec(directory: str, name: str) -> str:
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\nexit 0\n")
    os.chmod(path, 0o755)
    return path


def _clean_env(home_dir: str, extra: dict | None = None) -> dict:
    env = dict(os.environ)
    for var in (
        "PAIHUO_HOME",
        "PAIHUO_PORT",
        "PAIHUO_BIN_DIR",
        "PAIHUO_SERVICE_LABEL",
        "PAIHUO_JSON",
        "PAIHUO_EXPERIMENTAL",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "XAI_API_KEY",
        "GROK_API_KEY",
        "OPENROUTER_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "DEEPSEEK_API_KEY",
        "GROQ_API_KEY",
        "CODEBUDDY_API_KEY",
        "CODEBUDDY_AUTH_TOKEN",
        "CODEBUDDY_CONFIG_DIR",
        "GROKBOT_APP",
        "GROKBOT_CDP_PORT",
        "GEMINI_CHROME_BIN",
        "GEMINI_CDP_PORT",
        "GEMINI_CDP_WS_URL",
        "GEMINI_CHROME_PROFILE",
        "DOUBAO_APP",
        "DOUBAO_CDP_PORT",
        "DOUBAO_PROFILE",
    ):
        env.pop(var, None)
    env["HOME"] = home_dir
    env["PATH"] = os.path.join(home_dir, "empty-bin") + os.pathsep + "/usr/bin:/bin"
    env["GROKBOT_APP"] = "/nonexistent/grokbot"
    env["GEMINI_CHROME_BIN"] = "/nonexistent/chrome"
    env["DOUBAO_APP"] = "/nonexistent/doubao"
    env["GROKBOT_CDP_PORT"] = "1"
    env["GEMINI_CDP_PORT"] = "1"
    env["DOUBAO_CDP_PORT"] = "1"
    if extra:
        env.update(extra)
    return env


class CliAgentUxBase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-cli-ux-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.install_dir = os.path.join(self.tmp, "paihuo")
        self.bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(self.home)
        os.makedirs(self.install_dir)
        os.makedirs(self.bin_dir)
        shutil.copy(os.path.join(ROOT, "paihuo.py"), self.install_dir)
        shutil.copy(os.path.join(ROOT, "paihuo_cli.py"), self.install_dir)
        for bridge in ("gemini_web.py", "gemini_web_images.py"):
            src = os.path.join(ROOT, bridge)
            if os.path.isfile(src):
                shutil.copy(src, self.install_dir)
        shutil.copytree(os.path.join(ROOT, "examples"), os.path.join(self.install_dir, "examples"))
        self.key_secret = "tok-" + secrets.token_hex(10)
        self.key_path = os.path.join(self.install_dir, "api-key.txt")
        with open(self.key_path, "w", encoding="utf-8") as fh:
            fh.write(self.key_secret + "\n")
        os.chmod(self.key_path, 0o600)

    def _run_cli(self, *args: str, extra_env: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, os.path.join(self.install_dir, "paihuo_cli.py"), *args],
            env=_clean_env(self.home, extra_env),
            capture_output=True,
            text=True,
            timeout=30,
        )

    def _parse_single_json(self, stdout: str, label: str = "") -> dict:
        lines = [line for line in stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, "%s expected 1 JSON line, got: %r" % (label, stdout))
        data = json.loads(lines[0])
        self.assertIsInstance(data, dict)
        self.assertIn("ok", data)
        self.assertIn("command", data)
        self.assertIn("exit_code", data)
        return data


class ExitCodesAndJsonParityTest(CliAgentUxBase):
    def test_usage_errors_return_exit_code_2(self):
        cases = (
            ("invalid_port", ("status", "--dir", self.install_dir, "--port", "abc", "--json")),
            ("invalid_port_range", ("start", "--dir", self.install_dir, "--port", "99999", "--json")),
            ("invalid_label", ("start", "--dir", self.install_dir, "--label", "-bad", "--json")),
            ("bad_client", ("mcp-config", "--dir", self.install_dir, "--client", "vscode", "--json")),
            ("bad_name", ("mcp-config", "--dir", self.install_dir, "--name", "../bad", "--json")),
            ("mask_and_raw", ("mcp-config", "--dir", self.install_dir, "--mask", "--include-token", "--json")),
            ("bad_tier", ("scan", "--dir", self.install_dir, "--tier", "stable", "--json")),
            ("bad_status", ("scan", "--dir", self.install_dir, "--status", "unknown", "--json")),
            ("key_raw_json", ("key", "--dir", self.install_dir, "--raw", "--json")),
            ("check_plugin_no_path", ("check-plugin", "--dir", self.install_dir, "--json")),
            ("check_plugin_bad_flag", ("check-plugin", "--dir", self.install_dir, "examples/plugin-echo", "--bad-flag", "--json")),
            ("check_plugin_missing_val", ("check-plugin", "--json", "--dir", self.install_dir, "examples/plugin-echo", "--prompt")),
            ("unknown_flag", ("status", "--dir", self.install_dir, "--no-such-flag", "--json")),
        )
        for label, argv in cases:
            done = self._run_cli(*argv)
            data = self._parse_single_json(done.stdout, label)
            self.assertEqual(done.returncode, 2, (label, done.stdout, done.stderr))
            self.assertEqual(data["exit_code"], 2, (label, data))
            self.assertFalse(data["ok"], label)
            self.assertIn(data["code"], ("invalid_args", "invalid_port", "invalid_label"), label)

    def test_keyboard_interrupt_returns_130_json(self):
        buf = io.StringIO()
        with mock.patch.object(paihuo_cli, "cmd_status", side_effect=KeyboardInterrupt), contextlib.redirect_stdout(buf):
            rc = paihuo_cli.main(["status", "--json", "--dir", self.install_dir])
        self.assertEqual(rc, 130)
        data = self._parse_single_json(buf.getvalue(), "sigint")
        self.assertEqual((data["ok"], data["code"], data["exit_code"]), (False, "cancelled", 130))

    def test_check_plugin_json_pass_and_fail(self):
        ok_res = self._run_cli("check-plugin", "--dir", self.install_dir, "--json", "examples/plugin-echo", "--prompt", "hi")
        ok_data = self._parse_single_json(ok_res.stdout, "check-plugin pass")
        self.assertEqual(ok_res.returncode, 0, ok_res.stdout + ok_res.stderr)
        self.assertTrue(ok_data["ok"])
        self.assertEqual(ok_data["command"], "check-plugin")
        self.assertEqual(ok_data["exit_code"], 0)
        self.assertTrue(ok_data["passed"])
        self.assertEqual(ok_data["failures"], [])

        # Also works when --json is placed AFTER the plugin folder path.
        ok_after = self._run_cli("check-plugin", "--dir", self.install_dir, "examples/plugin-echo", "--json")
        self.assertEqual(ok_after.returncode, 0, ok_after.stdout + ok_after.stderr)
        self.assertTrue(self._parse_single_json(ok_after.stdout, "check-plugin trailing json")["passed"])

        # Value equal to "--json" passed to --prompt is forwarded as the prompt text (not stripped).
        ok_prompt_val = self._run_cli("check-plugin", "--json", "--dir", self.install_dir, "examples/plugin-echo", "--prompt=--json")
        self.assertEqual(ok_prompt_val.returncode, 0, ok_prompt_val.stdout + ok_prompt_val.stderr)
        prompt_data = self._parse_single_json(ok_prompt_val.stdout, "check-plugin prompt=--json value")
        self.assertEqual(prompt_data["args"], ["examples/plugin-echo", "--prompt=--json"])
        self.assertTrue(prompt_data["passed"])

        bad_dir = os.path.join(self.tmp, "bad-plugin")
        os.makedirs(bad_dir)
        fail_res = self._run_cli("check-plugin", "--dir", self.install_dir, "--json", bad_dir)
        fail_data = self._parse_single_json(fail_res.stdout, "check-plugin fail")
        self.assertEqual(fail_res.returncode, 1)
        self.assertFalse(fail_data["ok"])
        self.assertEqual(fail_data["code"], "plugin_check_failed")
        self.assertEqual(fail_data["exit_code"], 1)
        self.assertTrue(fail_data["failures"])

    def test_serve_json_reports_port_in_use_failure(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(4)
        busy_port = sock.getsockname()[1]
        self.addCleanup(sock.close)

        res = self._run_cli("serve", "--dir", self.install_dir, "--port", str(busy_port), "--json")
        data = self._parse_single_json(res.stdout, "serve busy port")
        self.assertEqual(res.returncode, 1)
        self.assertFalse(data["ok"])
        self.assertEqual(data["command"], "serve")
        self.assertEqual(data["exit_code"], 1)
        self.assertEqual(data["code"], "serve_failed")
        self.assertTrue(data["hints"])

    def test_all_subcommands_emit_single_json_with_exit_code(self):
        port = free_port()
        self.addCleanup(lambda: self._run_cli("stop", "--dir", self.install_dir))

        help_res = self._run_cli("--help", "--json")
        self.assertEqual(help_res.returncode, 0)
        self.assertEqual(self._parse_single_json(help_res.stdout, "help")["exit_code"], 0)

        setup_res = self._run_cli(
            "setup", "--dir", self.install_dir, "--bin-dir", self.bin_dir, "--port", str(port),
            "--no-service", "--no-path-edit", "--json",
        )
        self.assertEqual(setup_res.returncode, 0, setup_res.stdout + setup_res.stderr)
        self.assertEqual(self._parse_single_json(setup_res.stdout, "setup")["exit_code"], 0)

        for expected_rc, argv in (
            (0, ("init", "--dir", self.install_dir, "--json")),
            (0, ("start", "--dir", self.install_dir, "--no-service", "--json")),
            (0, ("status", "--dir", self.install_dir, "--json")),
            (0, ("doctor", "--dir", self.install_dir, "--json")),
            (0, ("scan", "--dir", self.install_dir, "--json")),
            (0, ("mcp-config", "--dir", self.install_dir, "--json")),
            (0, ("logs", "--dir", self.install_dir, "--json")),
            (0, ("key", "--dir", self.install_dir, "--json")),
            (0, ("restart", "--dir", self.install_dir, "--no-service", "--json")),
            (0, ("stop", "--dir", self.install_dir, "--json")),
            (1, ("status", "--dir", self.install_dir, "--json")),
            (0, ("uninstall", "--dir", self.install_dir, "--bin-dir", self.bin_dir, "--json")),
        ):
            res = self._run_cli(*argv)
            data = self._parse_single_json(res.stdout, " ".join(argv))
            self.assertEqual(res.returncode, expected_rc, (argv, res.stdout, res.stderr))
            self.assertEqual(data["exit_code"], expected_rc, (argv, data))


class ScanAndDoctorTest(CliAgentUxBase):
    def test_scan_classifies_all_states_without_leaking_secrets(self):
        fake_bin = os.path.join(self.tmp, "tools")
        _make_exec(fake_bin, "claude")  # Installed, missing login, not configured -> needs_login
        _make_exec(fake_bin, "codex")  # Installed + authed, not configured -> needs_config
        _make_exec(fake_bin, "grok")  # Installed + authed, configured -> ready
        _make_exec(fake_bin, "npx")
        # opencode not installed

        dummy_secret = "sk-" + secrets.token_hex(10)
        codex_dir = os.path.join(self.home, ".codex")
        os.makedirs(codex_dir)
        with open(os.path.join(codex_dir, "auth.json"), "w", encoding="utf-8") as fh:
            json.dump({"token": dummy_secret}, fh)

        # Island installed but not running
        island_bin = os.path.join(self.home, ".vibe-island", "bin")
        _make_exec(island_bin, "island")

        # Fake Chrome path exists, no profile -> needs_login
        fake_chrome = _make_exec(self.tmp, "fake-chrome")

        # Config files
        with open(os.path.join(self.install_dir, "cli-targets.json"), "w", encoding="utf-8") as fh:
            json.dump([{"name": "grok", "cmd": "grok", "args": ["-p", "{prompt}"], "extract": "last-line"}], fh)
        with open(os.path.join(self.install_dir, "acp-targets.json"), "w", encoding="utf-8") as fh:
            json.dump([{"name": "mock", "cmd": sys.executable, "args": ["examples/mock_acp.py"], "permission": "work"}], fh)
        with open(os.path.join(self.install_dir, "a2a-targets.json"), "w", encoding="utf-8") as fh:
            json.dump([{"name": "remote", "url": "https://example.ts.net/", "token_env": "MISSING_A2A_TOK"}], fh)
        with open(os.path.join(self.install_dir, "nodes.json"), "w", encoding="utf-8") as fh:
            json.dump([{"name": "tokyo", "url": "https://tokyo.example.ts.net/", "token_file": "missing.key"}], fh)
        with open(os.path.join(self.install_dir, "plugins.json"), "w", encoding="utf-8") as fh:
            json.dump([{"name": n, "permission": "work"} for n in ("broken", "grokbot")], fh)
        shutil.copytree(
            os.path.join(ROOT, "experimental", "grokbot"), os.path.join(self.install_dir, "plugins", "grokbot")
        )
        broken_plugin_dir = os.path.join(self.install_dir, "plugins", "broken")
        os.makedirs(broken_plugin_dir)
        with open(os.path.join(broken_plugin_dir, "plugin.json"), "w", encoding="utf-8") as fh:
            fh.write("{bad json")

        env_extra = {
            "PATH": fake_bin + os.pathsep + "/usr/bin:/bin",
            "XAI_API_KEY": dummy_secret,
            "GEMINI_CHROME_BIN": fake_chrome,
        }
        with mock.patch.dict(os.environ, _clean_env(self.home, env_extra), clear=True), mock.patch.object(
            paihuo_cli, "_is_vibe_island_app_running", return_value=False
        ):
            res = paihuo_cli.scan_all_targets(
                self.install_dir,
                8977,
                search_path=fake_bin,
                home=self.home,
            )

        by_id = {row["id"]: row for row in res["targets"]}
        self.assertEqual(by_id["cli:claude"]["status"], "needs_login")
        self.assertTrue(by_id["cli:claude"]["fix"])
        self.assertEqual(by_id["cli:codex"]["status"], "needs_config")
        self.assertEqual(by_id["cli:grok"]["status"], "ready")
        self.assertEqual(by_id["cli:opencode"]["status"], "not_installed")
        self.assertEqual(by_id["acp:mock"]["status"], "ready")
        self.assertEqual(by_id["acp:claude-acp"]["status"], "needs_login")
        self.assertEqual(by_id["acp:codex-acp"]["status"], "needs_config")
        self.assertEqual(by_id["island"]["status"], "not_running")
        self.assertEqual(by_id["a2a:remote"]["status"], "needs_login")
        self.assertEqual(by_id["node:tokyo"]["status"], "needs_login")
        self.assertEqual(by_id["plugin:broken"]["status"], "error")
        self.assertEqual(by_id["grokbot:desktop"]["status"], "ready")
        self.assertEqual(by_id["gemini:web"]["status"], "needs_login")
        self.assertEqual(by_id["doubao:desktop"]["status"], "not_installed")
        self.assertIn("/tree/main/experimental", by_id["doubao:desktop"]["fix"])

        rendered = json.dumps(res, ensure_ascii=False)
        self.assertNotIn(dummy_secret, rendered)
        self.assertNotIn(self.key_secret, rendered)

        # Disabled experimental + live error reporting
        with mock.patch.dict(
            os.environ, _clean_env(self.home, {"PAIHUO_EXPERIMENTAL": "gemini"}), clear=True
        ):
            probe = {
                "owned": True,
                "health": {"status": "ok", "island": "missing", "targets": {}},
                "targets": {},
                "experimental_errors": {"gemini": "probe timed out after 1.0s"},
            }
            res2 = paihuo_cli.scan_all_targets(
                self.install_dir, 8977, probe=probe, search_path=fake_bin, home=self.home
            )
        by_id2 = {row["id"]: row for row in res2["targets"]}
        self.assertEqual(by_id2["grokbot:desktop"]["status"], "disabled")
        self.assertEqual(by_id2["doubao:desktop"]["status"], "disabled")
        self.assertEqual(by_id2["gemini:web"]["status"], "error")

    def test_scan_and_init_know_codebuddy(self):
        fake_bin = os.path.join(self.tmp, "tools")
        os.makedirs(fake_bin)
        secret = "sk-" + secrets.token_hex(10)

        def scan(kind="cli", **extra):
            env = _clean_env(self.home, extra)
            with mock.patch.dict(os.environ, env, clear=True):
                with mock.patch("paihuo_cli.build_service_path", return_value=fake_bin):
                    res = paihuo_cli.scan_all_targets(
                        self.install_dir, 8977, search_path=fake_bin, home=self.home
                    )
            self.assertNotIn(secret, json.dumps(res, ensure_ascii=False))
            [row] = [row for row in res["targets"] if row["id"] == kind + ":codebuddy"]
            return row

        def note(path, text):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)

        row = scan()
        self.assertEqual(row["status"], "not_installed")
        # The packages with shorter names are other programs.
        self.assertIn("@tencent-ai/codebuddy-code", row["fix"])

        _make_exec(fake_bin, "codebuddy")
        row = scan()
        self.assertEqual(row["status"], "needs_login")
        self.assertIn("CODEBUDDY_API_KEY", row["fix"])
        self.assertIn("paihuo init --refresh", row["fix"])
        for name in ("CODEBUDDY_API_KEY", "CODEBUDDY_AUTH_TOKEN"):
            self.assertEqual(scan(**{name: secret})["status"], "needs_config")

        # The editor makes this folder too, and the program writes such settings itself.
        config = os.path.join(self.home, ".codebuddy")
        note(os.path.join(config, "settings.json"), '{"trustedDirectories": ["/"]}')
        self.assertEqual(scan()["status"], "needs_login")

        with mock.patch("paihuo_cli.build_service_path", return_value=fake_bin):
            info = paihuo_cli.init_config(self.install_dir, refresh=True, home=self.home)
        self.assertIn("codebuddy", [row["name"] for row in info["tools"]["clis"]])
        self.assertEqual(scan()["status"], "needs_login")
        entry = {"name": "codebuddy", "cmd": "codebuddy", "args": ["--acp"], "permission": "readonly"}
        note(os.path.join(self.install_dir, "acp-targets.json"), json.dumps([entry]))
        row = scan("acp")  # The same program with the same account.
        self.assertEqual(row["status"], "needs_login")
        self.assertIn("CODEBUDDY_API_KEY", row["fix"])

        # A key of one's own may be in there, but nobody can say whether it works.
        own = {
            "settings.json": {"env": {"CODEBUDDY_API_KEY": secret}},
            "models.json": {"models": [{"apiKey": secret}]},
        }
        for name, content in own.items():
            elsewhere = os.path.join(self.home, "with-" + name)
            note(os.path.join(elsewhere, name), json.dumps(content))
            for kind in ("cli", "acp"):
                row = scan(kind, CODEBUDDY_CONFIG_DIR=elsewhere)
                self.assertEqual((row["status"], row["fix"]), ("ready", ""))
                self.assertIn("没有检查", row["detail"])
                self.assertIn(elsewhere, row["detail"])

        base = {"darwin": "Library/Application Support"}.get(sys.platform, ".local/share")
        sign_in = os.path.join(
            self.home, base, "CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info"
        )
        note(sign_in, json.dumps({"auth": {"accessToken": secret}}))
        for kind in ("cli", "acp"):
            row = scan(kind)
            self.assertEqual((row["status"], row["fix"]), ("ready", ""))
            self.assertEqual(row["detail"], os.path.join(fake_bin, "codebuddy"))
        note(sign_in + ".logged-out", "")  # What signing out leaves behind.
        for kind in ("cli", "acp"):
            self.assertEqual(scan(kind)["status"], "needs_login")
            self.assertEqual(scan(kind, CODEBUDDY_API_KEY=secret)["status"], "ready")

    def test_where_codebuddy_keeps_its_sign_in(self):
        rest = "CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info"
        for platform, base in (("darwin", "Library/Application Support"), ("linux", ".local/share")):
            with self.subTest(platform):
                home = os.path.join(self.tmp, platform)
                path = os.path.join(home, base, rest)
                os.makedirs(os.path.dirname(path))
                with mock.patch.dict(os.environ, _clean_env(home), clear=True), mock.patch.object(
                    paihuo_cli.sys, "platform", platform
                ):
                    self.assertFalse(paihuo_cli._check_cli_auth("codebuddy", home)[0])
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write("something")
                    self.assertEqual(paihuo_cli._check_cli_auth("codebuddy", home), (True, "", ""))

    def test_scan_cli_filters_and_doctor_json_integration(self):
        res_all = self._run_cli("scan", "--dir", self.install_dir, "--json")
        self.assertEqual(res_all.returncode, 0, res_all.stdout + res_all.stderr)
        data_all = self._parse_single_json(res_all.stdout, "scan all")
        self.assertEqual(data_all["command"], "scan")
        self.assertFalse(data_all["service_running"])
        self.assertIn("summary", data_all)
        self.assertGreater(data_all["summary"]["total"], 0)

        res_exp = self._run_cli("scan", "--dir", self.install_dir, "--tier", "experimental", "--json")
        data_exp = self._parse_single_json(res_exp.stdout, "scan experimental")
        self.assertTrue(all(t["tier"] == "experimental" for t in data_exp["targets"]))
        self.assertEqual(len(data_exp["targets"]), 3)

        res_missing = self._run_cli(
            "scan", "--dir", self.install_dir, "--status", "not_installed", "--json"
        )
        data_missing = self._parse_single_json(res_missing.stdout, "scan not_installed")
        self.assertTrue(all(t["status"] == "not_installed" for t in data_missing["targets"]))

        res_human = self._run_cli("scan", "--dir", self.install_dir)
        self.assertEqual(res_human.returncode, 0)
        self.assertIn("[Standard 标准目标]", res_human.stdout)
        self.assertIn("[Experimental 实验性目标]", res_human.stdout)

        # Corrupt config JSON surfaces as an explicit error entry in scan (not swallowed).
        with open(os.path.join(self.install_dir, "cli-targets.json"), "w", encoding="utf-8") as fh:
            fh.write("{broken json")
        corrupt_res = self._run_cli("scan", "--dir", self.install_dir, "--status", "error", "--json")
        corrupt_data = self._parse_single_json(corrupt_res.stdout, "scan corrupt config")
        self.assertIn("config:cli-targets.json", [t["id"] for t in corrupt_data["targets"]])

        # doctor --json includes scanned_targets & scan_summary; service stopped -> exit 1.
        doc_res = self._run_cli("doctor", "--dir", self.install_dir, "--json")
        self.assertEqual(doc_res.returncode, 1)
        doc_data = self._parse_single_json(doc_res.stdout, "doctor scan")
        self.assertEqual(doc_data["exit_code"], 1)
        self.assertIn("scanned_targets", doc_data)
        self.assertIn("scan_summary", doc_data)
        self.assertNotIn(self.key_secret, doc_res.stdout)


class PluginScanTest(CliAgentUxBase):
    """grokbot:desktop and doubao:desktop are plugins, and scan always shows them."""

    IDS = {"grokbot": "grokbot:desktop", "doubao": "doubao:desktop"}
    NOT_INSTALLED = ("not_installed", False, "现在是插件，不随 paihuo 安装")
    READY = ("ready", True, "插件已启用；应用是否安装、是否登录，派任务时才检查", "")
    DISABLED = ("disabled", True, "已通过 PAIHUO_EXPERIMENTAL 禁用")

    def copy(self, name):
        source = os.path.join(ROOT, "experimental", name)
        folder = os.path.join(self.install_dir, "plugins", name)
        shutil.rmtree(folder, True)
        shutil.copytree(source, folder)
        return os.path.join(folder, "plugin.json")

    def enable(self, *names):
        with open(os.path.join(self.install_dir, "plugins.json"), "w", encoding="utf-8") as fh:
            json.dump([{"name": name, "permission": "work"} for name in names], fh)

    def scan(self, env=None, **service):
        """id -> row. `service` has what the running service says about the plugins."""
        probe = {"owned": True, "health": {"status": "ok"}, "targets": {"plugins": service}}
        with mock.patch.dict(os.environ, _clean_env(self.home, env), clear=True):
            found = paihuo_cli.scan_all_targets(
                self.install_dir, 1, probe=probe if service else None, home=self.home
            )
        rows = [row for row in found["targets"] if row["id"] in self.IDS.values()]
        self.assertEqual(len(rows), len({row["id"] for row in rows}))
        for row in rows:
            self.assertEqual((row["tier"], row["kind"]), ("experimental", "plugin"))
        return {row["id"]: row for row in found["targets"]}

    def state(self, name, env=None, **service):
        row = self.scan(env, **service)[self.IDS[name]]
        return row["status"], row["configured"], row["detail"], row["fix"]

    def test_neither_folder_nor_entry(self):
        for name in self.IDS:
            for service in ({}, {"echo": "ok"}):
                state = self.state(name, **service)
                self.assertEqual(state[:3], self.NOT_INSTALLED)
                self.assertIn("https://github.com/Igloo302/paihuo/tree/main/experimental", state[3])

    def test_a_folder_that_plugins_json_does_not_list(self):
        for name, permission in (("grokbot", "work"), ("doubao", "readonly")):
            self.copy(name)
            entry = json.dumps({"name": name, "permission": permission})
            detail = "plugins/%s 已有，但 plugins.json 里没有它" % name
            fix = "在 plugins.json 里加上 %s，不用重启。" % entry
            self.assertEqual(self.state(name), ("needs_config", False, detail, fix))

    def test_a_plugin_that_is_enabled(self):
        """Also if its app is missing: only a task finds that out."""
        self.enable(*self.IDS)
        for name in self.IDS:
            self.copy(name)
            self.assertEqual(self.state(name), self.READY)
            self.assertEqual(self.state(name, **{name: "ok"}), self.READY)

    def test_a_plugin_that_is_listed_and_cannot_be_used(self):
        self.enable("grokbot")
        status, configured, detail, fix = self.state("grokbot")
        self.assertEqual((status, configured), ("not_installed", True))
        self.assertIn("plugins/grokbot/plugin.json", detail)
        self.assertIn("plugins/grokbot", fix)
        reason = "there is no plugins/grokbot/plugin.json"
        self.assertEqual(self.state("grokbot", grokbot=reason)[:3], ("error", True, reason))
        with open(self.copy("grokbot"), "w", encoding="utf-8") as fh:
            fh.write("{")
        self.assertEqual(self.state("grokbot")[:2], ("error", True))
        self.assertEqual(self.state("grokbot", grokbot="bad")[:3], ("error", True, "bad"))

    def test_switched_off(self):
        off = {"PAIHUO_EXPERIMENTAL": "gemini"}
        for name in self.IDS:
            state = self.state(name, off)
            self.assertEqual(state[:3], ("disabled", False, self.DISABLED[2]))
            self.assertIn("PAIHUO_EXPERIMENTAL", state[3])
        self.enable(*self.IDS)
        for name in self.IDS:
            self.copy(name)
            self.assertEqual(self.state(name, off)[:3], self.DISABLED)
            self.assertEqual(self.state(name, {"PAIHUO_EXPERIMENTAL": name}), self.READY)

    def test_the_service_knows_better_than_the_terminal(self):
        """The variable may be set for only one of the two."""
        self.copy("grokbot")
        self.enable("grokbot")
        off = {"PAIHUO_EXPERIMENTAL": "0"}
        self.assertEqual(self.state("grokbot", off, grokbot="ok"), self.READY)
        said = "disabled by PAIHUO_EXPERIMENTAL"
        self.assertEqual(self.state("grokbot", grokbot=said)[:3], self.DISABLED)

    def test_a_list_that_cannot_be_read(self):
        """Nobody knows then whether they are installed, so nobody is told to do it."""
        with open(os.path.join(self.install_dir, "plugins.json"), "w", encoding="utf-8") as fh:
            fh.write("[{")
        rows = self.scan()
        self.assertEqual(rows["config:plugins.json"]["status"], "error")
        self.assertEqual(set(self.IDS.values()) & set(rows), set())

    def test_a_manifest_that_is_no_object_hides_no_other_target(self):
        self.enable("lab", "grokbot")
        self.copy("grokbot")
        folder = os.path.join(self.install_dir, "plugins", "lab")
        os.makedirs(folder)
        with open(os.path.join(folder, "plugin.json"), "w", encoding="utf-8") as fh:
            fh.write("[]")
        rows = self.scan()
        self.assertEqual(rows["plugin:lab"]["status"], "error")
        self.assertIn("cmd", rows["plugin:lab"]["detail"])
        self.assertEqual(rows["grokbot:desktop"]["status"], "ready")

    def test_a_plugin_of_somebody_else_says_its_tier_too(self):
        self.enable("lab", "echo")
        for name, tier in (("lab", "experimental"), ("echo", "standard")):
            with open(self.copy("grokbot"), encoding="utf-8") as fh:
                manifest = dict(json.load(fh), name=name, tier=tier)
            folder = os.path.join(self.install_dir, "plugins", name)
            os.makedirs(folder)
            with open(os.path.join(folder, "plugin.json"), "w", encoding="utf-8") as fh:
                json.dump(manifest, fh)
        for tier, ids in (("experimental", ["plugin:lab"]), ("standard", ["plugin:echo"])):
            done = self._run_cli("scan", "--dir", self.install_dir, "--tier", tier, "--json")
            rows = self._parse_single_json(done.stdout, "scan " + tier)["targets"]
            found = [row["id"] for row in rows if row["id"].startswith("plugin:")]
            self.assertEqual(found, ids)
            [row] = [row for row in rows if row["id"] in ids]
            self.assertEqual((row["status"], row["tier"]), ("ready", tier))
        off = self.scan({"PAIHUO_EXPERIMENTAL": "0"})
        self.assertEqual(off["plugin:lab"]["status"], "disabled")
        self.assertEqual(off["plugin:echo"]["status"], "ready")


class McpConfigTest(CliAgentUxBase):
    def test_human_mode_embeds_token_and_mask_hides_it(self):
        for client, alias in (("claude-code", "claude"), ("cursor", "cursor"), ("generic", "http")):
            res = self._run_cli("mcp-config", "--dir", self.install_dir, "--port", "9123", "--client", alias)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("http://127.0.0.1:9123/mcp", res.stdout)
            self.assertIn("Bearer " + self.key_secret, res.stdout)
            self.assertIn("Bearer Token", res.stderr)

            masked = self._run_cli("mcp-config", "--dir", self.install_dir, "--port", "9123", "--client", client, "--mask")
            self.assertEqual(masked.returncode, 0, masked.stdout + masked.stderr)
            self.assertIn("<PAIHUO_API_KEY>", masked.stdout)
            self.assertNotIn(self.key_secret, masked.stdout)

    def test_json_mode_safe_by_default_and_include_token_opt_in(self):
        res_safe = self._run_cli("mcp-config", "--dir", self.install_dir, "--port", "9124", "--json")
        self.assertEqual(res_safe.returncode, 0, res_safe.stdout + res_safe.stderr)
        safe_data = self._parse_single_json(res_safe.stdout, "mcp-config json safe")
        self.assertEqual(safe_data["command"], "mcp-config")
        self.assertFalse(safe_data["token_included"])
        self.assertNotIn(self.key_secret, res_safe.stdout)
        self.assertEqual(set(safe_data["clients"].keys()), {"claude-code", "cursor", "generic"})
        self.assertEqual(
            safe_data["clients"]["claude-code"]["config"]["mcpServers"]["paihuo"]["headers"]["Authorization"],
            "Bearer <PAIHUO_API_KEY>",
        )
        self.assertEqual(safe_data["mcp_url"], "http://127.0.0.1:9124/mcp")

        for flag in ("--include-token", "--raw"):
            res_raw = self._run_cli(
                "mcp-config", "--dir", self.install_dir, "--port", "9124",
                "--client", "claude", "--name", "local-paihuo", flag, "--json",
            )
            self.assertEqual(res_raw.returncode, 0, res_raw.stdout + res_raw.stderr)
            raw_data = self._parse_single_json(res_raw.stdout, "mcp-config " + flag)
            self.assertTrue(raw_data["token_included"])
            self.assertEqual(raw_data["client"], "claude-code")
            self.assertEqual(
                raw_data["config"]["mcpServers"]["local-paihuo"]["headers"]["Authorization"],
                "Bearer " + self.key_secret,
            )

    def test_missing_key_returns_exit_code_1(self):
        os.unlink(self.key_path)
        res = self._run_cli("mcp-config", "--dir", self.install_dir, "--json")
        self.assertEqual(res.returncode, 1)
        data = self._parse_single_json(res.stdout, "mcp-config missing key")
        self.assertEqual((data["ok"], data["code"], data["exit_code"]), (False, "key_missing", 1))


if __name__ == "__main__":
    unittest.main()
