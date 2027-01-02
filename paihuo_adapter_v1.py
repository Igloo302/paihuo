#!/usr/bin/env python3
"""Short-lived subprocess adapter Protocol v1 and black-box contract verifier.

Python 3.9+ standard library only. Unix-first (`start_new_session=True`,
process-group SIGTERM -> 2000ms -> SIGKILL teardown). Coexists cleanly with
existing ACP v1 plugins (`docs/plugins.md`).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    NamedTuple,
    NoReturn,
    Optional,
    Sequence,
    Set,
    Tuple,
)

PROTOCOL_VERSION = 1
ADAPTER_PREFIX = "paihuo-adapter-"
ADAPTER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
ADAPTER_RESERVED = frozenset(("acp", "cli", "a2a", "island", "paihuo"))
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

VALID_OPS = ("discover", "start", "poll", "extract", "cancel")
VALID_TIERS = ("standard", "experimental")
VALID_DISCOVER_STATUSES = (
    "ready",
    "needs_auth",
    "not_installed",
    "not_running",
    "needs_config",
    "disabled",
    "error",
)
VALID_JOB_STATUSES = ("queued", "running", "done", "failed", "cancelled")

DISCOVER_TIMEOUT_MS = 2000
POLL_TIMEOUT_MS = 1500
DEFAULT_START_TIMEOUT_MS = 30000
DEFAULT_EXTRACT_TIMEOUT_MS = 15000
DEFAULT_CANCEL_TIMEOUT_MS = 10000
KILL_GRACE_MS = 2000
STDERR_TAIL_MAX_BYTES = 4096

STANDARD_ERROR_CODES = frozenset(
    (
        "NOT_INSTALLED",
        "NEEDS_AUTH",
        "AUTH_EXPIRED",
        "INVALID_INPUT",
        "JOB_NOT_FOUND",
        "UPSTREAM_RATE_LIMIT",
        "UPSTREAM_ERROR",
        "TIMEOUT",
        "CANCELLED",
        "INTERNAL_ERROR",
    )
)
FRAMEWORK_ERROR_CODES = frozenset(("ADAPTER_CRASHED", "ADAPTER_TIMEOUT"))

BASE_ENV_KEYS = frozenset(
    ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR", "TZ")
)
STRIPPED_ENV_KEYS = frozenset(("VIRTUAL_ENV", "PYTHONPATH", "NODE_OPTIONS"))
SECRET_CONFIG_FILES = ("a2a-targets.json", "nodes.json", "pull-targets.json")

# Matches CSI, OSC, and 2-byte ANSI escape sequences.
ANSI_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)

USAGE = 'paihuo plugin test <adapter-path> [--live] [--prompt "TEXT"] [--strict] [--json]'
HELP_TEXT = """用法：%s

子命令：
  paihuo plugin test <adapter-path>   按 Protocol v1 合约执行黑盒测试（T01–T11）

选项：
  --live                 真实模式（不注入 PAIHUO_TEST_MODE=1，使用真实上游）
  --prompt TEXT          测试时发送给 start 的提示词
  --strict               将 SKIP 视为失败（退出码 1）
  --json                 输出单行 JSON 报告（也可用 PAIHUO_JSON=1）
  -h, --help             显示本帮助

退出码：
  0    全部通过（非 --strict 下允许 SKIP）
  1    存在 FAIL（或在 --strict 下存在 SKIP）
  2    命令行参数无效
  130  操作被用户中断（Ctrl-C）""" % USAGE


class AdapterCallResult(NamedTuple):
    ok: bool
    op: str
    exit_code: Optional[int]
    duration_ms: int
    data: Optional[Dict[str, Any]]
    error: Optional[Dict[str, Any]]
    code: str
    timed_out: bool
    stdout_raw: str
    stdout_pure: bool
    stdout_purity_error: str
    stderr_tail: str


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def has_ansi(text: str) -> bool:
    return ANSI_RE.search(text) is not None


def validate_adapter_name(path_or_name: str) -> Tuple[bool, str, str]:
    """Validate `paihuo-adapter-{name}` naming where `{name}` matches `^[a-z0-9][a-z0-9-]{0,31}$`."""
    base = os.path.basename(path_or_name.rstrip(os.sep))
    if not base.startswith(ADAPTER_PREFIX):
        return (
            False,
            "",
            "executable basename %r must start with %r" % (base, ADAPTER_PREFIX),
        )
    name = base[len(ADAPTER_PREFIX) :]
    if not ADAPTER_NAME_RE.fullmatch(name):
        return (
            False,
            "",
            "adapter name %r must match ^[a-z0-9][a-z0-9-]{0,31}$" % (name,),
        )
    return True, name, ""


def _extract_token_env_names(obj: Any, out: Set[str]) -> None:
    if isinstance(obj, dict):
        tok = obj.get("token_env")
        if isinstance(tok, str) and tok.strip():
            out.add(tok.strip())
        for val in obj.values():
            if isinstance(val, (dict, list)):
                _extract_token_env_names(val, out)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _extract_token_env_names(item, out)


def collect_secret_env_names(base_dir: Optional[str]) -> Set[str]:
    """Collect every `token_env` referenced in a2a-targets.json / nodes.json / pull-targets.json."""
    names: Set[str] = set()
    if not base_dir or not os.path.isdir(base_dir):
        return names
    for filename in SECRET_CONFIG_FILES:
        path = os.path.join(base_dir, filename)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError, RecursionError):
            continue
        _extract_token_env_names(data, names)
    return names


def adapter_env(
    state_dir: str,
    timeout_ms: int,
    *,
    declared_env: Optional[Sequence[str]] = None,
    test_mode: bool = False,
    base_dir: Optional[str] = None,
    extra_secret_names: Optional[Iterable[str]] = None,
    source_env: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Build a strictly scrubbed environment for a short-lived Protocol v1 adapter."""
    env_src = os.environ if source_env is None else source_env
    secrets = collect_secret_env_names(base_dir)
    if extra_secret_names:
        secrets.update(n for n in extra_secret_names if isinstance(n, str) and n)

    allowed_declared: Set[str] = set()
    for name in declared_env or ():
        if isinstance(name, str) and ENV_NAME_RE.fullmatch(name):
            allowed_declared.add(name)

    out: Dict[str, str] = {}
    for key, value in env_src.items():
        if key in STRIPPED_ENV_KEYS:
            continue
        if key.startswith("PAIHUO_"):
            continue
        if key in secrets:
            continue
        if key in BASE_ENV_KEYS or key.startswith("LC_") or key in allowed_declared:
            out[key] = value

    out["PAIHUO_PROTOCOL_VERSION"] = str(PROTOCOL_VERSION)
    out["PAIHUO_STATE_DIR"] = str(state_dir)
    out["PAIHUO_TIMEOUT_MS"] = str(int(timeout_ms))
    if test_mode:
        out["PAIHUO_TEST_MODE"] = "1"
    return out


def _tail_bytes(raw: bytes, limit: int = STDERR_TAIL_MAX_BYTES) -> bytes:
    if len(raw) <= limit:
        return raw
    return raw[-limit:]


def terminate_process_group(
    proc: subprocess.Popen,
    grace_ms: int = KILL_GRACE_MS,
) -> bool:
    """Send SIGTERM to `-pgid`, wait up to `grace_ms`, then SIGKILL and reap.

    Returns True if the process group exited cleanly on SIGTERM, False if SIGKILL was needed.
    """
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        pgid = proc.pid

    def _signal_group(sig: int) -> bool:
        try:
            os.killpg(pgid, sig)
            return True
        except OSError:
            return False

    _signal_group(signal.SIGTERM)
    deadline = time.monotonic() + (max(0, grace_ms) / 1000.0)
    while time.monotonic() < deadline:
        if proc.poll() is not None and not _signal_group(0):
            return True
        time.sleep(0.02)

    if proc.poll() is not None and not _signal_group(0):
        return True

    _signal_group(signal.SIGKILL)
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass
    return False


def _parse_pure_json_stdout(stdout_bytes: bytes) -> Tuple[bool, Optional[Dict[str, Any]], str, str]:
    """Validate stdout contains ONLY a single valid UTF-8 JSON object without ANSI or noise."""
    try:
        text = stdout_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return False, None, "stdout is not valid UTF-8: %s" % exc, stdout_bytes.decode("utf-8", "replace")

    if has_ansi(text):
        return False, None, "stdout contains ANSI escape sequences", text

    if not text or not text.strip():
        return False, None, "stdout is empty", text

    # Allow an optional single trailing newline (\n or \r\n), but no leading/trailing noise lines.
    trimmed_eol = text[:-2] if text.endswith("\r\n") else (text[:-1] if text.endswith("\n") else text)
    if trimmed_eol != trimmed_eol.strip():
        return False, None, "stdout contains leading or trailing whitespace/extra lines", text

    decoder = json.JSONDecoder()
    try:
        obj, end = decoder.raw_decode(trimmed_eol)
    except ValueError as exc:
        return False, None, "stdout is not valid JSON: %s" % exc, text

    if end != len(trimmed_eol):
        return False, None, "stdout contains trailing text or multiple JSON objects", text

    if not isinstance(obj, dict):
        return False, None, "stdout JSON root must be an object", text

    return True, obj, "", text


def _normalize_error_obj(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    code = raw.get("code")
    message = raw.get("message")
    if not isinstance(code, str) or not code.strip():
        return None
    if not isinstance(message, str):
        return None
    retryable = raw.get("retryable", False)
    if not isinstance(retryable, bool):
        return None
    hint = raw.get("hint", "")
    if hint is not None and not isinstance(hint, str):
        return None
    return {
        "code": code.strip(),
        "message": message,
        "retryable": retryable,
        "hint": hint or "",
    }


def _effective_timeout_ms(op: str, timeout_ms: Optional[int]) -> int:
    if op == "discover":
        val = DISCOVER_TIMEOUT_MS if timeout_ms is None else int(timeout_ms)
        return max(1, min(val, DISCOVER_TIMEOUT_MS))
    if op == "poll":
        val = POLL_TIMEOUT_MS if timeout_ms is None else int(timeout_ms)
        return max(1, min(val, POLL_TIMEOUT_MS))
    defaults = {
        "start": DEFAULT_START_TIMEOUT_MS,
        "extract": DEFAULT_EXTRACT_TIMEOUT_MS,
        "cancel": DEFAULT_CANCEL_TIMEOUT_MS,
    }
    val = defaults.get(op, DEFAULT_START_TIMEOUT_MS) if timeout_ms is None else int(timeout_ms)
    return max(1, val)


def run_adapter_op(
    adapter_path: str,
    op: str,
    payload: Optional[Dict[str, Any]] = None,
    *,
    raw_stdin: Optional[bytes] = None,
    state_dir: str,
    timeout_ms: Optional[int] = None,
    declared_env: Optional[Sequence[str]] = None,
    test_mode: bool = False,
    base_dir: Optional[str] = None,
    extra_secret_names: Optional[Iterable[str]] = None,
    cwd: Optional[str] = None,
    on_spawn: Optional[Callable[[subprocess.Popen], None]] = None,
) -> AdapterCallResult:
    """Invoke `<adapter_path> <op>` under Protocol v1 contract."""
    if op not in VALID_OPS:
        raise ValueError("unsupported adapter op: %r" % (op,))

    eff_timeout_ms = _effective_timeout_ms(op, timeout_ms)
    env = adapter_env(
        state_dir=state_dir,
        timeout_ms=eff_timeout_ms,
        declared_env=declared_env,
        test_mode=test_mode,
        base_dir=base_dir,
        extra_secret_names=extra_secret_names,
    )

    if raw_stdin is not None:
        stdin_bytes = raw_stdin
    else:
        body = dict(payload) if payload is not None else {}
        body.setdefault("protocol", PROTOCOL_VERSION)
        stdin_bytes = (
            json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")

    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            [adapter_path, op],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=env,
            start_new_session=True,
            shell=False,
        )
    except OSError as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        err = {
            "code": "ADAPTER_CRASHED",
            "message": "failed to spawn adapter: %s" % exc,
            "retryable": False,
            "hint": "Check executable path, permissions (+x), and shebang.",
        }
        return AdapterCallResult(
            ok=False,
            op=op,
            exit_code=None,
            duration_ms=elapsed_ms,
            data=None,
            error=err,
            code="ADAPTER_CRASHED",
            timed_out=False,
            stdout_raw="",
            stdout_pure=False,
            stdout_purity_error=str(exc),
            stderr_tail="",
        )

    if on_spawn is not None:
        try:
            on_spawn(proc)
        except Exception:
            pass

    try:
        stdout_bytes, stderr_bytes = proc.communicate(
            input=stdin_bytes, timeout=eff_timeout_ms / 1000.0
        )
    except subprocess.TimeoutExpired as exc:
        terminate_process_group(proc, grace_ms=KILL_GRACE_MS)
        out_b = exc.stdout if isinstance(exc.stdout, bytes) else b""
        err_b = exc.stderr if isinstance(exc.stderr, bytes) else b""
        try:
            rem_out, rem_err = proc.communicate(timeout=0.5)
            if rem_out:
                out_b += rem_out
            if rem_err:
                err_b += rem_err
        except Exception:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        elapsed_ms = int((time.monotonic() - started) * 1000)
        stderr_tail = _tail_bytes(err_b).decode("utf-8", "replace")
        err = {
            "code": "ADAPTER_TIMEOUT",
            "message": "%s timed out after %dms" % (op, eff_timeout_ms),
            "retryable": True,
            "hint": "Ensure %s finishes within %dms and closes stdout." % (op, eff_timeout_ms),
        }
        return AdapterCallResult(
            ok=False,
            op=op,
            exit_code=proc.returncode,
            duration_ms=elapsed_ms,
            data=None,
            error=err,
            code="ADAPTER_TIMEOUT",
            timed_out=True,
            stdout_raw=out_b.decode("utf-8", "replace"),
            stdout_pure=False,
            stdout_purity_error="timed out",
            stderr_tail=stderr_tail,
        )

    elapsed_ms = int((time.monotonic() - started) * 1000)
    stderr_tail = _tail_bytes(stderr_bytes).decode("utf-8", "replace")
    pure, obj, purity_err, stdout_text = _parse_pure_json_stdout(stdout_bytes)

    if not pure or obj is None:
        err = {
            "code": "ADAPTER_CRASHED",
            "message": "invalid stdout from %s (exit %s): %s" % (op, proc.returncode, purity_err),
            "retryable": False,
            "hint": "Write exactly one UTF-8 JSON object to stdout and log diagnostics to stderr.",
        }
        return AdapterCallResult(
            ok=False,
            op=op,
            exit_code=proc.returncode,
            duration_ms=elapsed_ms,
            data=None,
            error=err,
            code="ADAPTER_CRASHED",
            timed_out=False,
            stdout_raw=stdout_text,
            stdout_pure=False,
            stdout_purity_error=purity_err,
            stderr_tail=stderr_tail,
        )

    # Forward-compatible (Postel) parsing under protocol: 1.
    proto = obj.get("protocol")
    if proto is not None and (type(proto) is not int or proto != PROTOCOL_VERSION):
        err = {
            "code": "ADAPTER_CRASHED",
            "message": "unsupported protocol version %r (expected %d)" % (proto, PROTOCOL_VERSION),
            "retryable": False,
            "hint": "Emit protocol: 1 in response objects.",
        }
        return AdapterCallResult(
            ok=False,
            op=op,
            exit_code=proc.returncode,
            duration_ms=elapsed_ms,
            data=obj,
            error=err,
            code="ADAPTER_CRASHED",
            timed_out=False,
            stdout_raw=stdout_text,
            stdout_pure=True,
            stdout_purity_error="",
            stderr_tail=stderr_tail,
        )

    if proc.returncode == 0:
        if obj.get("ok") is True:
            return AdapterCallResult(
                ok=True,
                op=op,
                exit_code=0,
                duration_ms=elapsed_ms,
                data=obj,
                error=None,
                code="OK",
                timed_out=False,
                stdout_raw=stdout_text,
                stdout_pure=True,
                stdout_purity_error="",
                stderr_tail=stderr_tail,
            )
        err = {
            "code": "ADAPTER_CRASHED",
            "message": "exit code 0 but response ok is %r (expected true)" % (obj.get("ok"),),
            "retryable": False,
            "hint": "Return exit 0 only with {\"ok\": true, ...}; use exit 1 for errors.",
        }
        return AdapterCallResult(
            ok=False,
            op=op,
            exit_code=0,
            duration_ms=elapsed_ms,
            data=obj,
            error=err,
            code="ADAPTER_CRASHED",
            timed_out=False,
            stdout_raw=stdout_text,
            stdout_pure=True,
            stdout_purity_error="",
            stderr_tail=stderr_tail,
        )

    if proc.returncode == 1:
        norm_err = _normalize_error_obj(obj.get("error"))
        if obj.get("ok") is False and norm_err is not None:
            return AdapterCallResult(
                ok=False,
                op=op,
                exit_code=1,
                duration_ms=elapsed_ms,
                data=obj,
                error=norm_err,
                code=norm_err["code"],
                timed_out=False,
                stdout_raw=stdout_text,
                stdout_pure=True,
                stdout_purity_error="",
                stderr_tail=stderr_tail,
            )
        err = {
            "code": "ADAPTER_CRASHED",
            "message": "exit code 1 without valid ok:false structured error object",
            "retryable": False,
            "hint": "On exit 1 return {\"ok\": false, \"error\": {\"code\", \"message\", \"retryable\", \"hint\"}}.",
        }
        return AdapterCallResult(
            ok=False,
            op=op,
            exit_code=1,
            duration_ms=elapsed_ms,
            data=obj,
            error=err,
            code="ADAPTER_CRASHED",
            timed_out=False,
            stdout_raw=stdout_text,
            stdout_pure=True,
            stdout_purity_error="",
            stderr_tail=stderr_tail,
        )

    err = {
        "code": "ADAPTER_CRASHED",
        "message": "unexpected exit code %s from %s" % (proc.returncode, op),
        "retryable": False,
        "hint": "Protocol v1 adapters must exit with 0 (ok: true) or 1 (ok: false with structured error).",
    }
    return AdapterCallResult(
        ok=False,
        op=op,
        exit_code=proc.returncode,
        duration_ms=elapsed_ms,
        data=obj,
        error=err,
        code="ADAPTER_CRASHED",
        timed_out=False,
        stdout_raw=stdout_text,
        stdout_pure=True,
        stdout_purity_error="",
        stderr_tail=stderr_tail,
    )


def validate_discover_schema(
    data: Dict[str, Any],
    expected_name: Optional[str] = None,
) -> List[str]:
    """Validate discover response schema; returns list of problems."""
    problems: List[str] = []
    name = data.get("name")
    if not isinstance(name, str) or not ADAPTER_NAME_RE.fullmatch(name):
        problems.append("name must match ^[a-z0-9][a-z0-9-]{0,31}$")
    elif expected_name and name != expected_name:
        problems.append("name %r does not match executable name %r" % (name, expected_name))

    version = data.get("version")
    if not isinstance(version, str) or not version.strip() or len(version) > 40:
        problems.append("version must be a non-empty string (<= 40 chars)")

    tier = data.get("tier")
    if tier not in VALID_TIERS:
        problems.append("tier must be one of %s" % ", ".join(VALID_TIERS))

    status = data.get("status")
    if status not in VALID_DISCOVER_STATUSES:
        problems.append("status must be one of %s" % ", ".join(VALID_DISCOVER_STATUSES))

    caps = data.get("capabilities")
    if not isinstance(caps, dict):
        problems.append("capabilities must be a JSON object")

    hint = data.get("hint")
    if not isinstance(hint, str):
        problems.append("hint must be a string")

    auth_hint = data.get("auth_hint")
    if not isinstance(auth_hint, str):
        problems.append("auth_hint must be a string")

    return problems


def _pid_alive(pid: int) -> bool:
    if pid <= 1 or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # Check if zombie on Unix.
    try:
        done = subprocess.run(
            ["/bin/ps", "-o", "stat=", "-p", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=2,
            text=True,
        )
        if done.returncode == 0:
            stat_txt = done.stdout.strip()
            if not stat_txt or stat_txt.startswith("Z"):
                return False
    except (OSError, subprocess.SubprocessError):
        pass
    return True


def _find_worker_pids(
    state_dir: str,
    job_id: str,
    start_data: Optional[Dict[str, Any]] = None,
) -> Set[int]:
    """Find background worker PIDs from start response, state_dir markers, or ps."""
    pids: Set[int] = set()
    self_pid = os.getpid()

    def _add_pid(val: Any) -> None:
        if type(val) is int and val > 1 and val != self_pid:
            pids.add(val)

    if isinstance(start_data, dict):
        _add_pid(start_data.get("worker_pid"))
        _add_pid(start_data.get("pid"))

    if os.path.isdir(state_dir):
        for root, _dirs, files in os.walk(state_dir):
            for fname in files:
                fpath = os.path.join(root, fname)
                if fname.endswith(".pid"):
                    try:
                        with open(fpath, "r", encoding="utf-8") as fh:
                            raw = fh.read(64).strip()
                        if raw.isdigit():
                            _add_pid(int(raw))
                    except OSError:
                        pass
                elif fname.endswith(".json"):
                    try:
                        with open(fpath, "r", encoding="utf-8") as fh:
                            obj = json.load(fh)
                        if isinstance(obj, dict):
                            _add_pid(obj.get("worker_pid"))
                            _add_pid(obj.get("pid"))
                    except (OSError, ValueError):
                        pass

    # Also scan `ps` for processes mentioning the unique state_dir or job_id in argv.
    try:
        done = subprocess.run(
            ["/bin/ps", "-eo", "pid=,command="],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=2,
            text=True,
        )
        if done.returncode == 0:
            markers = [m for m in (state_dir, job_id) if m and len(m) >= 8]
            for line in done.stdout.splitlines():
                parts = line.strip().split(None, 1)
                if len(parts) != 2 or not parts[0].isdigit():
                    continue
                pid_val = int(parts[0])
                cmd_text = parts[1]
                if pid_val == self_pid:
                    continue
                if any(marker in cmd_text for marker in markers):
                    _add_pid(pid_val)
    except (OSError, subprocess.SubprocessError):
        pass

    return pids


def _cleanup_stray_pids(pids: Iterable[int]) -> None:
    """Best-effort cleanup so failed tests never leave orphan processes behind."""
    for pid in pids:
        if not _pid_alive(pid):
            continue
        try:
            pgid = os.getpgid(pid)
            if pgid != os.getpgid(0):
                os.killpg(pgid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def _make_check(
    check_id: str,
    status: str,
    duration_ms: int,
    actual: str,
    expected: str,
    fix_hint: str = "",
) -> Dict[str, Any]:
    return {
        "check_id": check_id,
        "status": status,
        "duration_ms": int(duration_ms),
        "actual": actual,
        "expected": expected,
        "fix_hint": fix_hint if status != "PASS" else "",
    }


def _poll_until_terminal(
    adapter_path: str,
    job_id: str,
    *,
    state_dir: str,
    test_mode: bool,
    base_dir: Optional[str],
    max_wait_sec: float = 15.0,
) -> Tuple[Optional[AdapterCallResult], List[int]]:
    """Poll a job until terminal status (`done`, `failed`, `cancelled`) or timeout."""
    poll_durations: List[int] = []
    deadline = time.monotonic() + max_wait_sec
    last_res: Optional[AdapterCallResult] = None
    while time.monotonic() < deadline:
        res = run_adapter_op(
            adapter_path,
            "poll",
            {"job_id": job_id},
            state_dir=state_dir,
            timeout_ms=POLL_TIMEOUT_MS,
            test_mode=test_mode,
            base_dir=base_dir,
        )
        poll_durations.append(res.duration_ms)
        last_res = res
        if not res.ok:
            return res, poll_durations
        status = (res.data or {}).get("status")
        if status in ("done", "failed", "cancelled"):
            return res, poll_durations
        time.sleep(0.05)
    return last_res, poll_durations


def verify_adapter(
    adapter_path: str,
    *,
    live: bool = False,
    prompt: Optional[str] = None,
    strict: bool = False,
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Run all 11 black-box contract checks (T01-T11) against an adapter executable."""
    resolved = os.path.abspath(os.path.expanduser(adapter_path))
    test_mode = not live
    test_prompt = prompt if prompt is not None else "Contract verification ping"
    checks: List[Dict[str, Any]] = []
    stray_pids: Set[int] = set()

    state_dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-adapter-test-"))
    try:
        # T01: Naming (`paihuo-adapter-{name}`) & executable bit
        t0 = time.monotonic()
        name_ok, expected_name, name_err = validate_adapter_name(resolved)
        exists = os.path.isfile(resolved)
        executable = exists and os.access(resolved, os.X_OK)
        t01_problems: List[str] = []
        if not name_ok:
            t01_problems.append(name_err)
        if not exists:
            t01_problems.append("file does not exist or is not a regular file")
        elif not executable:
            t01_problems.append("executable bit is not set")
        t01_ms = int((time.monotonic() - t0) * 1000)
        if t01_problems:
            checks.append(
                _make_check(
                    "T01",
                    "FAIL",
                    t01_ms,
                    "; ".join(t01_problems),
                    "executable file named paihuo-adapter-{name} with +x",
                    "Rename to paihuo-adapter-<lowercase-name> and run chmod +x.",
                )
            )
        else:
            checks.append(
                _make_check(
                    "T01",
                    "PASS",
                    t01_ms,
                    "basename=%s executable=true" % os.path.basename(resolved),
                    "executable file named paihuo-adapter-{name} with +x",
                )
            )

        if not executable:
            for cid in ("T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"):
                checks.append(
                    _make_check(
                        cid,
                        "SKIP",
                        0,
                        "skipped because adapter is not executable",
                        "executable adapter",
                        "Fix T01 first so the adapter can be executed.",
                    )
                )
            return _finalize_report(resolved, expected_name, live, strict, checks)

        # T02: discover SLA (<= 2000ms) & schema
        disc_res = run_adapter_op(
            resolved,
            "discover",
            {},
            state_dir=state_dir,
            timeout_ms=DISCOVER_TIMEOUT_MS,
            test_mode=test_mode,
            base_dir=base_dir,
        )
        disc_data = disc_res.data if isinstance(disc_res.data, dict) else {}
        t02_problems: List[str] = []
        if disc_res.timed_out or disc_res.duration_ms > DISCOVER_TIMEOUT_MS:
            t02_problems.append("discover took %dms (limit %dms)" % (disc_res.duration_ms, DISCOVER_TIMEOUT_MS))
        if not disc_res.ok:
            t02_problems.append("%s: %s" % (disc_res.code, (disc_res.error or {}).get("message", "")))
        else:
            t02_problems.extend(validate_discover_schema(disc_data, expected_name=expected_name or None))

        if t02_problems:
            checks.append(
                _make_check(
                    "T02",
                    "FAIL",
                    disc_res.duration_ms,
                    "; ".join(t02_problems),
                    "discover <= 2000ms with valid name/version/tier/status/capabilities/hint/auth_hint",
                    "Return valid discover JSON within 2000ms with all required fields.",
                )
            )
        else:
            checks.append(
                _make_check(
                    "T02",
                    "PASS",
                    disc_res.duration_ms,
                    "name=%s version=%s tier=%s status=%s (%dms)"
                    % (
                        disc_data.get("name"),
                        disc_data.get("version"),
                        disc_data.get("tier"),
                        disc_data.get("status"),
                        disc_res.duration_ms,
                    ),
                    "discover <= 2000ms with valid schema",
                )
            )

        # T03: stdout purity (exactly one JSON object, no ANSI/extra text)
        if disc_res.stdout_pure:
            checks.append(
                _make_check(
                    "T03",
                    "PASS",
                    0,
                    "single clean UTF-8 JSON object on stdout",
                    "exactly one JSON object on stdout with no ANSI or extra text",
                )
            )
        else:
            checks.append(
                _make_check(
                    "T03",
                    "FAIL",
                    0,
                    disc_res.stdout_purity_error or "impure stdout",
                    "exactly one JSON object on stdout with no ANSI or extra text",
                    "Write only one JSON object to stdout; send logs/banners to stderr without ANSI.",
                )
            )

        # T04: Malformed stdin resilience
        mal_res = run_adapter_op(
            resolved,
            "poll",
            raw_stdin=b"{not-valid-json\n",
            state_dir=state_dir,
            timeout_ms=POLL_TIMEOUT_MS,
            test_mode=test_mode,
            base_dir=base_dir,
        )
        t04_ok = (
            mal_res.exit_code == 1
            and mal_res.stdout_pure
            and not mal_res.ok
            and isinstance(mal_res.error, dict)
            and mal_res.error.get("code") in STANDARD_ERROR_CODES
            and bool(mal_res.error.get("message"))
        )
        if t04_ok:
            checks.append(
                _make_check(
                    "T04",
                    "PASS",
                    mal_res.duration_ms,
                    "exit=1 code=%s" % mal_res.code,
                    "exit 1 with structured INVALID_INPUT (or standard) error JSON",
                )
            )
        else:
            checks.append(
                _make_check(
                    "T04",
                    "FAIL",
                    mal_res.duration_ms,
                    "exit=%s pure=%s code=%s msg=%s"
                    % (
                        mal_res.exit_code,
                        mal_res.stdout_pure,
                        mal_res.code,
                        (mal_res.error or {}).get("message", ""),
                    ),
                    "exit 1 with structured INVALID_INPUT (or standard) error JSON",
                    "Catch JSON decode errors on stdin and exit 1 with {\"ok\": false, \"error\": {\"code\": \"INVALID_INPUT\", ...}}.",
                )
            )

        # T05: Unknown extra fields forward compatibility (Postel principle)
        postel_res = run_adapter_op(
            resolved,
            "discover",
            {
                "protocol": PROTOCOL_VERSION,
                "x_future_flag": True,
                "x_future_nested": {"a": 1, "b": ["x"]},
                "x_unknown_scalar": "ignore-me",
            },
            state_dir=state_dir,
            timeout_ms=DISCOVER_TIMEOUT_MS,
            test_mode=test_mode,
            base_dir=base_dir,
        )
        if postel_res.ok and postel_res.stdout_pure:
            checks.append(
                _make_check(
                    "T05",
                    "PASS",
                    postel_res.duration_ms,
                    "ignored unknown fields cleanly",
                    "exit 0 with ok:true when unknown extra fields are sent",
                )
            )
        else:
            checks.append(
                _make_check(
                    "T05",
                    "FAIL",
                    postel_res.duration_ms,
                    "exit=%s code=%s msg=%s"
                    % (
                        postel_res.exit_code,
                        postel_res.code,
                        (postel_res.error or {}).get("message", ""),
                    ),
                    "exit 0 with ok:true when unknown extra fields are sent",
                    "Ignore unrecognized keys in request JSON objects under protocol 1.",
                )
            )

        # T06: Invalid job_id returns JOB_NOT_FOUND
        nf_res = run_adapter_op(
            resolved,
            "poll",
            {"job_id": "nonexistent-job-000000"},
            state_dir=state_dir,
            timeout_ms=POLL_TIMEOUT_MS,
            test_mode=test_mode,
            base_dir=base_dir,
        )
        if nf_res.exit_code == 1 and nf_res.stdout_pure and nf_res.code == "JOB_NOT_FOUND":
            checks.append(
                _make_check(
                    "T06",
                    "PASS",
                    nf_res.duration_ms,
                    "exit=1 code=JOB_NOT_FOUND",
                    "exit 1 with error.code == JOB_NOT_FOUND",
                )
            )
        else:
            checks.append(
                _make_check(
                    "T06",
                    "FAIL",
                    nf_res.duration_ms,
                    "exit=%s code=%s msg=%s"
                    % (
                        nf_res.exit_code,
                        nf_res.code,
                        (nf_res.error or {}).get("message", ""),
                    ),
                    "exit 1 with error.code == JOB_NOT_FOUND",
                    "Return exit 1 with error.code = JOB_NOT_FOUND for unknown job_id in poll/extract/cancel.",
                )
            )

        # Check readiness for T07-T11
        disc_status = disc_data.get("status")
        caps = disc_data.get("capabilities") if isinstance(disc_data.get("capabilities"), dict) else {}
        supports_async = caps.get("async") is True
        supports_cancel = caps.get("cancel") is True

        if not disc_res.ok or disc_status != "ready":
            reason = (
                "adapter discover status is %r (not ready)" % (disc_status,)
                if disc_res.ok
                else "discover failed"
            )
            hint_parts = [
                p for p in (disc_data.get("auth_hint"), disc_data.get("hint")) if isinstance(p, str) and p
            ]
            hint = "; ".join(hint_parts) or "Ensure adapter reports status='ready' in discover."
            for cid in ("T07", "T08", "T09", "T10", "T11"):
                checks.append(_make_check(cid, "SKIP", 0, reason, "status == 'ready'", hint))
            return _finalize_report(resolved, expected_name or str(disc_data.get("name") or ""), live, strict, checks)

        # T07: Full lifecycle (start -> poll -> extract), sync + async when capabilities.async is true
        t07_start = time.monotonic()
        t07_problems: List[str] = []
        completed_job_id: Optional[str] = None
        observed_poll_ms: List[int] = []

        # 1) Default / sync flow
        start_res = run_adapter_op(
            resolved,
            "start",
            {
                "prompt": test_prompt,
                "max_chars": 300,
                "permission": "readonly",
            },
            state_dir=state_dir,
            test_mode=test_mode,
            base_dir=base_dir,
        )
        if not start_res.ok or not isinstance(start_res.data, dict):
            t07_problems.append(
                "start failed: %s %s" % (start_res.code, (start_res.error or {}).get("message", ""))
            )
        else:
            job_id = start_res.data.get("job_id")
            status = start_res.data.get("status")
            if not isinstance(job_id, str) or not job_id.strip():
                t07_problems.append("start response missing non-empty job_id")
            elif status not in ("done", "running", "queued"):
                t07_problems.append("start returned unexpected status %r" % (status,))
            else:
                if status in ("running", "queued"):
                    poll_res, poll_times = _poll_until_terminal(
                        resolved,
                        job_id,
                        state_dir=state_dir,
                        test_mode=test_mode,
                        base_dir=base_dir,
                    )
                    observed_poll_ms.extend(poll_times)
                    if poll_res is None or not poll_res.ok or (poll_res.data or {}).get("status") != "done":
                        t07_problems.append(
                            "job did not reach done via poll: %s"
                            % ((poll_res.data if poll_res else None) or (poll_res.error if poll_res else "timeout"),)
                        )
                if not t07_problems:
                    ext_res = run_adapter_op(
                        resolved,
                        "extract",
                        {"job_id": job_id, "include_raw": True, "max_chars": 300},
                        state_dir=state_dir,
                        test_mode=test_mode,
                        base_dir=base_dir,
                    )
                    if not ext_res.ok or not isinstance(ext_res.data, dict):
                        t07_problems.append(
                            "extract(include_raw=true) failed: %s"
                            % ((ext_res.error or {}).get("message", ext_res.code),)
                        )
                    else:
                        conc = ext_res.data.get("conclusion")
                        raw_out = ext_res.data.get("raw_output")
                        if not isinstance(conc, str) or not conc.strip():
                            t07_problems.append("extract conclusion must be a non-empty string")
                        if not isinstance(raw_out, str):
                            t07_problems.append("extract(include_raw=true) raw_output must be a string")
                        if not t07_problems:
                            completed_job_id = job_id

        # 2) Async flow when capabilities.async is true
        if not t07_problems and supports_async:
            async_payload: Dict[str, Any] = {
                "prompt": test_prompt,
                "max_chars": 300,
                "permission": "readonly",
                "async": True,
            }
            if test_mode:
                async_payload["delay_ms"] = 150
            a_start = run_adapter_op(
                resolved,
                "start",
                async_payload,
                state_dir=state_dir,
                test_mode=test_mode,
                base_dir=base_dir,
            )
            if not a_start.ok or not isinstance(a_start.data, dict):
                t07_problems.append(
                    "async start failed: %s %s" % (a_start.code, (a_start.error or {}).get("message", ""))
                )
            else:
                a_job_id = a_start.data.get("job_id")
                a_status = a_start.data.get("status")
                if not isinstance(a_job_id, str) or not a_job_id.strip():
                    t07_problems.append("async start missing job_id")
                elif a_status not in ("running", "queued", "done"):
                    t07_problems.append("async start unexpected status %r" % (a_status,))
                else:
                    if a_status in ("running", "queued"):
                        a_poll, a_times = _poll_until_terminal(
                            resolved,
                            a_job_id,
                            state_dir=state_dir,
                            test_mode=test_mode,
                            base_dir=base_dir,
                        )
                        observed_poll_ms.extend(a_times)
                        if a_poll is None or not a_poll.ok or (a_poll.data or {}).get("status") != "done":
                            t07_problems.append(
                                "async job did not reach done via poll: %s"
                                % ((a_poll.data if a_poll else None) or (a_poll.error if a_poll else "timeout"),)
                            )
                    if not t07_problems:
                        a_ext = run_adapter_op(
                            resolved,
                            "extract",
                            {"job_id": a_job_id, "include_raw": True, "max_chars": 300},
                            state_dir=state_dir,
                            test_mode=test_mode,
                            base_dir=base_dir,
                        )
                        if not a_ext.ok or not isinstance(a_ext.data, dict):
                            t07_problems.append("async extract failed: %s" % a_ext.code)
                        elif not isinstance(a_ext.data.get("conclusion"), str) or not isinstance(
                            a_ext.data.get("raw_output"), str
                        ):
                            t07_problems.append("async extract missing conclusion or raw_output")

        t07_ms = int((time.monotonic() - t07_start) * 1000)
        if t07_problems:
            checks.append(
                _make_check(
                    "T07",
                    "FAIL",
                    t07_ms,
                    "; ".join(t07_problems),
                    "start -> poll -> extract(include_raw=true) succeeds (sync and async if supported)",
                    "Ensure start creates a retrievable job_id, poll reaches done, and extract returns conclusion + raw_output.",
                )
            )
        else:
            checks.append(
                _make_check(
                    "T07",
                    "PASS",
                    t07_ms,
                    "lifecycle passed (async_tested=%s)" % supports_async,
                    "start -> poll -> extract(include_raw=true) succeeds",
                )
            )

        # T08: poll non-blocking (<= 1500ms)
        t08_start = time.monotonic()
        t08_problems: List[str] = []
        t08_poll_ms = 0
        if supports_async:
            # Start an async task long enough to guarantee poll runs while active.
            p_start = run_adapter_op(
                resolved,
                "start",
                {
                    "prompt": test_prompt,
                    "permission": "readonly",
                    "async": True,
                    **({"delay_ms": 400} if test_mode else {}),
                },
                state_dir=state_dir,
                test_mode=test_mode,
                base_dir=base_dir,
            )
            if not p_start.ok or not isinstance(p_start.data, dict) or not p_start.data.get("job_id"):
                t08_problems.append("could not start async job for poll SLA check")
            else:
                p_jid = str(p_start.data["job_id"])
                p_res = run_adapter_op(
                    resolved,
                    "poll",
                    {"job_id": p_jid},
                    state_dir=state_dir,
                    timeout_ms=POLL_TIMEOUT_MS,
                    test_mode=test_mode,
                    base_dir=base_dir,
                )
                t08_poll_ms = p_res.duration_ms
                if p_res.timed_out or p_res.duration_ms > POLL_TIMEOUT_MS:
                    t08_problems.append("poll took %dms (limit %dms)" % (p_res.duration_ms, POLL_TIMEOUT_MS))
                elif not p_res.ok or (p_res.data or {}).get("status") not in VALID_JOB_STATUSES:
                    t08_problems.append(
                        "poll returned invalid response: code=%s data=%r" % (p_res.code, p_res.data)
                    )
                # Clean up active job if still running.
                if p_res.ok and (p_res.data or {}).get("status") in ("running", "queued"):
                    if supports_cancel:
                        run_adapter_op(
                            resolved,
                            "cancel",
                            {"job_id": p_jid},
                            state_dir=state_dir,
                            test_mode=test_mode,
                            base_dir=base_dir,
                        )
                    else:
                        _poll_until_terminal(
                            resolved,
                            p_jid,
                            state_dir=state_dir,
                            test_mode=test_mode,
                            base_dir=base_dir,
                            max_wait_sec=5.0,
                        )
        elif completed_job_id is not None:
            p_res = run_adapter_op(
                resolved,
                "poll",
                {"job_id": completed_job_id},
                state_dir=state_dir,
                timeout_ms=POLL_TIMEOUT_MS,
                test_mode=test_mode,
                base_dir=base_dir,
            )
            t08_poll_ms = p_res.duration_ms
            if p_res.timed_out or p_res.duration_ms > POLL_TIMEOUT_MS:
                t08_problems.append("poll took %dms (limit %dms)" % (p_res.duration_ms, POLL_TIMEOUT_MS))
            elif not p_res.ok or (p_res.data or {}).get("status") not in VALID_JOB_STATUSES:
                t08_problems.append("poll failed: %s" % p_res.code)
        else:
            t08_problems.append("no job_id available from T07 to poll")

        if any(ms > POLL_TIMEOUT_MS for ms in observed_poll_ms):
            t08_problems.append("observed poll duration %dms exceeded %dms" % (max(observed_poll_ms), POLL_TIMEOUT_MS))

        t08_ms = t08_poll_ms or int((time.monotonic() - t08_start) * 1000)
        if t08_problems:
            checks.append(
                _make_check(
                    "T08",
                    "FAIL",
                    t08_ms,
                    "; ".join(t08_problems),
                    "poll returns non-blocking within <= 1500ms",
                    "Make poll inspect persisted job state and return immediately without waiting for completion.",
                )
            )
        else:
            checks.append(
                _make_check(
                    "T08",
                    "PASS",
                    t08_ms,
                    "poll completed in %dms" % t08_poll_ms,
                    "poll returns non-blocking within <= 1500ms",
                )
            )

        # T09: Conclusion line boundary & ANSI stripping
        t09_start = time.monotonic()
        t09_problems: List[str] = []
        max_chars_bound = 80
        boundary_prompt = (
            "\x1b[31mANSI-COLOR\x1b[0m " + ("boundary-check " * 12)
            if test_mode
            else test_prompt
        )
        b_start = run_adapter_op(
            resolved,
            "start",
            {
                "prompt": boundary_prompt,
                "max_chars": max_chars_bound,
                "permission": "readonly",
            },
            state_dir=state_dir,
            test_mode=test_mode,
            base_dir=base_dir,
        )
        b_job_id = (b_start.data or {}).get("job_id") if b_start.ok else None
        if not b_start.ok or not isinstance(b_job_id, str) or not b_job_id:
            t09_problems.append("start for boundary check failed: %s" % b_start.code)
        else:
            if (b_start.data or {}).get("status") in ("running", "queued"):
                _poll_until_terminal(
                    resolved,
                    b_job_id,
                    state_dir=state_dir,
                    test_mode=test_mode,
                    base_dir=base_dir,
                )
            b_ext = run_adapter_op(
                resolved,
                "extract",
                {"job_id": b_job_id, "include_raw": False, "max_chars": max_chars_bound},
                state_dir=state_dir,
                test_mode=test_mode,
                base_dir=base_dir,
            )
            if not b_ext.ok or not isinstance(b_ext.data, dict):
                t09_problems.append("extract failed: %s" % b_ext.code)
            else:
                conc = b_ext.data.get("conclusion")
                if not isinstance(conc, str) or not conc.strip():
                    t09_problems.append("conclusion must be a non-empty string")
                else:
                    if len(conc) > max_chars_bound:
                        t09_problems.append(
                            "len(conclusion)=%d exceeds max_chars=%d" % (len(conc), max_chars_bound)
                        )
                    if has_ansi(conc):
                        t09_problems.append("conclusion contains ANSI escape sequences")
                    if "\n" in conc or "\r" in conc:
                        t09_problems.append("conclusion must be a single line without newlines")

        t09_ms = int((time.monotonic() - t09_start) * 1000)
        if t09_problems:
            checks.append(
                _make_check(
                    "T09",
                    "FAIL",
                    t09_ms,
                    "; ".join(t09_problems),
                    "single-line conclusion with len <= %d and no ANSI escapes" % max_chars_bound,
                    "Strip ANSI escape codes, collapse newlines, and truncate conclusion to <= max_chars.",
                )
            )
        else:
            checks.append(
                _make_check(
                    "T09",
                    "PASS",
                    t09_ms,
                    "conclusion clean and <= %d chars" % max_chars_bound,
                    "single-line conclusion with len <= %d and no ANSI escapes" % max_chars_bound,
                )
            )

        # T10: extract idempotency
        t10_start = time.monotonic()
        t10_problems: List[str] = []
        if completed_job_id is None:
            checks.append(
                _make_check(
                    "T10",
                    "SKIP",
                    0,
                    "no completed job_id from T07",
                    "extract idempotency on completed job",
                    "Fix T07 first.",
                )
            )
        else:
            e1 = run_adapter_op(
                resolved,
                "extract",
                {"job_id": completed_job_id, "include_raw": False, "max_chars": 300},
                state_dir=state_dir,
                test_mode=test_mode,
                base_dir=base_dir,
            )
            e2 = run_adapter_op(
                resolved,
                "extract",
                {"job_id": completed_job_id, "include_raw": False, "max_chars": 300},
                state_dir=state_dir,
                test_mode=test_mode,
                base_dir=base_dir,
            )
            e3 = run_adapter_op(
                resolved,
                "extract",
                {"job_id": completed_job_id, "include_raw": True, "max_chars": 300},
                state_dir=state_dir,
                test_mode=test_mode,
                base_dir=base_dir,
            )
            e4 = run_adapter_op(
                resolved,
                "extract",
                {"job_id": completed_job_id, "include_raw": True, "max_chars": 300},
                state_dir=state_dir,
                test_mode=test_mode,
                base_dir=base_dir,
            )
            for label, res in (("call1(raw=false)", e1), ("call2(raw=false)", e2), ("call3(raw=true)", e3), ("call4(raw=true)", e4)):
                if not res.ok or not isinstance(res.data, dict):
                    t10_problems.append("%s failed: %s" % (label, res.code))
            if not t10_problems:
                d1, d2, d3, d4 = e1.data, e2.data, e3.data, e4.data  # type: ignore[misc]
                assert d1 is not None and d2 is not None and d3 is not None and d4 is not None
                if d1.get("raw_output") is not None or d2.get("raw_output") is not None:
                    t10_problems.append("include_raw=false must return raw_output: null")
                if not isinstance(d3.get("raw_output"), str) or not isinstance(d4.get("raw_output"), str):
                    t10_problems.append("include_raw=true must return string raw_output")
                elif d3.get("raw_output") != d4.get("raw_output"):
                    t10_problems.append("repeated include_raw=true returned differing raw_output")
                concs = {d.get("conclusion") for d in (d1, d2, d3, d4)}
                if len(concs) != 1:
                    t10_problems.append("repeated extract calls returned differing conclusion")
                for count_key in ("raw_chars", "truncated"):
                    vals = [d.get(count_key) for d in (d1, d2, d3, d4) if count_key in d]
                    if vals and len(set(vals)) != 1:
                        t10_problems.append("repeated extract calls returned differing %s" % count_key)

            t10_ms = int((time.monotonic() - t10_start) * 1000)
            if t10_problems:
                checks.append(
                    _make_check(
                        "T10",
                        "FAIL",
                        t10_ms,
                        "; ".join(t10_problems),
                        "include_raw=false gives raw_output=null; include_raw=true gives string; repeated calls identical",
                        "Do not delete or mutate stored job output on extract; honor include_raw strictly.",
                    )
                )
            else:
                checks.append(
                    _make_check(
                        "T10",
                        "PASS",
                        t10_ms,
                        "4 extract calls idempotent and raw_output semantics verified",
                        "include_raw=false gives raw_output=null; include_raw=true gives string; repeated calls identical",
                    )
                )

        # T11: cancel & zero orphan background worker processes
        if not supports_cancel or not supports_async:
            checks.append(
                _make_check(
                    "T11",
                    "SKIP",
                    0,
                    "capabilities.cancel=%r capabilities.async=%r" % (supports_cancel, supports_async),
                    "cancel terminates background worker cleanly",
                    "Implement async start + cancel and declare capabilities.async=true and capabilities.cancel=true.",
                )
            )
        else:
            t11_start = time.monotonic()
            t11_problems: List[str] = []
            cancel_state_dir = os.path.join(state_dir, "cancel-check")
            os.makedirs(cancel_state_dir, exist_ok=True)
            c_start = run_adapter_op(
                resolved,
                "start",
                {
                    "prompt": "long-running cancel verification",
                    "permission": "readonly",
                    "async": True,
                    "delay_ms": 15000,
                },
                state_dir=cancel_state_dir,
                test_mode=test_mode,
                base_dir=base_dir,
            )
            if not c_start.ok or not isinstance(c_start.data, dict) or not c_start.data.get("job_id"):
                t11_problems.append("could not start async job for cancel test: %s" % c_start.code)
            else:
                c_jid = str(c_start.data["job_id"])
                worker_pids = _find_worker_pids(cancel_state_dir, c_jid, c_start.data)
                if not worker_pids:
                    time.sleep(0.1)
                    worker_pids = _find_worker_pids(cancel_state_dir, c_jid, c_start.data)
                stray_pids.update(worker_pids)
                alive_before = {pid for pid in worker_pids if _pid_alive(pid)}

                c_res = run_adapter_op(
                    resolved,
                    "cancel",
                    {"job_id": c_jid},
                    state_dir=cancel_state_dir,
                    timeout_ms=DEFAULT_CANCEL_TIMEOUT_MS,
                    test_mode=test_mode,
                    base_dir=base_dir,
                )
                if not c_res.ok or not isinstance(c_res.data, dict):
                    t11_problems.append(
                        "cancel failed: %s %s" % (c_res.code, (c_res.error or {}).get("message", ""))
                    )
                elif c_res.data.get("status") != "cancelled":
                    t11_problems.append(
                        "cancel returned status=%r (expected 'cancelled')" % (c_res.data.get("status"),)
                    )

                # Wait up to 2500ms for background worker(s) to terminate.
                wait_deadline = time.monotonic() + 2.5
                still_alive: Set[int] = set()
                while True:
                    current_pids = worker_pids | _find_worker_pids(cancel_state_dir, c_jid, c_start.data)
                    stray_pids.update(current_pids)
                    still_alive = {pid for pid in current_pids if _pid_alive(pid)}
                    if not still_alive or time.monotonic() >= wait_deadline:
                        break
                    time.sleep(0.05)

                if still_alive:
                    t11_problems.append(
                        "orphan background worker process(es) still alive after cancel: %s"
                        % sorted(still_alive)
                    )

                # Also verify poll reports cancelled.
                post_poll = run_adapter_op(
                    resolved,
                    "poll",
                    {"job_id": c_jid},
                    state_dir=cancel_state_dir,
                    timeout_ms=POLL_TIMEOUT_MS,
                    test_mode=test_mode,
                    base_dir=base_dir,
                )
                if not post_poll.ok or (post_poll.data or {}).get("status") != "cancelled":
                    t11_problems.append(
                        "poll after cancel returned %r (expected status='cancelled')"
                        % ((post_poll.data if post_poll.ok else post_poll.error),)
                    )

            t11_ms = int((time.monotonic() - t11_start) * 1000)
            if t11_problems:
                checks.append(
                    _make_check(
                        "T11",
                        "FAIL",
                        t11_ms,
                        "; ".join(t11_problems),
                        "cancel returns status=cancelled and terminates all background worker processes",
                        "Record worker PID/PGID in PAIHUO_STATE_DIR on start and send SIGTERM -> SIGKILL to it in cancel.",
                    )
                )
            else:
                detail = (
                    "cancelled cleanly; verified worker PID(s) %s terminated" % sorted(alive_before)
                    if alive_before
                    else "cancelled cleanly; zero orphan processes detected"
                )
                checks.append(
                    _make_check(
                        "T11",
                        "PASS",
                        t11_ms,
                        detail,
                        "cancel returns status=cancelled and terminates all background worker processes",
                    )
                )

        return _finalize_report(
            resolved,
            expected_name or str(disc_data.get("name") or ""),
            live,
            strict,
            checks,
        )
    finally:
        _cleanup_stray_pids(stray_pids)
        shutil.rmtree(state_dir, ignore_errors=True)


def _finalize_report(
    adapter_path: str,
    adapter_name: str,
    live: bool,
    strict: bool,
    checks: List[Dict[str, Any]],
) -> Dict[str, Any]:
    passed = sum(1 for c in checks if c["status"] == "PASS")
    failed = sum(1 for c in checks if c["status"] == "FAIL")
    skipped = sum(1 for c in checks if c["status"] == "SKIP")
    ok = (failed == 0) and (not strict or skipped == 0)
    exit_code = 0 if ok else 1
    report: Dict[str, Any] = {
        "ok": ok,
        "command": "plugin test",
        "exit_code": exit_code,
        "adapter_path": adapter_path,
        "adapter_name": adapter_name,
        "mode": "live" if live else "test",
        "strict": bool(strict),
        "summary": {
            "total": len(checks),
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
        },
        "checks": checks,
    }
    if not ok:
        if failed > 0:
            report["code"] = "plugin_test_failed"
            report["message"] = "合约测试失败：%d 项 FAIL，%d 项 SKIP，%d 项 PASS。" % (
                failed,
                skipped,
                passed,
            )
        else:
            report["code"] = "plugin_test_strict_skip"
            report["message"] = "严格模式下存在 %d 项 SKIP。" % skipped
        hints = [c["fix_hint"] for c in checks if c["status"] != "PASS" and c.get("fix_hint")]
        report["hints"] = hints[:5]
    return report


def _format_report_text(report: Dict[str, Any]) -> str:
    lines: List[str] = [
        "paihuo plugin test: %s (mode=%s, strict=%s)"
        % (report["adapter_path"], report["mode"], str(report["strict"]).lower())
    ]
    for c in report["checks"]:
        line = "[%-4s] %s (%dms) %s" % (
            c["status"],
            c["check_id"],
            c["duration_ms"],
            c["actual"],
        )
        lines.append(line)
        if c["status"] != "PASS" and c.get("fix_hint"):
            lines.append("       hint: %s" % c["fix_hint"])
    s = report["summary"]
    lines.append(
        "Summary: %d passed, %d failed, %d skipped (total %d)"
        % (s["passed"], s["failed"], s["skipped"], s["total"])
    )
    return "\n".join(lines)


def _read_args(argv: Sequence[str]) -> Tuple[str, argparse.Namespace]:
    import paihuo_cli as cli

    def _usage_err(msg: str) -> NoReturn:
        raise cli.CliError(
            "命令行参数有误：%s" % msg,
            hints=["用法：" + USAGE],
            code="invalid_args",
            exit_code=cli.EXIT_USAGE,
        )

    args_list = list(argv)
    if not args_list or args_list[0] in ("-h", "--help", "help"):
        return "help", argparse.Namespace()

    subcmd = args_list[0]
    if subcmd != "test":
        _usage_err("未知子命令 %r（目前仅支持 test）" % subcmd)

    parser = argparse.ArgumentParser(
        prog="paihuo plugin test", add_help=False, allow_abbrev=False
    )
    parser.error = _usage_err  # type: ignore[method-assign]
    parser.add_argument("adapter_path", nargs="?")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--prompt")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--dir")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("-h", "--help", action="store_true")
    parsed = parser.parse_intermixed_args(args_list[1:])
    if parsed.help:
        return "help", parsed
    if not parsed.adapter_path or not str(parsed.adapter_path).strip():
        _usage_err("请提供适配器可执行文件路径")
    return "test", parsed


def main(_command: str, argv: Sequence[str]) -> int:
    import paihuo_cli as cli

    subcmd, args = _read_args(argv)
    if subcmd == "help":
        if cli.JSON_MODE:
            cli.emit_json({"ok": True, "command": "plugin", "exit_code": cli.EXIT_OK, "usage": HELP_TEXT})
        else:
            cli.say(HELP_TEXT)
        return cli.EXIT_OK

    base_dir = cli.resolve_dir(args.dir) if args.dir else cli.default_install_dir()
    report = verify_adapter(
        args.adapter_path,
        live=bool(args.live),
        prompt=args.prompt,
        strict=bool(args.strict),
        base_dir=base_dir,
    )
    if cli.JSON_MODE or getattr(args, "json", False):
        cli.emit_json(report)
    else:
        cli.say(_format_report_text(report))
    return int(report["exit_code"])


if __name__ == "__main__":
    import paihuo_cli as _cli

    raise SystemExit(_cli.main(["plugin", *sys.argv[1:]]))
