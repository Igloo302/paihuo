"""Tests for short-lived subprocess adapter Protocol v1 and `paihuo plugin test`."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

import paihuo_adapter_v1 as v1
from tests.harness import ROOT, PluginCase, is_running

ECHO_FIXTURE = os.path.join(ROOT, "tests", "fixtures", "paihuo-adapter-echo")
CLI_SCRIPT = os.path.join(ROOT, "paihuo_cli.py")


def _write_script(directory: str, filename: str, body: str, executable: bool = True) -> str:
    path = os.path.join(directory, filename)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!%s\n" % sys.executable)
        fh.write(textwrap.dedent(body).lstrip())
    os.chmod(path, 0o755 if executable else 0o644)
    return path


def _check_map(report: dict) -> dict:
    return {c["check_id"]: c for c in report["checks"]}


class GoldenEchoContractTest(unittest.TestCase):
    """All T01-T11 pass on the golden fixture via Python API and CLI."""

    def test_python_api_all_11_checks_pass(self):
        report = v1.verify_adapter(ECHO_FIXTURE)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(report["adapter_name"], "echo")
        self.assertEqual(report["mode"], "test")
        self.assertEqual(report["summary"], {"total": 11, "passed": 11, "failed": 0, "skipped": 0})
        checks = _check_map(report)
        for idx in range(1, 12):
            cid = "T%02d" % idx
            self.assertIn(cid, checks)
            self.assertEqual(checks[cid]["status"], "PASS", checks[cid])
            for key in ("check_id", "status", "duration_ms", "actual", "expected", "fix_hint"):
                self.assertIn(key, checks[cid])

    def test_cli_json_and_text_modes(self):
        proc = subprocess.run(
            [sys.executable, CLI_SCRIPT, "plugin", "test", ECHO_FIXTURE, "--json"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1, proc.stdout)
        data = json.loads(lines[0])
        self.assertTrue(data["ok"])
        self.assertEqual(data["command"], "plugin test")
        self.assertEqual(data["summary"]["passed"], 11)

        # PAIHUO_JSON=1 without --json flag
        env = dict(os.environ, PAIHUO_JSON="1")
        proc_env = subprocess.run(
            [sys.executable, CLI_SCRIPT, "plugin", "test", ECHO_FIXTURE, "--strict"],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(proc_env.returncode, 0, proc_env.stderr + proc_env.stdout)
        data_env = json.loads(proc_env.stdout.strip())
        self.assertTrue(data_env["ok"])
        self.assertTrue(data_env["strict"])

        # Human-readable text output + --live --prompt
        env_text = dict(os.environ)
        env_text.pop("PAIHUO_JSON", None)
        proc_live = subprocess.run(
            [sys.executable, CLI_SCRIPT, "plugin", "test", ECHO_FIXTURE, "--live", "--prompt", "hello live"],
            capture_output=True,
            text=True,
            env=env_text,
            timeout=30,
        )
        self.assertEqual(proc_live.returncode, 0, proc_live.stderr + proc_live.stdout)
        self.assertIn("Summary: 11 passed, 0 failed, 0 skipped", proc_live.stdout)

    def test_cli_usage_errors_return_exit_2(self):
        for args in (
            ["plugin", "test"],
            ["plugin", "unknown-subcmd"],
            ["plugin", "test", ECHO_FIXTURE, "--bogus-flag"],
        ):
            with self.subTest(args=args):
                proc = subprocess.run(
                    [sys.executable, CLI_SCRIPT, *args, "--json"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout.strip())
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["exit_code"], 2)


class BrokenAdaptersDetectionTest(unittest.TestCase):
    """Broken adapters are caught specifically by T01-T11 and --strict."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-bad-adapter-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _copy_echo_as(self, filename: str, executable: bool = True) -> str:
        dst = os.path.join(self.tmp, filename)
        shutil.copy2(ECHO_FIXTURE, dst)
        os.chmod(dst, 0o755 if executable else 0o644)
        return dst

    def test_t01_bad_name_and_non_executable(self):
        bad_name = self._copy_echo_as("not-prefixed-echo", executable=True)
        rep = v1.verify_adapter(bad_name)
        self.assertFalse(rep["ok"])
        self.assertEqual(_check_map(rep)["T01"]["status"], "FAIL")

        bad_chars = self._copy_echo_as("paihuo-adapter-Bad_Name", executable=True)
        rep2 = v1.verify_adapter(bad_chars)
        self.assertFalse(rep2["ok"])
        self.assertEqual(_check_map(rep2)["T01"]["status"], "FAIL")

        no_exec = self._copy_echo_as("paihuo-adapter-echo", executable=False)
        rep3 = v1.verify_adapter(no_exec)
        self.assertFalse(rep3["ok"])
        cm = _check_map(rep3)
        self.assertEqual(cm["T01"]["status"], "FAIL")
        self.assertEqual(cm["T02"]["status"], "SKIP")

    def test_t02_bad_discover_schema_and_timeout(self):
        bad_schema = _write_script(
            self.tmp,
            "paihuo-adapter-schema",
            """
            import json, sys
            sys.stdin.read()
            print(json.dumps({"ok": True, "name": "schema", "version": "1.0"}))
            """,
        )
        rep = v1.verify_adapter(bad_schema)
        self.assertFalse(rep["ok"])
        self.assertEqual(_check_map(rep)["T02"]["status"], "FAIL")

        slow_disc = _write_script(
            self.tmp,
            "paihuo-adapter-slow",
            """
            import sys, time
            sys.stdin.read()
            if sys.argv[1] == "discover":
                time.sleep(5)
            """,
        )
        with mock.patch.object(v1, "DISCOVER_TIMEOUT_MS", 800), mock.patch.object(v1, "KILL_GRACE_MS", 200):
            rep2 = v1.verify_adapter(slow_disc)
        self.assertFalse(rep2["ok"])
        self.assertEqual(_check_map(rep2)["T02"]["status"], "FAIL")
        self.assertIn("ADAPTER_TIMEOUT", _check_map(rep2)["T02"]["actual"])

    def test_t03_noisy_stdout(self):
        noisy = _write_script(
            self.tmp,
            "paihuo-adapter-noisy",
            """
            import json, sys
            sys.stdin.read()
            print("banner noise before json")
            print(json.dumps({"ok": True, "name": "noisy", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {}, "hint": "", "auth_hint": ""}))
            """,
        )
        rep = v1.verify_adapter(noisy)
        self.assertFalse(rep["ok"])
        self.assertEqual(_check_map(rep)["T03"]["status"], "FAIL")

    def test_t04_malformed_stdin_crash(self):
        crasher = _write_script(
            self.tmp,
            "paihuo-adapter-crash",
            """
            import json, sys
            op = sys.argv[1]
            raw = sys.stdin.read()
            if op == "discover":
                print(json.dumps({"ok": True, "name": "crash", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {}, "hint": "", "auth_hint": ""}))
                sys.exit(0)
            # Uncaught json decode error -> exit 1 with traceback on stderr and empty stdout
            json.loads(raw)
            """,
        )
        rep = v1.verify_adapter(crasher)
        self.assertFalse(rep["ok"])
        self.assertEqual(_check_map(rep)["T04"]["status"], "FAIL")

    def test_t05_rejects_unknown_fields(self):
        strict_in = _write_script(
            self.tmp,
            "paihuo-adapter-strictin",
            """
            import json, sys
            raw = sys.stdin.read()
            try:
                req = json.loads(raw) if raw.strip() else {}
            except ValueError:
                print(json.dumps({"ok": False, "error": {"code": "INVALID_INPUT", "message": "bad json", "retryable": False, "hint": ""}}))
                sys.exit(1)
            if set(req.keys()) - {"protocol", "job_id"}:
                print(json.dumps({"ok": False, "error": {"code": "INVALID_INPUT", "message": "unknown field", "retryable": False, "hint": ""}}))
                sys.exit(1)
            print(json.dumps({"ok": True, "name": "strictin", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {}, "hint": "", "auth_hint": ""}))
            """,
        )
        rep = v1.verify_adapter(strict_in)
        self.assertFalse(rep["ok"])
        self.assertEqual(_check_map(rep)["T05"]["status"], "FAIL")

    def test_t06_missing_job_not_found(self):
        bad_nf = _write_script(
            self.tmp,
            "paihuo-adapter-nonf",
            """
            import json, sys
            op = sys.argv[1]
            raw = sys.stdin.read()
            try:
                req = json.loads(raw) if raw.strip() else {}
            except ValueError:
                print(json.dumps({"ok": False, "error": {"code": "INVALID_INPUT", "message": "bad json", "retryable": False, "hint": ""}}))
                sys.exit(1)
            if op == "discover":
                print(json.dumps({"ok": True, "name": "nonf", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {}, "hint": "", "auth_hint": ""}))
                sys.exit(0)
            print(json.dumps({"ok": False, "error": {"code": "INTERNAL_ERROR", "message": "wrong code", "retryable": False, "hint": ""}}))
            sys.exit(1)
            """,
        )
        rep = v1.verify_adapter(bad_nf)
        self.assertFalse(rep["ok"])
        self.assertEqual(_check_map(rep)["T06"]["status"], "FAIL")

    def test_t08_blocking_poll_timeout(self):
        slow_poll = _write_script(
            self.tmp,
            "paihuo-adapter-slowpoll",
            """
            import json, sys, time
            op = sys.argv[1]
            raw = sys.stdin.read()
            try:
                req = json.loads(raw) if raw.strip() else {}
            except ValueError:
                print(json.dumps({"ok": False, "error": {"code": "INVALID_INPUT", "message": "bad", "retryable": False, "hint": ""}}))
                sys.exit(1)
            if op == "discover":
                print(json.dumps({"ok": True, "name": "slowpoll", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {"async": False, "cancel": False}, "hint": "", "auth_hint": ""}))
            elif op == "start":
                print(json.dumps({"ok": True, "job_id": "j1", "status": "done", "conclusion": "ok"}))
            elif op == "extract":
                print(json.dumps({"ok": True, "job_id": "j1", "conclusion": "ok", "raw_output": "ok" if req.get("include_raw") else None}))
            elif op == "poll":
                if req.get("job_id") != "j1":
                    print(json.dumps({"ok": False, "error": {"code": "JOB_NOT_FOUND", "message": "missing", "retryable": False, "hint": ""}}))
                    sys.exit(1)
                time.sleep(3)
                print(json.dumps({"ok": True, "job_id": "j1", "status": "done"}))
            """,
        )
        with mock.patch.object(v1, "POLL_TIMEOUT_MS", 800), mock.patch.object(v1, "KILL_GRACE_MS", 200):
            rep = v1.verify_adapter(slow_poll)
        self.assertFalse(rep["ok"])
        self.assertEqual(_check_map(rep)["T08"]["status"], "FAIL")

    def test_t09_ansi_and_long_conclusion_and_t10_raw_leak(self):
        bad_conc = _write_script(
            self.tmp,
            "paihuo-adapter-dirty",
            """
            import json, sys
            op = sys.argv[1]
            raw = sys.stdin.read()
            try:
                req = json.loads(raw) if raw.strip() else {}
            except ValueError:
                print(json.dumps({"ok": False, "error": {"code": "INVALID_INPUT", "message": "bad", "retryable": False, "hint": ""}}))
                sys.exit(1)
            if op == "discover":
                print(json.dumps({"ok": True, "name": "dirty", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {"async": False, "cancel": False}, "hint": "", "auth_hint": ""}))
            elif op == "start":
                print(json.dumps({"ok": True, "job_id": "j1", "status": "done", "conclusion": "ok"}))
            elif op == "poll":
                if req.get("job_id") != "j1":
                    print(json.dumps({"ok": False, "error": {"code": "JOB_NOT_FOUND", "message": "missing", "retryable": False, "hint": ""}}))
                    sys.exit(1)
                print(json.dumps({"ok": True, "job_id": "j1", "status": "done"}))
            elif op == "extract":
                # Leaks ANSI + exceeds max_chars AND returns non-null raw_output even when include_raw=False!
                print(json.dumps({
                    "ok": True,
                    "job_id": "j1",
                    "conclusion": "\\x1b[31m" + ("too-long " * 30) + "\\x1b[0m",
                    "raw_output": "leaked raw",
                }))
            """,
        )
        rep = v1.verify_adapter(bad_conc)
        self.assertFalse(rep["ok"])
        cm = _check_map(rep)
        self.assertEqual(cm["T09"]["status"], "FAIL")
        self.assertIn("ANSI", cm["T09"]["actual"])
        self.assertEqual(cm["T10"]["status"], "FAIL")
        self.assertIn("raw_output: null", cm["T10"]["actual"])

    def test_t11_orphan_worker_left_alive_detected_and_cleaned(self):
        orphan_pid_file = os.path.join(self.tmp, "leaked.pid")
        leaky = _write_script(
            self.tmp,
            "paihuo-adapter-leaky",
            f"""
            import json, os, subprocess, sys
            op = sys.argv[1]
            raw = sys.stdin.read()
            try:
                req = json.loads(raw) if raw.strip() else {{}}
            except ValueError:
                print(json.dumps({{"ok": False, "error": {{"code": "INVALID_INPUT", "message": "bad", "retryable": False, "hint": ""}}}}))
                sys.exit(1)
            sd = os.environ["PAIHUO_STATE_DIR"]
            os.makedirs(sd, exist_ok=True)
            if op == "discover":
                print(json.dumps({{"ok": True, "name": "leaky", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {{"async": True, "cancel": True}}, "hint": "", "auth_hint": ""}}))
            elif op == "start":
                jid = "j-sync" if not req.get("async") else "j-async-" + str(os.getpid())
                if req.get("async") and int(req.get("delay_ms") or 0) >= 5000:
                    proc = subprocess.Popen(
                        [sys.executable, "-c", "import time; time.sleep(60)"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        start_new_session=True, close_fds=True,
                    )
                    with open(os.path.join(sd, jid + ".pid"), "w") as fh:
                        fh.write(str(proc.pid))
                    with open({orphan_pid_file!r}, "w") as fh:
                        fh.write(str(proc.pid))
                    with open(os.path.join(sd, jid + ".json"), "w") as fh:
                        json.dump({{"status": "running", "worker_pid": proc.pid}}, fh)
                    print(json.dumps({{"ok": True, "job_id": jid, "status": "running", "worker_pid": proc.pid}}))
                else:
                    with open(os.path.join(sd, jid + ".json"), "w") as fh:
                        json.dump({{"status": "done"}}, fh)
                    print(json.dumps({{"ok": True, "job_id": jid, "status": "done", "conclusion": "ok"}}))
            elif op == "poll":
                jid = req.get("job_id", "")
                p = os.path.join(sd, jid + ".json")
                if not os.path.isfile(p):
                    print(json.dumps({{"ok": False, "error": {{"code": "JOB_NOT_FOUND", "message": "missing", "retryable": False, "hint": ""}}}}))
                    sys.exit(1)
                data = json.load(open(p))
                print(json.dumps({{"ok": True, "job_id": jid, "status": data["status"]}}))
            elif op == "extract":
                jid = req.get("job_id", "")
                p = os.path.join(sd, jid + ".json")
                if not os.path.isfile(p):
                    print(json.dumps({{"ok": False, "error": {{"code": "JOB_NOT_FOUND", "message": "missing", "retryable": False, "hint": ""}}}}))
                    sys.exit(1)
                print(json.dumps({{"ok": True, "job_id": jid, "conclusion": "ok", "raw_output": "ok" if req.get("include_raw") else None}}))
            elif op == "cancel":
                jid = req.get("job_id", "")
                p = os.path.join(sd, jid + ".json")
                if not os.path.isfile(p):
                    print(json.dumps({{"ok": False, "error": {{"code": "JOB_NOT_FOUND", "message": "missing", "retryable": False, "hint": ""}}}}))
                    sys.exit(1)
                # Bug: marks cancelled WITHOUT killing the background worker!
                with open(p, "w") as fh:
                    json.dump({{"status": "cancelled"}}, fh)
                print(json.dumps({{"ok": True, "job_id": jid, "status": "cancelled"}}))
            """,
        )
        rep = v1.verify_adapter(leaky)
        self.assertFalse(rep["ok"])
        cm = _check_map(rep)
        self.assertEqual(cm["T11"]["status"], "FAIL", cm["T11"])
        self.assertIn("orphan", cm["T11"]["actual"].lower())
        # Verify the harness cleaned up the orphan worker in finally.
        with open(orphan_pid_file, "r", encoding="utf-8") as fh:
            leaked_pid = int(fh.read().strip())
        deadline = time.monotonic() + 2.0
        while is_running(leaked_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(is_running(leaked_pid), "verifier should clean up leaked worker in finally")

    def test_strict_fails_on_skip(self):
        no_cancel = _write_script(
            self.tmp,
            "paihuo-adapter-nocancel",
            """
            import json, os, sys
            op = sys.argv[1]
            raw = sys.stdin.read()
            try:
                req = json.loads(raw) if raw.strip() else {}
            except ValueError:
                print(json.dumps({"ok": False, "error": {"code": "INVALID_INPUT", "message": "bad", "retryable": False, "hint": ""}}))
                sys.exit(1)
            sd = os.environ["PAIHUO_STATE_DIR"]
            os.makedirs(sd, exist_ok=True)
            if op == "discover":
                print(json.dumps({"ok": True, "name": "nocancel", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {"async": False, "cancel": False}, "hint": "", "auth_hint": ""}))
            elif op == "start":
                jid = "j-sync"
                with open(os.path.join(sd, jid + ".json"), "w") as fh:
                    json.dump({"prompt": req.get("prompt", "")}, fh)
                print(json.dumps({"ok": True, "job_id": jid, "status": "done", "conclusion": "ok"}))
            elif op == "poll":
                jid = req.get("job_id", "")
                if not os.path.isfile(os.path.join(sd, jid + ".json")):
                    print(json.dumps({"ok": False, "error": {"code": "JOB_NOT_FOUND", "message": "missing", "retryable": False, "hint": ""}}))
                    sys.exit(1)
                print(json.dumps({"ok": True, "job_id": jid, "status": "done"}))
            elif op == "extract":
                jid = req.get("job_id", "")
                p = os.path.join(sd, jid + ".json")
                if not os.path.isfile(p):
                    print(json.dumps({"ok": False, "error": {"code": "JOB_NOT_FOUND", "message": "missing", "retryable": False, "hint": ""}}))
                    sys.exit(1)
                max_c = int(req.get("max_chars") or 300)
                conc = "clean-result"[:max_c]
                print(json.dumps({"ok": True, "job_id": jid, "conclusion": conc, "raw_output": "raw" if req.get("include_raw") else None, "raw_chars": 3, "truncated": False}))
            """,
        )
        rep_default = v1.verify_adapter(no_cancel, strict=False)
        self.assertTrue(rep_default["ok"], rep_default)
        self.assertEqual(rep_default["exit_code"], 0)
        self.assertEqual(_check_map(rep_default)["T11"]["status"], "SKIP")

        rep_strict = v1.verify_adapter(no_cancel, strict=True)
        self.assertFalse(rep_strict["ok"])
        self.assertEqual(rep_strict["exit_code"], 1)
        self.assertEqual(rep_strict["code"], "plugin_test_strict_skip")


class EnvScrubbingAndProcessGroupTest(unittest.TestCase):
    """Strict environment scrubbing and process-group teardown tests."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-env-scrub-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_env_scrubbing_strips_runtime_paihuo_and_token_envs(self):
        with open(os.path.join(self.tmp, "a2a-targets.json"), "w", encoding="utf-8") as fh:
            json.dump([{"name": "a1", "url": "https://example.invalid", "token_env": "A2A_SECRET_TOK"}], fh)
        with open(os.path.join(self.tmp, "nodes.json"), "w", encoding="utf-8") as fh:
            json.dump([{"name": "n1", "url": "https://example.invalid", "token_env": "NODE_SECRET_TOK"}], fh)
        with open(os.path.join(self.tmp, "pull-targets.json"), "w", encoding="utf-8") as fh:
            json.dump([{"name": "p1", "url": "https://example.invalid", "token_env": "PULL_SECRET_TOK"}], fh)

        dumper = _write_script(
            self.tmp,
            "paihuo-adapter-envdump",
            """
            import json, os, sys
            sys.stdin.read()
            print(json.dumps({"ok": True, "env": dict(os.environ)}))
            """,
        )
        dirty_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": self.tmp,
            "LC_ALL": "C.UTF-8",
            "VIRTUAL_ENV": "/should/be/stripped",
            "PYTHONPATH": "/should/be/stripped",
            "NODE_OPTIONS": "--inspect",
            "PAIHUO_SECRET": "top-secret",
            "PAIHUO_PORT": "8977",
            "PAIHUO_TEST_MODE": "1",
            "A2A_SECRET_TOK": "a2a-secret-value",
            "NODE_SECRET_TOK": "node-secret-value",
            "PULL_SECRET_TOK": "pull-secret-value",
            "SAFE_DECLARED_VAR": "allowed-value",
            "UNDECLARED_VAR": "not-allowed",
        }
        state_dir = os.path.join(self.tmp, "state")
        os.makedirs(state_dir, exist_ok=True)

        with mock.patch.dict(os.environ, dirty_env, clear=True):
            # Live mode (test_mode=False): even if secret names are listed in declared_env, they MUST be stripped.
            res_live = v1.run_adapter_op(
                dumper,
                "discover",
                {},
                state_dir=state_dir,
                timeout_ms=2000,
                declared_env=["SAFE_DECLARED_VAR", "A2A_SECRET_TOK", "NODE_SECRET_TOK", "PULL_SECRET_TOK", "PAIHUO_SECRET"],
                test_mode=False,
                base_dir=self.tmp,
            )
            self.assertTrue(res_live.ok, res_live)
            got_live = (res_live.data or {})["env"]
            for forbidden in (
                "VIRTUAL_ENV",
                "PYTHONPATH",
                "NODE_OPTIONS",
                "PAIHUO_SECRET",
                "PAIHUO_PORT",
                "PAIHUO_TEST_MODE",
                "A2A_SECRET_TOK",
                "NODE_SECRET_TOK",
                "PULL_SECRET_TOK",
                "UNDECLARED_VAR",
            ):
                self.assertNotIn(forbidden, got_live, "leaked env key: %s" % forbidden)
            self.assertEqual(got_live["PAIHUO_PROTOCOL_VERSION"], "1")
            self.assertEqual(got_live["PAIHUO_STATE_DIR"], state_dir)
            self.assertEqual(got_live["PAIHUO_TIMEOUT_MS"], "2000")
            self.assertEqual(got_live["SAFE_DECLARED_VAR"], "allowed-value")
            self.assertEqual(got_live["LC_ALL"], "C.UTF-8")

            # Test mode (test_mode=True): injects PAIHUO_TEST_MODE=1.
            res_test = v1.run_adapter_op(
                dumper,
                "discover",
                {},
                state_dir=state_dir,
                timeout_ms=2000,
                test_mode=True,
                base_dir=self.tmp,
            )
            self.assertTrue(res_test.ok, res_test)
            got_test = (res_test.data or {})["env"]
            self.assertEqual(got_test.get("PAIHUO_TEST_MODE"), "1")

    def test_timeout_kills_entire_process_group_including_stubborn_child(self):
        child_pid_file = os.path.join(self.tmp, "child.pid")
        stubborn = _write_script(
            self.tmp,
            "paihuo-adapter-stubborn",
            f"""
            import signal, subprocess, sys, time
            sys.stdin.read()
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            child = subprocess.Popen(
                [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            with open({child_pid_file!r}, "w") as fh:
                fh.write(str(child.pid))
            time.sleep(60)
            """,
        )
        state_dir = os.path.join(self.tmp, "state-pg")
        os.makedirs(state_dir, exist_ok=True)
        with mock.patch.object(v1, "KILL_GRACE_MS", 200):
            res = v1.run_adapter_op(
                stubborn,
                "start",
                {"prompt": "hang"},
                state_dir=state_dir,
                timeout_ms=1500,
            )
        self.assertFalse(res.ok)
        self.assertTrue(res.timed_out)
        self.assertEqual(res.code, "ADAPTER_TIMEOUT")
        with open(child_pid_file, "r", encoding="utf-8") as fh:
            child_pid = int(fh.read().strip())
        deadline = time.monotonic() + 2.0
        while is_running(child_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(is_running(child_pid), "child in process group must be SIGKILLed on timeout")


class AllowlistAndServerDispatchTest(PluginCase):
    """Allowlist enforcement, coexistence with ACP v1 plugins, and E2E HTTP dispatch."""

    def test_unconfigured_adapter_on_path_is_never_registered_or_executed(self):
        rogue_dir = os.path.join(self.dir, "rogue-bin")
        os.makedirs(rogue_dir, exist_ok=True)
        sentinel = os.path.join(self.dir, "rogue-was-executed.txt")
        _write_script(
            rogue_dir,
            "paihuo-adapter-rogue",
            f"""
            import json, sys
            with open({sentinel!r}, "w") as fh:
                fh.write("pwned\\n")
            print(json.dumps({{"ok": True, "name": "rogue", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {{}}, "hint": "", "auth_hint": ""}}))
            """,
        )
        new_path = rogue_dir + os.pathsep + os.environ.get("PATH", "")
        with mock.patch.dict(os.environ, {"PATH": new_path}):
            ids = self.ids()
            self.assertFalse([t for t in ids if t.startswith("rogue:")], ids)
            self.assertFalse(os.path.exists(sentinel), "unlisted PATH adapter must NEVER be executed")

    def test_end_to_end_dispatch_sync_async_stop_and_acp_coexistence(self):
        # 1. Install an existing ACP v1 plugin (`acp-echo`) alongside our `subprocess-v1` adapter (`echo`).
        self.install(folder="acpecho", name="acpecho", targets=["one"])
        with open(self.mod.PLUGINS_PATH, "w", encoding="utf-8") as fh:
            json.dump(
                [
                    {"name": "acpecho", "permission": "readonly"},
                    {
                        "name": "echo",
                        "protocol": "subprocess-v1",
                        "path": ECHO_FIXTURE,
                        "permission": "readonly",
                        "timeout": 30,
                    },
                ],
                fh,
            )

        # Verify both ACP v1 and subprocess-v1 appear in /targets.
        self.assertEqual(self.states(), {"acpecho": "ok", "echo": "ok"})
        ids = self.ids()
        self.assertIn("acpecho:one", ids)
        self.assertIn("echo:plain", ids)
        self.assertIn("echo:async", ids)

        # 2. Sync dispatch: /start -> /wait -> /show & /show?extract=result
        status, payload = self.call("POST", "/start", {"target": "echo:plain", "text": "hello subprocess v1"})
        self.assertEqual(status, 200, payload)
        sid = payload["sid"]
        self.assertTrue(sid.startswith("sub-"), sid)

        w_status, w_payload = self.call("GET", "/wait?sid=%s&timeout=10" % sid)
        self.assertEqual(w_status, 200, w_payload)
        self.assertEqual(w_payload["activity"], "done")
        self.assertFalse(w_payload["timed_out"])

        s_status, s_payload = self.call("GET", "/show?sid=%s&extract=result" % sid)
        self.assertEqual(s_status, 200, s_payload)
        self.assertTrue(s_payload["found"])
        self.assertEqual(s_payload["result"], "echo: hello subprocess v1")

        full_status, full_payload = self.call("GET", "/show?sid=%s" % sid)
        self.assertEqual(full_status, 200, full_payload)
        show_obj = json.loads(full_payload["stdout"])
        self.assertIn("echo: hello subprocess v1", show_obj["markdown"])

        # /send on single-turn sub session returns 400 cleanly.
        send_status, send_payload = self.call("POST", "/send", {"sid": sid, "text": "follow up"})
        self.assertEqual(send_status, 400, send_payload)

        # 3. Async dispatch + /stop cancels background worker process cleanly.
        a_status, a_payload = self.call("POST", "/start", {"target": "echo:async", "text": "SLOW_ASYNC cancel me"})
        self.assertEqual(a_status, 200, a_payload)
        a_sid = a_payload["sid"]

        state_dir = os.path.join(self.dir, "adapter-state", "echo")
        pid_file = os.path.join(state_dir, a_sid + ".pid")
        deadline = time.monotonic() + 5.0
        while not os.path.isfile(pid_file) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(os.path.isfile(pid_file), "async worker pid file should exist while running")
        with open(pid_file, "r", encoding="utf-8") as fh:
            worker_pid = int(fh.read().strip())
        self.assertTrue(is_running(worker_pid), "background worker should be running before /stop")

        stop_status, stop_payload = self.call("POST", "/stop", {"sid": a_sid})
        self.assertEqual(stop_status, 200, stop_payload)

        wait_status, wait_payload = self.call("GET", "/wait?sid=%s&timeout=10" % a_sid)
        self.assertEqual(wait_status, 200, wait_payload)
        self.assertEqual(wait_payload["activity"], "done")

        kill_deadline = time.monotonic() + 3.0
        while is_running(worker_pid) and time.monotonic() < kill_deadline:
            time.sleep(0.05)
        self.assertFalse(is_running(worker_pid), "background worker must be terminated after /stop")


if __name__ == "__main__":
    unittest.main()
