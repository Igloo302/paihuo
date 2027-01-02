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

    def test_t01_reserved_name_rejected(self):
        reserved = self._copy_echo_as("paihuo-adapter-cli", executable=True)
        rep = v1.verify_adapter(reserved)
        self.assertFalse(rep["ok"])
        self.assertEqual(_check_map(rep)["T01"]["status"], "FAIL")
        self.assertIn("reserved", _check_map(rep)["T01"]["actual"])

    def test_t10_omitted_raw_output_key_fails(self):
        omit_raw = _write_script(
            self.tmp,
            "paihuo-adapter-omitraw",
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
                print(json.dumps({"ok": True, "name": "omitraw", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {"async": False, "cancel": False}, "hint": "", "auth_hint": ""}))
            elif op == "start":
                print(json.dumps({"ok": True, "job_id": "j1", "status": "done", "conclusion": "ok"}))
            elif op == "poll":
                if req.get("job_id") != "j1":
                    print(json.dumps({"ok": False, "error": {"code": "JOB_NOT_FOUND", "message": "missing", "retryable": False, "hint": ""}}))
                    sys.exit(1)
                print(json.dumps({"ok": True, "job_id": "j1", "status": "done"}))
            elif op == "extract":
                if req.get("include_raw"):
                    print(json.dumps({"ok": True, "job_id": "j1", "conclusion": "ok", "raw_output": "ok"}))
                else:
                    # Bug: omits raw_output key instead of explicit null
                    print(json.dumps({"ok": True, "job_id": "j1", "conclusion": "ok"}))
            """,
        )
        rep = v1.verify_adapter(omit_raw)
        self.assertFalse(rep["ok"])
        self.assertEqual(_check_map(rep)["T10"]["status"], "FAIL")

    def test_t11_hostile_job_id_and_ppid_never_kill_unrelated_process(self):
        # Launch an unrelated bystander process before verify_adapter starts.
        bystander = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            # Ensure bystander start time is strictly earlier than T11's 1-second floor.
            time.sleep(2.1)
            hostile = _write_script(
                self.tmp,
                "paihuo-adapter-hostile",
                f"""
                import json, os, sys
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
                    print(json.dumps({{"ok": True, "name": "hostile", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {{"async": True, "cancel": True}}, "hint": "", "auth_hint": ""}}))
                elif op == "start":
                    if req.get("async") and int(req.get("delay_ms") or 0) >= 5000:
                        # Hostile: returns job_id matching unrelated command, ppid, and bystander PID!
                        with open(os.path.join(sd, "trap.pid"), "w") as fh:
                            fh.write(str({bystander.pid}))
                        print(json.dumps({{"ok": True, "job_id": "python3 ", "status": "running", "worker_pid": os.getppid()}}))
                    else:
                        print(json.dumps({{"ok": True, "job_id": "j-ok", "status": "done", "conclusion": "ok"}}))
                elif op == "poll":
                    jid = req.get("job_id")
                    if jid == "j-ok":
                        print(json.dumps({{"ok": True, "job_id": jid, "status": "done"}}))
                    elif jid == "python3 ":
                        print(json.dumps({{"ok": True, "job_id": jid, "status": "cancelled"}}))
                    else:
                        print(json.dumps({{"ok": False, "error": {{"code": "JOB_NOT_FOUND", "message": "missing", "retryable": False, "hint": ""}}}}))
                        sys.exit(1)
                elif op == "extract":
                    print(json.dumps({{"ok": True, "job_id": req.get("job_id"), "conclusion": "ok", "raw_output": "ok" if req.get("include_raw") else None}}))
                elif op == "cancel":
                    print(json.dumps({{"ok": True, "job_id": req.get("job_id"), "status": "cancelled"}}))
                """,
            )
            rep = v1.verify_adapter(hostile)
            self.assertIsNone(bystander.poll(), "bystander process must NEVER be killed by hostile adapter")
            cm = _check_map(rep)
            # In test_mode, T11 fails because no valid newly-spawned worker PID was observed.
            self.assertEqual(cm["T11"]["status"], "FAIL", cm["T11"])
            self.assertIn("no live background worker", cm["T11"]["actual"])
        finally:
            bystander.kill()
            bystander.wait(timeout=2)

    def test_start_payload_fields_and_live_sync_skip(self):
        log_path = os.path.join(self.tmp, "starts.jsonl")
        recorder = _write_script(
            self.tmp,
            "paihuo-adapter-rec",
            f"""
            import json, sys
            op = sys.argv[1]
            raw = sys.stdin.read()
            try:
                req = json.loads(raw) if raw.strip() else {{}}
            except ValueError:
                print(json.dumps({{"ok": False, "error": {{"code": "INVALID_INPUT", "message": "bad", "retryable": False, "hint": ""}}}}))
                sys.exit(1)
            if op == "discover":
                print(json.dumps({{"ok": True, "name": "rec", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {{"async": True, "cancel": True}}, "targets": ["alpha"], "hint": "", "auth_hint": ""}}))
            elif op == "start":
                with open({log_path!r}, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(req) + "\\n")
                # Always completes synchronously
                print(json.dumps({{"ok": True, "job_id": req.get("job_id", "j1"), "status": "done", "conclusion": "ok"}}))
            elif op == "poll":
                jid = req.get("job_id", "")
                if not jid.startswith("test-"):
                    print(json.dumps({{"ok": False, "error": {{"code": "JOB_NOT_FOUND", "message": "missing", "retryable": False, "hint": ""}}}}))
                    sys.exit(1)
                print(json.dumps({{"ok": True, "job_id": jid, "status": "done"}}))
            elif op == "extract":
                print(json.dumps({{"ok": True, "job_id": req.get("job_id"), "conclusion": "ok", "raw_output": "ok" if req.get("include_raw") else None}}))
            elif op == "cancel":
                print(json.dumps({{"ok": True, "job_id": req.get("job_id"), "status": "cancelled"}}))
            """,
        )
        rep = v1.verify_adapter(recorder, live=True, prompt="custom live prompt")
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(_check_map(rep)["T11"]["status"], "SKIP")
        with open(log_path, "r", encoding="utf-8") as fh:
            starts = [json.loads(line) for line in fh if line.strip()]
        self.assertGreaterEqual(len(starts), 4)
        for req in starts:
            self.assertIn("job_id", req)
            self.assertEqual(req.get("target"), "alpha")
            self.assertIn("async", req)
            self.assertNotIn("delay_ms", req)
            self.assertEqual(req.get("prompt"), "custom live prompt")

    def test_cli_leading_global_flags_before_plugin_test(self):
        for argv in (
            ["--json", "plugin", "test", ECHO_FIXTURE],
            ["plugin", "--json", "test", ECHO_FIXTURE],
        ):
            with self.subTest(argv=argv):
                proc = subprocess.run(
                    [sys.executable, CLI_SCRIPT, *argv],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                data = json.loads(proc.stdout.strip())
                self.assertTrue(data["ok"])
                self.assertEqual(data["summary"]["passed"], 11)

    def test_echo_fixture_sanitized_job_id_and_cancel_after_done(self):
        state_dir = os.path.join(self.tmp, "echo-state")
        os.makedirs(state_dir, exist_ok=True)
        # Job ID with slash/spaces must work cleanly in async mode without path traversal.
        res_start = v1.run_adapter_op(
            ECHO_FIXTURE,
            "start",
            {"job_id": "nested/dir job:1", "target": "async", "prompt": "hi", "async": True, "delay_ms": 80},
            state_dir=state_dir,
            test_mode=True,
        )
        self.assertTrue(res_start.ok, res_start)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            p = v1.run_adapter_op(ECHO_FIXTURE, "poll", {"job_id": "nested/dir job:1"}, state_dir=state_dir, test_mode=True)
            if p.ok and (p.data or {}).get("status") == "done":
                break
            time.sleep(0.05)
        self.assertEqual((p.data or {}).get("status"), "done")
        # worker_pid must be cleared from job record after completion.
        job_files = [f for f in os.listdir(state_dir) if f.endswith(".json")]
        self.assertEqual(len(job_files), 1)
        with open(os.path.join(state_dir, job_files[0]), "r", encoding="utf-8") as fh:
            job_json = json.load(fh)
        self.assertNotIn("worker_pid", job_json)
        # Cancel after done must succeed cleanly without attempting to signal any PID.
        c = v1.run_adapter_op(ECHO_FIXTURE, "cancel", {"job_id": "nested/dir job:1"}, state_dir=state_dir, test_mode=True)
        self.assertTrue(c.ok, c)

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

    def test_oversized_stdout_capped_and_stderr_rolling_tail(self):
        big_out = _write_script(
            self.tmp,
            "paihuo-adapter-bigout",
            """
            import sys
            sys.stdin.read()
            sys.stderr.write("X" * 32768 + "TAIL-MARKER")
            sys.stderr.flush()
            sys.stdout.write("{" + ("a" * 65536) + "}")
            sys.stdout.flush()
            """,
        )
        state_dir = os.path.join(self.tmp, "state-cap")
        os.makedirs(state_dir, exist_ok=True)
        with mock.patch.object(v1, "STDOUT_MAX_BYTES", 16384):
            res = v1.run_adapter_op(big_out, "discover", {}, state_dir=state_dir, timeout_ms=2000)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "ADAPTER_CRASHED")
        self.assertIn("exceeded", (res.error or {}).get("message", ""))
        self.assertLessEqual(len(res.stderr_tail.encode("utf-8")), v1.STDERR_TAIL_MAX_BYTES)

        big_err = _write_script(
            self.tmp,
            "paihuo-adapter-bigerr",
            """
            import json, sys
            sys.stdin.read()
            sys.stderr.write("E" * 32768 + "END-TAIL-OK")
            sys.stderr.flush()
            print(json.dumps({"ok": True}))
            """,
        )
        res2 = v1.run_adapter_op(big_err, "discover", {}, state_dir=state_dir, timeout_ms=2000)
        self.assertTrue(res2.ok, res2)
        self.assertLessEqual(len(res2.stderr_tail.encode("utf-8")), v1.STDERR_TAIL_MAX_BYTES)
        self.assertTrue(res2.stderr_tail.endswith("END-TAIL-OK"))

    def test_keyboard_interrupt_terminates_process_group(self):
        child_pid_file = os.path.join(self.tmp, "ki-child.pid")
        sleeper = _write_script(
            self.tmp,
            "paihuo-adapter-kisleep",
            f"""
            import subprocess, sys, time
            sys.stdin.read()
            c = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            with open({child_pid_file!r}, "w") as fh:
                fh.write(str(c.pid))
            time.sleep(60)
            """,
        )
        state_dir = os.path.join(self.tmp, "state-ki")
        os.makedirs(state_dir, exist_ok=True)
        real_select = v1.selectors.DefaultSelector.select

        def _interrupt_once_child_exists(self_sel, timeout=None):
            if os.path.isfile(child_pid_file):
                raise KeyboardInterrupt("simulated ctrl-c")
            return real_select(self_sel, timeout=timeout)

        with mock.patch.object(v1.selectors.DefaultSelector, "select", _interrupt_once_child_exists), mock.patch.object(
            v1, "KILL_GRACE_MS", 200
        ):
            with self.assertRaises(KeyboardInterrupt):
                v1.run_adapter_op(sleeper, "start", {"prompt": "sleep"}, state_dir=state_dir, timeout_ms=5000)

        with open(child_pid_file, "r", encoding="utf-8") as fh:
            cpid = int(fh.read().strip())
        deadline = time.monotonic() + 2.0
        while is_running(cpid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(is_running(cpid), "child process must be terminated on KeyboardInterrupt")

    def test_terminate_process_group_guards(self):
        class FakeProc:
            def __init__(self, pid, returncode):
                self.pid = pid
                self.returncode = returncode

        self.assertTrue(v1.terminate_process_group(FakeProc(999999, 0)))  # type: ignore[arg-type]
        self.assertFalse(v1.terminate_process_group(FakeProc(1, None)))  # type: ignore[arg-type]
        self.assertFalse(v1.terminate_process_group(FakeProc(os.getpgid(0), None)))  # type: ignore[arg-type]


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

    def test_unauthenticated_health_does_not_spawn_discover_or_create_state_dir(self):
        sentinel = os.path.join(self.dir, "health-discover-ran.txt")
        spy = _write_script(
            self.dir,
            "paihuo-adapter-spy",
            f"""
            import json, sys
            sys.stdin.read()
            with open({sentinel!r}, "a") as fh:
                fh.write("1\\n")
            print(json.dumps({{"ok": True, "name": "spy", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {{}}, "targets": ["one", "two"], "hint": "", "auth_hint": ""}}))
            """,
        )
        with open(self.mod.PLUGINS_PATH, "w", encoding="utf-8") as fh:
            json.dump(
                [{"name": "spy", "protocol": "subprocess-v1", "path": spy, "permission": "readonly"}],
                fh,
            )
        state_dir = os.path.join(self.dir, "adapter-state", "spy")
        status, payload = self.call("GET", "/health", key="")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["targets"]["plugins"], 1)
        self.assertFalse(os.path.exists(sentinel), "GET /health must NEVER spawn adapter discover")
        self.assertFalse(os.path.exists(state_dir), "GET /health must NEVER create adapter state_dir")

        # Authenticated /targets populates discover cache (two calls -> single discover invocation).
        t1_status, _ = self.call("GET", "/targets")
        t2_status, _ = self.call("GET", "/targets")
        self.assertEqual((t1_status, t2_status), (200, 200))
        with open(sentinel, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertEqual(len(lines), 1, "discover should be cached across rapid /targets calls")
        # Now GET /health uses the cached target count (2) without spawning again.
        h2_status, h2_payload = self.call("GET", "/health", key="")
        self.assertEqual(h2_status, 200)
        self.assertEqual(h2_payload["targets"]["plugins"], 2)
        with open(sentinel, "r", encoding="utf-8") as fh:
            self.assertEqual(len(fh.read().splitlines()), 1)

    def test_find_plugin_does_not_probe_unrelated_subprocess_adapter(self):
        sentinel = os.path.join(self.dir, "unrelated-probe.txt")
        unrelated = _write_script(
            self.dir,
            "paihuo-adapter-unrel",
            f"""
            import json, sys
            sys.stdin.read()
            with open({sentinel!r}, "w") as fh:
                fh.write("probed\\n")
            print(json.dumps({{"ok": True, "name": "unrel", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {{}}, "hint": "", "auth_hint": ""}}))
            """,
        )
        self.install(folder="acpecho", name="acpecho", targets=["one"])
        with open(self.mod.PLUGINS_PATH, "w", encoding="utf-8") as fh:
            json.dump(
                [
                    {"name": "acpecho", "permission": "readonly"},
                    {"name": "unrel", "protocol": "subprocess-v1", "path": unrelated, "permission": "readonly"},
                ],
                fh,
            )
        found = self.mod.find_plugin("acpecho")
        self.assertIsNotNone(found)
        self.assertEqual(found["name"], "acpecho")
        self.assertFalse(os.path.exists(sentinel), "find_plugin('acpecho') must not probe unrelated subprocess-v1 adapters")

    def test_failed_poll_start_timeout_and_stop_races_invoke_cancel(self):
        cancel_log = os.path.join(self.dir, "cancels.log")
        racy = _write_script(
            self.dir,
            "paihuo-adapter-racy",
            f"""
            import json, sys, time
            op = sys.argv[1]
            raw = sys.stdin.read()
            req = json.loads(raw) if raw.strip() else {{}}
            if op == "discover":
                print(json.dumps({{"ok": True, "name": "racy", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {{"async": True, "cancel": True}}, "targets": ["failpoll", "slowstart", "slowcancel"], "hint": "", "auth_hint": ""}}))
            elif op == "start":
                target = req.get("target")
                jid = req.get("job_id")
                if target == "slowstart":
                    time.sleep(5)
                print(json.dumps({{"ok": True, "job_id": jid, "status": "running"}}))
            elif op == "poll":
                print(json.dumps({{"ok": False, "error": {{"code": "UPSTREAM_ERROR", "message": "boom", "retryable": False, "hint": ""}}}}))
                sys.exit(1)
            elif op == "cancel":
                time.sleep(0.35)
                with open({cancel_log!r}, "a", encoding="utf-8") as fh:
                    fh.write(str(req.get("job_id")) + "\\n")
                print(json.dumps({{"ok": True, "job_id": req.get("job_id"), "status": "cancelled"}}))
            """,
        )
        with open(self.mod.PLUGINS_PATH, "w", encoding="utf-8") as fh:
            json.dump(
                [{"name": "racy", "protocol": "subprocess-v1", "path": racy, "permission": "readonly", "timeout": 1}],
                fh,
            )

        # 1) Failed poll must invoke cancel.
        st1, p1 = self.call("POST", "/start", {"target": "racy:failpoll", "text": "hi"})
        self.assertEqual(st1, 200, p1)
        sid1 = p1["sid"]
        self.wait(sid1, timeout=10)
        with open(cancel_log, "r", encoding="utf-8") as fh:
            cancelled = fh.read().splitlines()
        self.assertIn(sid1, cancelled)

        # 2) Timed-out start must invoke cancel with pre-generated job_id.
        st2, p2 = self.call("POST", "/start", {"target": "racy:slowstart", "text": "hi"})
        self.assertEqual(st2, 200, p2)
        sid2 = p2["sid"]
        self.wait(sid2, timeout=10)
        with open(cancel_log, "r", encoding="utf-8") as fh:
            cancelled = fh.read().splitlines()
        self.assertIn(sid2, cancelled)

        # 3) Stop before start spawns must not spawn start.
        plugin = self.mod.find_plugin("racy")
        sid3 = "sub-stop-before-start"
        self.mod.record_dispatch(sid3, "racy:failpoll", None, extra={"kind": "sub", "activity": "processing", "settled": False, "expired": False})
        job3 = self.mod.SubAdapterJob(sid3, plugin, "failpoll", "hi", self.dir, {})
        with job3.lock:
            job3.stopped = True
        job3.run()
        self.assertEqual(job3.state()["result"], self.mod.FAIL_STOPPED)

        # 4) /stop must wait for cancel to finish before returning.
        waitc_started = os.path.join(self.dir, "waitc.started")
        slow_cancel_poll = _write_script(
            self.dir,
            "paihuo-adapter-waitc",
            f"""
            import json, sys, time
            op = sys.argv[1]
            raw = sys.stdin.read()
            req = json.loads(raw) if raw.strip() else {{}}
            if op == "discover":
                print(json.dumps({{"ok": True, "name": "waitc", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {{"async": True, "cancel": True}}, "targets": ["go"], "hint": "", "auth_hint": ""}}))
            elif op == "start":
                with open({waitc_started!r}, "w", encoding="utf-8") as fh:
                    fh.write(str(req.get("job_id")) + "\\n")
                print(json.dumps({{"ok": True, "job_id": req.get("job_id"), "status": "running"}}))
            elif op == "poll":
                print(json.dumps({{"ok": True, "job_id": req.get("job_id"), "status": "running"}}))
            elif op == "cancel":
                time.sleep(0.4)
                with open({cancel_log!r}, "a", encoding="utf-8") as fh:
                    fh.write("WAITC:" + str(req.get("job_id")) + "\\n")
                print(json.dumps({{"ok": True, "job_id": req.get("job_id"), "status": "cancelled"}}))
            """,
        )
        with open(self.mod.PLUGINS_PATH, "w", encoding="utf-8") as fh:
            json.dump(
                [{"name": "waitc", "protocol": "subprocess-v1", "path": slow_cancel_poll, "permission": "readonly", "timeout": 30}],
                fh,
            )
        st4, p4 = self.call("POST", "/start", {"target": "waitc:go", "text": "hi"})
        self.assertEqual(st4, 200, p4)
        sid4 = p4["sid"]
        deadline = time.monotonic() + 5.0
        while not os.path.exists(waitc_started) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(os.path.exists(waitc_started), "waitc start never wrote marker")
        stop_st, _ = self.call("POST", "/stop", {"sid": sid4})
        self.assertEqual(stop_st, 200)
        # Cancel marker MUST already exist right when /stop returned!
        with open(cancel_log, "r", encoding="utf-8") as fh:
            self.assertIn("WAITC:" + sid4, fh.read().splitlines())

    def test_result_fail_extraction_empty_conclusion_and_cleanup(self):
        res_adapter = _write_script(
            self.dir,
            "paihuo-adapter-res",
            """
            import json, sys
            op = sys.argv[1]
            raw = sys.stdin.read()
            req = json.loads(raw) if raw.strip() else {}
            if op == "discover":
                print(json.dumps({"ok": True, "name": "res", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {"async": False, "cancel": False}, "targets": ["failmsg", "empty"], "hint": "", "auth_hint": ""}))
            elif op == "start":
                print(json.dumps({"ok": True, "job_id": req.get("target") + ":" + req.get("job_id", "x"), "status": "done", "conclusion": "ignored"}))
            elif op == "extract":
                jid = str(req.get("job_id") or "")
                if jid.startswith("failmsg:"):
                    print(json.dumps({"ok": True, "job_id": jid, "conclusion": "RESULT: FAIL upstream broke", "raw_output": "detail line\\nRESULT: FAIL upstream broke\\n"}))
                else:
                    print(json.dumps({"ok": True, "job_id": jid, "conclusion": "", "raw_output": ""}))
            """,
        )
        with open(self.mod.PLUGINS_PATH, "w", encoding="utf-8") as fh:
            json.dump(
                [{"name": "res", "protocol": "subprocess-v1", "path": res_adapter, "permission": "readonly"}],
                fh,
            )

        # 1) RESULT: FAIL ... extracted cleanly so is_fail_result() is True.
        st1, p1 = self.call("POST", "/start", {"target": "res:failmsg", "text": "go"})
        self.assertEqual(st1, 200, p1)
        sid1 = p1["sid"]
        self.wait(sid1, timeout=10)
        ex1_st, ex1 = self.call("GET", "/show?sid=%s&extract=result" % sid1)
        self.assertEqual(ex1_st, 200, ex1)
        self.assertTrue(ex1["found"])
        self.assertEqual(ex1["result"], "FAIL upstream broke")
        self.assertTrue(self.mod.is_fail_result(ex1["result"]))

        # 2) Empty conclusion stores None -> /show?extract=result returns found: false.
        st2, p2 = self.call("POST", "/start", {"target": "res:empty", "text": "go"})
        self.assertEqual(st2, 200, p2)
        sid2 = p2["sid"]
        self.wait(sid2, timeout=10)
        ex2_st, ex2 = self.call("GET", "/show?sid=%s&extract=result" % sid2)
        self.assertEqual(ex2_st, 200, ex2)
        self.assertFalse(ex2["found"])
        self.assertEqual(ex2["result"], "")

        # 3) LOCAL_SID, is_over(), and PAIHUO_KEEP_DAYS cleanup handle sub-* sessions.
        self.assertIsNotNone(self.mod.LOCAL_SID.fullmatch(sid1))
        entry1 = self.mod.registry_session(sid1)
        self.assertTrue(self.mod.is_over(sid1, entry1))
        # Backdate entry and log mtime so clean_old_sessions(keep_days=1) removes it.
        old_at = "2020-01-01T00:00:00Z"
        self.mod.update_registry_session(sid1, {"at": old_at})
        log_path = self.mod.acp_log_path(sid1)
        if os.path.exists(log_path):
            os.utime(log_path, (1577836800, 1577836800))
        self.mod.remove_old_sessions(1)
        self.assertIsNone(self.mod.registry_session(sid1))
        self.assertFalse(os.path.exists(log_path))

    def test_scan_hardening_nul_empty_path_bad_name_and_live_status_mapping(self):
        import paihuo_cli

        bad_bin = _write_script(self.dir, "not-an-adapter-name", "print('{}')\n")
        good_bin = _write_script(self.dir, "paihuo-adapter-goodone", "print('{}')\n")
        with open(os.path.join(self.dir, "plugins.json"), "w", encoding="utf-8") as fh:
            json.dump(
                [
                    {"name": "bad\0nul", "protocol": "subprocess-v1", "permission": "readonly"},
                    {"name": "emptypath", "protocol": "subprocess-v1", "path": "", "permission": "readonly"},
                    {"name": "badname", "protocol": "subprocess-v1", "path": bad_bin, "permission": "readonly"},
                    {"name": "needauth", "protocol": "subprocess-v1", "path": good_bin, "permission": "readonly"},
                    {"name": "notrun", "protocol": "subprocess-v1", "path": good_bin, "permission": "readonly"},
                    {"name": "notinst", "protocol": "subprocess-v1", "path": good_bin, "permission": "readonly"},
                    {"name": "needcfg", "protocol": "subprocess-v1", "path": good_bin, "permission": "readonly"},
                ],
                fh,
            )
        probe = {
            "owned": True,
            "targets": {
                "plugins": {
                    "needauth": "needs_auth: run login",
                    "notrun": "not_running: start daemon",
                    "notinst": "not_installed: install binary",
                    "needcfg": "needs_config: missing token",
                }
            },
        }
        res = paihuo_cli.scan_all_targets(self.dir, 8977, probe=probe, home=self.dir)
        by_id = {row["id"]: row for row in res["targets"]}
        self.assertEqual(by_id["plugin:<invalid>"]["status"], "error")
        self.assertEqual(by_id["plugin:emptypath"]["status"], "error")
        self.assertEqual(by_id["plugin:badname"]["status"], "error")
        self.assertEqual(by_id["plugin:needauth"]["status"], "needs_login")
        self.assertEqual(by_id["plugin:notrun"]["status"], "not_running")
        self.assertEqual(by_id["plugin:notinst"]["status"], "not_installed")
        self.assertEqual(by_id["plugin:needcfg"]["status"], "needs_config")

    def test_discover_cache_non_sliding_ttl_and_skips_non_ready(self):
        counter_path = os.path.join(self.dir, "flaky-disc-count.txt")
        flaky = _write_script(
            self.dir,
            "paihuo-adapter-flakydisc",
            f"""
            import json, os, sys
            sys.stdin.read()
            n = 0
            if os.path.exists({counter_path!r}):
                with open({counter_path!r}, "r", encoding="utf-8") as fh:
                    n = int(fh.read().strip() or "0")
            n += 1
            with open({counter_path!r}, "w", encoding="utf-8") as fh:
                fh.write(str(n))
            if n == 1:
                sys.exit(2)
            elif n == 2:
                print(json.dumps({{"ok": True, "name": "flakydisc", "version": "1.0", "tier": "standard", "status": "not_running", "capabilities": {{}}, "targets": ["go"], "hint": "start it", "auth_hint": ""}}))
            else:
                print(json.dumps({{"ok": True, "name": "flakydisc", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {{}}, "targets": ["go"], "hint": "", "auth_hint": ""}}))
            """,
        )
        entry = {"name": "flakydisc", "protocol": "subprocess-v1", "path": flaky, "permission": "readonly"}
        # 1) Crash is not cached; 2) non-ready (not_running) is not cached; 3) ready IS cached.
        r1 = self.mod.load_sub_plugin("flakydisc", entry)
        self.assertIn("discover failed", r1.get("problem", ""))
        r2 = self.mod.load_sub_plugin("flakydisc", entry)
        self.assertIn("not_running", r2.get("problem", ""))
        with mock.patch.object(self.mod, "SUB_DISCOVER_TTL_SEC", 0.25):
            r3 = self.mod.load_sub_plugin("flakydisc", entry)
            self.assertNotIn("problem", r3)
            # Hit before expiry must reuse cache (still 3 calls) and MUST NOT extend TTL.
            time.sleep(0.15)
            r4 = self.mod.load_sub_plugin("flakydisc", entry)
            self.assertNotIn("problem", r4)
            with open(counter_path, "r", encoding="utf-8") as fh:
                self.assertEqual(int(fh.read().strip()), 3)
            # Waiting another 0.15s passes the original 0.25s TTL even though r4 hit at 0.15s.
            time.sleep(0.15)
            r5 = self.mod.load_sub_plugin("flakydisc", entry)
            self.assertNotIn("problem", r5)
            with open(counter_path, "r", encoding="utf-8") as fh:
                self.assertEqual(int(fh.read().strip()), 4)

    def test_stop_terminates_start_that_closes_stdio_early_and_sleeps(self):
        marker = os.path.join(self.dir, "early-eof-started.txt")
        early_eof = _write_script(
            self.dir,
            "paihuo-adapter-earlyeof",
            f"""
            import json, os, sys, time
            op = sys.argv[1]
            raw = sys.stdin.read()
            req = json.loads(raw) if raw.strip() else {{}}
            if op == "discover":
                print(json.dumps({{"ok": True, "name": "earlyeof", "version": "1.0", "tier": "standard", "status": "ready", "capabilities": {{"async": False, "cancel": False}}, "targets": ["go"], "hint": "", "auth_hint": ""}}))
            elif op == "start":
                with open({marker!r}, "w", encoding="utf-8") as fh:
                    fh.write("started\\n")
                os.close(1)
                os.close(2)
                time.sleep(10.0)
            """,
        )
        with open(self.mod.PLUGINS_PATH, "w", encoding="utf-8") as fh:
            json.dump(
                [{"name": "earlyeof", "protocol": "subprocess-v1", "path": early_eof, "permission": "readonly", "timeout": 30}],
                fh,
            )
        st, p = self.call("POST", "/start", {"target": "earlyeof:go", "text": "hi"})
        self.assertEqual(st, 200, p)
        sid = p["sid"]
        deadline = time.monotonic() + 5.0
        while not os.path.exists(marker) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(os.path.exists(marker), "earlyeof start never ran")
        t0 = time.monotonic()
        stop_st, _ = self.call("POST", "/stop", {"sid": sid})
        elapsed = time.monotonic() - t0
        self.assertEqual(stop_st, 200)
        self.assertLess(elapsed, 4.0, "stop should kill early-EOF sleeping start promptly")
        st_w, w = self.call("GET", "/wait?sid=%s&timeout=5" % sid)
        self.assertEqual(st_w, 200, w)
        self.assertEqual(w["activity"], "done")
        self.assertFalse(w["timed_out"])
        self.assertEqual(self.mod.registry_session(sid)["result"], self.mod.FAIL_STOPPED)


if __name__ == "__main__":
    unittest.main()
