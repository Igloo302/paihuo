"""Unit, mocked service-manager, and end-to-end tests for install.sh and paihuo_cli.py."""

from __future__ import annotations

import contextlib
import functools
import http.server
import io
import json
import os
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest import mock

import paihuo_cli
from tests.harness import ROOT, free_port


def _isolated_env(home_dir: str, extra: dict | None = None) -> dict:
    env = dict(os.environ)
    env["HOME"] = home_dir
    for var in (
        "PAIHUO_HOME",
        "PAIHUO_PORT",
        "PAIHUO_BIN_DIR",
        "PAIHUO_SERVICE_LABEL",
        "PAIHUO_SOURCE",
        "PAIHUO_TARBALL_URL",
        "PAIHUO_PYTHON",
        "PAIHUO_FOLDERS",
        "PAIHUO_KEEP_DAYS",
        "PAIHUO_EXPERIMENTAL",
        "GROKBOT_APP",
        "GEMINI_CHROME_BIN",
    ):
        env.pop(var, None)
    env["SHELL"] = "/bin/zsh"
    env["GROKBOT_APP"] = "/nonexistent"
    env["GEMINI_CHROME_BIN"] = "/nonexistent"
    env["DOUBAO_APP"] = "/nonexistent"
    env["DOUBAO_CDP_PORT"] = "1"
    env["PATH"] = os.path.join(home_dir, "empty-bin") + os.pathsep + env.get("PATH", "")
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    if extra:
        env.update(extra)
    return env


def _create_fake_cli(bin_dir: str, name: str) -> str:
    os.makedirs(bin_dir, exist_ok=True)
    path = os.path.join(bin_dir, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\necho ok\n")
    os.chmod(path, 0o755)
    return path


class UnitHelpersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-cli-unit-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_validate_port(self):
        self.assertEqual(paihuo_cli.validate_port("8977"), 8977)
        self.assertEqual(paihuo_cli.validate_port(1), 1)
        self.assertEqual(paihuo_cli.validate_port(65535), 65535)
        for bad in ("", "0", "-1", "65536", "abc", "89.7", "99999"):
            with self.assertRaises(paihuo_cli.CliError):
                paihuo_cli.validate_port(bad)

    def test_validate_label(self):
        self.assertEqual(paihuo_cli.validate_label("com.igloo.paihuo"), "com.igloo.paihuo")
        self.assertEqual(paihuo_cli.validate_label("paihuo_2-dev"), "paihuo_2-dev")
        for bad in ("", "../evil", "a/b", "a..b", "bad label", "x" * 65, ".hidden"):
            if bad == ".hidden":
                self.assertEqual(paihuo_cli.validate_label(bad), ".hidden")
                continue
            with self.assertRaises(paihuo_cli.CliError):
                paihuo_cli.validate_label(bad)

    def test_build_service_path_drops_relative_and_deduplicates(self):
        real_dir = os.path.join(self.tmp, "bin")
        os.makedirs(real_dir)
        raw = os.pathsep.join([".", "relative/dir", "", real_dir, real_dir])
        result = paihuo_cli.build_service_path(current_path=raw, home=self.tmp)
        parts = result.split(os.pathsep)
        self.assertEqual(parts.count(real_dir), 1)
        self.assertNotIn(".", parts)
        self.assertNotIn("relative/dir", parts)
        self.assertTrue(all(os.path.isabs(p) for p in parts))

    def test_detect_local_tools(self):
        fake_bin = os.path.join(self.tmp, "tools")
        _create_fake_cli(fake_bin, "codex")
        _create_fake_cli(fake_bin, "npx")
        island_dir = os.path.join(self.tmp, ".vibe-island", "bin")
        _create_fake_cli(island_dir, "island")
        tools = paihuo_cli.detect_local_tools(search_path=fake_bin, home=self.tmp)
        cli_names = [item["name"] for item in tools["clis"]]
        self.assertIn("codex", cli_names)
        self.assertIsNotNone(tools["npx"])
        self.assertIsNotNone(tools["island"])

    def test_a_missing_or_bad_example_only_means_no_new_entries(self):
        fake_bin = os.path.join(self.tmp, "tools")
        _create_fake_cli(fake_bin, "claude")
        path = os.path.join(self.tmp, "example.json")
        good = {"name": "claude", "cmd": "claude"}
        with mock.patch("paihuo_cli.CLI_EXAMPLE_PATH", path):
            for text, names in (
                (None, []),
                ("{", []),
                (json.dumps(["x", {"name": "x"}, {"cmd": "claude"}, good]), ["claude"]),
            ):
                if text is not None:
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(text)
                tools = paihuo_cli.detect_local_tools(search_path=fake_bin, home=self.tmp)
                self.assertEqual([item["name"] for item in tools["clis"]], names)
                self.assertEqual(bool(tools["examples_error"]), not names)
                with mock.patch.object(paihuo_cli, "detect_local_tools", lambda: tools):
                    said = io.StringIO()
                    with contextlib.redirect_stdout(said):
                        paihuo_cli.main(["doctor", "--dir", self.tmp, "--port", "1"])
                # The programs may well be there: nobody could look for them.
                self.assertEqual("示例配置不可用" in said.getvalue(), not names)
                self.assertNotIn("未检测到 claude", said.getvalue())

    def test_init_config_creates_preserves_and_refreshes(self):
        install_dir = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(install_dir, "examples"))
        with open(os.path.join(install_dir, "examples", "mock_acp.py"), "w", encoding="utf-8") as fh:
            fh.write("# mock\n")
        fake_bin = os.path.join(self.tmp, "tools")
        _create_fake_cli(fake_bin, "claude")

        with mock.patch("paihuo_cli.build_service_path", return_value=fake_bin):
            info = paihuo_cli.init_config(install_dir, python_bin="/usr/bin/python3", home=self.tmp)
        self.assertTrue(info["key_created"])
        key_path = os.path.join(install_dir, "api-key.txt")
        self.assertEqual(os.stat(key_path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.join(install_dir, "logs")).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(os.path.join(install_dir, "workspace")).st_mode & 0o777, 0o700)

        with open(key_path, encoding="utf-8") as fh:
            original_key = fh.read().strip()
        with open(os.path.join(install_dir, "acp-targets.json"), encoding="utf-8") as fh:
            acp = json.load(fh)
        self.assertEqual([item["name"] for item in acp], ["mock"])
        with open(os.path.join(install_dir, "cli-targets.json"), encoding="utf-8") as fh:
            clis = json.load(fh)
        # Complete, with the fields that let it go on with a conversation.
        self.assertEqual(clis, [item for item in self.examples() if item["name"] == "claude"])
        self.assertIn("resume", clis[0])
        for empty_name in ("a2a-targets.json", "nodes.json", "plugins.json"):
            with open(os.path.join(install_dir, empty_name), encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), [])

        # Customize cli-targets.json (an entry from before "resume") and install another CLI.
        clis = [{"name": "claude", "cmd": "claude", "args": ["-p", "--custom", "{prompt}"], "extract": "last-line"}]
        with open(os.path.join(install_dir, "cli-targets.json"), "w", encoding="utf-8") as fh:
            json.dump(clis, fh)
        _create_fake_cli(fake_bin, "grok")

        # Re-init without refresh leaves existing files untouched.
        with mock.patch("paihuo_cli.build_service_path", return_value=fake_bin):
            info2 = paihuo_cli.init_config(install_dir, python_bin="/usr/bin/python3", refresh=False, home=self.tmp)
        self.assertFalse(info2["key_created"])
        with open(key_path, encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), original_key)
        with open(os.path.join(install_dir, "cli-targets.json"), encoding="utf-8") as fh:
            self.assertEqual([item["name"] for item in json.load(fh)], ["claude"])

        # Refresh appends newly detected CLI without overwriting existing entry.
        with mock.patch("paihuo_cli.build_service_path", return_value=fake_bin):
            info3 = paihuo_cli.init_config(install_dir, python_bin="/usr/bin/python3", refresh=True, home=self.tmp)
        self.assertEqual(info3["added_clis"], ["grok"])
        with open(os.path.join(install_dir, "cli-targets.json"), encoding="utf-8") as fh:
            refreshed = json.load(fh)
        self.assertEqual([item["name"] for item in refreshed], ["claude", "grok"])
        self.assertEqual(refreshed[0], clis[0])

    def examples(self):
        with open(os.path.join(ROOT, "cli-targets.example.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_init_config_reports_broken_json_and_empty_key(self):
        install_dir = os.path.join(self.tmp, "bad")
        os.makedirs(install_dir)
        with open(os.path.join(install_dir, "api-key.txt"), "w", encoding="utf-8") as fh:
            fh.write("   \n")
        with self.assertRaises(paihuo_cli.CliError) as ctx:
            paihuo_cli.init_config(install_dir, home=self.tmp)
        self.assertIn("空", ctx.exception.message)

        with open(os.path.join(install_dir, "api-key.txt"), "w", encoding="utf-8") as fh:
            fh.write("valid-test-key\n")
        bad_cfg = os.path.join(install_dir, "cli-targets.json")
        with open(bad_cfg, "w", encoding="utf-8") as fh:
            fh.write("[\n  broken\n")
        with self.assertRaises(paihuo_cli.CliError) as ctx2:
            paihuo_cli.init_config(install_dir, home=self.tmp)
        self.assertIn(bad_cfg, ctx2.exception.message)
        self.assertIn("第 2 行", ctx2.exception.message)

    def test_render_launchd_and_systemd_no_secrets_and_conflict_detection(self):
        install_a = os.path.join(self.tmp, "a")
        install_b = os.path.join(self.tmp, "b")
        os.makedirs(install_a)
        os.makedirs(install_b)
        fake_key = "SUPER_SECRET_DO_NOT_LEAK"

        plist_bytes = paihuo_cli.render_launchd_plist(
            "com.igloo.test", install_a, "/usr/bin/python3", 9123, "/usr/bin:/bin", self.tmp
        )
        parsed = plistlib.loads(plist_bytes)
        self.assertEqual(parsed["Label"], "com.igloo.test")
        self.assertEqual(parsed["WorkingDirectory"], install_a)
        self.assertEqual(parsed["EnvironmentVariables"]["PAIHUO_PORT"], "9123")
        self.assertNotIn(fake_key, plist_bytes.decode("utf-8"))
        self.assertNotIn("API_KEY", plist_bytes.decode("utf-8"))

        plist_file = os.path.join(self.tmp, "com.igloo.test.plist")
        with open(plist_file, "wb") as fh:
            fh.write(plist_bytes)
        paihuo_cli.check_launchd_conflict(plist_file, install_a)
        with self.assertRaises(paihuo_cli.CliError):
            paihuo_cli.check_launchd_conflict(plist_file, install_b)

        unit_dir = os.path.join(self.tmp, "dir%with space")
        unit_text = paihuo_cli.render_systemd_unit(
            "paihuo-test", unit_dir, "/usr/bin/python3", 9124, "/usr/bin:/bin"
        )
        self.assertIn("KillMode=mixed", unit_text)
        self.assertIn("Restart=always", unit_text)
        self.assertIn("PAIHUO_PORT=9124", unit_text)
        self.assertIn("dir%%with space", unit_text)
        self.assertNotIn(fake_key, unit_text)

        unit_file = os.path.join(self.tmp, "paihuo-test.service")
        with open(unit_file, "w", encoding="utf-8") as fh:
            fh.write(unit_text)
        paihuo_cli.check_systemd_conflict(unit_file, unit_dir)
        with self.assertRaises(paihuo_cli.CliError):
            paihuo_cli.check_systemd_conflict(unit_file, install_b)

    def test_shell_rc_add_idempotent_and_remove(self):
        rc_path = os.path.join(self.tmp, ".zshrc")
        with open(rc_path, "w", encoding="utf-8") as fh:
            fh.write("export FOO=bar\n")
        bin_dir = os.path.join(self.tmp, ".local", "bin")

        res1 = paihuo_cli.ensure_bin_in_shell_rc(
            bin_dir, home=self.tmp, current_path="/usr/bin:/bin", shell_env="/bin/zsh"
        )
        self.assertTrue(res1["updated"])
        res2 = paihuo_cli.ensure_bin_in_shell_rc(
            bin_dir, home=self.tmp, current_path="/usr/bin:/bin", shell_env="/bin/zsh"
        )
        self.assertFalse(res2["updated"])
        with open(rc_path, encoding="utf-8") as fh:
            content = fh.read()
        self.assertEqual(content.count(paihuo_cli.PATH_BLOCK_START), 1)
        self.assertIn("export FOO=bar", content)

        cleaned = paihuo_cli.remove_shell_rc_block(home=self.tmp)
        self.assertEqual(cleaned, [rc_path])
        with open(rc_path, encoding="utf-8") as fh:
            after = fh.read()
        self.assertNotIn(paihuo_cli.PATH_BLOCK_START, after)
        self.assertIn("export FOO=bar", after)

    def test_diagnose_stderr_translations(self):
        cases = (
            ("cannot listen on 127.0.0.1:8977: Address already in use", "已被其他程序占用"),
            ("another paihuo is already running in /tmp/x", "已经有一个 paihuo"),
            ("PAIHUO_FOLDERS must list existing folders", "PAIHUO_FOLDERS"),
            ("PAIHUO_KEEP_DAYS must be a whole number", "PAIHUO_KEEP_DAYS"),
            ("PAIHUO_PORT must be a number from 1 to 65535", "PAIHUO_PORT"),
            ("api-key.txt is empty", "为空"),
        )
        for line, expected in cases:
            msg, hints, tail = paihuo_cli.diagnose_stderr(self.tmp, 9001, extra_lines=[line])
            self.assertIn(expected, msg, line)
            self.assertTrue(hints)
            self.assertEqual(tail, [line])

    def test_the_summary_names_the_state_of_island(self):
        def summary(state, **targets):
            return paihuo_cli._format_target_summary({"island": state, "targets": targets})

        for state, words in (
            ("missing", "未安装 Vibe Island"),
            ("error", "Vibe Island 响应异常"),
            ("not_running", "Vibe Island 没有打开，打开它就能用；其他目标不受影响"),
        ):
            text = summary(state, island=None, acp=2)
            self.assertTrue(text.startswith("ACP:2（"), text)
            self.assertIn(words, text)
        self.assertEqual(summary("ok", island=3, acp=2), "Island:3、ACP:2")
        self.assertIn("Vibe Island 没有打开", summary("not_running", island=None, acp=0))
        self.assertIn("Vibe Island 响应异常", summary("error", island=None, acp=0))
        self.assertNotIn("Vibe Island", summary("missing", island=None, acp=0))

    def test_the_names_of_the_targets_do_not_hide_a_closed_island(self):
        for state, words in (("not_running", "没有打开"), ("error", "响应异常"), ("ok", ""), ("missing", "")):
            line = paihuo_cli._format_target_ids_line(["cli:a", "acp:b"], {"island": state})
            self.assertTrue(line.startswith("cli:a、acp:b"), line)
            self.assertEqual("Vibe Island" in line, bool(words), line)
            self.assertIn(words, line)

    def island_does_not_answer(self, key_status=405, island="not_running"):
        """A paihuo whose Vibe Island lets every question wait."""
        health = {"status": "ok", "island": island, "targets": {"acp": 1}}

        def answer(port, path, key=None, timeout=2.0):
            if path == "/health":  # 5 seconds for Vibe Island, and 2 for ps before and after.
                return (200, health) if timeout > 9 else (None, None)
            if key_status == 401 or path == "/mcp":
                return key_status, {}
            return None, None  # /targets: after a minute.

        for patch in (
            mock.patch.object(paihuo_cli, "http_get_json", answer),
            mock.patch.object(paihuo_cli, "is_lock_held", lambda _dir: True),
            mock.patch.dict(os.environ, HOME=self.tmp),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        with open(os.path.join(self.tmp, "api-key.txt"), "w") as fh:
            fh.write("k\n")
        return health

    def test_an_island_that_does_not_answer_is_no_reason_to_look_dead(self):
        health = self.island_does_not_answer()
        self.assertEqual(paihuo_cli.wait_until_healthy(self.tmp, 1)[0], health)
        for command in ("status", "doctor"):
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                paihuo_cli.main([command, "--dir", self.tmp, "--port", "1"])
            self.assertIn("ACP:1（Vibe Island 没有打开", said.getvalue())
            self.assertNotIn("健康检查未通过", said.getvalue())

    def doctor(self):
        """What it says about the service, and whether it finds a problem there."""
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            paihuo_cli.main(["doctor", "--dir", self.tmp, "--port", "1"])
        lines = said.getvalue().splitlines()
        start = next(n for n, line in enumerate(lines) if "服务运行正常" in line)
        end = next(n for n, line in enumerate(lines) if "本机可用命令行" in line or "未检测到 claude" in line)
        about = "\n".join(lines[start:end])
        return about, "[X]" in about

    def test_doctor_does_not_say_that_targets_has_answered(self):
        for island, problem in (("not_running", False), ("ok", False), ("error", True)):
            self.island_does_not_answer(island=island)
            about, failed = self.doctor()
            self.assertNotIn("/targets 鉴权均通过", about)
            self.assertIn("/targets 没有马上回答", about)
            self.assertEqual(failed, problem, about)
        self.assertIn("退出 Vibe Island 再打开", about)
        with mock.patch.object(paihuo_cli, "_ask_targets", lambda *_args: (200, {})):
            about, failed = self.doctor()
        self.assertIn("/health 与 /targets 鉴权均通过", about)
        self.assertNotIn("没有马上回答", about)
        self.assertFalse(failed)

    def test_the_paihuo_of_another_folder_is_known_then(self):
        self.island_does_not_answer()
        for name, value in (
            ("port_listening", True),
            ("is_lock_held", False),
            ("describe_port_holder", ""),
        ):
            patch = mock.patch.object(paihuo_cli, name, lambda *_args, value=value: value)
            patch.start()
            self.addCleanup(patch.stop)
        with self.assertRaisesRegex(paihuo_cli.CliError, "另一个目录的 paihuo"):
            paihuo_cli.check_port_available_for_start(self.tmp, 1)

    def test_a_wrong_key_is_still_found_then(self):
        self.island_does_not_answer(key_status=401)
        self.assertFalse(paihuo_cli._probe_owned_service(self.tmp, 1)["owned"])
        with self.assertRaisesRegex(paihuo_cli.CliError, "密钥不匹配"):
            paihuo_cli.wait_until_healthy(self.tmp, 1)

    def test_http_get_json_ignores_unreachable_proxy(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')

            def log_message(self, format, *args):
                return

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        bad_proxy = {
            "http_proxy": "http://127.0.0.1:1",
            "HTTP_PROXY": "http://127.0.0.1:1",
            "ALL_PROXY": "http://127.0.0.1:1",
        }
        with mock.patch.dict(os.environ, bad_proxy):
            status, data = paihuo_cli.http_get_json(port, "/health")
        self.assertEqual(status, 200)
        self.assertEqual(data, {"status": "ok"})


class MockedServiceManagersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-cli-svc-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.install_dir = os.path.join(self.tmp, "paihuo")
        os.makedirs(self.install_dir)
        with open(os.path.join(self.install_dir, "paihuo.py"), "w", encoding="utf-8") as fh:
            fh.write("# stub\n")

    def test_launchd_start_rollback_on_health_failure(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("paihuo_cli.choose_service_mode", return_value=("launchd", None)), \
             mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.port_listening", return_value=False), \
             mock.patch("paihuo_cli.subprocess.run", side_effect=fake_run), \
             mock.patch("paihuo_cli.wait_until_healthy", side_effect=paihuo_cli.CliError("health failed")):
            with self.assertRaises(paihuo_cli.CliError):
                paihuo_cli._start_and_verify(
                    self.install_dir, 9125, "com.igloo.test", sys.executable, None, no_service=False
                )

        verbs = [c[1] for c in calls if c[0] == "launchctl"]
        self.assertIn("bootstrap", verbs)
        self.assertGreaterEqual(verbs.count("bootout"), 2)  # pre-unload + rollback
        plist_path = paihuo_cli.launchd_plist_path("com.igloo.test", home=self.tmp)
        self.assertFalse(os.path.exists(plist_path))
        self.assertFalse(os.path.exists(paihuo_cli.service_meta_path(self.install_dir)))

    def test_systemd_start_rollback_on_health_failure_and_uninstall(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("paihuo_cli.choose_service_mode", return_value=("systemd", None)), \
             mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.port_listening", return_value=False), \
             mock.patch("paihuo_cli.subprocess.run", side_effect=fake_run), \
             mock.patch("paihuo_cli.wait_until_healthy", side_effect=paihuo_cli.CliError("health failed")):
            with self.assertRaises(paihuo_cli.CliError):
                paihuo_cli._start_and_verify(
                    self.install_dir, 9126, "paihuo-test", sys.executable, None, no_service=False
                )

        self.assertTrue(any(c[:4] == ["systemctl", "--user", "enable", "--now"] for c in calls))
        self.assertTrue(any(c[:4] == ["systemctl", "--user", "disable", "--now"] for c in calls))
        unit_path = paihuo_cli.systemd_unit_path("paihuo-test", home=self.tmp)
        self.assertFalse(os.path.exists(unit_path))

        # Test remove_systemd removes existing unit file owned by this install_dir.
        os.makedirs(os.path.dirname(unit_path), exist_ok=True)
        with open(unit_path, "w", encoding="utf-8") as fh:
            fh.write("[Service]\nWorkingDirectory=%s\n" % self.install_dir)
        with mock.patch("paihuo_cli.subprocess.run", side_effect=fake_run):
            self.assertTrue(paihuo_cli.remove_systemd(self.install_dir, "paihuo-test", home=self.tmp))
        self.assertFalse(os.path.exists(unit_path))

    def test_stop_and_remove_refuse_service_owned_by_other_dir(self):
        other_dir = os.path.join(self.tmp, "other-install")
        os.makedirs(other_dir)
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        # Foreign launchd plist must not be stopped or deleted.
        plist_path = paihuo_cli.launchd_plist_path("com.igloo.other", home=self.tmp)
        os.makedirs(os.path.dirname(plist_path), exist_ok=True)
        with open(plist_path, "wb") as fh:
            fh.write(
                paihuo_cli.render_launchd_plist(
                    "com.igloo.other", other_dir, sys.executable, 9127, "/usr/bin:/bin", self.tmp
                )
            )
        with mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.platform.system", return_value="Darwin"), \
             mock.patch("paihuo_cli.shutil.which", return_value="/bin/launchctl"), \
             mock.patch("paihuo_cli.subprocess.run", side_effect=fake_run):
            self.assertFalse(paihuo_cli.stop_launchd(self.install_dir, "com.igloo.other", home=self.tmp))
            self.assertFalse(paihuo_cli.remove_launchd(self.install_dir, "com.igloo.other", home=self.tmp))
            self.assertEqual(paihuo_cli._stop_current(self.install_dir, explicit_label="com.igloo.other"), [])
        self.assertTrue(os.path.isfile(plist_path))
        self.assertEqual(calls, [])

        # Foreign systemd unit must not be stopped or deleted.
        unit_path = paihuo_cli.systemd_unit_path("paihuo-other", home=self.tmp)
        os.makedirs(os.path.dirname(unit_path), exist_ok=True)
        with open(unit_path, "w", encoding="utf-8") as fh:
            fh.write(paihuo_cli.render_systemd_unit("paihuo-other", other_dir, sys.executable, 9128, "/usr/bin:/bin"))
        with mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.platform.system", return_value="Linux"), \
             mock.patch("paihuo_cli.shutil.which", return_value="/usr/bin/systemctl"), \
             mock.patch("paihuo_cli.subprocess.run", side_effect=fake_run):
            self.assertFalse(paihuo_cli.stop_systemd(self.install_dir, "paihuo-other", home=self.tmp))
            self.assertFalse(paihuo_cli.remove_systemd(self.install_dir, "paihuo-other", home=self.tmp))
            self.assertEqual(paihuo_cli._stop_current(self.install_dir, explicit_label="paihuo-other"), [])
        self.assertTrue(os.path.isfile(unit_path))
        self.assertEqual(calls, [])

    def test_rollback_restores_existing_plist_and_unit_and_kills_unlocked_proc(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        # Existing launchd plist is restored & re-bootstrapped on failed health check.
        plist_path = paihuo_cli.launchd_plist_path("com.igloo.upgrade", home=self.tmp)
        os.makedirs(os.path.dirname(plist_path), exist_ok=True)
        old_plist = paihuo_cli.render_launchd_plist(
            "com.igloo.upgrade", self.install_dir, sys.executable, 9130, "/usr/bin:/bin", self.tmp
        )
        with open(plist_path, "wb") as fh:
            fh.write(old_plist)
        with mock.patch("paihuo_cli.choose_service_mode", return_value=("launchd", None)), \
             mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.port_listening", return_value=False), \
             mock.patch("paihuo_cli.subprocess.run", side_effect=fake_run), \
             mock.patch("paihuo_cli.wait_until_healthy", side_effect=paihuo_cli.CliError("health failed")):
            with self.assertRaises(paihuo_cli.CliError):
                paihuo_cli._start_and_verify(
                    self.install_dir, 9131, "com.igloo.upgrade", sys.executable, None, no_service=False
                )
        with open(plist_path, "rb") as fh:
            self.assertEqual(fh.read(), old_plist)
        self.assertGreaterEqual(sum(1 for c in calls if c[:2] == ["launchctl", "bootstrap"]), 2)

        # Existing systemd unit is restored & re-enabled on failed health check.
        calls.clear()
        unit_path = paihuo_cli.systemd_unit_path("paihuo-upgrade", home=self.tmp)
        os.makedirs(os.path.dirname(unit_path), exist_ok=True)
        old_unit = paihuo_cli.render_systemd_unit(
            "paihuo-upgrade", self.install_dir, sys.executable, 9132, "/usr/bin:/bin"
        )
        with open(unit_path, "w", encoding="utf-8") as fh:
            fh.write(old_unit)
        with mock.patch("paihuo_cli.choose_service_mode", return_value=("systemd", None)), \
             mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.port_listening", return_value=False), \
             mock.patch("paihuo_cli.subprocess.run", side_effect=fake_run), \
             mock.patch("paihuo_cli.wait_until_healthy", side_effect=paihuo_cli.CliError("health failed")):
            with self.assertRaises(paihuo_cli.CliError):
                paihuo_cli._start_and_verify(
                    self.install_dir, 9133, "paihuo-upgrade", sys.executable, None, no_service=False
                )
        with open(unit_path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), old_unit)
        self.assertGreaterEqual(sum(1 for c in calls if c[:4] == ["systemctl", "--user", "enable", "--now"]), 1)
        self.assertTrue(any(c[:3] == ["systemctl", "--user", "restart"] for c in calls))

        # Background rollback kills freshly spawned proc even before paihuo.lock exists.
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        paihuo_cli.stop_background(self.install_dir, timeout=2.0, proc=proc)
        self.assertIsNotNone(proc.poll())

    def test_concurrent_is_lock_held_and_purge_and_wrapper_guards(self):
        lock_path = os.path.join(self.install_dir, "paihuo.lock")
        with open(lock_path, "w", encoding="utf-8"):
            pass
        if os.name != "nt":
            import fcntl

            # Shared probe must not block another shared probe on an unlocked file.
            fd = os.open(lock_path, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                self.assertFalse(paihuo_cli.is_lock_held(self.install_dir))
            finally:
                os.close(fd)

        # Non-paihuo dir and symlink are rejected by _is_safe_to_purge.
        non_paihuo = os.path.join(self.tmp, "random-dir")
        os.makedirs(non_paihuo)
        self.assertFalse(paihuo_cli._is_safe_to_purge(non_paihuo))
        link_dir = os.path.join(self.tmp, "link-dir")
        os.symlink(self.install_dir, link_dir)
        self.assertFalse(paihuo_cli._is_safe_to_purge(link_dir))

        # Secondary uninstall leaves primary wrapper and rc block untouched.
        primary_dir = os.path.join(self.tmp, "primary")
        os.makedirs(primary_dir)
        bin_dir = os.path.join(self.tmp, "bin")
        wrapper = paihuo_cli.install_cli_wrapper(primary_dir, bin_dir, sys.executable)
        rc_path = os.path.join(self.tmp, ".zshrc")
        with open(rc_path, "w", encoding="utf-8") as fh:
            fh.write("%s\nexport PATH=\"%s:$PATH\"\n%s\n" % (paihuo_cli.PATH_BLOCK_START, bin_dir, paihuo_cli.PATH_BLOCK_END))
        with mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.default_bin_dir", return_value=bin_dir):
            ns = paihuo_cli.build_parser().parse_args(["uninstall", "--dir", self.install_dir])
            self.assertEqual(paihuo_cli.cmd_uninstall(ns), 0)
        self.assertTrue(os.path.isfile(wrapper))
        with open(rc_path, encoding="utf-8") as fh:
            self.assertIn(paihuo_cli.PATH_BLOCK_START, fh.read())

    def test_linux_falls_back_to_background_without_systemd_user(self):
        failed = subprocess.CompletedProcess(["systemctl"], 1, "", "Failed to connect to bus")
        with mock.patch("paihuo_cli.shutil.which", return_value="/usr/bin/systemctl"), \
             mock.patch("paihuo_cli.subprocess.run", return_value=failed):
            mode, note = paihuo_cli.choose_service_mode(no_service=False, platform_name="Linux")
        self.assertEqual(mode, "background")
        self.assertIn("systemd", note or "")


class InstallerEndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-cli-e2e-"))
        self.home = os.path.join(self.tmp, "home")
        self.install_dir = os.path.join(self.home, ".paihuo")
        self.bin_dir = os.path.join(self.home, ".local", "bin")
        os.makedirs(self.home)
        self.addCleanup(self._cleanup_dirs)

    def _cleanup_dirs(self):
        wrapper = os.path.join(self.bin_dir, "paihuo")
        if os.path.isfile(wrapper):
            subprocess.run(
                [wrapper, "stop", "--dir", self.install_dir],
                env=_isolated_env(self.home),
                capture_output=True,
                timeout=20,
            )
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_wrapper(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        wrapper = os.path.join(self.bin_dir, "paihuo")
        return subprocess.run(
            [wrapper] + list(args),
            env=env or _isolated_env(self.home),
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_full_local_install_lifecycle_and_idempotency(self):
        port = free_port()
        env = _isolated_env(self.home)
        install_sh = os.path.join(ROOT, "install.sh")

        done = subprocess.run(
            [
                "bash",
                install_sh,
                "--no-service",
                "--dir",
                self.install_dir,
                "--bin-dir",
                self.bin_dir,
                "--port",
                str(port),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(done.returncode, 0, done.stdout + "\n" + done.stderr)
        self.assertIn("paihuo 已安装并成功启动", done.stdout)
        self.assertTrue(os.path.isfile(os.path.join(self.install_dir, "paihuo.py")))
        for plugin in ("grokbot_desktop.py", "gemini_web.py", "gemini_web_images.py", "doubao_desktop.py", "experimental"):
            self.assertFalse(os.path.exists(os.path.join(self.install_dir, plugin)), plugin)
        self.assertEqual(os.stat(os.path.join(self.install_dir, "api-key.txt")).st_mode & 0o777, 0o600)

        # Wrapper status & doctor succeed.
        st = self._run_wrapper("status", "--dir", self.install_dir, env=env)
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        doc = self._run_wrapper("doctor", "--dir", self.install_dir, env=env)
        self.assertEqual(doc.returncode, 0, doc.stdout + doc.stderr)

        # Key command masks secret by default, --raw matches api-key.txt.
        with open(os.path.join(self.install_dir, "api-key.txt"), encoding="utf-8") as fh:
            real_key = fh.read().strip()
        key_masked = self._run_wrapper("key", "--dir", self.install_dir, env=env)
        self.assertEqual(key_masked.returncode, 0, key_masked.stderr)
        self.assertNotIn(real_key, key_masked.stdout)
        key_raw = self._run_wrapper("key", "--dir", self.install_dir, "--raw", env=env)
        self.assertEqual(key_raw.returncode, 0, key_raw.stderr)
        self.assertEqual(key_raw.stdout.strip(), real_key)

        # Re-run install.sh without --port preserves custom port, api-key.txt,
        # custom cli-targets.json, and restarts the running process.
        old_pid = paihuo_cli.read_pid_file(self.install_dir)
        self.assertIsNotNone(old_pid)
        custom_cli = [{"name": "mycli", "cmd": "echo", "args": ["{prompt}"], "extract": "last-line"}]
        cli_path = os.path.join(self.install_dir, "cli-targets.json")
        with open(cli_path, "w", encoding="utf-8") as fh:
            json.dump(custom_cli, fh)
        done2 = subprocess.run(
            [
                "bash",
                install_sh,
                "--no-service",
                "--dir",
                self.install_dir,
                "--bin-dir",
                self.bin_dir,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(done2.returncode, 0, done2.stdout + "\n" + done2.stderr)
        self.assertIn("http://127.0.0.1:%d" % port, done2.stdout)
        self.assertIn("正在重启", done2.stdout)
        new_pid = paihuo_cli.read_pid_file(self.install_dir)
        self.assertIsNotNone(new_pid)
        self.assertNotEqual(new_pid, old_pid)
        with open(os.path.join(self.install_dir, "api-key.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), real_key)
        with open(cli_path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), custom_cli)

        # Restart and stop.
        rst = self._run_wrapper("restart", "--dir", self.install_dir, "--no-service", env=env)
        self.assertEqual(rst.returncode, 0, rst.stdout + rst.stderr)
        stp = self._run_wrapper("stop", "--dir", self.install_dir, env=env)
        self.assertEqual(stp.returncode, 0, stp.stdout + stp.stderr)
        self.assertFalse(paihuo_cli.is_lock_held(self.install_dir))
        self.assertFalse(paihuo_cli.port_listening(port))

        # Uninstall without --purge keeps data directory and cleans rc block.
        un = self._run_wrapper("uninstall", "--dir", self.install_dir, "--bin-dir", self.bin_dir, env=env)
        self.assertEqual(un.returncode, 0, un.stdout + un.stderr)
        self.assertTrue(os.path.isdir(self.install_dir))
        self.assertFalse(os.path.exists(os.path.join(self.bin_dir, "paihuo")))
        zshrc = os.path.join(self.home, ".zshrc")
        if os.path.exists(zshrc):
            with open(zshrc, encoding="utf-8") as fh:
                self.assertNotIn(paihuo_cli.PATH_BLOCK_START, fh.read())

        # Re-run setup --no-start then uninstall --purge removes data dir.
        subprocess.run(
            [
                sys.executable,
                os.path.join(self.install_dir, "paihuo_cli.py"),
                "setup",
                "--dir",
                self.install_dir,
                "--bin-dir",
                self.bin_dir,
                "--no-start",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        purged = self._run_wrapper(
            "uninstall", "--dir", self.install_dir, "--bin-dir", self.bin_dir, "--purge", env=env
        )
        self.assertEqual(purged.returncode, 0, purged.stdout + purged.stderr)
        self.assertFalse(os.path.exists(self.install_dir))

    def test_simulated_curl_pipe_bash_tarball_install(self):
        serve_dir = os.path.join(self.tmp, "serve")
        os.makedirs(serve_dir)
        tar_path = os.path.join(serve_dir, "paihuo.tar.gz")
        with tarfile.open(tar_path, "w:gz") as tf:
            for name in os.listdir(ROOT):
                if name.endswith(".py") or name.endswith(".example.json") or name in (
                    "install.sh",
                    "AGENTS.md",
                    "README.md",
                    "LICENSE",
                    "examples",
                    "skills",
                ):
                    tf.add(os.path.join(ROOT, name), arcname="paihuo-main/" + name)

        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, format, *args):
                return

        handler = functools.partial(QuietHandler, directory=serve_dir)
        httpd = http.server.HTTPServer(("127.0.0.1", 0), handler)
        http_port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        port = free_port()
        with open(os.path.join(ROOT, "install.sh"), "rb") as fh:
            script_bytes = fh.read()

        env = _isolated_env(
            self.home,
            {
                "PAIHUO_TARBALL_URL": "http://127.0.0.1:%d/paihuo.tar.gz" % http_port,
                "PAIHUO_HOME": self.install_dir,
                "PAIHUO_BIN_DIR": self.bin_dir,
                "PAIHUO_PORT": str(port),
            },
        )
        done = subprocess.run(
            ["bash", "-s", "--", "--no-service", "--no-path-edit"],
            input=script_bytes,
            env=env,
            capture_output=True,
            timeout=45,
        )
        out = done.stdout.decode("utf-8", "replace")
        err = done.stderr.decode("utf-8", "replace")
        self.assertEqual(done.returncode, 0, out + "\n" + err)
        self.assertIn("paihuo 已安装并成功启动", out)
        self.assertEqual(self._run_wrapper("status", "--dir", self.install_dir, env=env).returncode, 0)
        self.assertEqual(self._run_wrapper("stop", "--dir", self.install_dir, env=env).returncode, 0)

    def test_port_conflict_against_another_real_paihuo(self):
        port = free_port()
        dir_a = os.path.join(self.tmp, "dir-a")
        dir_b = os.path.join(self.tmp, "dir-b")
        env = _isolated_env(self.home)
        install_sh = os.path.join(ROOT, "install.sh")

        ok_a = subprocess.run(
            ["bash", install_sh, "--no-service", "--no-path-edit", "--dir", dir_a, "--bin-dir", self.bin_dir, "--port", str(port)],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(ok_a.returncode, 0, ok_a.stdout + ok_a.stderr)
        self.addCleanup(
            lambda: subprocess.run(
                [sys.executable, os.path.join(dir_a, "paihuo_cli.py"), "stop", "--dir", dir_a],
                env=env,
                capture_output=True,
                timeout=20,
            )
        )

        bad_b = subprocess.run(
            ["bash", install_sh, "--no-service", "--no-path-edit", "--dir", dir_b, "--bin-dir", self.bin_dir, "--port", str(port)],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertNotEqual(bad_b.returncode, 0)
        self.assertIn("--port", bad_b.stderr)
        self.assertIn("另一个目录", bad_b.stderr)
        # First instance remains healthy.
        status_a = subprocess.run(
            [sys.executable, os.path.join(dir_a, "paihuo_cli.py"), "status", "--dir", dir_a],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(status_a.returncode, 0, status_a.stdout + status_a.stderr)

        # Plain non-paihuo TCP listener is also detected and left untouched.
        raw_sock = socket.socket()
        raw_sock.bind(("127.0.0.1", 0))
        raw_sock.listen(16)
        raw_port = raw_sock.getsockname()[1]

        def _accept_and_close():
            while True:
                try:
                    conn, _ = raw_sock.accept()
                except OSError:
                    break
                conn.close()

        acceptor = threading.Thread(target=_accept_and_close, daemon=True)
        acceptor.start()
        self.addCleanup(raw_sock.close)
        dir_c = os.path.join(self.tmp, "dir-c")
        bad_c = subprocess.run(
            ["bash", install_sh, "--no-service", "--no-path-edit", "--dir", dir_c, "--bin-dir", self.bin_dir, "--port", str(raw_port)],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertNotEqual(bad_c.returncode, 0)
        self.assertIn("已被其他程序占用", bad_c.stderr)
        self.assertIn("--port", bad_c.stderr)

        # doctor reports the raw listening socket as port occupied, not "not running".
        doc_c = subprocess.run(
            [sys.executable, os.path.join(dir_c, "paihuo_cli.py"), "doctor", "--dir", dir_c, "--port", str(raw_port)],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertNotEqual(doc_c.returncode, 0)
        self.assertIn("已被其他程序占用", doc_c.stdout)
        self.assertNotIn("服务当前未运行", doc_c.stdout)

    def test_install_sh_error_paths(self):
        install_sh = os.path.join(ROOT, "install.sh")
        env = _isolated_env(self.home)

        # Invalid port.
        r1 = subprocess.run(
            ["bash", install_sh, "--port", "99999", "--dir", self.install_dir],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("超出范围", r1.stderr)

        # Fake old Python (< 3.9).
        old_py = os.path.join(self.tmp, "old-python")
        with open(old_py, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nif [ \"$1\" = \"-c\" ]; then\n  case \"$2\" in *SystemExit*) exit 1;; *) echo 3.8.10;; esac\nfi\n")
        os.chmod(old_py, 0o755)
        r2 = subprocess.run(
            ["bash", install_sh, "--dir", self.install_dir],
            env=_isolated_env(self.home, {"PAIHUO_PYTHON": old_py}),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("3.9", r2.stderr)

        # Symlinked --dir pointing to the same physical checkout must not delete examples/skills/docs.
        src_copy = os.path.join(self.tmp, "src-checkout")
        os.makedirs(os.path.join(src_copy, "examples"))
        with open(os.path.join(src_copy, "paihuo.py"), "w", encoding="utf-8") as fh:
            fh.write("# stub\n")
        with open(os.path.join(src_copy, "paihuo_cli.py"), "w", encoding="utf-8") as fh:
            fh.write("raise SystemExit(0)\n")
        with open(os.path.join(src_copy, "examples", "keep.txt"), "w", encoding="utf-8") as fh:
            fh.write("keep\n")
        src_link = os.path.join(self.tmp, "src-link")
        os.symlink(src_copy, src_link)
        r4 = subprocess.run(
            ["bash", install_sh, "--from", src_copy, "--dir", src_link, "--no-start", "--no-path-edit"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(r4.returncode, 0, r4.stdout + r4.stderr)
        self.assertTrue(os.path.isfile(os.path.join(src_copy, "examples", "keep.txt")))

        # Unreachable tarball URL.
        dead_port = free_port()
        r3 = subprocess.run(
            ["bash", install_sh, "--dir", self.install_dir],
            env=_isolated_env(self.home, {"PAIHUO_TARBALL_URL": "http://127.0.0.1:%d/missing.tar.gz" % dead_port}),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("下载安装包失败", r3.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.install_dir, "paihuo.py")))


class MovedTargetsTest(unittest.TestCase):
    """grokbot:desktop, gemini:web and doubao:desktop were installed with paihuo once."""

    MODULES = ("grokbot_desktop.py", "gemini_web.py", "gemini_web_images.py", "doubao_desktop.py")
    # What belongs to the user, also what these targets have left behind.
    KEPT = {
        "doubao-profile/Default/Cookies": "a login",
        "chrome-profile/Default/Cookies": "another login",
        "plugins/grokbot/plugin.json": "{}",
        "plugins.json": '[{"name": "grokbot", "permission": "work"}]',
        "registry.json": '{"runs": {}, "sessions": {}}',
        "logs/acp-grokbot-1.md": "an old answer",
        "logs/images/gemini-1/gemini-1.png": "an old picture",
    }

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-install-moved-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.install_dir = os.path.join(self.tmp, "paihuo")
        for name, text in self.KEPT.items():
            self.write(self.install_dir, name, text)

    def write(self, folder, name, text):
        path = os.path.join(folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def add_old_modules(self, folder):
        for name in self.MODULES:
            self.write(folder, name, "# of an older version\n")

    def there(self):
        """The old modules that are installed."""
        rows = sorted(os.listdir(self.install_dir))
        self.assertNotIn("experimental", rows)
        return [name for name in self.MODULES if name in rows]

    def install(self, *more, source=ROOT):
        done = subprocess.run(
            ["bash", os.path.join(source, "install.sh")]
            + ["--no-service", "--no-start", "--no-path-edit", "--dir", self.install_dir]
            + ["--bin-dir", os.path.join(self.tmp, "bin"), "--port", str(free_port())]
            + list(more),
            env=_isolated_env(self.tmp),
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for name, text in self.KEPT.items():
            with open(os.path.join(self.install_dir, name), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), text, name)
        return done

    def test_an_upgrade_removes_the_modules_and_says_so_once(self):
        self.add_old_modules(self.install_dir)
        said = self.install().stdout
        self.assertEqual(self.there(), [])
        [line] = [line for line in said.splitlines() if "grokbot:desktop" in line]
        self.assertIn("gemini:web、doubao:desktop", line)
        self.assertIn("https://github.com/Igloo302/paihuo/tree/main/experimental", line)
        self.assertNotIn("grokbot:desktop", self.install().stdout)

    def test_an_upgrade_from_the_version_that_had_only_gemini(self):
        """The other two are plugins since the version before."""
        for name in self.MODULES[1:3]:
            self.write(self.install_dir, name, "# of an older version\n")
        self.assertIn("gemini:web", self.install().stdout)
        self.assertEqual(self.there(), [])

    def test_with_json_it_stays_one_line(self):
        self.add_old_modules(self.install_dir)
        done = self.install("--json")
        self.assertEqual((len(done.stdout.splitlines()), done.stderr), (1, ""))
        self.assertTrue(json.loads(done.stdout)["ok"])
        self.assertEqual(self.there(), [])

    def test_an_older_version_can_still_be_installed(self):
        source = os.path.join(self.tmp, "source")
        os.makedirs(source)
        for name in os.listdir(ROOT):
            if name.endswith((".py", ".json")) or name == "install.sh":
                shutil.copy(os.path.join(ROOT, name), source)
        shutil.copytree(os.path.join(ROOT, "examples"), os.path.join(source, "examples"))
        self.add_old_modules(source)
        for _again in range(2):
            self.assertNotIn("grokbot:desktop", self.install(source=source).stdout)
            self.assertEqual(self.there(), list(self.MODULES))


class AgentUxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-agent-ux-"))
        self.home = os.path.join(self.tmp, "home")
        self.install_dir = os.path.join(self.home, ".paihuo")
        self.bin_dir = os.path.join(self.home, ".local", "bin")
        os.makedirs(self.home)
        self.addCleanup(self._cleanup_dirs)

    def _cleanup_dirs(self):
        wrapper = os.path.join(self.bin_dir, "paihuo")
        if os.path.isfile(wrapper):
            subprocess.run(
                [wrapper, "stop", "--dir", self.install_dir],
                env=_isolated_env(self.home),
                capture_output=True,
                timeout=20,
            )
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _parse_single_json(stdout: str, label: str) -> dict:
        lines = [line for line in stdout.splitlines() if line.strip()]
        if len(lines) != 1:
            raise AssertionError("%s: expected 1 JSON line, got %d: %r" % (label, len(lines), stdout))
        data = json.loads(lines[0])
        if not isinstance(data, dict):
            raise AssertionError("%s: expected JSON object, got %r" % (label, type(data)))
        return data

    def test_validation_hardening_and_agents_md_contract(self):
        import re

        for bad_port in ("²", "٨٩٧٧", "8977a", "89_77", "+8977"):
            with self.assertRaises(paihuo_cli.CliError) as ctx:
                paihuo_cli.validate_port(bad_port)
            self.assertEqual(ctx.exception.code, "invalid_port")

        with self.assertRaises(paihuo_cli.CliError) as ctx_label:
            paihuo_cli.validate_label("-bad")
        self.assertEqual(ctx_label.exception.code, "invalid_label")

        # read_pid_file ignores non-ASCII digits.
        install_dir = os.path.join(self.tmp, "pid-test")
        os.makedirs(install_dir)
        with open(os.path.join(install_dir, "paihuo.pid"), "w", encoding="utf-8") as fh:
            fh.write("١٢٣٤\n")
        self.assertIsNone(paihuo_cli.read_pid_file(install_dir))

        # extract_target_ids supports stdout-wrapped /targets JSON and direct list.
        wrapped = {"stdout": json.dumps({"targets": [{"id": "acp:mock"}, {"id": "cli:codex"}]})}
        self.assertEqual(paihuo_cli.extract_target_ids(wrapped), ["acp:mock", "cli:codex"])
        self.assertEqual(paihuo_cli.extract_target_ids({"targets": [{"id": "a2a:demo"}]}), ["a2a:demo"])

        # Subcommand --verbose is accepted by argparse without failing.
        args = paihuo_cli.build_parser().parse_args(["status", "--verbose", "--json"])
        self.assertTrue(args.verbose)
        self.assertTrue(args.json)

        # AGENTS.md must exist and must not trigger verify.mjs degradation regex.
        agents_path = os.path.join(ROOT, "AGENTS.md")
        self.assertTrue(os.path.isfile(agents_path))
        with open(agents_path, encoding="utf-8") as fh:
            content = fh.read()
        self.assertIsNone(re.search(r"\breview\b|盲审|代码审查", content, re.I))

    def test_service_register_failed_falls_back_while_conflict_raises(self):
        install_dir = os.path.join(self.tmp, "svc-dir")
        other_dir = os.path.join(self.tmp, "other-dir")
        os.makedirs(install_dir)
        os.makedirs(other_dir)
        with open(os.path.join(install_dir, "paihuo.py"), "w", encoding="utf-8") as fh:
            fh.write("# stub\n")

        # launchd bootstrap exit 1 -> cleans up plist & falls back to background.
        plist_path = paihuo_cli.launchd_plist_path("com.igloo.fallback", home=self.tmp)
        def fake_launchctl_fail(cmd, **kwargs):
            if cmd[:2] == ["launchctl", "bootstrap"]:
                return subprocess.CompletedProcess(cmd, 1, "", "Bootstrap failed: 5")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("paihuo_cli.choose_service_mode", return_value=("launchd", None)), \
             mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.port_listening", return_value=False), \
             mock.patch("paihuo_cli.subprocess.run", side_effect=fake_launchctl_fail), \
             mock.patch("paihuo_cli.start_background", return_value=None) as bg_mock, \
             mock.patch("paihuo_cli.wait_until_healthy", return_value=({"targets": {}}, {"stdout": '{"targets":[{"id":"acp:mock"}]}'})):
            mode, note, _service_note, _health, target_ids = paihuo_cli._start_and_verify(
                install_dir, 9201, "com.igloo.fallback", sys.executable, None, no_service=False
            )
        self.assertEqual(mode, "background")
        self.assertTrue(note)
        self.assertEqual(target_ids, ["acp:mock"])
        bg_mock.assert_called_once()
        self.assertFalse(os.path.exists(plist_path))

        # systemd enable --now exit 1 -> cleans up unit & falls back to background.
        unit_path = paihuo_cli.systemd_unit_path("paihuo-fallback", home=self.tmp)
        def fake_systemctl_fail(cmd, **kwargs):
            if cmd[:4] == ["systemctl", "--user", "enable", "--now"]:
                return subprocess.CompletedProcess(cmd, 1, "", "Failed to connect to bus")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("paihuo_cli.choose_service_mode", return_value=("systemd", None)), \
             mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.port_listening", return_value=False), \
             mock.patch("paihuo_cli.subprocess.run", side_effect=fake_systemctl_fail), \
             mock.patch("paihuo_cli.start_background", return_value=None) as bg_mock2, \
             mock.patch("paihuo_cli.wait_until_healthy", return_value=({"targets": {}}, {"stdout": '{"targets":[{"id":"acp:mock"}]}'})):
            mode2, note2, _service_note2, _health2, _ids2 = paihuo_cli._start_and_verify(
                install_dir, 9202, "paihuo-fallback", sys.executable, None, no_service=False
            )
        self.assertEqual(mode2, "background")
        self.assertTrue(note2)
        bg_mock2.assert_called_once()
        self.assertFalse(os.path.exists(unit_path))

        # service_conflict must NOT fall back to background.
        conflict_plist = paihuo_cli.launchd_plist_path("com.igloo.conflict", home=self.tmp)
        os.makedirs(os.path.dirname(conflict_plist), exist_ok=True)
        with open(conflict_plist, "wb") as fh:
            fh.write(
                paihuo_cli.render_launchd_plist(
                    "com.igloo.conflict", other_dir, sys.executable, 9203, "/usr/bin:/bin", self.tmp
                )
            )
        with mock.patch("paihuo_cli.choose_service_mode", return_value=("launchd", None)), \
             mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.port_listening", return_value=False), \
             mock.patch("paihuo_cli.start_background") as bg_mock3:
            with self.assertRaises(paihuo_cli.CliError) as ctx_conflict:
                paihuo_cli._start_and_verify(
                    install_dir, 9203, "com.igloo.conflict", sys.executable, None, no_service=False
                )
        self.assertEqual(ctx_conflict.exception.code, "service_conflict")
        bg_mock3.assert_not_called()

        # Existing launchd plist (existed=True): registration failure restores old plist and does NOT fall back to background.
        existing_plist = paihuo_cli.launchd_plist_path("com.igloo.existing", home=self.tmp)
        os.makedirs(os.path.dirname(existing_plist), exist_ok=True)
        old_plist_bytes = paihuo_cli.render_launchd_plist(
            "com.igloo.existing", install_dir, sys.executable, 9204, "/usr/bin:/bin", self.tmp
        )
        with open(existing_plist, "wb") as fh:
            fh.write(old_plist_bytes)
        boot_calls = []

        def fake_existing_launchctl(cmd, **kwargs):
            boot_calls.append(cmd)
            if cmd[:2] == ["launchctl", "bootstrap"] and len([c for c in boot_calls if c[:2] == ["launchctl", "bootstrap"]]) == 1:
                return subprocess.CompletedProcess(cmd, 5, "", "Bootstrap failed: 5")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("paihuo_cli.choose_service_mode", return_value=("launchd", None)), \
             mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.port_listening", return_value=False), \
             mock.patch("paihuo_cli.subprocess.run", side_effect=fake_existing_launchctl), \
             mock.patch("paihuo_cli.start_background") as bg_mock4:
            with self.assertRaises(paihuo_cli.CliError) as ctx_exist_mac:
                paihuo_cli._start_and_verify(
                    install_dir, 9205, "com.igloo.existing", sys.executable, None, no_service=False
                )
        self.assertEqual(ctx_exist_mac.exception.code, "service_register_failed")
        bg_mock4.assert_not_called()
        with open(existing_plist, "rb") as fh:
            self.assertEqual(fh.read(), old_plist_bytes)

        # Existing systemd unit (existed=True): registration failure restores old unit and does NOT fall back to background.
        existing_unit = paihuo_cli.systemd_unit_path("paihuo-existing", home=self.tmp)
        os.makedirs(os.path.dirname(existing_unit), exist_ok=True)
        old_unit_text = paihuo_cli.render_systemd_unit(
            "paihuo-existing", install_dir, sys.executable, 9206, "/usr/bin:/bin"
        )
        with open(existing_unit, "w", encoding="utf-8") as fh:
            fh.write(old_unit_text)

        def fake_existing_systemctl(cmd, **kwargs):
            if cmd[:4] == ["systemctl", "--user", "enable", "--now"]:
                return subprocess.CompletedProcess(cmd, 1, "", "enable failed")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("paihuo_cli.choose_service_mode", return_value=("systemd", None)), \
             mock.patch("paihuo_cli.default_home", return_value=self.tmp), \
             mock.patch("paihuo_cli.port_listening", return_value=False), \
             mock.patch("paihuo_cli.subprocess.run", side_effect=fake_existing_systemctl), \
             mock.patch("paihuo_cli.start_background") as bg_mock5:
            with self.assertRaises(paihuo_cli.CliError) as ctx_exist_lin:
                paihuo_cli._start_and_verify(
                    install_dir, 9207, "paihuo-existing", sys.executable, None, no_service=False
                )
        self.assertEqual(ctx_exist_lin.exception.code, "service_register_failed")
        bg_mock5.assert_not_called()
        with open(existing_unit, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), old_unit_text)

    def test_json_install_lifecycle_and_secret_safety(self):
        port = free_port()
        env = _isolated_env(self.home)
        install_sh = os.path.join(ROOT, "install.sh")

        done = subprocess.run(
            [
                "bash",
                install_sh,
                "--no-service",
                "--dir",
                self.install_dir,
                "--bin-dir",
                self.bin_dir,
                "--port",
                str(port),
                "--json",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(done.returncode, 0, done.stdout + "\n" + done.stderr)
        setup_data = self._parse_single_json(done.stdout, "install.sh --json")
        self.assertTrue(setup_data["ok"])
        self.assertEqual(setup_data["command"], "setup")
        self.assertEqual(setup_data["status"], "running")
        self.assertEqual(setup_data["http_url"], "http://127.0.0.1:%d" % port)
        self.assertEqual(setup_data["mcp_url"], "http://127.0.0.1:%d/mcp" % port)
        self.assertEqual(setup_data["service_mode"], "background")
        self.assertIn("acp:mock", setup_data["target_ids"])
        self.assertTrue(os.path.isfile(os.path.join(self.install_dir, "AGENTS.md")))

        with open(setup_data["key_path"], encoding="utf-8") as fh:
            real_key = fh.read().strip()
        self.assertNotIn(real_key, done.stdout)
        self.assertNotIn(real_key, done.stderr)

        wrapper = setup_data["bin_path"]

        # status --json and PAIHUO_JSON=1 env var
        st = subprocess.run([wrapper, "status", "--json", "--dir", self.install_dir], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        st_data = self._parse_single_json(st.stdout, "status --json")
        self.assertTrue(st_data["ok"])
        self.assertEqual(st_data["state"], "running")
        self.assertIn("acp:mock", st_data["target_ids"])

        st_env = subprocess.run(
            [wrapper, "status", "--dir", self.install_dir],
            env=_isolated_env(self.home, {"PAIHUO_JSON": "1"}),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(st_env.returncode, 0, st_env.stdout + st_env.stderr)
        self.assertTrue(self._parse_single_json(st_env.stdout, "PAIHUO_JSON=1 status")["ok"])

        # --json before subcommand also works cleanly.
        st_pre = subprocess.run(
            [wrapper, "--json", "status", "--dir", self.install_dir],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(st_pre.returncode, 0, st_pre.stdout + st_pre.stderr)
        self.assertEqual(self._parse_single_json(st_pre.stdout, "--json status")["state"], "running")

        # doctor --json
        doc = subprocess.run([wrapper, "doctor", "--json", "--dir", self.install_dir], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(doc.returncode, 0, doc.stdout + doc.stderr)
        doc_data = self._parse_single_json(doc.stdout, "doctor --json")
        self.assertTrue(doc_data["ok"])
        self.assertEqual(doc_data["failures"], 0)
        self.assertIsInstance(doc_data["checks"], list)
        self.assertIn("acp:mock", doc_data["target_ids"])

        # key --json masks secret; key --raw --json is refused.
        k_res = subprocess.run([wrapper, "key", "--json", "--dir", self.install_dir], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(k_res.returncode, 0, k_res.stdout + k_res.stderr)
        k_data = self._parse_single_json(k_res.stdout, "key --json")
        self.assertTrue(k_data["ok"])
        self.assertNotIn(real_key, k_res.stdout)
        k_raw = subprocess.run([wrapper, "key", "--raw", "--json", "--dir", self.install_dir], env=env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(k_raw.returncode, 0)
        k_raw_data = self._parse_single_json(k_raw.stdout, "key --raw --json")
        self.assertFalse(k_raw_data["ok"])
        self.assertEqual(k_raw_data["code"], "invalid_args")
        self.assertNotIn(real_key, k_raw.stdout)

        # init --json, logs --json, restart --json, stop --json, uninstall --json
        init_res = subprocess.run([wrapper, "init", "--json", "--dir", self.install_dir], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(init_res.returncode, 0, init_res.stdout + init_res.stderr)
        self.assertTrue(self._parse_single_json(init_res.stdout, "init --json")["ok"])

        logs_res = subprocess.run([wrapper, "logs", "--json", "--dir", self.install_dir], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(logs_res.returncode, 0, logs_res.stdout + logs_res.stderr)
        self.assertIsInstance(self._parse_single_json(logs_res.stdout, "logs --json")["lines"], list)

        rst_res = subprocess.run([wrapper, "restart", "--no-service", "--json", "--dir", self.install_dir], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(rst_res.returncode, 0, rst_res.stdout + rst_res.stderr)
        self.assertEqual(self._parse_single_json(rst_res.stdout, "restart --json")["status"], "running")

        stp_res = subprocess.run([wrapper, "stop", "--json", "--dir", self.install_dir], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(stp_res.returncode, 0, stp_res.stdout + stp_res.stderr)
        self.assertEqual(self._parse_single_json(stp_res.stdout, "stop --json")["status"], "stopped")

        un_res = subprocess.run([wrapper, "uninstall", "--json", "--dir", self.install_dir, "--bin-dir", self.bin_dir], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(un_res.returncode, 0, un_res.stdout + un_res.stderr)
        un_data = self._parse_single_json(un_res.stdout, "uninstall --json")
        self.assertTrue(un_data["ok"])
        self.assertIn(wrapper, un_data["removed_wrappers"])
        self.assertFalse(un_data["purged"])

    def test_json_error_codes_and_preflight_preserves_primary_wrapper(self):
        install_sh = os.path.join(ROOT, "install.sh")
        env = _isolated_env(self.home)

        # Invalid port (with quote to exercise pure-bash json_escape)
        r_port = subprocess.run(
            ["bash", install_sh, "--json", "--port", 'bad"port', "--dir", self.install_dir],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(r_port.returncode, 1)
        self.assertEqual(self._parse_single_json(r_port.stdout, "bad port")["code"], "invalid_port")

        r_range = subprocess.run(
            ["bash", install_sh, "--json", "--port", "99999", "--dir", self.install_dir],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(r_range.returncode, 1)
        self.assertEqual(self._parse_single_json(r_range.stdout, "port range")["code"], "invalid_port")

        # Old Python
        old_py = os.path.join(self.tmp, "old-python")
        with open(old_py, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nif [ \"$1\" = \"-c\" ]; then\n  case \"$2\" in *SystemExit*) exit 1;; *) echo 3.8.10;; esac\nfi\n")
        os.chmod(old_py, 0o755)
        r_py = subprocess.run(
            ["bash", install_sh, "--json", "--dir", self.install_dir],
            env=_isolated_env(self.home, {"PAIHUO_PYTHON": old_py}),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(r_py.returncode, 1)
        self.assertEqual(self._parse_single_json(r_py.stdout, "old python")["code"], "python_too_old")

        # Unreachable tarball
        dead_port = free_port()
        r_dl = subprocess.run(
            ["bash", install_sh, "--json", "--dir", self.install_dir],
            env=_isolated_env(self.home, {"PAIHUO_TARBALL_URL": "http://127.0.0.1:%d/missing.tar.gz" % dead_port}),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(r_dl.returncode, 1)
        self.assertEqual(self._parse_single_json(r_dl.stdout, "download failed")["code"], "download_failed")

        # Pre-flight port conflict preserves dir_a's wrapper and .zshrc.
        port = free_port()
        dir_a = os.path.join(self.tmp, "dir-a")
        dir_b = os.path.join(self.tmp, "dir-b")
        ok_a = subprocess.run(
            ["bash", install_sh, "--no-service", "--dir", dir_a, "--bin-dir", self.bin_dir, "--port", str(port), "--json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(ok_a.returncode, 0, ok_a.stdout + ok_a.stderr)
        self.addCleanup(
            lambda: subprocess.run(
                [sys.executable, os.path.join(dir_a, "paihuo_cli.py"), "stop", "--dir", dir_a],
                env=env,
                capture_output=True,
                timeout=20,
            )
        )
        wrapper = os.path.join(self.bin_dir, "paihuo")
        zshrc = os.path.join(self.home, ".zshrc")
        with open(wrapper, encoding="utf-8") as fh:
            wrapper_before = fh.read()
        zshrc_before = None
        if os.path.exists(zshrc):
            with open(zshrc, encoding="utf-8") as fh:
                zshrc_before = fh.read()

        bad_b = subprocess.run(
            ["bash", install_sh, "--no-service", "--dir", dir_b, "--bin-dir", self.bin_dir, "--port", str(port), "--json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(bad_b.returncode, 1)
        conflict_data = self._parse_single_json(bad_b.stdout, "port conflict")
        self.assertFalse(conflict_data["ok"])
        self.assertEqual(conflict_data["code"], "port_in_use_by_other_paihuo")
        self.assertIn("suggested_port", conflict_data)
        with open(wrapper, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), wrapper_before)
        if zshrc_before is not None:
            with open(zshrc, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), zshrc_before)
        else:
            self.assertFalse(os.path.exists(zshrc))

        # Switching dir_a via restart --port to an occupied raw port fails BEFORE stopping dir_a.
        raw_sock = socket.socket()
        raw_sock.bind(("127.0.0.1", 0))
        raw_sock.listen(16)
        raw_port = raw_sock.getsockname()[1]
        self.addCleanup(raw_sock.close)
        # Nobody will ever answer there, so a shorter wait for an answer finds the same.
        with open(os.path.join(dir_a, "paihuo_cli.py"), encoding="utf-8") as fh:
            shipped = fh.read()
        hasty, count = re.subn(r"(?m)^HEALTH_REPLY_SEC = .*$", "HEALTH_REPLY_SEC = 2.0", shipped)
        self.assertEqual(count, 1)
        with open(os.path.join(dir_a, "paihuo_cli.py"), "w", encoding="utf-8") as fh:
            fh.write(hasty)
        rst_conflict = subprocess.run(
            [wrapper, "restart", "--dir", dir_a, "--port", str(raw_port), "--no-service", "--json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(rst_conflict.returncode, 1)
        self.assertEqual(self._parse_single_json(rst_conflict.stdout, "restart conflict")["code"], "port_in_use")
        st_conflict = subprocess.run(
            [wrapper, "status", "--dir", dir_b, "--port", str(raw_port), "--json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(st_conflict.returncode, 1)
        st_conflict_data = self._parse_single_json(st_conflict.stdout, "status port_in_use")
        self.assertEqual(st_conflict_data["code"], "port_in_use")
        self.assertIn("suggested_port", st_conflict_data)
        with open(os.path.join(dir_a, "paihuo_cli.py"), "w", encoding="utf-8") as fh:
            fh.write(shipped)
        still_up = subprocess.run(
            [wrapper, "status", "--dir", dir_a, "--json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(still_up.returncode, 0, still_up.stdout + still_up.stderr)
        self.assertEqual(self._parse_single_json(still_up.stdout, "still up")["state"], "running")

    def test_simulated_curl_pipe_bash_json_mode(self):
        serve_dir = os.path.join(self.tmp, "serve")
        os.makedirs(serve_dir)
        tar_path = os.path.join(serve_dir, "paihuo.tar.gz")
        with tarfile.open(tar_path, "w:gz") as tf:
            for name in os.listdir(ROOT):
                if name.endswith(".py") or name.endswith(".example.json") or name in (
                    "install.sh",
                    "AGENTS.md",
                    "README.md",
                    "LICENSE",
                    "examples",
                    "skills",
                ):
                    tf.add(os.path.join(ROOT, name), arcname="paihuo-main/" + name)

        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, format, *args):
                return

        handler = functools.partial(QuietHandler, directory=serve_dir)
        httpd = http.server.HTTPServer(("127.0.0.1", 0), handler)
        http_port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        port = free_port()
        with open(os.path.join(ROOT, "install.sh"), "rb") as fh:
            script_bytes = fh.read()

        env = _isolated_env(
            self.home,
            {
                "PAIHUO_TARBALL_URL": "http://127.0.0.1:%d/paihuo.tar.gz" % http_port,
                "PAIHUO_HOME": self.install_dir,
                "PAIHUO_BIN_DIR": self.bin_dir,
                "PAIHUO_PORT": str(port),
            },
        )
        done = subprocess.run(
            ["bash", "-s", "--", "--no-service", "--no-path-edit", "--json"],
            input=script_bytes,
            env=env,
            capture_output=True,
            timeout=45,
        )
        out = done.stdout.decode("utf-8", "replace")
        err = done.stderr.decode("utf-8", "replace")
        self.assertEqual(done.returncode, 0, out + "\n" + err)
        data = self._parse_single_json(out, "curl | bash --json")
        self.assertTrue(data["ok"])
        self.assertIn("acp:mock", data["target_ids"])
        self.assertEqual(
            subprocess.run([data["bin_path"], "stop", "--dir", self.install_dir, "--json"], env=env, capture_output=True, timeout=20).returncode,
            0,
        )


if __name__ == "__main__":
    unittest.main()
