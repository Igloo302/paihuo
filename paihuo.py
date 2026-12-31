#!/usr/bin/env python3
"""Minimal local HTTP wrapper around the Vibe Island CLI and ACP, CLI and A2A agents.

It can also pass tasks on to the paihuo of other machines, and to plugins.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import hmac
import http.client
import io
import importlib.util
import inspect
import ipaddress
import json
import math
import os
import re
import secrets
import select
import shutil
import signal
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlencode
from urllib.parse import urljoin, urlparse, urlsplit

VERSION = "0.1.0"
HOST = "127.0.0.1"
PORT = 8977
ISLAND = os.path.expanduser("~/.vibe-island/bin/island")
# The app, not its `island` command, which may be a link into it.
ISLAND_APP = re.compile(r"/Vibe Island\.app/Contents/MacOS/(?!island *$)[^/\n]+$", re.M)
ISLAND_HINT = (
    "Vibe Island 没有打开，打开它就能用；其他目标不受影响。 / "
    "Vibe Island is not open. Open it to use its targets; all others work."
)
PS = "/bin/ps"
PS_SEC = 2
TIMEOUT_SEC = 60
MAX_CHARS = 6000
BODY_MAX = 1_000_000
DIGITS_MAX = 4000  # Of one number in JSON from outside.
JSON_DEPTH_MAX = 100  # Of the lists and objects in an answer of a node.
JSON_TYPE = "application/json; charset=utf-8"
SHOW_DEFAULT_LIMIT = 20
WAIT_DEFAULT_SEC = 120
WAIT_MAX_SEC = 600
EARLIER_DEFAULT = 20
EARLIER_MAX = 50
FIND_DEFAULT_SEC = 30
WAIT_POLL_SEC = 3
SOCKET_TIMEOUT_SEC = 30
DROP_BODY_SEC = 2  # Without a byte of a body that nobody needs.
WAIT_MISSING_SEC = 15
WAIT_DONE = ("waiting_for_input", "done", "failed")
RUN_DONE = WAIT_DONE + ("missing",)
FANOUT_MAX_TASKS = 32
FANOUT_DEFAULT_CONCURRENT = 4
FANOUT_MAX_CONCURRENT = 16
FANOUT_MAX_ACTIVE_BATCHES = 16
FANOUT_HISTORY_MAX = 64
FANOUT_SLOT_WAIT_SEC = 60
FANOUT_NODE_ERROR_SEC = 30  # So long a node or Vibe Island may fail, then the task has.
FANOUT_FETCH_SEC = 10  # For the conclusion of a turn that is over there.
FANOUT_POLL_SEC = 0.15
FANOUT_RESULT_MAX = 300
FANOUT_SUMMARY_LINE_MAX = 200
FANOUT_SUMMARY_MAX = 4000
FANOUT_ID_MAX = 64
BATCH_RUNS = {}
BATCH_RUNS_LOCK = threading.Lock()
HEALTH_ISLAND_SEC = 5
HEALTH_CACHE_SEC = 30
HEALTH_LOOK_SEC = 2
HEALTH_OLD_SEC = 60
HEALTH_LOCK = threading.Lock()
ISLAND_HEALTH = (float("-inf"), None)  # when Island answered, what it said
ISLAND_LOOKED = float("-inf")  # when /health last checked on an app that was closed
MESSAGES = {}  # sid elsewhere -> what send_elsewhere() has noted of its messages
MESSAGES_LOCK = threading.Lock()
SESSIONS_LOCK = threading.Lock()
ISLAND_SESSIONS = (float("-inf"), float("-inf"), None)  # began, ended, the answer
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KEY_PATH = os.path.join(BASE_DIR, "api-key.txt")
REGISTRY_PATH = os.path.join(BASE_DIR, "registry.json")
REPORT_SUFFIX = "做完最后一行输出 RESULT: <一句话结论>，失败输出 RESULT: FAIL <原因>。"
RESULT_LINE = re.compile(r"^RESULT:\s*(.*)$")
SHOW_EXTRACT_LIMIT = 50
UINT = re.compile(r"[0-9]{1,4000}")
ISO_TIME = re.compile(
    r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:?\d\d)?"
)
LOCAL_SID = re.compile(r"(?:acp|cli|a2a|grokbot|gemini|doubao)-[0-9a-z-]+")
CLEANUP_EVERY_SEC = 60 * 60
DAY_SEC = 24 * 60 * 60
KEEP_DAYS_MAX = 999999999
REGISTRY_THREAD_LOCK = threading.Lock()
UNRECORDED = []  # (sid, fields) of each turn whose end is not in registry.json yet
LOCK_PATH = os.path.join(BASE_DIR, "paihuo.lock")
ACP_TARGETS_PATH = os.path.join(BASE_DIR, "acp-targets.json")
CLI_TARGETS_PATH = os.path.join(BASE_DIR, "cli-targets.json")
A2A_TARGETS_PATH = os.path.join(BASE_DIR, "a2a-targets.json")
NODES_PATH = os.path.join(BASE_DIR, "nodes.json")
PLUGINS_PATH = os.path.join(BASE_DIR, "plugins.json")
PLUGINS_DIR = os.path.join(BASE_DIR, "plugins")
TARGET_TIMEOUT_MAX_SEC = 86400
LOGS_DIR = os.path.join(BASE_DIR, "logs")
WORKSPACE_DIR = os.path.join(BASE_DIR, "workspace")
FOLDER_ROOTS = None  # None: the home folder without its private parts.
ACP_LINE_MAX = 16_000_000
ACP_TURN_MAX = 2_000_000
ACP_TURN_HARD_SEC = 600
ACP_TURN_SILENCE_SEC = 120
ACP_IDLE_TTL_SEC = 15 * 60
REAP_EVERY_SEC = 15
ACP_MAX_CONCURRENT = 4
ACP_INIT_TIMEOUT_SEC = 30
ACP_REOPEN_SEC = 45  # With the start before it still less than NODE_CALL_SEC.
ACP_REPLAY_QUIET_SEC = 0.3
ACP_LEAVE_SEC = 10
ACP_CANCEL_WAIT_SEC = 3
ACP_WRITE_SEC = 30
ACP_STDERR_MAX = 2_000_000
ACP_STDERR_TAIL = 2000
ACP_AUTH_REQUIRED = -32000
ACP_NOT_FOUND = -32002
ACP_NO_METHOD = -32601
# After these answers to resume or load, another try cannot help. -32602 is a bad
# parameter: some agents say that of a session that they do not have.
ACP_LOST = (ACP_NOT_FOUND, ACP_NO_METHOD, -32602)
ACP_CUT_SHORT = ("refusal", "max_tokens", "max_turn_requests")
ACP_LIVE = {}
ACP_LIVE_LOCK = threading.Lock()
ACP_REAPER_STARTED = False
STOPPING = threading.Event()
DISPATCH_PAUSED = threading.Event()
DISPATCH_GATE_COND = threading.Condition()
EVENTS_COND = threading.Condition()
EVENTS_SEQ = 0
EVENTS_LAST_REASON = "snapshot"
SSE_KEEPALIVE_SEC = 20.0
FAIL_STOPPED = "FAIL stopped"


def notify_events(reason="state"):
    """Wake SSE subscribers after a local state or pause-gate transition."""
    global EVENTS_SEQ, EVENTS_LAST_REASON
    with EVENTS_COND:
        EVENTS_SEQ += 1
        EVENTS_LAST_REASON = str(reason or "state")
        EVENTS_COND.notify_all()


def set_dispatch_paused(paused):
    with DISPATCH_GATE_COND:
        if paused:
            DISPATCH_PAUSED.set()
        else:
            DISPATCH_PAUSED.clear()
        DISPATCH_GATE_COND.notify_all()
    notify_events("pause")
    return {"paused": DISPATCH_PAUSED.is_set()}


def _sse_keepalive_sec():
    raw = os.environ.get("PAIHUO_SSE_KEEPALIVE_SEC")
    if raw is None:
        return SSE_KEEPALIVE_SEC
    try:
        value = float(raw)
        if 0.05 <= value <= 300.0:
            return value
    except ValueError:
        pass
    return SSE_KEEPALIVE_SEC


def events_snapshot_payload(seq, reason):
    """Lightweight local status snapshot for SSE clients (no raw logs or secrets)."""
    rows = local_session_rows()
    running = sum(1 for row in rows if row.get("activity") == "processing")
    attention = sum(1 for row in rows if row.get("attention"))
    failed = sum(1 for row in rows if row.get("activity") == "failed")
    return {
        "seq": seq,
        "reason": reason,
        "paused": DISPATCH_PAUSED.is_set(),
        "running": running,
        "attention": attention,
        "failed": failed,
        "ts": utc_now(),
    }

ADAPTER_TIER_STANDARD = "standard"
ADAPTER_TIER_EXPERIMENTAL = "experimental"
ADAPTER_TIERS = (ADAPTER_TIER_STANDARD, ADAPTER_TIER_EXPERIMENTAL)

# Declarative adapter stability registry:
# - standard: CLI / ACP / A2A / plugins / Vibe Island bridge (protocol or CLI driven)
# - experimental: loopback CDP debug port / web login-state bridges
STANDARD_ADAPTERS = {
    "island": {"tier": ADAPTER_TIER_STANDARD, "transport": "island-cli"},
    "acp": {"tier": ADAPTER_TIER_STANDARD, "transport": "acp-stdio"},
    "cli": {"tier": ADAPTER_TIER_STANDARD, "transport": "cli-argv"},
    "a2a": {"tier": ADAPTER_TIER_STANDARD, "transport": "a2a-http"},
    "plugin": {"tier": ADAPTER_TIER_STANDARD, "transport": "plugin-acp"},
}

EXPERIMENTAL_ADAPTERS = (
    {
        "kind": "grokbot",
        "target": "grokbot:desktop",
        "module": "grokbot_desktop",
        "label": "Grok Bot desktop (experimental)",
        "tier": ADAPTER_TIER_EXPERIMENTAL,
        "transport": "cdp-debug-port",
    },
    {
        "kind": "gemini",
        "target": "gemini:web",
        "module": "gemini_web",
        "label": "Gemini Web via Chrome CDP (experimental)",
        "tier": ADAPTER_TIER_EXPERIMENTAL,
        "transport": "cdp-web-session",
    },
    {
        "kind": "doubao",
        "target": "doubao:desktop",
        "module": "doubao_desktop",
        "label": "Doubao Work desktop (experimental, unmaintained)",
        "tier": ADAPTER_TIER_EXPERIMENTAL,
        "transport": "cdp-debug-port",
    },
)
EXPERIMENTAL_BY_KIND = {spec["kind"]: spec for spec in EXPERIMENTAL_ADAPTERS}
EXPERIMENTAL_BY_TARGET = {spec["target"]: spec for spec in EXPERIMENTAL_ADAPTERS}
EXPERIMENTAL_DISABLED_VALUES = ("0", "false", "no", "off", "none")
EXPERIMENTAL_ENABLED_VALUES = ("1", "true", "yes", "on", "all")
EXPERIMENTAL_PROBE_TIMEOUT_SEC = 1.0  # Well below paihuo_cli.py's 2.0s /targets timeout.
EXPERIMENTAL_LOAD_ERRORS = {}  # kind -> "load failed: <reason>"
EXPERIMENTAL_PROBES_LOCK = threading.Lock()
EXPERIMENTAL_PROBES = {}  # kind -> in-flight probe state dict
EXPERIMENTAL_FAULT_LOGGED = {}  # kind -> last logged fault string
_EXPERIMENTAL_ENV_WARNED = None
_UNSET = object()


def adapter_tier(kind):
    return (
        ADAPTER_TIER_EXPERIMENTAL
        if kind in EXPERIMENTAL_BY_KIND
        else ADAPTER_TIER_STANDARD
    )


def target_tier_for_id(target_id):
    if not isinstance(target_id, str):
        return ADAPTER_TIER_STANDARD
    prefix, sep, _rest = target_id.partition(":")
    if sep and prefix in EXPERIMENTAL_BY_KIND:
        return ADAPTER_TIER_EXPERIMENTAL
    return ADAPTER_TIER_STANDARD


def experimental_enabled(kind=None):
    """Whether experimental adapters (or a specific one) are enabled by env."""
    global _EXPERIMENTAL_ENV_WARNED
    raw = os.environ.get("PAIHUO_EXPERIMENTAL")
    if raw is None or not raw.strip():
        return True
    normalized = raw.strip().lower()
    if normalized in EXPERIMENTAL_ENABLED_VALUES:
        return True
    if normalized in EXPERIMENTAL_DISABLED_VALUES:
        return False
    tokens = [tok.strip().lower() for tok in raw.split(",") if tok.strip()]
    if not tokens:
        return True
    allowed = {tok for tok in tokens if tok in EXPERIMENTAL_BY_KIND}
    unknown = [tok for tok in tokens if tok not in EXPERIMENTAL_BY_KIND]
    if unknown and _EXPERIMENTAL_ENV_WARNED != normalized:
        _EXPERIMENTAL_ENV_WARNED = normalized
        sys.stderr.write(
            "PAIHUO_EXPERIMENTAL ignored unknown target(s): %s\n"
            % ", ".join(unknown)
        )
    if kind is None:
        return bool(allowed)
    return kind in allowed


def _format_bridge_error(exc):
    return clip(" ".join(str(exc).split()) or type(exc).__name__)
SESSION_STAYS = "the conversation stays: send continues it"
RUNS_ON = (
    "the command still runs since before paihuo restarted; it cannot be stopped here"
)


def resolve_acp_exec_path(value, folder=None):
    """A program or file name as it is, a path as an absolute one.

    It is relative to `folder`, or to BASE_DIR without one.
    """
    if not isinstance(value, str):
        return value
    raw = value.strip()
    if not raw:
        return raw
    expanded = os.path.expanduser(raw)
    if os.path.isabs(expanded):
        return expanded
    looks_like_path = (
        raw.startswith((".", "~"))
        or os.sep in raw
        or (os.altsep and os.altsep in raw)
        or raw.endswith((".py", ".js", ".mjs", ".cjs", ".sh"))
    )
    if looks_like_path and not raw.startswith("@"):
        return os.path.abspath(os.path.join(folder or BASE_DIR, expanded))
    return raw


def load_or_create_key():
    if not os.path.exists(KEY_PATH):
        key = secrets.token_urlsafe(32)
        fd = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as fh:
                fh.write(key + "\n")
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        os.chmod(KEY_PATH, 0o600)
        return key
    with open(KEY_PATH, "r", encoding="utf-8") as fh:
        key = fh.read().strip()
    if not key:
        raise RuntimeError("api-key.txt is empty")
    try:
        if os.stat(KEY_PATH).st_mode & 0o077:
            os.chmod(KEY_PATH, 0o600)
    except OSError as exc:
        sys.stderr.write("cannot restrict api-key.txt: %s\n" % exc)
    return key


# With an argument this is no server but a command, which needs no key and gets
# none: see check_plugin_command(). A typo must not start a server either.
CHECKING = __name__ == "__main__" and len(sys.argv) > 1
API_KEY = "" if CHECKING else load_or_create_key()


def clip(text):
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    # A node may send anything in the place of a text.
    return str(text or "")[:MAX_CHARS]


def is_uint(raw):
    """ASCII digits only: str.isdigit() also accepts characters int() rejects."""
    return UINT.fullmatch(raw) is not None


def clean_text(text):
    """Join split surrogate pairs; replace the ones left alone with U+FFFD."""
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def clean_strings(data):
    """A copy of a dictionary with clean text in it."""
    return {
        key: clean_text(value) if isinstance(value, str) else value
        for key, value in data.items()
    }


def open_private(path, flags):
    """Open for writing as UTF-8; a new file is readable by its owner only."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | flags, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8")


def clipped_payload(code, stdout, stderr):
    payload = {"exit_code": code, "stdout": clip(stdout), "stderr": clip(stderr)}
    if len(stdout) > MAX_CHARS:
        payload["truncated"] = True
    return payload


def island_installed():
    return os.path.exists(ISLAND)


def running_programs():
    """The paths of all programs that run, one a line; empty if nobody knows."""
    if sys.platform != "darwin":  # Elsewhere ps gives no paths, and there is no app.
        return ""
    options = {"encoding": "utf-8", "errors": "replace", "timeout": PS_SEC}
    try:
        proc = subprocess.run([PS, "-axo", "comm="], capture_output=True, **options)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def island_closed():
    """Fields for the answer after the command has failed: the app is not open.

    Nothing if it is open, or if that cannot be found out. Only after the
    command, because perhaps that can start the app by itself.
    """
    programs = running_programs() if island_installed() else ""
    if not programs.strip() or ISLAND_APP.search(programs):
        return {}
    return {"island": "not_running", "hint": ISLAND_HINT}


TOKEN_ENV_NAMES = set()  # every token_env that a config file has had


def child_env():
    """The environment for what paihuo starts: without tokens of A2A targets and nodes.

    A local agent may print its environment, and that would end up in its log.
    A name stays on the list while paihuo runs: the config may be broken for a
    moment, or no longer have the entry, and the variable is still set.
    """
    for path in (A2A_TARGETS_PATH, NODES_PATH):
        read_entries(path)  # It notes the names.
    return {k: v for k, v in os.environ.items() if k not in TOKEN_ENV_NAMES}


def run_in_own_group(cmd, timeout, **options):
    """subprocess.run(), but a timeout also ends what the command has started."""
    with subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        **options
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def run_island(args, timeout=TIMEOUT_SEC, clip_output=True, own_group=False):
    cmd = [ISLAND, "--json"] + list(args)
    options = {"encoding": "utf-8", "errors": "replace", "shell": False}
    options["env"] = child_env()
    try:
        if own_group:
            proc = run_in_own_group(cmd, timeout, **options)
        else:
            proc = subprocess.run(cmd, capture_output=True, timeout=timeout, **options)
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        if clip_output:
            stdout = clip(stdout)
            stderr = clip(stderr)
        else:
            stderr = clip(stderr)
        return proc.returncode, stdout, stderr, False
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        if clip_output:
            stdout = clip(stdout)
        elif not isinstance(stdout, str):
            stdout = stdout.decode("utf-8", "replace")
        stderr = clip(exc.stderr) or ("island timed out after %ss" % timeout)
        return 124, stdout, stderr, True
    except (OSError, ValueError) as exc:
        return 127, "", clip(str(exc)), False


def _agent_name(agent):
    if isinstance(agent, dict):
        name = agent.get("name")
        return name if isinstance(name, str) else ""
    if isinstance(agent, str):
        return agent
    return ""


def _preview_user(preview):
    user = ""
    if isinstance(preview, dict):
        raw = preview.get("user")
        if isinstance(raw, str):
            user = raw
        elif raw is not None:
            user = str(raw)
    elif isinstance(preview, str):
        user = preview
    return user[:80]


def parse_sessions_rows(stdout):
    data = json.loads(stdout)
    if isinstance(data, dict):
        rows = data.get("sessions")
    elif isinstance(data, list):
        rows = data
    else:
        raise ValueError("unexpected sessions payload")
    if not isinstance(rows, list):
        raise ValueError("sessions is not a list")
    return data, rows


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def created_sec(value):
    """createdAt as epoch seconds, or None if it cannot be read.

    ISO 8601, UTC without an offset, or a number in seconds or milliseconds.
    """
    if isinstance(value, str):
        match = ISO_TIME.fullmatch(value)
        if match is None:
            return None
        day, clock, fraction, offset = match.groups()
        try:
            at = datetime.strptime(day + clock + (offset or "Z"), "%Y-%m-%d%H:%M:%S%z")
        except ValueError:
            return None
        return at.timestamp() + float(fraction or 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not abs(value) < 1e15:  # NaN is not smaller either.
        return None
    return value / 1000 if abs(value) >= 1e11 else value


def newest_first(rows):
    """Rows without a readable createdAt keep their order and come last."""

    def key(row):
        created = created_sec(row["createdAt"])
        return float("-inf") if created is None else created

    return sorted(rows, key=key, reverse=True)


def time_spent(began, duration=None):
    """The duration once it is known, until then the seconds since `began`."""
    if duration is not None:
        return duration
    return 0.0 if began is None else round(time.monotonic() - began, 1)


def details(row):
    """What goes with every session: two numbers, which an Island row does not
    have, and `attention` if the session needs something."""
    found = {key: row.get(key) for key in ("duration_sec", "process_exit_code")}
    if attention_nonempty(row.get("attention")):
        found["attention"] = row["attention"]
    return found


def truthy(value):
    if value is True or value == 1:
        return True
    if isinstance(value, str) and value.strip().lower() in ("1", "true", "yes"):
        return True
    return False


def empty_registry():
    return {"runs": {}, "sessions": {}}


def _normalize_registry(data):
    if not isinstance(data, dict):
        return empty_registry()
    runs = data.get("runs")
    sessions = data.get("sessions")
    if not isinstance(runs, dict):
        runs = {}
    if not isinstance(sessions, dict):
        sessions = {}
    return {"runs": runs, "sessions": sessions}


def load_registry():
    if not os.path.exists(REGISTRY_PATH):
        return empty_registry()
    with open(REGISTRY_PATH, "r", encoding="utf-8") as fh:
        try:
            data = json.load(fh)
        except json.JSONDecodeError:
            return empty_registry()
    return _normalize_registry(data)


def save_registry(data):
    payload = _normalize_registry(data)
    tmp_path = REGISTRY_PATH + ".tmp"
    with open_private(tmp_path, os.O_TRUNC) as fh:
        fh.write(clean_text(json.dumps(payload, ensure_ascii=False, indent=2)))
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, REGISTRY_PATH)
    os.chmod(REGISTRY_PATH, 0o600)
    notify_events("state")


def with_registry(mutator):
    with REGISTRY_THREAD_LOCK:
        fd = os.open(REGISTRY_PATH, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with os.fdopen(os.dup(fd), "r", encoding="utf-8") as fh:
                raw = fh.read()
            if raw.strip():
                try:
                    data = _normalize_registry(json.loads(raw))
                except json.JSONDecodeError:
                    data = empty_registry()
            else:
                data = empty_registry()
            ended = list(UNRECORDED)
            for sid, fields in ended:
                change_entry(data, sid, fields)
            result = mutator(data)
            save_registry(data)
            del UNRECORDED[: len(ended)]
            return result
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)


def record_dispatch(sid, target, run, extra=None):
    now = utc_now()

    def mutate(data):
        entry = {"target": target, "run": run, "at": now}
        if isinstance(extra, dict):
            entry.update(extra)
        track_a2a_turn(sid, entry)
        data["sessions"][sid] = entry
        if run:
            bucket = data["runs"].get(run)
            if not isinstance(bucket, list):
                bucket = []
            bucket.append({"sid": sid, "at": now})
            data["runs"][run] = bucket
        return data["sessions"][sid]

    return with_registry(mutate)


def owned_targets():
    """The target of every session that was started through paihuo, by sid."""
    return {
        sid: entry.get("target") if isinstance(entry, dict) else None
        for sid, entry in load_registry()["sessions"].items()
        if sid
    }


def run_sids(run):
    data = load_registry()
    bucket = (data.get("runs") or {}).get(run)
    sids = []
    seen = set()
    if isinstance(bucket, list):
        for item in bucket:
            sid = None
            if isinstance(item, dict):
                sid = item.get("sid")
            elif isinstance(item, str):
                sid = item
            if isinstance(sid, str) and sid and sid not in seen:
                seen.add(sid)
                sids.append(sid)
    return sids


def parse_start_sid(stdout):
    text = stdout or ""
    data = None
    try:
        data = json.loads(text)
    except (ValueError, json.JSONDecodeError, TypeError):
        data = None
    candidates = []
    if isinstance(data, dict):
        candidates.append(data)
        for key in ("session", "result", "started"):
            nested = data.get(key)
            if isinstance(nested, dict):
                candidates.append(nested)
    for obj in candidates:
        for key in ("sid", "sessionId", "id"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    match = re.search(r'"sid"\s*:\s*"([^"]+)"', text)
    if match:
        return match.group(1)
    return None


def extract_result_from_show(stdout):
    data = json.loads(stdout)
    if not isinstance(data, dict):
        raise ValueError("unexpected show payload")
    items = data.get("items")
    texts = []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            for key in ("text", "summary"):
                val = item.get(key)
                if isinstance(val, str) and val.strip():
                    texts.append(val)
    markdown = data.get("markdown")
    if isinstance(markdown, str) and markdown.strip():
        texts.append(markdown)
    found = None
    for text in texts:
        for line in text.splitlines():
            match = RESULT_LINE.match(line.strip())
            if match:
                found = match.group(1)
    return found


def simplify_sessions_stdout(stdout):
    data, rows = parse_sessions_rows(stdout)
    owned = owned_targets()
    simplified = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("session row is not an object")
        sid = row.get("sid")
        mine = isinstance(sid, str) and sid in owned
        simplified.append(
            {
                "sid": sid,
                "agent": _agent_name(row.get("agent")),
                "activity": row.get("activity"),
                "attention": row.get("attention"),
                "project": row.get("project"),
                "preview": {"user": _preview_user(row.get("preview"))},
                "createdAt": row.get("createdAt"),
                "mine": mine,
                "kind": "island",
                "target": owned[sid] if mine else None,
                "result": None,
                **details({}),
            }
        )
    payload = {"sessions": simplified}
    if isinstance(data, dict) and "v" in data:
        payload["v"] = data["v"]
    return json.dumps(payload, ensure_ascii=False)


def attention_nonempty(value):
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip() != ""
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) > 0
    return True


def filter_pending_sessions_stdout(stdout):
    data = json.loads(stdout)
    if not isinstance(data, dict):
        raise ValueError("unexpected simplified sessions payload")
    rows = data.get("sessions")
    if not isinstance(rows, list):
        raise ValueError("sessions is not a list")
    data["sessions"] = [
        row
        for row in rows
        if isinstance(row, dict) and attention_nonempty(row.get("attention"))
    ]
    return json.dumps(data, ensure_ascii=False)


def _id_label_choices(items):
    out = []
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        choice = {}
        if "id" in item:
            choice["id"] = item.get("id")
        if "label" in item:
            choice["label"] = item.get("label")
        if choice:
            out.append(choice)
    return out


def _target_models_efforts(target):
    models = None
    efforts = None
    block = target.get("models")
    if isinstance(block, dict):
        if "models" in block:
            models = _id_label_choices(block.get("models"))
        if "efforts" in block:
            efforts = _id_label_choices(block.get("efforts"))
    controls = target.get("controls")
    if isinstance(controls, dict):
        if models is None:
            model_ctrl = controls.get("model")
            if isinstance(model_ctrl, dict) and "choices" in model_ctrl:
                models = _id_label_choices(model_ctrl.get("choices"))
        if efforts is None:
            effort_ctrl = controls.get("effort")
            if isinstance(effort_ctrl, dict) and "choices" in effort_ctrl:
                efforts = _id_label_choices(effort_ctrl.get("choices"))
    return models, efforts


def simplify_targets_stdout(stdout):
    data = json.loads(stdout)
    if not isinstance(data, dict):
        raise ValueError("unexpected targets payload")
    folders_out = []
    folders = data.get("folders")
    if isinstance(folders, list):
        for folder in folders:
            if not isinstance(folder, dict):
                continue
            item = {}
            for key in ("id", "name", "hint"):
                if key in folder:
                    item[key] = folder.get(key)
            if item:
                folders_out.append(item)
    targets = data.get("targets")
    if not isinstance(targets, list):
        raise ValueError("targets is not a list")
    targets_out = []
    for target in targets:
        if not isinstance(target, dict):
            raise ValueError("target row is not an object")
        models, efforts = _target_models_efforts(target)
        row = {
            "id": target.get("id"),
            "label": target.get("label"),
            "agent": target.get("agent"),
            "agentKey": target.get("agentKey"),
            "folder": target.get("folder"),
            "tier": ADAPTER_TIER_STANDARD,
        }
        if models is not None:
            row["models"] = models
        if efforts is not None:
            row["efforts"] = efforts
        targets_out.append(row)
    payload = {"folders": folders_out, "targets": targets_out}
    if "v" in data:
        payload["v"] = data["v"]
    return json.dumps(payload, ensure_ascii=False)


def match_session_row(rows, sid):
    """The row with this sid, or the only one it is a prefix of."""
    by_sid = {
        row["sid"]: row
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("sid"), str)
    }
    if sid in by_sid:
        return by_sid[sid]
    hits = [key for key in by_sid if len(sid) >= 6 and key.startswith(sid)]
    return by_sid[hits[0]] if len(hits) == 1 else None


def island_sessions(since):
    """What `island sessions` says, for requests that wait.

    They share one process if they ask while it runs. It has to be younger than
    `since`, when the request came in, and than every /send: an answer from before
    that would say that the turn is over.
    """
    global ISLAND_SESSIONS
    asked = time.monotonic()
    with SESSIONS_LOCK:
        began, ended, answer = ISLAND_SESSIONS
        with MESSAGES_LOCK:
            taken = [max(noted["plain"], noted["steer"]) for noted in MESSAGES.values()]
            newest = max([since] + taken)
        if began < newest or ended < asked:
            began = time.monotonic()
            answer = run_island(["sessions"], clip_output=False)
            ISLAND_SESSIONS = began, time.monotonic(), answer
        return answer


def lookup_island_session(sid, since):
    code, stdout, stderr, timed_out = island_sessions(since)
    if timed_out:
        return None, "timeout", stderr
    if code != 0:
        return None, "island", stderr or stdout
    try:
        _data, rows = parse_sessions_rows(stdout)
    except (ValueError, json.JSONDecodeError, TypeError):
        return None, "parse", stderr or "failed to parse sessions"
    row = match_session_row(rows, sid)
    if row is None:
        return None, "missing", ""
    return row, None, ""


def lookup_session(sid, since):
    row = lookup_local_session_row(sid)
    if row is not None:
        return row, None, ""
    if local_sid_error(sid):
        return None, "missing", ""
    return lookup_island_session(sid, since)


def slice_items(items, limit, offset):
    end = max(len(items) - offset, 0)
    begin = 0 if limit is None else max(end - limit, 0)
    return items[begin:end]


def _shorten_strings(value, size):
    if isinstance(value, dict):
        return {
            key: val[:size] if isinstance(val, str) else val
            for key, val in value.items()
        }
    return value


def fit_show_json(data):
    """Serialise a show payload within MAX_CHARS, keeping the newest items.

    Cutting the JSON string itself would leave the caller with something that
    cannot be parsed.
    """

    def dump(value):
        return json.dumps(value, ensure_ascii=False)

    raw = dump(data)
    if len(raw) <= MAX_CHARS:
        return raw
    items = data.get("items")
    items = items if isinstance(items, list) else []
    markdown = data.get("markdown")
    if isinstance(markdown, str) and markdown:
        data = dict(data, markdown="", markdown_truncated=True)
        size = MAX_CHARS
        while not items and size:
            raw = dump(dict(data, markdown=markdown[-size:]))
            if len(raw) <= MAX_CHARS:
                return raw
            size //= 2
        raw = dump(data)
        if len(raw) <= MAX_CHARS:
            return raw
    data = dict(data, items=[], truncated=True)
    room = MAX_CHARS - len(dump(data))
    kept = []
    for item in reversed(items):
        room -= len(dump(item)) + 2
        if room < 0:
            break
        kept.insert(0, item)
    size = MAX_CHARS
    while items and not kept and size:
        raw = dump(dict(data, items=[_shorten_strings(items[-1], size)]))
        if len(raw) <= MAX_CHARS:
            return raw
        size //= 2
    raw = dump(dict(data, items=kept))
    if len(raw) <= MAX_CHARS:
        return raw
    return dump({"sid": data.get("sid"), "items": [], "truncated": True})


def json_bytes(payload):
    return clean_text(json.dumps(payload, ensure_ascii=False)).encode("utf-8")


def ensure_logs_dir():
    if not os.path.isdir(LOGS_DIR):
        os.makedirs(LOGS_DIR, 0o700)
    try:
        os.chmod(LOGS_DIR, 0o700)
    except OSError:
        pass


def ensure_targets_file(path):
    if os.path.exists(path):
        return
    try:
        with open_private(path, os.O_EXCL) as fh:
            fh.write("[]\n")
    except FileExistsError:
        pass  # Somebody else was faster.


def parse_target_timeout(value, default):
    """The limit in whole seconds, `default` without one, None if it is bad."""
    if value is None:
        return default
    if type(value) is not int or not 1 <= value <= TARGET_TIMEOUT_MAX_SEC:
        return None
    return value


def load_acp_targets():
    ensure_targets_file(ACP_TARGETS_PATH)
    try:
        with open(ACP_TARGETS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        cmd = item.get("cmd")
        args = item.get("args")
        permission = item.get("permission")
        if not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(cmd, str) or not cmd.strip():
            continue
        if args is None:
            args = []
        if not isinstance(args, list) or any(not isinstance(a, str) for a in args):
            continue
        if permission not in ("work", "readonly"):
            continue
        timeout = parse_target_timeout(item.get("timeout"), ACP_TURN_HARD_SEC)
        if timeout is None:
            continue
        out.append(
            {
                "name": name.strip(),
                "cmd": resolve_acp_exec_path(cmd.strip()),
                "args": [resolve_acp_exec_path(a) for a in args],
                "permission": permission,
                "timeout": timeout,
            }
        )
    return out


def find_acp_target(name):
    for item in load_acp_targets():
        if item["name"] == name:
            return item
    return None


def target_rows(kind, items):
    tier = adapter_tier(kind)
    return [
        {
            "id": kind + ":" + item["name"],
            "label": item["name"],
            "agent": kind,
            "agentKey": kind,
            "folder": None,
            "tier": tier,
        }
        for item in items
    ]


def merge_local_targets_stdout(stdout, plugins, experimental_rows=None):
    data = json.loads(stdout)
    if not isinstance(data, dict):
        raise ValueError("unexpected targets payload")
    targets = data.get("targets")
    if not isinstance(targets, list):
        raise ValueError("targets is not a list")
    if experimental_rows is None:
        experimental_rows, _faults = collect_experimental_targets()
    data["targets"] = (
        targets
        + target_rows("acp", load_acp_targets())
        + target_rows("cli", load_cli_targets())
        + target_rows("a2a", load_a2a_targets())
        + plugin_target_rows(plugins)
        + experimental_rows
    )
    return json.dumps(data, ensure_ascii=False)


def registry_session(sid):
    data = load_registry()
    sessions = data.get("sessions") or {}
    entry = sessions.get(sid)
    if isinstance(entry, dict):
        return entry
    return None


def is_acp_entry(entry):
    if not isinstance(entry, dict):
        return False
    if entry.get("kind") == "acp":
        return True
    target = entry.get("target")
    return isinstance(target, str) and target.startswith("acp:")


def is_cli_entry(entry):
    if not isinstance(entry, dict):
        return False
    if entry.get("kind") == "cli":
        return True
    target = entry.get("target")
    return isinstance(target, str) and target.startswith("cli:")


def is_grokbot_entry(entry):
    if not isinstance(entry, dict):
        return False
    if entry.get("kind") == "grokbot":
        return True
    target = entry.get("target")
    return isinstance(target, str) and target.startswith("grokbot:")


def is_gemini_entry(entry):
    if not isinstance(entry, dict):
        return False
    if entry.get("kind") == "gemini":
        return True
    target = entry.get("target")
    return isinstance(target, str) and target.startswith("gemini:")


def is_doubao_entry(entry):
    if not isinstance(entry, dict):
        return False
    if entry.get("kind") == "doubao":
        return True
    target = entry.get("target")
    return isinstance(target, str) and target.startswith("doubao:")


def is_a2a_entry(entry):
    """A session with a remote agent, not one that a remote agent began here."""
    return isinstance(entry, dict) and entry.get("kind") == "a2a"


def is_node_entry(entry):
    """A session that this paihuo started on another machine."""
    return isinstance(entry, dict) and isinstance(entry.get("node"), str)


def is_local_entry(entry):
    """A session paihuo runs itself, as opposed to one that lives in Island."""
    return (
        is_acp_entry(entry)
        or is_cli_entry(entry)
        or is_a2a_entry(entry)
        or is_grokbot_entry(entry)
        or is_gemini_entry(entry)
        or is_doubao_entry(entry)
    )


def _resolve_sid(sid, wanted):
    """The full sid for a sid or a unique prefix of one, or None."""
    sessions = load_registry().get("sessions") or {}
    if sid in sessions and wanted(sessions.get(sid)):
        return sid
    if len(sid) < 6:
        return None
    hits = [key for key in sessions if key.startswith(sid) and wanted(sessions[key])]
    return hits[0] if len(hits) == 1 else None


def resolve_acp_sid(sid):
    return _resolve_sid(sid, is_acp_entry)


def resolve_cli_sid(sid):
    return _resolve_sid(sid, is_cli_entry)


def resolve_grokbot_sid(sid):
    return _resolve_sid(sid, is_grokbot_entry)


def resolve_gemini_sid(sid):
    return _resolve_sid(sid, is_gemini_entry)


def resolve_doubao_sid(sid):
    return _resolve_sid(sid, is_doubao_entry)


def resolve_a2a_sid(sid):
    return _resolve_sid(sid, is_a2a_entry)


def resolve_local_sid(sid):
    return _resolve_sid(sid, is_local_entry)


def local_sid_error(sid):
    """Reject a local sid that names no session, or more than one."""
    local = ("acp-", "cli-", "a2a-", "grokbot-", "gemini-", "doubao-")
    if not sid.startswith(local) or resolve_local_sid(sid):
        return None
    sessions = load_registry().get("sessions") or {}
    if len(sid) >= 6 and any(key.startswith(sid) for key in sessions):
        return 409, {"error": "ambiguous sid"}
    return 404, {"error": "sid not found"}


def bridge_job_state(job):
    return {
        "activity": job["activity"],
        "result": None,
        "duration_sec": time_spent(job["began"], job["duration"]),
        "process_exit_code": None,
    }


def live_state(sid):
    """What a session with a live process or turn is doing, or None without one."""
    with ACP_LIVE_LOCK:
        client = ACP_LIVE.get(sid)
    client = client or live_remote(sid)
    if client is not None:
        return client.state()
    with CLI_LIVE_LOCK:
        job = CLI_LIVE.get(sid)
        if job is not None:
            return cli_job_state(job)
    with GROKBOT_LIVE_LOCK:
        job = GROKBOT_LIVE.get(sid)
        if job is not None:
            return bridge_job_state(job)
    with GEMINI_LIVE_LOCK:
        job = GEMINI_LIVE.get(sid)
        if job is not None:
            return bridge_job_state(job)
    with DOUBAO_LIVE_LOCK:
        job = DOUBAO_LIVE.get(sid)
        return bridge_job_state(job) if job is not None else None


def live_done_event(sid):
    """Completion event for an active local/remote turn, or None if not live."""
    with ACP_LIVE_LOCK:
        client = ACP_LIVE.get(sid)
    if client is not None:
        return client.turn_done
    remote = live_remote(sid)
    if remote is not None:
        return remote.done
    for lock, table in (
        (CLI_LIVE_LOCK, CLI_LIVE),
        (GROKBOT_LIVE_LOCK, GROKBOT_LIVE),
        (GEMINI_LIVE_LOCK, GEMINI_LIVE),
        (DOUBAO_LIVE_LOCK, DOUBAO_LIVE),
    ):
        with lock:
            job = table.get(sid)
        if job is not None:
            return job.get("done")
    return None


def local_kind(entry):
    if is_cli_entry(entry):
        return "cli"
    if is_a2a_entry(entry):
        return "a2a"
    if is_grokbot_entry(entry):
        return "grokbot"
    if is_gemini_entry(entry):
        return "gemini"
    if is_doubao_entry(entry):
        return "doubao"
    return "acp"


def ended_entry(sid, entry):
    """The entry as it is by now, if it was read during a turn.

    The end of that turn is recorded, or still waits for room on the disk.
    """
    if entry.get("activity") != "processing":
        return entry
    # In this order: it may be recorded in between.
    ends = [fields for name, fields in list(UNRECORDED) if name == sid]
    data = {"sessions": {sid: registry_session(sid) or entry}}
    for fields in ends:
        change_entry(data, sid, fields)
    return data["sessions"][sid]


def local_state(sid, entry):
    """activity, result, details and maybe attention; no result yet is None."""
    state = live_state(sid)
    if state is not None:
        return state
    return recorded_state(sid, ended_entry(sid, entry))


def recorded_state(sid, entry):
    activity = entry.get("activity") or "done"
    result = conclusion(sid, entry) if activity != "processing" else None
    attention = entry.get("attention")
    return dict(details(entry), activity=activity, result=result, attention=attention)


def local_row(sid, entry):
    kind = local_kind(entry)
    preview = entry.get("preview") or ""
    if not isinstance(preview, str):
        preview = str(preview)
    folder = str(entry.get("folder") or "")
    state = local_state(sid, entry)
    return {
        "sid": sid,
        "agent": entry.get("target") or kind,
        "activity": state["activity"],
        "attention": state.get("attention") or "",
        "project": os.path.basename(folder.rstrip("/")),
        "preview": {"user": preview[:80]},
        "createdAt": entry.get("at"),
        "mine": True,
        "kind": kind,
        "target": entry.get("target"),
        "result": state["result"] or "",
        **details(state),
    }


def lookup_local_session_row(sid):
    real = resolve_local_sid(sid)
    if not real:
        return None
    return local_row(real, registry_session(real) or {})


def local_session_rows(include_archived=False):
    sessions = load_registry().get("sessions") or {}
    return [
        local_row(sid, entry)
        for sid, entry in sessions.items()
        if is_local_entry(entry) and (include_archived or not entry.get("archived"))
    ]


def merge_local_sessions_stdout(stdout):
    data = json.loads(stdout)
    if not isinstance(data, dict):
        raise ValueError("unexpected simplified sessions payload")
    rows = data.get("sessions")
    if not isinstance(rows, list):
        raise ValueError("sessions is not a list")
    seen = {row.get("sid") for row in rows if isinstance(row, dict)}
    local = [row for row in local_session_rows() if row["sid"] not in seen]
    # The registry is in starting order, and its times have whole seconds only.
    data["sessions"] = newest_first(rows + local[::-1])
    return json.dumps(data, ensure_ascii=False)


def change_entry(data, sid, fields):
    entry = data["sessions"].get(sid)
    # A session stopped while it was still starting was never recorded.
    if isinstance(entry, dict):
        if fields.get("reopened", math.inf) < entry.get("reopened", 0):
            return entry  # The late end of a process: the session has a new one.
        if fields.get("activity") == "processing":
            batch = get_batch_run(entry.get("run"))
            if batch is not None:  # It may not have looked since the last turn has ended.
                batch.keep_end(sid, recorded_state(sid, entry))
        entry.update(fields)
        if "activity" in fields:
            track_a2a_turn(sid, entry)
    return entry


def update_registry_session(sid, fields):
    return with_registry(lambda data: change_entry(data, sid, fields))


def record_end(sid, fields):
    """Record how a turn ended: now, or with the next write that works.

    If it got lost, the turn would seem to run until paihuo is restarted.
    """
    json.dumps(fields)  # What is no JSON would stop every write after this one, too.
    UNRECORDED.append((sid, fields))
    record_ends()


def record_ends():
    if UNRECORDED:
        with_registry(lambda data: None)


def acp_log_path(sid):
    return os.path.join(LOGS_DIR, sid + ".md")


def acp_stderr_path(sid):
    return os.path.join(LOGS_DIR, sid + ".stderr.log")


def read_acp_log(sid, size=-1):
    """The log of a session, or only the first `size` bytes of it."""
    try:
        with open(acp_log_path(sid), "rb") as fh:
            raw = io.BytesIO(fh.read(size))
    except FileNotFoundError:
        return ""
    return io.TextIOWrapper(raw, encoding="utf-8", errors="replace").read()


def log_size(sid):
    try:
        return os.path.getsize(acp_log_path(sid))
    except OSError:
        return 0


def extract_result_from_text(text):
    found = None
    if not isinstance(text, str):
        return None
    for line in text.splitlines():
        match = RESULT_LINE.match(line.strip())
        if match:
            found = match.group(1)
    return found


def result_from_log(entry):
    """Whether a RESULT: line in the log counts more than the stored result."""
    stored = str(entry.get("result") or "")
    if not stored.startswith("FAIL"):
        return True
    if is_cli_entry(entry):
        # A command may well succeed and still end with a line like "FAIL: 0".
        ended = entry.get("activity") == "failed" or stored == FAIL_STOPPED
        return stored == CLI_NO_EXTRACT or not ended
    # An agent that is asked to stop may still give a RESULT: line.
    return stored == FAIL_STOPPED


def conclusion(sid, entry):
    """The final result of a session that is over, or None if it gave none.

    It is settled once, when the turn or the job ends. So /sessions does not have
    to read every log, and a child that outlives its command cannot change it.
    """
    stored = entry.get("result")
    if entry.get("settled") or not result_from_log(entry):
        return stored
    try:
        found = extract_result_from_text(read_acp_log(sid))
    except (OSError, ValueError) as exc:
        sys.stderr.write("cannot read the log of %r: %s\n" % (sid, exc))
        return stored
    if found is None:
        found = extract_result_from_text(stored)
    return (stored or None) if found is None else found


def pick_permission_option(options, permission):
    if permission == "work":
        wanted = ("allow_once", "allow_always")
    else:
        wanted = ("reject_once", "reject_always")
    if not isinstance(options, list):
        return None
    for kind in wanted:
        for opt in options:
            if not isinstance(opt, dict):
                continue
            if opt.get("kind") != kind:
                continue
            option_id = opt.get("optionId")
            if isinstance(option_id, str) and option_id:
                return option_id
    return None


def chunk_text(update):
    if not isinstance(update, dict):
        return ""
    content = update.get("content")
    if isinstance(content, dict):
        text = content.get("text")
        if isinstance(text, str):
            return text
        return ""
    if isinstance(content, str):
        return content
    return ""


FILES_MAX = 20  # In one turn.
FILES_CHARS_MAX = 5000  # Of the list as JSON: /show has MAX_CHARS for everything.
# What would break a line of a log, or cannot be written to registry.json. Not
# isprintable(): that refuses names of real files, such as those of screenshots.
BAD_IN_PATH = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")


def files_folder(sid):
    """Where a session with a plugin has the files that the plugin hands back."""
    return os.path.join(LOGS_DIR, "files", sid)


def handed_file(content, folder):
    """The path of a file that a plugin hands back, or None if it may not.

    Only a file that is in the folder of its session now. What the plugin does
    to it later, nobody checks.
    """
    try:
        uri = urlsplit(str(content.get("uri")))
        if uri.scheme != "file" or uri.netloc not in ("", "localhost"):
            return None
        path = unquote(uri.path, errors="strict")
        if uri.query or uri.fragment or BAD_IN_PATH.search(path):
            return None
        # One that long is never listed, and realpath() may take minutes for it.
        if not os.path.isabs(path) or len(path) > FILES_CHARS_MAX:
            return None
        path, root = os.path.realpath(path), os.path.realpath(folder)
    except (OSError, ValueError):  # A link it may not read, or a bad address.
        return None
    # A newer Python keeps such a link in the path, but the system still follows it.
    if has_link(path) or os.path.islink(folder) or not os.path.isfile(path):
        return None
    names = names_below(root, path)
    if not names:
        return None
    # macOS has more than one way to the same folder, so not as it was given.
    path = os.path.join(root, *names)
    return None if BAD_IN_PATH.search(path) else path


def kill_process_group(proc):
    """SIGTERM the process group, then SIGKILL whatever is left of it.

    Returns whether the SIGTERM was enough.
    """

    def signal_group(signum):
        try:
            os.killpg(proc.pid, signum)
            return True
        except OSError:
            return False

    signal_group(signal.SIGTERM)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if proc.poll() is not None and not signal_group(0):
            return True
        time.sleep(0.02)
    signal_group(signal.SIGKILL)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        sys.stderr.write("process %d did not exit\n" % proc.pid)
    return False


class AcpError(RuntimeError):
    """An error response from the agent. The session itself is still usable."""

    def __init__(self, error):
        error = error if isinstance(error, dict) else {"message": error}
        self.code = error.get("code")
        text = "acp error %s: %s" % (self.code, error.get("message"))
        if error.get("data"):
            text += " " + json.dumps(error["data"], ensure_ascii=False)
        RuntimeError.__init__(self, text)


def acp_ways(info):
    """How an agent can open an old session, as it says in its first answer."""
    can = info.get("agentCapabilities")
    can = can if isinstance(can, dict) else {}
    more = can.get("sessionCapabilities")
    ways = []
    # An object means yes, even an empty one.
    if isinstance(more, dict) and more.get("resume") not in (None, False):
        ways.append("resume")
    if can.get("loadSession") is True:
        ways.append("load")
    return ways


class AcpClient(object):
    stderr_keep = ACP_STDERR_TAIL

    def __init__(self, sid, target, cwd):
        self.sid = sid
        self.target = target
        self.cwd = cwd
        self.permission = target["permission"]
        self.proc = None
        self.acp_session_id = None
        self.ways = []  # Not empty if the session can go on with another process.
        self.reopened = 0  # How many processes the session had before this one.
        self.opening = False  # It opens an old session, and no turn has begun.
        self.deaf = False  # What the agent says now is not of the running turn.
        self.gone = threading.Event()  # Another process may open the session.
        self.activity = "processing"
        self.expired = False
        self.yields = False  # Started through A2A: see close_for_new_work().
        self.batch_yield = False  # Started in a fan-out batch: yields when idle.
        self.leaving = False  # New work has its slot already.
        self.lost = False  # The agent has said that it cannot open the session.
        self.cancelled = False
        self.closed = False
        self.stop_fields = None
        self.turn_done = threading.Event()
        self.began = time.monotonic()
        self.duration = None
        self.exit_code = None
        self.result = None
        self.next_id = 1
        self.pending = {}
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.last_rx = time.monotonic()
        self.last_active = time.monotonic()
        self.turn_bytes = 0
        self.turn_truncated = False
        self.half_pair = ""
        self.at_line_start = True
        self.message_id = None
        self.tool_since_text = False
        self.open_tools = set()
        self.eof = False
        self.fault = ""
        self.auth_methods = []
        self.reader = None
        self.err_reader = None
        self.stderr_fh = None
        self.stderr_tail = b""
        self.files = []  # What a plugin has handed back in this turn.

    def start_process(self):
        ensure_logs_dir()
        if self.target.get("files"):
            os.makedirs(files_folder(self.sid), 0o700, exist_ok=True)
        fd = os.open(
            acp_stderr_path(self.sid), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600
        )
        # The agent inherits the lock and keeps it if paihuo dies before it.
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.stderr_fh = os.fdopen(fd, "ab")
        cmd = [self.target["cmd"]] + list(self.target["args"])
        env = child_env()
        if "plugin" in self.target:
            env = plugin_env(self.target["env"])
        with self.lock:
            if self.closed:
                raise RuntimeError("session was stopped before it started")
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.cwd,
                env=env,
                start_new_session=True,
                pass_fds=(fd,),
                bufsize=0,
            )
        os.set_blocking(self.proc.stdin.fileno(), False)
        self.reader = threading.Thread(target=self._read_stdout, daemon=True)
        self.err_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self.reader.start()
        self.err_reader.start()

    def _read_stderr(self):
        try:
            written = self.stderr_fh.tell()  # An earlier process may have written too.
            while True:
                chunk = self.proc.stderr.read(4096)
                if not chunk:
                    break
                self.stderr_tail = (self.stderr_tail + chunk)[-self.stderr_keep :]
                written += len(chunk)
                if self.stderr_fh and written <= ACP_STDERR_MAX:
                    self.stderr_fh.write(chunk)
                    self.stderr_fh.flush()
        except Exception:
            pass

    def _read_stdout(self):
        buf = bytearray()
        try:
            while True:
                piece = self.proc.stdout.read(65536)
                if not piece:
                    break
                self.last_rx = time.monotonic()
                scanned = len(buf)
                buf += piece
                while True:
                    nl = buf.find(b"\n", scanned)
                    if nl < 0:
                        break
                    line = bytes(buf[:nl])
                    del buf[: nl + 1]
                    scanned = 0
                    self._read_line(line)
                if len(buf) > ACP_LINE_MAX:
                    self.fault = "acp message larger than %d bytes" % ACP_LINE_MAX
                    break
        except Exception as exc:
            self.fault = "acp reader failed: %s" % exc
        self._on_eof()

    def _read_line(self, line):
        self.last_active = time.monotonic()
        text = line.decode("utf-8", "replace").strip()
        if not text:
            return
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if isinstance(msg, dict):
            self._dispatch(msg)

    def _on_eof(self):
        """The agent is gone. A running turn notices by itself."""
        with self.lock:
            self.eof = True
            if self.activity == "processing" or self.closed:
                return
            self.closed = True
        self.retire()

    def retire(self):
        """End a session that takes no more turns and free its slot."""
        if self.eof:
            try:
                self.proc.wait(timeout=1)  # Let it exit, for its exit code.
            except subprocess.TimeoutExpired:
                pass
        self.kill()
        try:
            settle_entry(self.sid, **self._own(process_exit_code=self.exit_code))
        finally:
            drop_live_acp(self)

    def leave(self):
        """Wait until the session is free for a new process. False if it is not."""
        if self._exited() and self.close_for_new_work():
            self.retire()  # A child of it holds the output open.
        if not self.closed and not self._exited():
            return False
        return self.gone.wait(ACP_LEAVE_SEC)

    def _own(self, **fields):
        """Fields for the entry that count only while no later process has it."""
        return dict(fields, reopened=self.reopened) if self.ways else fields

    def _dispatch(self, msg):
        method = msg.get("method")
        msg_id = msg.get("id")
        if method and msg_id is not None:
            self._handle_agent_request(msg)
            return
        if method:
            self._handle_notification(msg)
            return
        if msg_id is not None:
            with self.lock:
                waiter = self.pending.get(msg_id)
            if waiter is not None:
                waiter["response"] = msg
                waiter["event"].set()

    def _handle_notification(self, msg):
        if msg.get("method") != "session/update" or self.deaf:
            return
        params = msg.get("params")
        if not isinstance(params, dict):
            return
        update = params.get("update")
        if not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        if kind in ("tool_call", "tool_call_update"):
            self._track_tool(update)
        if kind != "agent_message_chunk":
            return
        content = update.get("content")
        if isinstance(content, dict) and content.get("type") == "resource_link":
            self._take_file(content)
        text = chunk_text(update)
        if not text:
            return
        self._append_turn_text(text, update.get("messageId"))

    def _take_file(self, content):
        """Put a file on the list of this turn. False if it does not get there."""
        if not self.target.get("files"):
            return False  # Any agent may send links; that hands nothing back.
        path = handed_file(content, files_folder(self.sid))
        with self.lock:
            if path and path not in self.files:
                files = self.files + [path]
                size = len(json.dumps(files, ensure_ascii=False))
                if len(files) <= FILES_MAX and size <= FILES_CHARS_MAX:
                    self.files = files
            listed = path in self.files
        if not listed:
            sys.stderr.write("%s: a file of the plugin is not listed\n" % self.sid)
        return listed

    def _track_tool(self, update):
        if update.get("sessionUpdate") == "tool_call":
            self.tool_since_text = True
        tool_id = update.get("toolCallId")
        if not isinstance(tool_id, str):
            return
        # Some agents leave a tool "pending" until it has completed.
        if update.get("status") in ("completed", "failed"):
            self.open_tools.discard(tool_id)
        elif update.get("sessionUpdate") == "tool_call" or update.get("status"):
            self.open_tools.add(tool_id)

    def _append_turn_text(self, text, message_id):
        with self.lock:
            # Start a new message on its own line, or its RESULT: is not found.
            # messageId is optional; without it a tool call separates messages.
            if message_id is None and self.message_id is None:
                is_new = self.tool_since_text
            else:
                is_new = message_id != self.message_id
            self.message_id = message_id
            self.tool_since_text = False
            if is_new and self.turn_bytes and not self.at_line_start:
                text = "\n" + text
            text = self.half_pair + text
            self.half_pair = ""
            if "\ud800" <= text[-1] <= "\udbff":
                self.half_pair = text[-1]
                text = text[:-1]
            self._write_log(clean_text(text))

    def _write_log(self, text):
        """Append to this turn's log. The caller holds self.lock."""
        if self.turn_truncated or not text:
            return
        data = text.encode("utf-8")
        remain = ACP_TURN_MAX - self.turn_bytes
        if len(data) > remain:
            text = data[:remain].decode("utf-8", "ignore") + "\n[truncated at 2MB]\n"
            self.turn_truncated = True
        self.turn_bytes += len(data)
        self.at_line_start = text.endswith("\n")
        with open_private(acp_log_path(self.sid), os.O_APPEND) as fh:
            fh.write(text)

    def _handle_agent_request(self, msg):
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if method == "session/request_permission":
            if self.cancelled or self.deaf:
                result = {"outcome": {"outcome": "cancelled"}}
            else:
                option_id = pick_permission_option(
                    params.get("options"), self.permission
                )
                if option_id is None:
                    result = {"outcome": {"outcome": "cancelled"}}
                else:
                    result = {
                        "outcome": {"outcome": "selected", "optionId": option_id}
                    }
            self._answer({"jsonrpc": "2.0", "id": msg_id, "result": result})
            return
        self._answer(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": "method not found"},
            }
        )

    def _answer(self, obj):
        try:
            self._send(obj)
        except (OSError, RuntimeError):
            pass  # The turn's own checks report an agent that is gone or stuck.

    def _send(self, obj, timeout=None):
        """Write one message, giving up if the agent does not read its stdin."""
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        timeout = ACP_WRITE_SEC if timeout is None else timeout
        deadline = time.monotonic() + timeout
        stuck = "acp agent is not reading its input"
        if not self.write_lock.acquire(timeout=timeout):
            raise TimeoutError(stuck)
        try:
            if not self.proc or not self.proc.stdin or self.proc.stdin.closed:
                raise RuntimeError("acp process stdin closed")
            fd = self.proc.stdin.fileno()
            poller = select.poll()
            poller.register(fd, select.POLLOUT)
            while data:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(stuck)
                # Something the agent has started can still hold the pipe open.
                if self.closed and self._exited():
                    raise RuntimeError("acp process exited")
                if poller.poll(int(min(0.2, remaining) * 1000) + 1):
                    try:
                        data = data[os.write(fd, data[:65536]) :]
                    except BlockingIOError:
                        pass
        finally:
            self.write_lock.release()

    def request(self, method, params, timeout):
        with self.lock:
            msg_id = self.next_id
            self.next_id += 1
            waiter = {"event": threading.Event(), "response": None}
            self.pending[msg_id] = waiter
        try:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "method": method,
                    "params": params,
                }
            )
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("%s timed out" % method)
                if waiter["event"].wait(min(0.2, remaining)):
                    break
                self._check_agent(waiter)
            resp = waiter["response"] or {}
            if "error" in resp:
                raise AcpError(resp.get("error"))
            return resp.get("result")
        finally:
            with self.lock:
                self.pending.pop(msg_id, None)

    def _check_agent(self, waiter):
        """Raise if no response can come any more."""
        # The reader sets eof last, so a final response is never missed.
        # A child of the agent can keep the pipe open after the agent is gone.
        gone = self.eof or (self._exited() and time.monotonic() - self.last_rx > 1)
        if gone and not waiter["event"].is_set():
            raise RuntimeError(self.fault or "acp process exited")

    def _exited(self):
        return self.proc is not None and self.proc.poll() is not None

    def notify(self, method, params, timeout=None):
        self._send({"jsonrpc": "2.0", "method": method, "params": params}, timeout)

    def initialize(self):
        """The first call. Returns what every call that opens a session needs."""
        info = self.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
                "clientInfo": {"name": "paihuo", "version": VERSION},
            },
            ACP_INIT_TIMEOUT_SEC,
        )
        info = info if isinstance(info, dict) else {}
        version = info.get("protocolVersion", 1)
        if version != 1:
            raise RuntimeError("agent wants ACP protocol version %s, not 1" % version)
        if isinstance(info.get("authMethods"), list):
            self.auth_methods = info["authMethods"]
        if self.target.get("multi_turn") is not False:
            self.ways = acp_ways(info)
        params = {"cwd": self.cwd, "mcpServers": []}
        if "meta" in self.target:
            told = self.target["meta"]["paihuo"]
            if self.target["files"]:
                told = dict(told, files=files_folder(self.sid))
            params["_meta"] = {"paihuo": told}
        return params

    def initialize_and_new(self):
        params = self.initialize()
        result = self.request("session/new", params, ACP_INIT_TIMEOUT_SEC)
        if not isinstance(result, dict) or not isinstance(result.get("sessionId"), str):
            raise RuntimeError("session/new missing sessionId")
        self.acp_session_id = result.get("sessionId")
        self.began = time.monotonic()  # The first turn follows at once.

    def initialize_and_reopen(self, session, deadline):
        """Open the session that an earlier process had.

        session/load sends the whole conversation again. That is not for the log
        of the next turn, so the client is deaf until the prompt goes out.
        """
        params = dict(self.initialize(), sessionId=session)
        deadline = min(deadline, time.monotonic() + ACP_REOPEN_SEC)
        problem = AcpError({"code": ACP_NOT_FOUND, "message": "it opens none"})
        for way in self.ways:
            try:
                left = deadline - time.monotonic()
                self.request("session/" + way, params, left)
                # Some agents answer first and send the old conversation after it.
                while time.monotonic() - self.last_rx < ACP_REPLAY_QUIET_SEC:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("session/%s does not come to an end" % way)
                    time.sleep(0.05)
                self.acp_session_id = session
                return
            except AcpError as exc:
                problem = exc
                if exc.code != ACP_NO_METHOD:
                    break
        self.lost = problem.code in ACP_LOST
        raise problem

    def state(self):
        with self.lock:
            running = self.activity == "processing"
            return {
                "activity": self.activity,
                "result": None if running else self.result,
                "duration_sec": time_spent(self.began, self.duration),
                "process_exit_code": None if running else self.exit_code,
            }

    def begin_turn(self):
        """Claim the session for one turn, or return 0 if it is not idle.

        Runs in the request thread, so /wait and /show called right after /send
        already see the new turn. Returns its number if the session comes from
        A2A, else 1.
        """
        with self.lock:
            if self.closed or (self.activity == "processing" and not self.opening):
                return 0
            previous = self.activity, self.duration
            self.activity = "processing"
            self.began = self.last_active = time.monotonic()
            self.duration = None
            if not self.opening:  # Else somebody may know the event already.
                self.turn_done = threading.Event()
            self.opening = False
            self.turn_bytes = 0
            self.turn_truncated = False
            self.half_pair = ""
            self.at_line_start = True
            self.message_id = None
            self.tool_since_text = False
            self.open_tools.clear()
            self.files = []
        try:
            # First, with no change of its own: it records the end of the last turn, which
            # needs the log it left, and fails on a full disk while that log is still there.
            with_registry(lambda data: None)
            if self.yields:
                keep_a2a_log(self.sid)
            with open_private(acp_log_path(self.sid), os.O_TRUNC):
                pass
            entry = update_registry_session(
                self.sid,
                self._own(
                    activity="processing",
                    expired=False,
                    result="",
                    settled=False,
                    duration_sec=None,
                    process_exit_code=None,
                    files=[],
                ),
            )
        except OSError:
            with self.lock:
                self.activity, self.duration = previous
                self.turn_done.set()  # No turn has begun: stop() must not wait for its end.
            raise
        return len(a2a_turns(entry)) or 1

    def run_prompt(self, text):
        turn_done = self.turn_done
        lost = False
        over = self.target.get("multi_turn") is False  # No turn comes after it.
        try:
            fields = self._turn_fields(self._prompt_with_timeouts(text))
        except AcpError as exc:
            fields = {"activity": "failed", "result": "FAIL " + clip(str(exc))}
        except Exception as exc:
            lost = True
            fields = {
                "activity": "failed",
                "result": "FAIL " + clip(" ".join(self.describe(exc).split())),
                "expired": True,
            }
        if over and not lost:
            activity = "failed" if fields["activity"] == "failed" else "done"
            fields.update(activity=activity, expired=True)
            with self.lock:
                # A /stop that comes while the process ends changes nothing.
                self.stop_fields = self.stop_fields or fields
        try:
            if lost:
                self._cancel()
            if lost or over:
                self.kill()
            self._finish_turn(fields, lost or over)
            if self.eof and not (lost or over):
                self.retire()
        finally:
            turn_done.set()

    def _finish_turn(self, fields, over):
        """Record the outcome, then publish it.

        /wait reads self.activity, so the registry has to be written first, and
        a session that is over has to have left its slot.
        """
        try:
            record_end(self.sid, self._outcome(fields))
        except OSError as exc:
            sys.stderr.write("cannot record %s: %s\n" % (self.sid, exc))
        finally:
            if over:
                drop_live_acp(self)
            with self.lock:
                # Without its output it takes no more turns, so /send must not
                # clear the result while retire() waits for it to exit.
                self.closed = self.closed or self.eof
                self.activity = (self.stop_fields or fields)["activity"]
                self.last_active = time.monotonic()

    def _outcome(self, fields):
        """What to record about the latest turn. A /stop has the last word."""
        fields = dict(
            self.stop_fields or fields,
            duration_sec=self.duration,
            process_exit_code=self.exit_code,
        )
        fields = self._own(**fields)
        if "result" in fields:
            result = conclusion(self.sid, fields)
            self.result = fields["result"] = result and clean_text(result)
            fields["settled"] = True
            fields["files"] = self.files
        return fields

    def _end_turn(self):
        """Stop the clock of the turn, unless that has been done."""
        with self.lock:
            self.duration = time_spent(self.began, self.duration)

    def _turn_fields(self, result):
        with self.lock:
            if self.half_pair:
                self._write_log(clean_text(self.half_pair))
                self.half_pair = ""
        log_text = read_acp_log(self.sid)
        stop = result.get("stopReason") if isinstance(result, dict) else ""
        conclusion = extract_result_from_text(log_text)
        if conclusion is None and stop in ACP_CUT_SHORT:
            conclusion = "FAIL " + stop
        return {
            "activity": "done" if stop == "cancelled" else "waiting_for_input",
            "preview": log_text[:80],
            "result": conclusion or "",
        }

    def describe(self, exc):
        """The error, plus the end of the agent's stderr if it has exited."""
        message = str(exc) or exc.__class__.__name__
        if getattr(exc, "code", None) == ACP_AUTH_REQUIRED:
            hints = [
                "%s: %s" % (m.get("name"), m.get("description") or m.get("id"))
                for m in self.auth_methods
                if isinstance(m, dict)
            ]
            return "\n".join([message] + hints)
        if self.proc is None or self.fault or not (self.eof or self._exited()):
            return message
        try:
            self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            return message
        self.err_reader.join(1)
        tail = self.last_errors()
        message = "%s (exit code %s)" % (message, self.proc.returncode)
        return message + "\n" + tail if tail else message

    def last_errors(self):
        return self.stderr_tail.decode("utf-8", "replace").strip()

    def _prompt_with_timeouts(self, text):
        with self.lock:
            msg_id = self.next_id
            self.next_id += 1
            waiter = {"event": threading.Event(), "response": None}
            self.pending[msg_id] = waiter
        self.last_rx = time.monotonic()
        start = time.monotonic()
        limit = self.target["timeout"]
        with self.lock:
            # After a /stop the log may already be that of another process.
            self.deaf = self.deaf and self.closed
        try:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "method": "session/prompt",
                    "params": {
                        "sessionId": self.acp_session_id,
                        "prompt": [{"type": "text", "text": text}],
                    },
                },
                min(ACP_WRITE_SEC, limit),
            )
            while True:
                if waiter["event"].wait(0.2):
                    break
                now = time.monotonic()
                if now - start >= limit:
                    raise TimeoutError("acp turn hard timeout after %ss" % limit)
                silent = now - self.last_rx >= ACP_TURN_SILENCE_SEC
                if silent and not self.open_tools:
                    raise TimeoutError("acp turn silence timeout")
                self._check_agent(waiter)
            resp = waiter["response"] or {}
            if "error" in resp:
                raise AcpError(resp.get("error"))
            return resp.get("result")
        finally:
            self._end_turn()
            with self.lock:
                self.pending.pop(msg_id, None)

    def _take_over(self):
        """From here on paihuo ends the agent.

        An exit code counts only if the agent has ended by itself before that.
        """
        with self.lock:
            if not self.cancelled and self.proc is not None:
                self.exit_code = self.proc.poll()
            self.cancelled = True

    def _cancel(self):
        """Ask the agent to end the turn and give it a moment to do so."""
        self._take_over()
        if self.proc is None or self.proc.poll() is not None:
            return
        if self.acp_session_id is None:
            return
        try:
            self.notify("session/cancel", {"sessionId": self.acp_session_id}, 1)
        except Exception:
            return
        deadline = time.monotonic() + ACP_CANCEL_WAIT_SEC
        while time.monotonic() < deadline:
            if self.proc.poll() is not None or self.turn_done.wait(0.1):
                return

    def kill(self):
        self._take_over()
        with self.lock:
            self.closed = True
        if self.proc is not None:
            kill_process_group(self.proc)
        with self.lock:  # Two threads may be here at once.
            stderr_fh, self.stderr_fh = self.stderr_fh, None
        if stderr_fh:
            try:
                # A program that the agent has left behind may have the lock too.
                fcntl.flock(stderr_fh, fcntl.LOCK_UN)
                stderr_fh.close()
            except OSError:
                pass
        # The process is dead, so a blocked write has failed and freed the lock.
        if self.proc is not None and self.write_lock.acquire(timeout=1):
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            finally:
                self.write_lock.release()

    def stop(self, reason="", turn=None):
        """End the session. A turn cut short for `reason` is recorded as failed.

        With `turn`, the turn_done of one turn, it returns False and does nothing
        if the agent has finished that turn: an idle session would end, and its
        memory with it.
        """
        with self.lock:
            finished, done = self.duration is not None, self.turn_done
        if finished:
            # Its outcome counts, although it may not be recorded yet.
            done.wait(ACP_CANCEL_WAIT_SEC)
        with self.lock:
            if turn is not None:
                if turn is not self.turn_done or self.duration is not None:
                    return False
            self.closed = True
            opening = self.opening
            busy = self.activity == "processing"
            if self.stop_fields is None and not opening:
                failed = self.activity == "failed" or (busy and reason)
                activity = "failed" if failed else "done"
                self.stop_fields = {"activity": activity, "expired": True}
                if busy:
                    result = "FAIL " + reason if reason else FAIL_STOPPED
                    self.stop_fields["result"] = result
        if opening:
            # No turn has begun, so the entry stays as the last one left it.
            self.kill()
            self.gone.wait(ACP_CANCEL_WAIT_SEC)  # /send notices it at once.
            return True
        if busy:
            self._cancel()
        self.kill()
        if busy:
            self.turn_done.wait(1)
        self._end_turn()
        try:
            update_registry_session(self.sid, self._outcome(self.stop_fields))
        finally:
            drop_live_acp(self)
            with self.lock:
                self.activity = self.stop_fields["activity"]
        return True

    def close_for_new_work(self):
        """Close the session to new turns if new work may take its slot.

        A2A has no way to end a conversation, so one that was started there
        gives way as soon as its turn is over. So does one that can be opened
        again: it loses nothing.
        """
        with self.lock:
            spare = self.activity == "failed" or (
                (self.yields or self.ways or self.batch_yield)
                and self.activity != "processing"
            )
            if self.closed or not spare:
                return False
            self.closed = True
            return True

    def close_if_idle(self, now):
        """Close the session to new turns if it has been idle long enough."""
        with self.lock:
            idle = now - self.last_active
            if self.activity == "processing" or idle < ACP_IDLE_TTL_SEC:
                return False
            self.closed = True
            return True


def full_acp_limit(target):
    """(name, live sessions) of a limit that a new session would pass, or None.

    The caller holds ACP_LIVE_LOCK.
    """
    live = [client for client in ACP_LIVE.values() if not client.leaving]
    most = target.get("concurrent")
    if most:
        own = [c for c in live if c.target.get("plugin") == target["plugin"]]
        if len(own) >= most:
            # After a limit became lower, one that makes room would not be enough.
            return target["plugin"], own if len(own) == most else []
    return ("acp", live) if len(live) >= ACP_MAX_CONCURRENT else None


def admit_live_acp(client):
    """Take one of the ACP slots before the slow start, so starts cannot race.

    A session whose last turn failed, or a finished one from A2A, can still be
    used, but not at the cost of new work: the one idle for longest makes room.
    One that can be opened again comes first, because it loses nothing.
    Returns None, or the refusal.
    """
    with ACP_LIVE_LOCK:
        if STOPPING.is_set():
            return no_slot("acp")
        if client.sid in ACP_LIVE:  # Another /send has been faster.
            return 409, {"error": "acp turn in progress"}
        retired = None
        full = full_acp_limit(client.target)
        if full:
            by_age = sorted(full[1], key=lambda c: (not c.ways, c.last_active))
            retired = next((c for c in by_age if c.close_for_new_work()), None)
            if retired is None:
                return no_slot(full[0])
            # It stays in ACP_LIVE until it has ended, so nobody opens it before.
            retired.leaving = True
        ACP_LIVE[client.sid] = client
    if retired is not None:
        try:
            retired.retire()
        except OSError as exc:  # It has ended; the new one must not suffer.
            sys.stderr.write("cannot record %s: %s\n" % (retired.sid, exc))
    return None


def no_slot(kind):
    if STOPPING.is_set():
        return 503, {"error": "paihuo is stopping"}
    return 429, {"error": kind + " concurrency limit"}


def get_live_acp(sid):
    real = resolve_acp_sid(sid) or sid
    with ACP_LIVE_LOCK:
        return ACP_LIVE.get(real), real


def drop_live_acp(client):
    with ACP_LIVE_LOCK:
        # Its session may have another process by now.
        if ACP_LIVE.get(client.sid) is client:
            del ACP_LIVE[client.sid]
    if client.ways:
        client.deaf = True  # The log may soon be that of another process.
    client.gone.set()


def settle_entry(sid, if_idle=False, **fields):
    """Mark a finished session as expired; a failed one stays failed.

    With `if_idle`, it stays as it is if its next turn has begun meanwhile.
    """

    def mutate(data):
        if if_idle and live_state(sid) is not None:
            return
        entry = data["sessions"].get(sid) or {}
        ended = {} if entry.get("activity") == "failed" else {"activity": "done"}
        change_entry(data, sid, dict(fields, expired=True, **ended))

    with_registry(mutate)


def reap_acp_idle():
    now = time.monotonic()
    with ACP_LIVE_LOCK:
        clients = list(ACP_LIVE.values())
    for client in clients:
        if client.close_if_idle(now):
            client.retire()


def reap_gemini_idle():
    if gemini_web is None or not callable(getattr(gemini_web, "reap_idle", None)):
        return
    with GEMINI_LIVE_LOCK:
        busy = bool(GEMINI_LIVE)
    if busy:
        return
    gemini_web.reap_idle(busy=False)


def acp_reaper_loop(keep_days):
    cleaned = time.monotonic()
    while True:
        time.sleep(REAP_EVERY_SEC)
        try:
            reap_acp_idle()
            reap_gemini_idle()
            record_ends()
            if keep_days and time.monotonic() - cleaned >= CLEANUP_EVERY_SEC:
                cleaned = time.monotonic()
                remove_old_sessions(keep_days)
        except Exception:
            pass


def start_acp_reaper(keep_days):
    global ACP_REAPER_STARTED
    if ACP_REAPER_STARTED:
        return
    ACP_REAPER_STARTED = True
    thread = threading.Thread(target=acp_reaper_loop, args=(keep_days,), daemon=True)
    thread.start()


def recover_sessions():
    """Settle sessions whose process or turn went away with the previous paihuo."""

    def mutate(data):
        for sid, entry in data["sessions"].items():
            if not is_local_entry(entry):
                continue
            if not entry.get("expired"):
                # A conversation with a remote agent has no process here to lose.
                entry["expired"] = not is_a2a_entry(entry)
                if entry.get("activity") == "processing":
                    entry["activity"] = "failed"
                    entry["result"] = "FAIL paihuo restarted"
                    track_a2a_turn(sid, entry)
                elif entry["expired"] and entry.get("activity") != "failed":
                    entry["activity"] = "done"
            if not entry.get("settled"):
                # Cut off just now, or left by a version that did not settle it.
                entry["result"] = conclusion(sid, entry)
                entry["settled"] = True

    with_registry(mutate)


def read_keep_days():
    """PAIHUO_KEEP_DAYS as a number; 0 or unset keeps every session."""
    raw = os.environ.get("PAIHUO_KEEP_DAYS") or "0"
    if not is_uint(raw) or int(raw) > KEEP_DAYS_MAX:
        raise SystemExit(
            "PAIHUO_KEEP_DAYS must be a whole number of days from 0 to %d, not %.40r"
            % (KEEP_DAYS_MAX, raw)
        )
    return int(raw)


def is_over(sid, entry):
    """A finished session of our own that nothing will write to again.

    One with a remote agent never expires by itself. The sid becomes a file name,
    so it has to look like one paihuo made.
    """
    return (
        LOCAL_SID.fullmatch(sid) is not None
        and is_local_entry(entry)
        and (bool(entry.get("expired")) or is_a2a_entry(entry))
        and live_state(sid) is None
    )


def begun(entry):
    """Epoch seconds of the start."""
    try:
        at = datetime.strptime(entry.get("at"), "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return float("inf")  # Unknown, so never old enough to remove.
    return at.replace(tzinfo=timezone.utc).timestamp()


def last_activity(sid, entry):
    """Epoch seconds of the start or the last log write, whichever is later."""
    times = [begun(entry)]
    for path in (acp_log_path(sid), acp_stderr_path(sid)):
        try:
            times.append(os.lstat(path).st_mtime)
        except OSError:
            pass
    return max(times)


def remove_folder(folder):
    """Delete a folder with all that is in it. False if something is still there."""
    try:
        try:
            shutil.rmtree(folder)
        except PermissionError:
            # Folders may be read-only, such as those of an unpacked archive.
            os.chmod(folder, 0o700)
            for path, names, _files in os.walk(folder):
                for name in names:
                    if not os.path.islink(os.path.join(path, name)):
                        os.chmod(os.path.join(path, name), 0o700)
            shutil.rmtree(folder)
    except FileNotFoundError:
        pass
    # Python 3.9 gives up on a thousand folders in each other.
    except (OSError, RecursionError) as exc:
        sys.stderr.write("cannot remove old files: %s\n" % exc)
        return False
    return True


def remove_logs(sid, entry):
    """Delete all logs and files of a session. False if one is still there."""
    earlier = [acp_log_path(name) for name in a2a_log_names(sid, entry)]
    gone = True
    for path in earlier + [acp_log_path(sid), acp_stderr_path(sid)]:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            gone = False
            sys.stderr.write("cannot remove old log: %s\n" % exc)
    # images: what gemini:web has downloaded.
    for folder in (files_folder(sid), os.path.join(LOGS_DIR, "images", sid)):
        if os.path.islink(folder) or os.path.islink(os.path.dirname(folder)):
            continue  # The user keeps them elsewhere, and there they stay.
        gone = remove_folder(folder) and gone
    return gone


def forget_sessions(sids):
    """Drop sessions from the registry, and the runs that this leaves empty."""

    def forgotten(item):
        sid = item.get("sid") if isinstance(item, dict) else item
        return isinstance(sid, str) and sid in sids

    def mutate(data):
        for sid in sids:
            data["sessions"].pop(sid, None)
        for run, bucket in list(data["runs"].items()):
            if not isinstance(bucket, list) or not any(map(forgotten, bucket)):
                continue
            data["runs"][run] = [item for item in bucket if not forgotten(item)]
            if not data["runs"][run]:
                del data["runs"][run]

    with_registry(mutate)


def claim_conversations(sids, oldest):
    """Those of the sessions that may be removed. They take no more messages.

    One that was idle a moment ago may have got a message since.
    """

    def mutate(data):
        claimed = set()
        for sid in sids:
            entry = data["sessions"].get(sid)
            idle = live_state(sid) is None
            if entry and idle and last_activity(sid, entry) < oldest:
                entry["expired"] = entry["removed"] = True
                claimed.add(sid)
        return claimed

    try:
        return with_registry(mutate) if sids else set()
    except OSError as exc:
        sys.stderr.write("cannot expire old sessions: %s\n" % exc)
        return set()


def remove_old_sessions(keep_days):
    """Remove finished sessions without activity in the last keep_days days.

    The logs go first. If paihuo dies in between, the entry is still there and
    the next pass removes it; the other way round nothing would find the logs.
    A session on a node has no log here, and only the node knows its state.
    """
    oldest = time.time() - keep_days * DAY_SEC
    sessions = load_registry()["sessions"]
    old = {
        sid: entry
        for sid, entry in sessions.items()
        if is_over(sid, entry) and last_activity(sid, entry) < oldest
    }
    # These still take messages, and so does an ACP session that can be opened again.
    kinds = ("a2a", "cli", "grokbot", "gemini")
    idle = {
        sid
        for sid, entry in old.items()
        if local_kind(entry) in kinds or entry.get("session")
    }
    ready = set(old) - idle | claim_conversations(idle, oldest)
    gone = {sid for sid in ready if remove_logs(sid, old[sid])}
    gone.update(
        sid
        for sid, entry in sessions.items()
        if is_node_entry(entry) and begun(entry) < oldest
    )
    if not gone:
        return
    try:
        forget_sessions(gone)
    except OSError as exc:
        sys.stderr.write("cannot forget old sessions: %s\n" % exc)


def stop_all(reason):
    """End every local session or job, side by side, and start no more.

    A2A clients that wait for one of them still get their answer. So does whoever
    has a message on its way to a remote agent.
    """
    STOPPING.set()
    with DISPATCH_GATE_COND:
        DISPATCH_GATE_COND.notify_all()
    notify_events("stopping")
    cancel_all_batches(reason)
    with ACP_LIVE_LOCK:
        clients = list(ACP_LIVE.values())
    with CLI_LIVE_LOCK:
        jobs = list(CLI_LIVE)
    with GROKBOT_LIVE_LOCK:
        grok_jobs = list(GROKBOT_LIVE)
    with GEMINI_LIVE_LOCK:
        gemini_jobs = list(GEMINI_LIVE)
    with DOUBAO_LIVE_LOCK:
        doubao_jobs = list(DOUBAO_LIVE)
    calls = [(client.stop, (reason,)) for client in clients]
    calls += [(stop_cli_job, (sid, reason)) for sid in jobs]
    calls += [(stop_grokbot_job, (sid, reason)) for sid in grok_jobs]
    calls += [(stop_gemini_job, (sid, reason)) for sid in gemini_jobs]
    calls += [(stop_doubao_job, (sid, reason)) for sid in doubao_jobs]
    with REMOTE_LOCK:
        turns = list(REMOTE_LIVE.values())
    calls += [(turn.stop, (reason,)) for turn in turns]
    threads = [
        threading.Thread(target=func, args=args, daemon=True) for func, args in calls
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    deadline = time.monotonic() + A2A_LAST_ANSWER_SEC
    for thread in list(A2A_CALLS) + [turn.caller for turn in turns if turn.began is None]:
        thread.join(max(0, deadline - time.monotonic()))
    # An `open` that fails has to take the mark off its session. One that hangs is
    # ended by run_in_terminal(), which may take kill_process_group() some seconds.
    while CLI_OPENING and time.monotonic() < deadline + 5:
        time.sleep(0.02)
    try:
        record_ends()  # The disk may have room again, and nobody else does it any more.
    except OSError as exc:
        sys.stderr.write("cannot record how the last turns ended: %s\n" % exc)


FOLDER_MAX_CHARS = 4096
NO_FOLDER = "folder must be an existing directory"
# Below the first one macOS has every file by its number, and nobody can tell what is
# above that file. After each of the other two may come any path, also one of those.
MAC_NUMBERS = re.compile(r"/\.(vol|nofollow|resolve)/")
MAC_DATA = "/System/Volumes/Data"  # Here a Mac has the folders of its users once more.


def read_folder_roots():
    """PAIHUO_FOLDERS as a list of resolved paths, or None if unset or empty."""
    raw = os.environ.get("PAIHUO_FOLDERS")
    if not raw:
        return None
    roots = []
    for item in raw.split(os.pathsep):
        path = os.path.expanduser(item)
        if not os.path.isabs(path) or not os.path.isdir(path):
            raise SystemExit(
                "PAIHUO_FOLDERS must list existing folders, each absolute or "
                "beginning with ~, not %r" % item
            )
        roots.append(os.path.realpath(path))
    return roots


def same_file(path, other):
    try:
        return os.path.samefile(path, other)
    except OSError:
        return False


def names_below(root, path):
    """The names that lead from root to path; None if path is not inside root.

    Compares files, not strings: macOS usually ignores case in names.
    """
    names = []
    while not same_file(root, path):
        path, name = os.path.split(path)
        if not name:
            return None
        names.insert(0, name)
    return names


def in_folder_roots(path):
    if names_below(WORKSPACE_DIR, path) is not None:
        return True  # Tasks without a folder run there anyway, and in ~/.paihuo it is hidden.
    if FOLDER_ROOTS is not None:
        return any(names_below(root, path) is not None for root in FOLDER_ROOTS)
    home = os.path.expanduser("~")
    names = names_below(home, path)
    # Hidden folders and Library hold credentials, and home holds them all.
    if not names or names[0].startswith("."):
        return False
    return not same_file(os.path.join(home, names[0]), os.path.join(home, "Library"))


def is_above(path, folder):
    """Whether path is folder or above it, or above the link by which folder is named.

    On a Mac also by way of its data volume.
    """
    real = os.path.realpath(folder)
    ways = (real, os.path.abspath(folder), MAC_DATA + real)
    return any(names_below(path, way) is not None for way in ways)


def exposes_paihuo(path):
    """True inside BASE_DIR, except in the workspace, and in every folder above it.

    The same goes for the Chrome profile of gemini:web and the profile of
    doubao:desktop, if they are elsewhere.
    """
    if MAC_NUMBERS.match(path):
        return True  # It may be.
    for env_name in ("GEMINI_CHROME_PROFILE", "DOUBAO_PROFILE"):
        profile = os.environ.get(env_name)
        if profile and (names_below(profile, path) is not None or is_above(path, profile)):
            return True
    if is_above(path, BASE_DIR):
        return True
    names = names_below(BASE_DIR, path)
    return names is not None and not same_file(
        os.path.join(BASE_DIR, names[0]), WORKSPACE_DIR
    )


def has_link(path):
    while not os.path.islink(path):
        parent = os.path.dirname(path)
        if parent == path:
            return False
        path = parent
    return True


def folder_problem(path):
    """Why no task may run in this resolved path: (status, error), or None.

    Whether the path exists comes last, so that nobody learns it about a folder
    that is not allowed.
    """
    if not in_folder_roots(path):
        return 403, (
            "folder is not allowed: to allow it, list it in PAIHUO_FOLDERS "
            "and restart paihuo (see README)"
        )
    if exposes_paihuo(path):
        return 403, (
            "folder is not allowed: paihuo starts nothing in its own folder, "
            "except in workspace/, in a bridge profile (gemini:web or "
            "doubao:desktop), or in a folder above one of them"
        )
    # realpath() keeps a link it may not read, but the system still follows it.
    if not os.path.isdir(path) or has_link(path):
        return 400, NO_FOLDER
    return None


def agent_folder(folder):
    """Returns (resolved directory to run in, None) or (None, (status, payload))."""
    try:
        os.makedirs(WORKSPACE_DIR, 0o700, exist_ok=True)
    except OSError:
        if folder is None:
            raise
    if folder is None:
        # Not BASE_DIR: api-key.txt and the logs would be inside the agent's project.
        return os.path.realpath(WORKSPACE_DIR), None
    try:
        path = os.path.expanduser(folder.strip())
        if len(path) > FOLDER_MAX_CHARS:
            problem = 400, NO_FOLDER
        elif os.path.isabs(path):
            path = os.path.realpath(path)
            problem = folder_problem(path)
        else:
            problem = 400, "folder must be an absolute path or begin with ~"
    except (OSError, ValueError):  # A link it may not read, or a NUL byte.
        problem = 400, NO_FOLDER
    if problem:
        return None, (problem[0], {"error": problem[1]})
    return path, None


def last_folder(entry):
    """agent_folder() for the next turn of a session: is its folder still allowed?"""
    folder = entry.get("folder")
    if folder == os.path.realpath(WORKSPACE_DIR):
        folder = None  # A task without a folder may run there whatever is set by now.
    return agent_folder(folder)


def started(sid, run):
    payload = {
        "exit_code": 0,
        "stdout": json.dumps({"sid": sid}, ensure_ascii=False),
        "stderr": "",
        "sid": sid,
    }
    if run:
        payload["run"] = run
    return 200, payload


def start_acp_session(name, text, run, folder, inbound=None, batch_yield=False):
    target = find_acp_target(name)
    if target is None:
        return 400, {"error": "unknown acp target"}
    extra = {"inbound": inbound} if inbound else {}
    return open_acp_session(
        "acp:" + name, target, text, run, folder, extra, batch_yield=batch_yield
    )


def agent_failed(error, reason):
    return 502, {"error": error, "stderr": clip(reason), "exit_code": 1, "stdout": ""}


def open_acp_session(target_id, target, text, run, folder, extra, batch_yield=False):
    """Start an ACP agent and its first turn. `extra` goes into the registry."""
    cwd, refusal = agent_folder(folder)
    if refusal:
        return refusal
    sid = "acp-" + str(uuid.uuid4())
    client = AcpClient(sid, target, cwd)
    client.yields = "inbound" in extra
    client.batch_yield = bool(batch_yield)
    refusal = admit_live_acp(client)
    if refusal:
        return refusal
    try:
        client.start_process()
        client.initialize_and_new()
        if client.ways:
            extra = dict(extra, session=client.acp_session_id)
        record_dispatch(
            sid,
            target_id,
            run,
            extra={
                "kind": "acp",
                "folder": cwd,
                "activity": "processing",
                "result": "",
                "preview": text[:80],
                "expired": False,
                "permission": target["permission"],
                **extra,
            },
        )
    except Exception as exc:
        try:
            reason = client.describe(exc)
            client.kill()
            # Nobody has this sid, so no clean-up would ever find the folder.
            remove_folder(files_folder(sid))
        finally:
            drop_live_acp(client)  # Not earlier: the next one may need the same app.
        if STOPPING.is_set():
            return no_slot("acp")  # It was paihuo that has ended the agent.
        return agent_failed("acp start failed", reason)
    worker = threading.Thread(target=client.run_prompt, args=(text,), daemon=True)
    worker.start()
    return started(sid, run)


def shown_text(sid, entry):
    """What /show gives of a session: its log, or the words in it.

    An agent that can go on may write JSON lines, and nobody wants to read those.
    """
    kind, path = parse_cli_extract(entry.get("extract"))
    if "session" not in entry or kind != "json-field":
        return read_acp_log(sid)
    running = live_state(sid) is not None  # Asked first: it may end in between.
    log = read_acp_log(sid)
    return json_field_words(log, path) or ("" if running else log)


def local_show_stdout(sid, limit, offset):
    real = resolve_local_sid(sid)
    if not real:
        return None
    entry = ended_entry(real, registry_session(real) or {})
    text = shown_text(real, entry)
    items = []
    if text:
        for line in text.splitlines():
            items.append({"text": line})
        if not items:
            items.append({"text": text})
    items = slice_items(items, limit, offset)
    data = {"sid": real, "markdown": text, "items": items}
    files = entry.get("files")
    if isinstance(files, list) and files:
        data["files"] = [p for p in files if isinstance(p, str) and p]
        if not data["files"]:
            del data["files"]
    return fit_show_json(data)


def acp_target_of(entry):
    """(target of a session as the config has it now, None), or (None, refusal).

    Not as it was at the start: rights that were taken away since stay away.
    """
    kind, _colon, name = str(entry.get("target")).partition(":")
    gone = 410, {"error": "acp target is gone"}
    if kind == "acp":
        target = find_acp_target(name)
        return target, None if target else gone
    plugin = find_plugin(kind)
    if plugin is None:
        return None, gone
    refusal = plugin_refusal(plugin)
    if refusal:
        return None, refusal
    if name not in plugin["targets"]:
        return None, gone
    if not plugin["multi_turn"]:
        return None, (400, {"error": "acp session cannot send"})
    options = [key for key in ("model", "effort") if key in plugin["accepts"]]
    options = {key: entry[key] for key in options if entry.get(key)}
    return plugin_target(plugin, name, options), None


def acp_runs_on(sid, entry):
    """Whether an agent that an earlier paihuo started still has the session open.

    It should exit when paihuo has crashed, but may need a moment for that.
    Sessions that cannot be opened again answer as they always did.
    """
    known = is_acp_entry(entry) and entry.get("session")
    deadline = time.monotonic() + ACP_LEAVE_SEC
    while known and still_runs(acp_stderr_path(sid)):
        # In ACP_LIVE it is one of this paihuo.
        if get_live_acp(sid)[0] or time.monotonic() >= deadline:
            return True
        time.sleep(0.05)
    return False


def reopen_acp(sid, entry, old):
    """Open a session that has ended again, and begin its next turn.

    `old` is the process it had, if that is not gone yet. Returns (client, number
    of the turn, None), or (None, 0, refusal) with the last turn as it was.
    """
    deadline = time.monotonic() + ACP_INIT_TIMEOUT_SEC + ACP_REOPEN_SEC
    if not entry or not entry.get("session") or entry.get("archived"):
        return None, 0, (410, {"error": "acp session expired"})
    target, refusal = acp_target_of(entry)
    if not refusal:
        cwd, refusal = last_folder(entry)
    if not refusal and (old and not old.leave() or acp_runs_on(sid, entry)):
        # Without a process here, waiting for the turn would never help.
        busy = get_live_acp(sid)[0]
        refusal = 409, {"error": "acp turn in progress" if busy else RUNS_ON}
    if refusal:
        return None, 0, refusal
    client = AcpClient(sid, target, cwd)
    client.opening = client.deaf = True
    client.yields = "inbound" in entry
    refusal = admit_live_acp(client)
    if refusal:
        return None, 0, refusal
    number = 0
    try:
        refusal = open_old_session(client, deadline)
        if not refusal:
            fields = {"permission": target["permission"]}
            if "plugin" in target:
                fields["plugin"] = plugin_label(target)
            # First: if the disk is full, the old log has to stay.
            entry = update_registry_session(sid, fields)
            if entry is None or entry.get("removed"):  # The clean-up was faster.
                refusal = 404, {"error": "sid not found"}
            else:
                number = client.begin_turn()
                refusal = None if number else reopen_refusal(client)
    finally:
        if not number:
            try:
                client.kill()
            finally:
                drop_live_acp(client)
                client.turn_done.set()
    return client, number, refusal


def open_old_session(client, deadline):
    """Start the agent and let it open its session. None, or the refusal."""
    # Only now: until it had the slot, another turn could change the entry.
    entry = registry_session(client.sid)
    if entry is None or entry.get("removed"):  # The clean-up has come before it.
        return 404, {"error": "sid not found"}
    if entry.get("archived"):
        return 410, {"error": "acp session expired"}
    client.reopened = entry.get("reopened", 0) + 1
    try:
        client.start_process()
        client.initialize_and_reopen(entry["session"], deadline)
    except Exception as exc:
        return reopen_refusal(client, exc)
    return None


def reopen_refusal(client, exc=None):
    """Why no turn has begun: somebody has ended the session, or what went wrong."""
    if STOPPING.is_set():
        return no_slot("acp")
    entry = registry_session(client.sid) or {}
    if entry.get("archived") or client.lost:
        return 410, {"error": "acp session expired"}
    if client.closed:
        return 409, {"error": "acp session was stopped"}
    return agent_failed("acp reopen failed", client.describe(exc))


def acp_next_turn(sid, text):
    """Returns (status, payload, number of the turn), or None if it is not ACP."""
    client, real = get_live_acp(sid)
    entry = registry_session(real) if real else None
    if not is_acp_entry(entry) and client is None:
        return None
    if isinstance(entry, dict) and entry.get("multi_turn") is False:
        return 400, {"error": "acp session cannot send"}, 0
    if client is not None and client.opening:
        return 409, {"error": "acp turn in progress"}, 0
    number = 0
    ended = client is None or (isinstance(entry, dict) and entry.get("expired"))
    if not ended and client.proc is not None and client.proc.poll() is None:
        number = client.begin_turn()
        if not number and not client.closed:
            return 409, {"error": "acp turn in progress"}, 0
    if not number:
        client, number, refusal = reopen_acp(real, entry, client)
        if refusal:
            return refusal + (0,)
    worker = threading.Thread(target=client.run_prompt, args=(text,), daemon=True)
    worker.start()
    return 200, {"exit_code": 0, "stdout": "", "stderr": "", "sid": real}, number


def acp_send(sid, text):
    turn = acp_next_turn(sid, text)
    return turn and turn[:2]


def acp_stop(sid):
    client, real = get_live_acp(sid)
    entry = registry_session(real) if real else None
    if client is None and not is_acp_entry(entry):
        return None
    runs_on = False
    if client is None:
        runs_on = acp_runs_on(real, entry)
        settle_entry(real, if_idle=True)
        client, _real = get_live_acp(real)  # A /send may have been faster than that.
    if client is not None:
        client.stop()
    elif runs_on:
        return 409, {"error": RUNS_ON}
    payload = {"exit_code": 0, "stdout": "", "stderr": ""}
    entry = registry_session(real) or {}
    if entry.get("session") and not entry.get("archived"):
        if not acp_target_of(entry)[1]:
            payload["note"] = SESSION_STAYS
    return 200, payload


def archive_local(sid):
    """End the session if needed and hide it from /sessions. Its log stays."""
    real = resolve_local_sid(sid)
    if real is None:
        return None
    try:
        update_registry_session(real, {"archived": True})  # No /send from now on.
    except OSError:
        pass  # The task has to end all the same. The last update reports the error.
    client, _real = get_live_acp(real)
    if client is not None:
        client.stop()
    ended = stop_cli_job(real)
    stop_grokbot_job(real)
    stop_gemini_job(real)
    stop_doubao_job(real)
    remote_stop(real)
    entry = update_registry_session(real, {"archived": True, "expired": True})
    if (
        entry
        and entry.get("kind") == "gemini"
        and gemini_web is not None
        and callable(getattr(gemini_web, "close_tab", None))
        and (entry.get("target_id") or entry.get("tab_url"))
    ):
        try:
            gemini_web.close_tab(
                target_id=entry.get("target_id"), tab_url=entry.get("tab_url")
            )
        except Exception:
            pass
    payload = {"exit_code": 0, "stdout": "", "stderr": ""}
    if acp_runs_on(real, entry) or (not ended and cli_runs_on(real, entry)):
        payload["note"] = RUNS_ON
    return 200, payload


CLI_TURN_HARD_SEC = 600
CLI_MAX_CONCURRENT = 4
CLI_CHILD_WAIT_SEC = 1
CLI_STOP_WAIT_SEC = 3
CLI_RESULT_MAX = 300
CLI_NO_EXTRACT = "FAIL extract"
CLI_INTERRUPT_SEC = 3
CLI_SESSION_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z._:-]{0,199}")
# Permission rules such as Bash(./test.sh) or mcp__*,Edit(src/**), also after --name=.
CLI_RULE = re.compile(r"(--[\w-]+=)?([\w*:-]+[, ]+)*\w+\(")
CLI_LIVE = {}
CLI_LIVE_LOCK = threading.Lock()
CLI_OPEN_SEC = 20
CLI_OPENING = set()  # Sessions whose `open` command runs. Also under CLI_LIVE_LOCK.
CLI_OPENED = "opened in the app of the agent: go on there"


def _load_bridge_module(name, kind=None):
    """The module, or None: a bridge that does not load must not stop the rest."""
    if kind is None:
        for spec in EXPERIMENTAL_ADAPTERS:
            if spec["module"] == name:
                kind = spec["kind"]
                break
    if kind is not None:
        EXPERIMENTAL_LOAD_ERRORS.pop(kind, None)
        if not experimental_enabled(kind):
            return None
    try:
        path = os.path.join(BASE_DIR, name + ".py")
        if not os.path.lexists(path):
            return None
        if not os.path.isfile(path):
            raise OSError("%s.py is not a regular file" % name)
        mod_name = "paihuo_bridge_%s_%s" % (name, uuid.uuid4().hex)
        spec = importlib.util.spec_from_file_location(mod_name, path)
        if spec is None or spec.loader is None:
            raise ImportError("cannot load module spec for %s.py" % name)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.child_env = child_env
        return module
    except (Exception, SystemExit) as exc:
        reason = _format_bridge_error(exc)
        if kind is not None:
            EXPERIMENTAL_LOAD_ERRORS[kind] = "load failed: " + reason
        sys.stderr.write("%s.py is not used: %s\n" % (name, reason))
        return None


grokbot_desktop = _load_bridge_module("grokbot_desktop", "grokbot")
gemini_web = _load_bridge_module("gemini_web", "gemini")
doubao_desktop = _load_bridge_module("doubao_desktop", "doubao")

GROKBOT_TARGET = EXPERIMENTAL_BY_KIND["grokbot"]["target"]
GROKBOT_TURN_HARD_SEC = 600
GROKBOT_MAX_CONCURRENT = 1
GROKBOT_LIVE = {}
GROKBOT_LIVE_LOCK = threading.Lock()

GEMINI_TARGET = EXPERIMENTAL_BY_KIND["gemini"]["target"]
GEMINI_TURN_HARD_SEC = 600
GEMINI_MAX_CONCURRENT = 1
GEMINI_LIVE = {}
GEMINI_LIVE_LOCK = threading.Lock()

DOUBAO_TARGET = EXPERIMENTAL_BY_KIND["doubao"]["target"]
DOUBAO_TURN_HARD_SEC = 600
DOUBAO_MAX_CONCURRENT = 1
DOUBAO_LIVE = {}
DOUBAO_LIVE_LOCK = threading.Lock()

BRIDGE_STOP_WAIT_SEC = 5


def resolve_cli_exec_path(value):
    if not isinstance(value, str):
        return value
    raw = value.strip()
    if not raw:
        return raw
    expanded = os.path.expanduser(raw)
    if os.path.isabs(expanded):
        return expanded
    looks_like_path = (
        raw.startswith((".", "~"))
        or os.sep in raw
        or (os.altsep and os.altsep in raw)
        or raw.endswith((".py", ".js", ".mjs", ".cjs", ".sh"))
    )
    if CLI_RULE.match(raw):
        looks_like_path = False
    if looks_like_path and not raw.startswith("@") and "{prompt}" not in raw:
        return os.path.abspath(os.path.join(BASE_DIR, expanded))
    return raw


def parse_cli_extract(value):
    if value == "last-line":
        return "last-line", None
    if isinstance(value, str) and value.startswith("json-field:"):
        path = value[len("json-field:") :].strip()
        if path:
            return "json-field", path
    return None, None


def parse_cli_session(item):
    """How a target goes on with a conversation; {} if it cannot, None if it is bad.

    "{session}" in args is the place of `new` in the first turn and of `resume` in
    every later one. All other arguments are written once, so a later turn has the
    rights of the first. The id is ours if `new` has "{id}"; otherwise `session_id`
    says where in the output it is.
    """
    if "resume" not in item:
        return {}
    new, resume = item.get("new", []), item["resume"]
    for args in (new, resume):
        if not isinstance(args, list) or any(not isinstance(a, str) for a in args):
            return None
    paths = {}
    for name in ("session_id", "error"):
        kind, paths[name] = parse_cli_extract(item.get(name))
        if name in item and kind != "json-field":
            return None
    args = item.get("args") or []
    if "{session}" not in args or sum(a.count("{session}") for a in args) != 1:
        return None
    ours = any("{id}" in a for a in new)
    if ours == ("session_id" in item) or not any("{id}" in a for a in resume):
        return None
    # A whole command: it shows the conversation in the app of the agent.
    opener = item.get("open", [])
    if not isinstance(opener, list) or any(not isinstance(a, str) for a in opener):
        return None
    if "open" in item and not any("{id}" in a for a in opener[1:]):
        return None
    return {
        "new": [resolve_cli_exec_path(a) for a in new],
        "resume": [resolve_cli_exec_path(a) for a in resume],
        "session_path": paths["session_id"],
        "error_path": paths["error"],
        # Only the command may be a path: codex://threads/{id} looks like one.
        "open": [resolve_cli_exec_path(a) for a in opener[:1]] + opener[1:],
    }


def load_cli_targets():
    ensure_targets_file(CLI_TARGETS_PATH)
    try:
        with open(CLI_TARGETS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        cmd = item.get("cmd")
        args = item.get("args")
        extract = item.get("extract")
        if not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(cmd, str) or not cmd.strip():
            continue
        if args is None:
            args = []
        if not isinstance(args, list) or any(not isinstance(a, str) for a in args):
            continue
        kind, path = parse_cli_extract(extract)
        if kind is None:
            continue
        timeout = parse_target_timeout(item.get("timeout"), CLI_TURN_HARD_SEC)
        if timeout is None:
            continue
        session = parse_cli_session(item)
        if session is None:
            continue
        out.append(
            {
                "name": name.strip(),
                "cmd": resolve_cli_exec_path(cmd.strip()),
                "args": [resolve_cli_exec_path(a) for a in args],
                "extract": extract,
                "extract_kind": kind,
                "extract_path": path,
                "timeout": timeout,
                **session,
            }
        )
    return out


def find_cli_target(name):
    for item in load_cli_targets():
        if item["name"] == name:
            return item
    return None


def cli_turn_args(target, session, part):
    """The arguments of a turn, but for the prompt. `part` is "new" or "resume"."""
    args = target["args"]
    if "resume" not in target:
        return args
    at = args.index("{session}")
    # The id has no braces. The prompt, which comes after it, may have any.
    own = [a.replace("{id}", session or "") for a in target[part]]
    return args[:at] + own + args[at + 1 :]


def fill_prompt_args(args, prompt):
    # A CLI would read a prompt that begins with "-" as an option.
    pad = " " if prompt.startswith("-") else ""
    filled = []
    saw = False
    for item in args:
        if "{prompt}" in item:
            text = item.replace("{prompt}", prompt)
            filled.append(pad + text if item.startswith("{prompt}") else text)
            saw = True
        else:
            filled.append(item)
    if not saw:
        filled.append(pad + prompt)
    return filled


def json_field_value(data, path):
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur.get(part)
            continue
        if isinstance(cur, list) and part.isdigit():
            idx = int(part)
            if 0 <= idx < len(cur):
                cur = cur[idx]
                continue
        return None
    if cur is None:
        return None
    if isinstance(cur, str):
        return cur
    if isinstance(cur, (int, float, bool)):
        return str(cur)
    return json.dumps(cur, ensure_ascii=False)


def json_field_values(text, path, newest_first=False):
    """The values of a field in an output that is JSON, or that has JSON lines."""
    lines = [text.strip()]
    try:
        json.loads(lines[0])
    except (ValueError, RecursionError):
        # Not splitlines(): a JSON string may hold U+2028 as it is.
        lines = re.split(r"[\r\n]+", lines[0])
    for line in lines[::-1] if newest_first else lines:
        try:
            value = json_field_value(json.loads(line.strip()), path)
        except (ValueError, RecursionError):
            continue
        if value is not None:
            yield value


def json_field_words(text, path):
    """The values of a field, one below the other."""
    values = [value.rstrip() for value in json_field_values(text, path)]
    values = list(filter(None, values))
    # A closing line may repeat the text before it, which may have been cut off.
    if len(values) > 1 and values[-1].startswith(values[-2]):
        del values[-2]
    return "\n".join(values)


def cli_session_id(stdout, path):
    """The id that an agent gave its conversation, or None.

    It becomes an argument of the next command, so it must not look like an
    option, a path or anything else but an id.
    """
    ids = filter(CLI_SESSION_ID.fullmatch, json_field_values(stdout, path))
    return next(ids, None)


def extract_cli_conclusion(stdout, target):
    text = stdout or ""
    kind = target.get("extract_kind")
    if kind == "last-line":
        found = None
        for line in text.splitlines():
            if line.strip():
                found = line.strip()
        return found
    if kind == "json-field":
        # The last line that has the field: usage, for example, may come after it.
        values = json_field_values(text, target.get("extract_path") or "", True)
        return next(values, "").strip() or None
    return None


def read_cli_stderr(sid):
    """What the command wrote to stderr. It only explains a failure."""
    try:
        with open(acp_stderr_path(sid), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def wait_for_group(job, proc):
    """Let the children of a command that has exited write their last lines.

    When the job is being stopped, they are about to be ended: wait for that.
    """
    began = time.monotonic()
    while True:
        limit = CLI_STOP_WAIT_SEC if job["stopped"] else CLI_CHILD_WAIT_SEC
        if time.monotonic() - began > limit:
            return
        try:
            os.killpg(proc.pid, 0)
        except OSError:
            return
        time.sleep(0.02)


def cli_job_state(job):
    return {
        "activity": job["activity"],
        "result": None,
        "duration_sec": time_spent(job["began"], job["duration"]),
        "process_exit_code": None,
    }


def run_cli_job(sid, target, args, prompt, cwd):
    with CLI_LIVE_LOCK:
        job = CLI_LIVE[sid]
    try:
        try:
            code, timed_out = run_cli_process(sid, job, target, args, prompt, cwd)
            stdout, stderr = read_acp_log(sid), read_cli_stderr(sid)
            fields = cli_outcome(job, target, code, stdout, stderr, timed_out)
            fields["result"] = conclusion(sid, dict(fields, kind="cli"))
        except OSError as exc:
            fields = {"activity": "failed", "result": "FAIL log error: %s" % exc}
        proc = job["proc"]
        if proc is None and job["first"]:
            fields["session"] = ""  # No agent has ever heard of this id.
        fields["duration_sec"] = job["duration"]
        fields["process_exit_code"] = proc.returncode if proc is not None else None
        record_end(sid, dict(fields, expired=True, settled=True))
    except OSError as exc:
        sys.stderr.write("cannot record %s: %s\n" % (sid, exc))
    finally:
        with CLI_LIVE_LOCK:
            CLI_LIVE.pop(sid, None)
        job["done"].set()


def end_cli_process(proc, target):
    """End the command. One that can go on is asked first, as with Ctrl-C.

    Then it can save the conversation and end the commands that it runs itself,
    which may be in groups of their own.
    """
    if "resume" in target:
        deadline = time.monotonic() + CLI_INTERRUPT_SEC
        try:
            os.killpg(proc.pid, signal.SIGINT)
            # Wait for all: the command may be a wrapper that ends before the agent.
            while time.monotonic() < deadline:
                proc.poll()
                os.killpg(proc.pid, 0)
                time.sleep(0.02)
        except OSError:
            pass  # They have ended.
    kill_process_group(proc)


def still_runs(log):
    """Whether a command that an earlier paihuo started has not ended yet.

    It holds the lock of a log: a CLI command of its output, an ACP agent of its
    errors.
    """
    try:
        with open(log, "rb") as fh:
            fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        pass
    except BlockingIOError:
        return True
    return False


def run_cli_process(sid, job, target, args, prompt, cwd):
    """Run the command to its end, writing to the logs. Returns (code, timed_out).

    The code is None, with the system error in the stderr log, if it cannot start.
    """
    argv = [target["cmd"]] + fill_prompt_args(args, prompt)
    ensure_logs_dir()
    with open_private(acp_log_path(sid), os.O_APPEND) as out, open_private(
        acp_stderr_path(sid), os.O_APPEND
    ) as err:
        # The command inherits the lock, and keeps it if paihuo dies before it.
        # Only still_runs() may have it now, and only for a moment.
        fcntl.flock(out, fcntl.LOCK_EX)
        try:
            with CLI_LIVE_LOCK:
                if job["stopped"]:
                    return 1, False
                began = time.monotonic()
                proc = job["proc"] = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=err,
                    cwd=cwd,
                    env=child_env(),
                    start_new_session=True,
                    shell=False,
                )
                job["began"] = began
        except (OSError, ValueError) as exc:
            err.write(clean_text(str(exc)))
            return None, False
        # Wait for the command only: a child it leaves behind may keep the logs open.
        timed_out = False
        try:
            proc.wait(timeout=target["timeout"])
        except subprocess.TimeoutExpired:
            end_cli_process(proc, target)
            timed_out = True
        fcntl.flock(out, fcntl.LOCK_UN)
    job["duration"] = time_spent(began)
    if not timed_out:
        wait_for_group(job, proc)
    return proc.returncode, timed_out


def cli_failure(code, stdout, conclusion, stderr):
    """One line that begins with FAIL, whatever the failed command printed."""
    conclusion = conclusion or ""
    result = extract_result_from_text(stdout) or ""
    if not result.startswith("FAIL"):
        # It said RESULT: before it failed; what it said last is the reason.
        result = extract_result_from_text(conclusion)
    text = " ".join((result or conclusion).split())
    if not text.startswith("FAIL"):
        last = extract_cli_conclusion(stderr, {"extract_kind": "last-line"})
        reason = text or " ".join((last or "").split())
        text = "FAIL cannot start" if code is None else "FAIL exit %s" % code
        if reason:
            text += ": " + reason
    return text[:CLI_RESULT_MAX]


def cli_outcome(job, target, code, stdout, stderr, timed_out):
    if job["stopped"]:
        reason = job["reason"]
        return {
            "activity": "failed" if reason else "done",
            "result": "FAIL " + reason if reason else FAIL_STOPPED,
        }
    if timed_out:
        return {
            "activity": "failed",
            "result": "FAIL timeout after %ss" % target["timeout"],
        }
    conclusion = extract_cli_conclusion(stdout, target)
    preview = ""
    if "resume" in target and target["extract_kind"] == "json-field":
        preview = json_field_words(stdout, target["extract_path"])
    preview = preview or stdout
    if code != 0:
        if target.get("error_path"):
            reasons = json_field_values(stdout, target["error_path"], True)
            conclusion = next(reasons, "").strip() or conclusion
        return {
            "activity": "failed",
            "result": cli_failure(code, stdout, conclusion, stderr),
            "preview": (preview or stderr)[:80],
        }
    return {
        "activity": "failed" if conclusion is None else "done",
        "result": CLI_NO_EXTRACT if conclusion is None else conclusion,
        "preview": preview[:80],
    }


def new_cli_job(target, first=False):
    """`first`: with this turn begins a conversation that can go on."""
    return {
        "target": target,
        "first": first,
        "proc": None,
        "activity": "processing",
        "began": None,
        "duration": None,
        "stopped": False,
        "reason": "",
        "done": threading.Event(),
    }


def run_cli_turn(sid, target, args, prompt, cwd):
    """Start the turn of a session that has its job in CLI_LIVE already."""
    turn = (sid, target, args, prompt, cwd)
    try:
        threading.Thread(target=run_cli_job, args=turn, daemon=True).start()
    except RuntimeError as exc:  # Too many threads.
        with CLI_LIVE_LOCK:
            CLI_LIVE[sid].update(stopped=True, reason="cannot start: %s" % exc)
        run_cli_job(*turn)  # It starts nothing now, but records this and frees the slot.
        raise


def start_cli_session(name, text, run, folder, inbound=None):
    target = find_cli_target(name)
    if target is None:
        return 400, {"error": "unknown cli target"}
    cwd, refusal = agent_folder(folder)
    if refusal:
        return refusal
    sid = "cli-" + str(uuid.uuid4())
    # The agent's id of the conversation. Empty until the output says it.
    session = ""
    if "resume" in target and not target["session_path"]:
        session = str(uuid.uuid4())
    with CLI_LIVE_LOCK:
        if STOPPING.is_set() or len(CLI_LIVE) >= CLI_MAX_CONCURRENT:
            return no_slot("cli")
        CLI_LIVE[sid] = new_cli_job(target, first="resume" in target)
    extra = {
        "kind": "cli",
        "folder": cwd,
        "activity": "processing",
        "result": "",
        "preview": text[:80],
        "expired": False,
        "extract": target["extract"],
        **({"session": session} if "resume" in target else {}),
        **({"inbound": inbound} if inbound else {}),
    }
    try:
        record_dispatch(sid, "cli:" + name, run, extra=extra)
    except Exception:
        with CLI_LIVE_LOCK:
            CLI_LIVE.pop(sid, None)
        raise
    run_cli_turn(sid, target, cli_turn_args(target, session, "new"), text, cwd)
    return started(sid, run)


def cli_target_of(entry):
    """The target of a session as it is in the config now; {} if it is gone.

    Not as it was at the start: rights that were taken away since stay away.
    """
    return find_cli_target(str(entry.get("target"))[4:]) or {}


def cli_runs_on(sid, entry):
    """Whether /stop and /archive have to say that they did not end the command.

    Without `resume` they answer as they always did.
    """
    known = is_cli_entry(entry) and "resume" in cli_target_of(entry)
    return known and still_runs(acp_log_path(sid))


def cli_conversation(sid, entry, target):
    """The id with which a session goes on, or None if it cannot."""
    if "resume" not in target or entry.get("archived"):
        return None
    found = None
    if target["session_path"]:
        # From the log, so also after a turn that was cut off. The latest turn
        # counts: an agent may go on under another id.
        found = cli_session_id(read_acp_log(sid), target["session_path"])
    return found or entry.get("session") or None


def cli_next_turn(sid, text):
    """Returns (status, payload, number of the turn), or None if it is not CLI."""
    real = resolve_cli_sid(sid)
    entry = registry_session(real) if real else None
    if not is_cli_entry(entry):
        return None
    target = cli_target_of(entry)
    if "resume" not in target:
        return 400, {"error": "cli session cannot send"}, 0
    job = new_cli_job(target)
    with CLI_LIVE_LOCK:
        if real in CLI_LIVE or real in CLI_OPENING:
            return 409, {"error": "cli turn in progress"}, 0
        if STOPPING.is_set() or len(CLI_LIVE) >= CLI_MAX_CONCURRENT:
            return no_slot("cli") + (0,)
        CLI_LIVE[real] = job
    entry = None
    try:
        cwd, session, refusal = cli_next_place(real, target)
        if not refusal and (registry_session(real) or {}).get("opened"):
            # paihuo does not see the turns of the app, and only one may write.
            refusal = 410, {"error": CLI_OPENED}
        if not refusal:
            args = cli_turn_args(target, session, "resume")
            first = {"session": session}
            fields = {"extract": target["extract"], "preview": text[:80]}
            entry, refusal = begin_bridge_turn(
                real, "cli", CLI_LIVE, CLI_LIVE_LOCK, first, **fields
            )
    finally:
        if entry is None:
            with CLI_LIVE_LOCK:
                if CLI_LIVE.get(real) is job:
                    del CLI_LIVE[real]
            job["done"].set()
    if refusal:
        return refusal + (0,)
    run_cli_turn(real, target, args, text, cwd)
    payload = {"exit_code": 0, "stdout": "", "stderr": "", "sid": real}
    return 200, payload, len(a2a_turns(entry)) or 1


def cli_next_place(sid, target):
    """(folder, id of the conversation, None) for the next turn, or the refusal last."""
    if still_runs(acp_log_path(sid)):
        return None, None, (409, {"error": "cli turn in progress"})
    record_ends()
    # Only now: until it had the slot, another turn could change the entry.
    entry = registry_session(sid) or {}
    session = cli_conversation(sid, entry, target)
    if session is None:
        return None, None, (410, {"error": "cli session expired"})
    cwd, refusal = last_folder(entry)
    return cwd, session, refusal


def cli_send(sid, text):
    turn = cli_next_turn(sid, text)
    return turn and turn[:2]


def run_in_terminal(cmd, timeout, **options):
    """(exit code, the end of what it wrote) of a command that may want a terminal.

    What it leaves behind, such as an app, is neither waited for nor ended. A command
    that takes too long is ended with all that it started; when paihuo stops, that is
    soon.
    """
    ours, its = os.openpty()
    try:
        os.set_blocking(ours, False)
        deadline = time.monotonic() + timeout
        proc = subprocess.Popen(
            cmd, stdin=its, stdout=its, stderr=its, start_new_session=True, **options
        )
        output = b""
        while True:
            if STOPPING.is_set():
                deadline = min(deadline, time.monotonic() + A2A_LAST_ANSWER_SEC)
            # Asked before the read, so that its last words are not missed.
            ended, late = proc.poll() is not None, time.monotonic() > deadline
            try:
                part = os.read(ours, 4096)
            except BlockingIOError:
                part = b""
            output = (output + part)[-MAX_CHARS:]
            if late or (ended and not part):
                # Without the titles, colors and carriage returns that a terminal gets.
                codes = r"\r|\x1b\][^\x07\x1b]*(\x07|\x1b\\)"
                codes += r"|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[ -/]*[0-~]"
                text = re.sub(codes, "", output.decode("utf-8", "replace"))
                if ended:
                    return proc.returncode, text
                kill_process_group(proc)
                raise subprocess.TimeoutExpired(cmd, timeout, text)
            if not part:
                time.sleep(0.02)
    finally:
        os.close(its)  # Not before: a read fails if nobody has the other end.
        threading.Thread(target=read_on, args=(ours,), daemon=True).start()


def read_on(ours):
    """Until nobody has the other end: an app that writes there would get an error."""
    os.set_blocking(ours, True)
    with open(ours, "rb", buffering=0) as terminal:
        try:
            while terminal.read(4096):
                pass
        except OSError:  # So Linux says that it is over.
            pass


def cli_open(sid):
    """Show the conversation in the app of the agent. From then on it goes on there."""
    real = resolve_cli_sid(sid)
    entry = registry_session(real) if real else None
    if not is_cli_entry(entry):
        return None
    target = cli_target_of(entry)
    if not target.get("open"):
        return 400, {"error": "cli target has no open"}
    with CLI_LIVE_LOCK:
        # Until this is over, no turn can begin: a /send in between is told 409.
        if real in CLI_LIVE or real in CLI_OPENING:
            return 409, {"error": "cli turn in progress"}
        if STOPPING.is_set():
            return no_slot("cli")
        CLI_OPENING.add(real)
    try:
        cwd, session, refusal = cli_next_place(real, target)
        return refusal or open_conversation(real, target, session, cwd)
    finally:
        with CLI_LIVE_LOCK:
            CLI_OPENING.discard(real)


def open_conversation(sid, target, session, cwd):
    """Run the `open` command of a session that is in CLI_OPENING."""
    before = (registry_session(sid) or {}).get("opened")
    # First: if paihuo ends in between, the app may have the conversation.
    update_registry_session(sid, {"opened": True})
    cmd = [a.replace("{id}", session) for a in target["open"]]
    try:
        code, output = run_in_terminal(cmd, CLI_OPEN_SEC, cwd=cwd, env=child_env())
    except subprocess.TimeoutExpired as exc:
        # It may be open by now: the mark stays. Or it asked something, and nobody saw it.
        said = {"exit_code": 124, "stdout": "", "stderr": exc.output}
        return 504, dict(said, error="timeout")
    except (OSError, ValueError) as exc:
        code, output = 127, "`open` in cli-targets.json cannot start: %s" % exc
    if code and not output.strip():
        output = "`open` ended with exit code %d and said nothing" % code
    if code and not before:
        with_registry(lambda data: data["sessions"].get(sid, {}).pop("opened", None))
    return 200, {"exit_code": code, "stdout": "", "stderr": output if code else ""}


def stop_cli_job(sid, reason="", only=None):
    """End a running job and wait until its outcome is recorded.

    With `only`, the job of one turn, it does nothing if another one runs.
    """
    with CLI_LIVE_LOCK:
        job = CLI_LIVE.get(sid)
        if job is None or (only and only is not job):
            return False
        job["stopped"] = True
        job["reason"] = reason
        proc = job["proc"]
    if proc is not None:
        end_cli_process(proc, job["target"])
    job["done"].wait(CLI_STOP_WAIT_SEC)
    return True


def cli_stop(sid):
    real = resolve_cli_sid(sid)
    if real is None:
        return None
    ended = stop_cli_job(real)
    if not ended:
        settle_entry(real, if_idle=True)
        ended = stop_cli_job(real)  # A /send may have been faster than that.
    entry = registry_session(real) or {}
    if not ended and cli_runs_on(real, entry):
        return 409, {"error": RUNS_ON}
    payload = {"exit_code": 0, "stdout": "", "stderr": ""}
    if cli_conversation(real, entry, cli_target_of(entry)) and not entry.get("opened"):
        payload["note"] = SESSION_STAYS
    return 200, payload


def task_run(body):
    """The checked run of a new task. ValueError if it is bad."""
    run = body.get("run")
    if run is not None and (not isinstance(run, str) or not run.strip()):
        raise ValueError("run must be a string")
    return run and run.strip()


def task_options(body):
    """The checked (report, run, folder) of a new task. ValueError if one is bad."""
    report, folder = body.get("report"), body.get("folder")
    if report is not None and not isinstance(report, (bool, str, int)):
        raise ValueError("report must be a boolean")
    run = task_run(body)
    if folder is not None and (not isinstance(folder, str) or not folder):
        raise ValueError("folder must be a string")
    return truthy(report), run, folder


def add_report_suffix(text):
    return text.rstrip() + "\n\n" + REPORT_SUFFIX


def name_ignored(payload, body, keys=("model", "effort")):
    """Say which /start options the target does not use."""
    ignored = [key for key in keys if body.get(key)]
    if "sid" in payload and ignored:
        return dict(payload, ignored=ignored)
    return payload


def _new_bridge_job():
    return {
        "activity": "processing",
        "began": time.monotonic(),
        "duration": None,
        "stopped": False,
        "reason": "",
        "stop_event": threading.Event(),
        "done": threading.Event(),
    }


def write_bridge_log(sid, text):
    ensure_logs_dir()
    path = acp_log_path(sid)
    tmp = path + ".tmp"
    with open_private(tmp, os.O_TRUNC) as fh:
        fh.write(clean_text(text or ""))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _experimental_module(kind):
    spec = EXPERIMENTAL_BY_KIND.get(kind)
    return globals().get(spec["module"]) if spec else None


def _log_experimental_fault(kind, message):
    with EXPERIMENTAL_PROBES_LOCK:
        if EXPERIMENTAL_FAULT_LOGGED.get(kind) == message:
            return
        EXPERIMENTAL_FAULT_LOGGED[kind] = message
    sys.stderr.write("experimental adapter %s isolated: %s\n" % (kind, message))


def _clear_experimental_fault(kind):
    with EXPERIMENTAL_PROBES_LOCK:
        EXPERIMENTAL_FAULT_LOGGED.pop(kind, None)


def _start_or_get_probe(kind, probe_fn):
    with EXPERIMENTAL_PROBES_LOCK:
        state = EXPERIMENTAL_PROBES.get(kind)
        if state is not None and not state["done"].is_set() and state["probe_fn"] is probe_fn:
            return state, state["timed_out"]
        state = {
            "probe_fn": probe_fn,
            "done": threading.Event(),
            "missing": None,
            "error": None,
            "timed_out": False,
        }
        EXPERIMENTAL_PROBES[kind] = state

    def run_probe():
        try:
            res = probe_fn()
            if res is None or res == "":
                state["missing"] = ""
            elif isinstance(res, str):
                state["missing"] = res
            else:
                state["error"] = "missing() returned %s" % type(res).__name__
        except BaseException as exc:
            state["error"] = _format_bridge_error(exc)
        finally:
            with EXPERIMENTAL_PROBES_LOCK:
                if EXPERIMENTAL_PROBES.get(kind) is state:
                    EXPERIMENTAL_PROBES.pop(kind, None)
            state["done"].set()

    thread = threading.Thread(
        target=run_probe, name="paihuo-probe-%s" % kind, daemon=True
    )
    try:
        thread.start()
    except Exception as exc:
        state["error"] = _format_bridge_error(exc)
        with EXPERIMENTAL_PROBES_LOCK:
            if EXPERIMENTAL_PROBES.get(kind) is state:
                EXPERIMENTAL_PROBES.pop(kind, None)
        state["done"].set()
        raise
    return state, False


def _prepare_probe(kind, module):
    if not experimental_enabled(kind):
        return "disabled", "disabled by PAIHUO_EXPERIMENTAL", None
    if module is None:
        load_err = EXPERIMENTAL_LOAD_ERRORS.get(kind)
        if load_err:
            return "fault", load_err, None
        return "absent", "", None
    try:
        probe_fn = getattr(module, "missing", None)
    except (Exception, SystemExit) as exc:
        detail = "probe failed: " + _format_bridge_error(exc)
        _log_experimental_fault(kind, detail)
        return "fault", detail, None
    if not callable(probe_fn):
        detail = "probe failed: missing() is not callable"
        _log_experimental_fault(kind, detail)
        return "fault", detail, None
    return None, None, _start_or_get_probe(kind, probe_fn)


def _finish_probe(kind, state, already_timed_out, deadline):
    timeout_msg = "probe timed out after %.1fs" % EXPERIMENTAL_PROBE_TIMEOUT_SEC
    if already_timed_out:
        _log_experimental_fault(kind, timeout_msg)
        return "fault", timeout_msg
    remaining = max(0.0, deadline - time.monotonic())
    if not state["done"].wait(remaining):
        with EXPERIMENTAL_PROBES_LOCK:
            if not state["done"].is_set():
                state["timed_out"] = True
                _timed_out = True
            else:
                _timed_out = False
        if _timed_out:
            _log_experimental_fault(kind, timeout_msg)
            return "fault", timeout_msg
    if state["error"] is not None:
        detail = "probe failed: " + state["error"]
        _log_experimental_fault(kind, detail)
        return "fault", detail
    _clear_experimental_fault(kind)
    if state["missing"]:
        return "missing", state["missing"]
    return "ok", ""


def probe_experimental_statuses():
    """Probe all experimental adapters in parallel within one shared deadline."""
    deadline = time.monotonic() + EXPERIMENTAL_PROBE_TIMEOUT_SEC
    statuses = {}
    pending = []
    for spec in EXPERIMENTAL_ADAPTERS:
        kind = spec["kind"]
        try:
            status, detail, handle = _prepare_probe(kind, _experimental_module(kind))
        except (Exception, SystemExit) as exc:
            detail = "probe failed: " + _format_bridge_error(exc)
            _log_experimental_fault(kind, detail)
            statuses[kind] = ("fault", detail)
            continue
        if handle is None:
            statuses[kind] = (status, detail)
        else:
            pending.append((kind, handle))
    for kind, (state, already_timed_out) in pending:
        try:
            statuses[kind] = _finish_probe(kind, state, already_timed_out, deadline)
        except (Exception, SystemExit) as exc:
            detail = "probe failed: " + _format_bridge_error(exc)
            _log_experimental_fault(kind, detail)
            statuses[kind] = ("fault", detail)
    return statuses


def probe_experimental_target(kind, module=_UNSET):
    """Safely probe one experimental adapter; never raises."""
    if module is _UNSET:
        module = _experimental_module(kind)
    deadline = time.monotonic() + EXPERIMENTAL_PROBE_TIMEOUT_SEC
    try:
        status, detail, handle = _prepare_probe(kind, module)
        if handle is None:
            return status, detail
        state, already_timed_out = handle
        return _finish_probe(kind, state, already_timed_out, deadline)
    except (Exception, SystemExit) as exc:
        detail = "probe failed: " + _format_bridge_error(exc)
        _log_experimental_fault(kind, detail)
        return "fault", detail


def _experimental_row(spec):
    row = {
        "id": spec["target"],
        "label": spec["label"],
        "agent": spec["kind"],
        "agentKey": spec["kind"],
        "folder": None,
        "tier": spec["tier"],
    }
    if spec["kind"] == "gemini" and gemini_web is not None:
        models = getattr(gemini_web, "GEMINI_MODELS", None)
        efforts = getattr(gemini_web, "GEMINI_EFFORTS", None)
        if models:
            row["models"] = [dict(item) for item in models]
        if efforts:
            row["efforts"] = [dict(item) for item in efforts]
    return row


def collect_experimental_targets():
    """Return (available_rows, fault_map) for experimental adapters; never raises."""
    statuses = probe_experimental_statuses()
    rows = []
    faults = {}
    for spec in EXPERIMENTAL_ADAPTERS:
        kind = spec["kind"]
        status, detail = statuses.get(kind, ("absent", ""))
        if status == "ok":
            rows.append(_experimental_row(spec))
        elif status == "fault":
            faults[kind] = detail
    return rows, faults


def experimental_target_rows(kind):
    spec = EXPERIMENTAL_BY_KIND.get(kind)
    if spec is None:
        return []
    status, _detail = probe_experimental_target(kind)
    return [_experimental_row(spec)] if status == "ok" else []


def bridge_problem(module, kind):
    """The refusal if a bridge cannot be used on this computer, or None."""
    status, detail = probe_experimental_target(kind, module=module)
    if status == "ok":
        return None
    if status == "disabled":
        return 400, {"error": "unknown %s target: %s" % (kind, detail)}
    if status == "absent":
        return 400, {"error": "unknown %s target" % kind}
    if status == "missing":
        return 400, {"error": "unknown %s target: %s" % (kind, detail)}
    return 503, {"error": "%s bridge unavailable: %s" % (kind, detail)}


def grokbot_target_rows():
    return experimental_target_rows("grokbot")


def gemini_target_rows():
    return experimental_target_rows("gemini")


def doubao_target_rows():
    return experimental_target_rows("doubao")


def begin_bridge_turn(sid, kind, live, lock, first=None, **more):
    """Record the next turn of a session, which has its job in `live` already.

    `more` are further fields of its entry, and `first` those that have to be there
    before its log is gone. Returns (the entry, None), or (None, refusal) without
    the job.
    """

    def mutate(data):
        entry = data["sessions"].get(sid)
        if not entry or entry.get("removed"):  # The clean-up has come before it.
            return None, (404, {"error": "sid not found"})
        if entry.get("archived"):
            return None, (410, {"error": kind + " session expired"})
        ensure_logs_dir()
        if entry.get("inbound"):
            keep_a2a_log(sid)
        for path in (acp_log_path(sid), acp_stderr_path(sid)):
            # Not emptied: a child that a command left behind still writes to it.
            if os.path.exists(path):
                os.unlink(path)
        with open_private(acp_log_path(sid), os.O_TRUNC):
            pass
        fields = {
            "activity": "processing",
            "expired": False,
            "result": "",
            "settled": False,
            "duration_sec": None,
            "process_exit_code": None,
            "files": [],
            **more,
        }
        return change_entry(data, sid, fields), None

    entry = None
    try:
        # First: if the disk is full, the old log has to stay.
        update_registry_session(sid, first or {})
        entry, refusal = with_registry(mutate)
    finally:
        if entry is None:
            with lock:
                live.pop(sid)["done"].set()
    return entry, refusal


def _bridge_outcome(stopped, reason, result, timeout_sec, extra_fields, prompt):
    status = result.get("status") if isinstance(result, dict) else ""
    text = (result.get("text") or "") if isinstance(result, dict) else ""
    conclusion = result.get("result") if isinstance(result, dict) else None
    fields = {"preview": clean_text(prompt or "")[:80]}
    fields.update(extra_fields)
    if stopped or status == "stopped":
        fields.update(
            {
                "activity": "failed" if reason else "done",
                "result": "FAIL " + reason if reason else FAIL_STOPPED,
            }
        )
    elif status == "needs_input":
        fields.update(
            {
                "activity": "waiting_for_input",
                "result": clean_text(conclusion)
                if conclusion is not None
                else "FAIL needs_input",
            }
        )
    elif status == "timeout":
        fields.update(
            {
                "activity": "failed",
                "result": clean_text(conclusion)
                if conclusion
                else ("FAIL timeout after %ss" % timeout_sec),
            }
        )
    elif conclusion is not None:
        fields.update({"activity": "done", "result": clean_text(conclusion)})
    elif text.strip():
        fields.update({"activity": "done", "result": None})
    else:
        fields.update({"activity": "failed", "result": CLI_NO_EXTRACT})
    return text, fields


def run_grokbot_job(sid, prompt, bot_query):
    with GROKBOT_LIVE_LOCK:
        job = GROKBOT_LIVE[sid]
    began = job["began"]
    result = None
    error = None

    def on_started(info):
        if not isinstance(info, dict):
            return
        bid = info.get("bot_id") or ""
        if bid:
            try:
                update_registry_session(
                    sid, {"bot": info.get("bot") or "", "bot_id": bid}
                )
            except OSError:
                pass

    try:
        try:
            result = grokbot_desktop.run_turn(
                prompt,
                bot_query=bot_query,
                timeout=GROKBOT_TURN_HARD_SEC,
                on_started=on_started,
                stop_event=job["stop_event"],
            )
        except (Exception, SystemExit) as exc:
            error = exc
        job["duration"] = time_spent(began)
        with GROKBOT_LIVE_LOCK:
            stopped = job["stopped"]
            reason = job["reason"]
        if error is not None:
            text = ""
            if stopped:
                fields = {
                    "activity": "failed" if reason else "done",
                    "result": "FAIL " + reason if reason else FAIL_STOPPED,
                }
            else:
                fields = {
                    "activity": "failed",
                    "result": "FAIL " + _format_bridge_error(error),
                }
        else:
            extra_fields = {}
            if isinstance(result, dict):
                if result.get("bot"):
                    extra_fields["bot"] = result["bot"]
                if result.get("bot_id"):
                    extra_fields["bot_id"] = result["bot_id"]
            text, fields = _bridge_outcome(
                stopped, reason, result, GROKBOT_TURN_HARD_SEC, extra_fields, prompt
            )
        try:
            write_bridge_log(sid, text)
        except OSError as exc:
            fields = {"activity": "failed", "result": "FAIL log error: %s" % exc}
        fields["duration_sec"] = job["duration"]
        fields["process_exit_code"] = None
        record_end(sid, dict(fields, expired=True, settled=True))
    except OSError as exc:
        sys.stderr.write("cannot record %s: %s\n" % (sid, exc))
    except (Exception, SystemExit) as exc:
        msg = _format_bridge_error(exc)
        sys.stderr.write("grokbot job %s crashed: %s\n" % (sid, msg))
        try:
            record_end(
                sid,
                {
                    "activity": "failed",
                    "result": "FAIL " + msg,
                    "duration_sec": job["duration"] if job["duration"] is not None else time_spent(began),
                    "process_exit_code": None,
                    "expired": True,
                    "settled": True,
                },
            )
        except OSError:
            pass
    finally:
        if job["duration"] is None:
            job["duration"] = time_spent(began)
        with GROKBOT_LIVE_LOCK:
            GROKBOT_LIVE.pop(sid, None)
        job["done"].set()


def start_grokbot_session(text, run, bot_query):
    problem = bridge_problem(grokbot_desktop, "grokbot")
    if problem:
        return problem
    sid = "grokbot-" + str(uuid.uuid4())
    job = _new_bridge_job()
    with GROKBOT_LIVE_LOCK:
        if STOPPING.is_set() or len(GROKBOT_LIVE) >= GROKBOT_MAX_CONCURRENT:
            return no_slot("grokbot")
        GROKBOT_LIVE[sid] = job
    extra = {
        "kind": "grokbot",
        "activity": "processing",
        "result": "",
        "preview": text[:80],
        "expired": False,
        "bot": bot_query or "",
    }
    try:
        record_dispatch(sid, GROKBOT_TARGET, run, extra=extra)
    except Exception:
        with GROKBOT_LIVE_LOCK:
            GROKBOT_LIVE.pop(sid, None)
        raise
    worker = threading.Thread(
        target=run_grokbot_job, args=(sid, text, bot_query), daemon=True
    )
    worker.start()
    payload = {
        "exit_code": 0,
        "stdout": json.dumps({"sid": sid}, ensure_ascii=False),
        "stderr": "",
        "sid": sid,
    }
    if run:
        payload["run"] = run
    return 200, payload


def grokbot_send(sid, text):
    real = resolve_grokbot_sid(sid)
    if real is None:
        return None
    if not experimental_enabled("grokbot"):
        return 400, {"error": "unknown grokbot target: disabled by PAIHUO_EXPERIMENTAL"}
    try:
        run_fn = getattr(grokbot_desktop, "run_turn", None) if grokbot_desktop is not None else None
    except (Exception, SystemExit):
        run_fn = None
    if not callable(run_fn):
        return 503, {"error": "grokbot bridge unavailable"}
    job = _new_bridge_job()
    with GROKBOT_LIVE_LOCK:
        if real in GROKBOT_LIVE:
            return 409, {"error": "grokbot turn in progress"}
        if STOPPING.is_set() or len(GROKBOT_LIVE) >= GROKBOT_MAX_CONCURRENT:
            return no_slot("grokbot")
        GROKBOT_LIVE[real] = job
    entry, refusal = begin_bridge_turn(
        real, "grokbot", GROKBOT_LIVE, GROKBOT_LIVE_LOCK
    )
    if refusal:
        return refusal
    bot_query = entry.get("bot_id") or entry.get("bot")
    worker = threading.Thread(
        target=run_grokbot_job, args=(real, text, bot_query), daemon=True
    )
    worker.start()
    return 200, {"exit_code": 0, "stdout": "", "stderr": "", "sid": real}


def stop_grokbot_job(sid, reason=""):
    """End a running Grok Bot turn and wait until its outcome is recorded."""
    with GROKBOT_LIVE_LOCK:
        job = GROKBOT_LIVE.get(sid)
        if job is None:
            return False
        job["reason"] = reason
        job["stopped"] = True
        job["stop_event"].set()  # The turn itself asks the bot to stop.
    job["done"].wait(BRIDGE_STOP_WAIT_SEC)
    return True


def grokbot_stop(sid):
    real = resolve_grokbot_sid(sid)
    if real is None:
        return None
    if not stop_grokbot_job(real):
        settle_entry(real)
    return 200, {"exit_code": 0, "stdout": "", "stderr": ""}


def gemini_image_dir(sid):
    custom = (os.environ.get("GEMINI_IMAGES_DIR") or "").strip()
    if custom:
        return os.path.abspath(os.path.expanduser(custom))
    return os.path.join(LOGS_DIR, "images", sid)


def _gemini_run_turn_accepts(fn, name):
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _gemini_run_turn_accepts_image_dir(fn):
    return _gemini_run_turn_accepts(fn, "image_dir")


def run_gemini_job(
    sid, prompt, target_id=None, tab_url=None, create_new=True, model=None, effort=None
):
    with GEMINI_LIVE_LOCK:
        job = GEMINI_LIVE[sid]
    began = job["began"]
    result = None
    error = None

    def on_started(info):
        if not isinstance(info, dict):
            return
        tid = info.get("target_id") or ""
        if tid:
            fields = {"target_id": tid}
            if info.get("url"):
                fields["tab_url"] = info["url"]
            try:
                update_registry_session(sid, fields)
            except OSError:
                pass

    try:
        try:
            turn_kwargs = {
                "target_id": target_id,
                "tab_url": tab_url,
                "create_new": create_new,
                "timeout": GEMINI_TURN_HARD_SEC,
                "on_started": on_started,
                "stop_event": job["stop_event"],
            }
            if _gemini_run_turn_accepts_image_dir(gemini_web.run_turn):
                turn_kwargs["image_dir"] = gemini_image_dir(sid)
            if model and _gemini_run_turn_accepts(gemini_web.run_turn, "model"):
                turn_kwargs["model"] = model
            if effort and _gemini_run_turn_accepts(gemini_web.run_turn, "effort"):
                turn_kwargs["effort"] = effort
            result = gemini_web.run_turn(prompt, **turn_kwargs)
        except (Exception, SystemExit) as exc:
            error = exc
        job["duration"] = time_spent(began)
        with GEMINI_LIVE_LOCK:
            stopped = job["stopped"]
            reason = job["reason"]
        if error is not None:
            text = ""
            if stopped:
                fields = {
                    "activity": "failed" if reason else "done",
                    "result": "FAIL " + reason if reason else FAIL_STOPPED,
                    "files": [],
                }
            else:
                fields = {
                    "activity": "failed",
                    "result": "FAIL " + _format_bridge_error(error),
                    "files": [],
                }
        else:
            extra_fields = {}
            if isinstance(result, dict):
                if result.get("target_id"):
                    extra_fields["target_id"] = result["target_id"]
                if result.get("url"):
                    extra_fields["tab_url"] = result["url"]
                if result.get("selected_model"):
                    extra_fields["model"] = result["selected_model"]
                if result.get("selected_effort"):
                    extra_fields["effort"] = result["selected_effort"]
                raw_files_in = result.get("files")
                raw_files = (
                    [p for p in raw_files_in if isinstance(p, str) and p]
                    if isinstance(raw_files_in, list)
                    else []
                )
                extra_fields["files"] = [] if stopped else raw_files
            text, fields = _bridge_outcome(
                stopped, reason, result, GEMINI_TURN_HARD_SEC, extra_fields, prompt
            )
        try:
            write_bridge_log(sid, text)
        except OSError as exc:
            fields = {"activity": "failed", "result": "FAIL log error: %s" % exc}
        fields["duration_sec"] = job["duration"]
        fields["process_exit_code"] = None
        record_end(sid, dict(fields, expired=True, settled=True))
    except OSError as exc:
        sys.stderr.write("cannot record %s: %s\n" % (sid, exc))
    except (Exception, SystemExit) as exc:
        msg = _format_bridge_error(exc)
        sys.stderr.write("gemini job %s crashed: %s\n" % (sid, msg))
        try:
            record_end(
                sid,
                {
                    "activity": "failed",
                    "result": "FAIL " + msg,
                    "files": [],
                    "duration_sec": job["duration"] if job["duration"] is not None else time_spent(began),
                    "process_exit_code": None,
                    "expired": True,
                    "settled": True,
                },
            )
        except OSError:
            pass
    finally:
        if job["duration"] is None:
            job["duration"] = time_spent(began)
        with GEMINI_LIVE_LOCK:
            GEMINI_LIVE.pop(sid, None)
        job["done"].set()


def start_gemini_session(text, run, model=None, effort=None):
    problem = bridge_problem(gemini_web, "gemini")
    if problem:
        return problem
    sid = "gemini-" + str(uuid.uuid4())
    job = _new_bridge_job()
    with GEMINI_LIVE_LOCK:
        if STOPPING.is_set() or len(GEMINI_LIVE) >= GEMINI_MAX_CONCURRENT:
            return no_slot("gemini")
        GEMINI_LIVE[sid] = job
    extra = {
        "kind": "gemini",
        "activity": "processing",
        "result": "",
        "preview": text[:80],
        "expired": False,
    }
    if model:
        extra["model"] = model
    if effort:
        extra["effort"] = effort
    try:
        record_dispatch(sid, GEMINI_TARGET, run, extra=extra)
    except Exception:
        with GEMINI_LIVE_LOCK:
            GEMINI_LIVE.pop(sid, None)
        raise
    worker = threading.Thread(
        target=run_gemini_job,
        args=(sid, text, None, None, True, model, effort),
        daemon=True,
    )
    worker.start()
    payload = {
        "exit_code": 0,
        "stdout": json.dumps({"sid": sid}, ensure_ascii=False),
        "stderr": "",
        "sid": sid,
    }
    if run:
        payload["run"] = run
    return 200, payload


def gemini_send(sid, text, model=None, effort=None):
    real = resolve_gemini_sid(sid)
    if real is None:
        return None
    if not experimental_enabled("gemini"):
        return 400, {"error": "unknown gemini target: disabled by PAIHUO_EXPERIMENTAL"}
    try:
        run_fn = getattr(gemini_web, "run_turn", None) if gemini_web is not None else None
    except (Exception, SystemExit):
        run_fn = None
    if not callable(run_fn):
        return 503, {"error": "gemini bridge unavailable"}
    job = _new_bridge_job()
    with GEMINI_LIVE_LOCK:
        if real in GEMINI_LIVE:
            return 409, {"error": "gemini turn in progress"}
        if STOPPING.is_set() or len(GEMINI_LIVE) >= GEMINI_MAX_CONCURRENT:
            return no_slot("gemini")
        GEMINI_LIVE[real] = job
    entry, refusal = begin_bridge_turn(real, "gemini", GEMINI_LIVE, GEMINI_LIVE_LOCK)
    if refusal:
        return refusal
    target_id, tab_url = entry.get("target_id"), entry.get("tab_url")
    worker = threading.Thread(
        target=run_gemini_job,
        args=(real, text, target_id, tab_url, False, model, effort),
        daemon=True,
    )
    worker.start()
    return 200, {"exit_code": 0, "stdout": "", "stderr": "", "sid": real}


def stop_gemini_job(sid, reason=""):
    """End a running Gemini Web turn and wait until its outcome is recorded."""
    with GEMINI_LIVE_LOCK:
        job = GEMINI_LIVE.get(sid)
        if job is None:
            return False
        job["reason"] = reason
        job["stopped"] = True
        job["stop_event"].set()  # The turn itself presses the stop button.
    job["done"].wait(BRIDGE_STOP_WAIT_SEC)
    return True


def gemini_stop(sid):
    real = resolve_gemini_sid(sid)
    if real is None:
        return None
    if not stop_gemini_job(real):
        settle_entry(real)
    return 200, {"exit_code": 0, "stdout": "", "stderr": ""}


def run_doubao_job(sid, prompt):
    with DOUBAO_LIVE_LOCK:
        job = DOUBAO_LIVE[sid]
    began = job["began"]
    result = None
    error = None
    try:
        try:
            result = doubao_desktop.run_turn(
                prompt,
                timeout=DOUBAO_TURN_HARD_SEC,
                stop_event=job["stop_event"],
            )
        except (Exception, SystemExit) as exc:
            error = exc
        job["duration"] = time_spent(began)
        with DOUBAO_LIVE_LOCK:
            stopped = job["stopped"]
            reason = job["reason"]
        if error is not None:
            text = ""
            if stopped:
                fields = {
                    "activity": "failed" if reason else "done",
                    "result": "FAIL " + reason if reason else FAIL_STOPPED,
                }
            else:
                fields = {
                    "activity": "failed",
                    "result": "FAIL " + _format_bridge_error(error),
                }
        else:
            text, fields = _bridge_outcome(
                stopped, reason, result, DOUBAO_TURN_HARD_SEC, {}, prompt
            )
        try:
            write_bridge_log(sid, text)
        except OSError as exc:
            fields = {"activity": "failed", "result": "FAIL log error: %s" % exc}
        fields["duration_sec"] = job["duration"]
        fields["process_exit_code"] = None
        record_end(sid, dict(fields, expired=True, settled=True))
    except OSError as exc:
        sys.stderr.write("cannot record %s: %s\n" % (sid, exc))
    except (Exception, SystemExit) as exc:
        msg = _format_bridge_error(exc)
        sys.stderr.write("doubao job %s crashed: %s\n" % (sid, msg))
        try:
            record_end(
                sid,
                {
                    "activity": "failed",
                    "result": "FAIL " + msg,
                    "duration_sec": job["duration"] if job["duration"] is not None else time_spent(began),
                    "process_exit_code": None,
                    "expired": True,
                    "settled": True,
                },
            )
        except OSError:
            pass
    finally:
        if job["duration"] is None:
            job["duration"] = time_spent(began)
        with DOUBAO_LIVE_LOCK:
            DOUBAO_LIVE.pop(sid, None)
        job["done"].set()


def start_doubao_session(text, run):
    problem = bridge_problem(doubao_desktop, "doubao")
    if problem:
        return problem
    sid = "doubao-" + str(uuid.uuid4())
    job = _new_bridge_job()
    with DOUBAO_LIVE_LOCK:
        if STOPPING.is_set() or len(DOUBAO_LIVE) >= DOUBAO_MAX_CONCURRENT:
            return no_slot("doubao")
        DOUBAO_LIVE[sid] = job
    extra = {
        "kind": "doubao",
        "activity": "processing",
        "result": "",
        "preview": text[:80],
        "expired": False,
    }
    try:
        record_dispatch(sid, DOUBAO_TARGET, run, extra=extra)
    except Exception:
        with DOUBAO_LIVE_LOCK:
            DOUBAO_LIVE.pop(sid, None)
        raise
    worker = threading.Thread(target=run_doubao_job, args=(sid, text), daemon=True)
    worker.start()
    payload = {
        "exit_code": 0,
        "stdout": json.dumps({"sid": sid}, ensure_ascii=False),
        "stderr": "",
        "sid": sid,
    }
    if run:
        payload["run"] = run
    return 200, payload


def doubao_send(sid, _text):
    real = resolve_doubao_sid(sid)
    if real is None:
        return None
    return 400, {"error": "doubao session cannot send"}


def stop_doubao_job(sid, reason=""):
    """End a running Doubao Work turn and wait until its outcome is recorded."""
    with DOUBAO_LIVE_LOCK:
        job = DOUBAO_LIVE.get(sid)
        if job is None:
            return False
        job["reason"] = reason
        job["stopped"] = True
        job["stop_event"].set()
    job["done"].wait(BRIDGE_STOP_WAIT_SEC)
    return True


def doubao_stop(sid):
    real = resolve_doubao_sid(sid)
    if real is None:
        return None
    if not stop_doubao_job(real):
        settle_entry(real)
    return 200, {"exit_code": 0, "stdout": "", "stderr": ""}


MCP_SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MCP_DEFAULT_VERSION = MCP_SUPPORTED_VERSIONS[0]
MCP_WAIT_DEFAULT_SEC = 45  # Many clients give up on a tool after 60.
# Pages that may call /mcp: those of this computer. See Handler._mcp_admits().
MCP_LOCAL_ORIGIN = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", re.IGNORECASE
)
MCP_SERVER_INFO = {"name": "paihuo", "version": VERSION}
# A client may let tools that only read run without asking the user. The others
# end a session or let an agent act, and that may be impossible to undo.
MCP_READS = {"readOnlyHint": True}
MCP_ACTS = {"readOnlyHint": False, "destructiveHint": True}
MCP_NO_INPUT = {"type": "object", "properties": {}, "additionalProperties": False}
MCP_SID_INPUT = {
    "type": "object",
    "properties": {"sid": {"type": "string", "description": "Session id."}},
    "required": ["sid"],
    "additionalProperties": False,
}

MCP_TOOLS = [
    {
        "name": "targets",
        "description": (
            "List available paihuo execution targets grouped by stability tier "
            "(each row has tier: 'standard' for Vibe Island, ACP, CLI, A2A, and plugins; "
            "'experimental' for optional loopback CDP bridges such as grokbot:desktop, "
            "gemini:web, and doubao:desktop), with supported models and reasoning efforts. "
            "Experimental adapter faults are isolated and reported inline under 'experimental'."
        ),
        "annotations": MCP_READS,
        "inputSchema": MCP_NO_INPUT,
    },
    {
        "name": "start",
        "description": (
            "Start a new agent session on a target with a task prompt, or dispatch a "
            "concurrent fan-out batch with tasks (mutually exclusive with target). "
            "Single mode returns sid at once: call wait, then show. "
            "Batch mode enforces max_concurrent (default 4, max 16), queues on slot "
            "limits (429), isolates branch failures/timeouts, and with wait=true "
            "waits and returns the converged summary (default timeout 45s). "
            "Fields that the target does not use are listed in ignored. "
            "If it says concurrency limit, too many sessions are open, and finished "
            "ones may count too: stop those that you started and no longer need."
        ),
        "annotations": MCP_ACTS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Target name from targets (e.g. claude, codex, acp:..., cli:..., a2a:..., grokbot:desktop, gemini:web, doubao:desktop, <plugin>:...). <node>/<target> runs on another machine. Mutually exclusive with tasks.",
                },
                "text": {
                    "type": "string",
                    "description": "Task prompt or instruction (in batch mode, used as default text for tasks that omit text).",
                },
                "folder": {
                    "type": "string",
                    "description": "Optional folder to work in, on the machine of the target: an absolute path, or one that begins with ~. Without it, ACP and CLI agents work in a folder of paihuo and do not see the project of the user.",
                },
                "model": {
                    "type": "string",
                    "description": "Optional model identifier. For grokbot:desktop, selects a bot by name or id.",
                },
                "effort": {
                    "type": "string",
                    "description": "Optional reasoning effort level.",
                },
                "run": {
                    "type": "string",
                    "description": "Optional run/batch label to group multiple sessions (auto-generated in batch mode if omitted).",
                },
                "report": {
                    "type": "boolean",
                    "description": "If true, appends a RESULT: line requirement for show(extract='result').",
                },
                "tasks": {
                    "type": "array",
                    "description": "Optional batch of independent tasks to dispatch concurrently (mutually exclusive with target).",
                    "minItems": 1,
                    "maxItems": FANOUT_MAX_TASKS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {
                                "type": "string",
                                "description": "Optional unique branch label (default t1, t2, ...).",
                            },
                            "target": {
                                "type": "string",
                                "description": "Target name from targets.",
                            },
                            "text": {
                                "type": "string",
                                "description": "Task prompt (overrides top-level text).",
                            },
                            "folder": {
                                "type": "string",
                                "description": "Optional folder override.",
                            },
                            "model": {
                                "type": "string",
                                "description": "Optional model override.",
                            },
                            "effort": {
                                "type": "string",
                                "description": "Optional reasoning effort override.",
                            },
                            "report": {
                                "type": "boolean",
                                "description": "Optional report flag override.",
                            },
                            "timeout": {
                                "type": "integer",
                                "description": "Optional per-task timeout in seconds (1-%d)."
                                % TARGET_TIMEOUT_MAX_SEC,
                                "minimum": 1,
                                "maximum": TARGET_TIMEOUT_MAX_SEC,
                            },
                        },
                        "required": ["target"],
                        "additionalProperties": False,
                    },
                },
                "max_concurrent": {
                    "type": "integer",
                    "description": "Batch mode only: max tasks running at once (1-%d, default %d)."
                    % (FANOUT_MAX_CONCURRENT, FANOUT_DEFAULT_CONCURRENT),
                    "minimum": 1,
                    "maximum": FANOUT_MAX_CONCURRENT,
                },
                "task_timeout": {
                    "type": "integer",
                    "description": "Batch mode only: default per-task timeout in seconds (1-%d)."
                    % TARGET_TIMEOUT_MAX_SEC,
                    "minimum": 1,
                    "maximum": TARGET_TIMEOUT_MAX_SEC,
                },
                "wait": {
                    "type": "boolean",
                    "description": "Batch mode only: if true, wait for convergence and return summary.",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Batch mode with wait=true: max seconds to wait (1-%d, default %d)."
                    % (WAIT_MAX_SEC, MCP_WAIT_DEFAULT_SEC),
                    "minimum": 1,
                    "maximum": WAIT_MAX_SEC,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "wait",
        "description": (
            "Wait until a session (sid), multiple sessions (sids), or all sessions in "
            "a run finish (waiting_for_input, done, or failed) or until timeout. "
            "With sids, batch runs, or summary=true, isolates branch errors and returns "
            "counts plus a minimal multi-branch summary with RESULT: conclusions. "
            "done only means that the turn is over: a CLI target may lack the right "
            "to change things, and only its answer says so. "
            "If timed_out is true, call wait again: the task is still running. "
            "Keep timeout below the limit of your client for one tool call. "
            "If attention is input-required, the agent asks something: "
            "read it with show and answer with send. "
            "Any other attention means that the session waits for the user in "
            "Vibe Island: tell the user instead of only waiting again. "
            "With run or sids, a session with an error could not be asked: if the error "
            "stays, tell the user. After node is gone it never finishes."
        ),
        "annotations": MCP_READS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "sid": {
                    "type": "string",
                    "description": "Session id to wait for (provide sid, sids, or run).",
                },
                "sids": {
                    "type": "array",
                    "description": "Multiple session ids to wait for in parallel (provide sid, sids, or run).",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": FANOUT_MAX_TASKS,
                },
                "run": {
                    "type": "string",
                    "description": "Run label to wait for all sessions in that run (provide sid, sids, or run).",
                },
                "summary": {
                    "type": "boolean",
                    "description": "Include normalized status, result, counts, and summary text (default true for sids and batch runs, false for legacy runs).",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Max seconds to wait (1-600, default 45).",
                    "minimum": 1,
                    "maximum": WAIT_MAX_SEC,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "show",
        "description": (
            "Read output/transcript of a session, or extract its final RESULT: conclusion line. "
            "ACP, CLI, A2A and plugin sessions have only their latest turn. "
            "At most %d characters come at once: if truncated or markdown_truncated is "
            "true, read what comes before with offset." % MAX_CHARS
        ),
        "annotations": MCP_READS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "sid": {
                    "type": "string",
                    "description": "Session id.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Optional max number of output items to return (0 returns none). "
                    "The default is %d, except for Vibe Island sessions."
                    % SHOW_DEFAULT_LIMIT,
                    "minimum": 0,
                },
                "offset": {
                    "type": "integer",
                    "description": "How many of the newest items to skip (default 0).",
                    "minimum": 0,
                },
                "extract": {
                    "type": "string",
                    "enum": ["result"],
                    "description": "Set to 'result' to extract only the final RESULT: line.",
                },
            },
            "required": ["sid"],
            "additionalProperties": False,
        },
    },
    {
        "name": "send",
        "description": (
            "Send another message to a session: continue the conversation after its turn, "
            "or answer the question of an A2A agent. Then call wait again. "
            "Read the last answer with show first: the new turn may replace it. "
            "An ACP or plugin session that has ended is opened again if its agent "
            "can do that. That can take 75 seconds; if your client gives up earlier, "
            "call wait before you send the message again. If it says session expired, "
            "start a new one. If it says concurrency limit, the conversation stays: "
            "send again when another session is done. If it says reopen failed, try "
            "once more, then tell the user instead of starting a new one. Sessions of "
            "some CLI targets and of some plugins take no further messages."
        ),
        "annotations": MCP_ACTS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "sid": {
                    "type": "string",
                    "description": "Session id.",
                },
                "text": {
                    "type": "string",
                    "description": "The message or the answer.",
                },
                "steer": {
                    "type": "boolean",
                    "description": "Vibe Island sessions only: passed on to Island as --steer.",
                },
                "model": {
                    "type": "string",
                    "description": "Optional model override for targets that support switching on send (e.g. gemini:web).",
                },
                "effort": {
                    "type": "string",
                    "description": "Optional thinking level override for targets that support switching on send (e.g. gemini:web).",
                },
            },
            "required": ["sid", "text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "stop",
        "description": (
            "Stop what a session is doing and end it. A2A sessions cannot be "
            "continued afterwards, and ACP, CLI and plugin sessions only if note in "
            "the result says that the conversation stays. To end one for good, use "
            "archive."
        ),
        "annotations": MCP_ACTS,
        "inputSchema": MCP_SID_INPUT,
    },
    {
        "name": "archive",
        "description": (
            "End a session if it is still running, and hide it from sessions. "
            "Its log stays, so show can still read it, but send cannot continue it; "
            "a Vibe Island session is archived by Vibe Island itself."
        ),
        "annotations": MCP_ACTS,
        "inputSchema": MCP_SID_INPUT,
    },
    {
        "name": "open",
        "description": (
            "Show the conversation of a finished CLI session in the desktop app of the "
            "agent, on the computer that has the session. Only when the user asks for "
            "it: it should bring the app to the front, and from then on the user goes "
            "on there and send is refused. exit_code 0 only says that the command "
            "worked: ask the user whether the app shows the conversation. After the "
            "error timeout the app may have it as well: ask the user. With any other "
            "exit_code it did not open: tell the user the reason in stderr; send works "
            "as it did before."
        ),
        "annotations": MCP_ACTS,
        "inputSchema": MCP_SID_INPUT,
    },
    {
        "name": "resume",
        "description": (
            "Resume a Vibe Island session. Sessions of any other kind are "
            "refused: continue them with send, or start a new one."
        ),
        "annotations": MCP_ACTS,
        "inputSchema": MCP_SID_INPUT,
    },
    {
        "name": "restart",
        "description": (
            "Restart a Vibe Island session. Sessions of any other kind are "
            "refused: continue them with send, or start a new one."
        ),
        "annotations": MCP_ACTS,
        "inputSchema": MCP_SID_INPUT,
    },
    {
        "name": "sessions",
        "description": (
            "List all sessions that are not archived, newest first, with activity, "
            "attention and result. It has finished ones too, until they are archived, "
            "so it can be long: if you know the sid, use wait or show. Sessions of "
            "other machines follow and have node: to start there again, the target is "
            "<node>/<target>, because target alone means this machine."
        ),
        "annotations": MCP_READS,
        "inputSchema": MCP_NO_INPUT,
    },
    {
        "name": "pending",
        "description": (
            "List only the sessions whose attention is not empty. If it is "
            "input-required, read the question with show and answer with send; "
            "any other attention is for the user in Vibe Island, so tell the user. "
            "An agent that only ends its answer with a question is not listed: its "
            "activity in sessions is waiting_for_input, as after every finished turn."
        ),
        "annotations": MCP_READS,
        "inputSchema": MCP_NO_INPUT,
    },
    {
        "name": "usage",
        "description": (
            "Get the usage information of Vibe Island, "
            "which has to be installed on the paihuo host. "
            "If truncated is true, the end is missing."
        ),
        "annotations": MCP_READS,
        "inputSchema": MCP_NO_INPUT,
    },
    {
        "name": "earlier",
        "description": (
            "Get earlier entries from Vibe Island, "
            "which has to be installed on the paihuo host. "
            "For current sessions use sessions. "
            "If truncated is true, the end is missing: use a smaller limit."
        ),
        "annotations": MCP_READS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Max number of entries (1-%d, default %d)."
                    % (EARLIER_MAX, EARLIER_DEFAULT),
                    "minimum": 1,
                    "maximum": EARLIER_MAX,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "find",
        "description": (
            "Search in Vibe Island, which has to be installed on the paihuo host. "
            "It may take as long as timeout: "
            "keep that below the limit of your client for one tool call. "
            "If Vibe Island hangs, it takes 60 seconds or more. "
            "If truncated is true, the end is missing."
        ),
        "annotations": MCP_READS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {
                    "type": "string",
                    "description": "What to search for.",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Max seconds to search (1-%d, default %d)."
                    % (WAIT_MAX_SEC, FIND_DEFAULT_SEC),
                    "minimum": 1,
                    "maximum": WAIT_MAX_SEC,
                },
            },
            "required": ["q"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tasks",
        "description": (
            "List the tasks of Vibe Island, "
            "which has to be installed on the paihuo host. "
            "For what you began with start, use sessions, wait or show. "
            "If truncated is true, the end is missing."
        ),
        "annotations": MCP_READS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "pending": {
                    "type": "boolean",
                    "description": "If true, only pending tasks.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "inbox",
        "description": (
            "Read the inbox of Vibe Island, "
            "which has to be installed on the paihuo host. "
            "For sessions that wait for somebody, use pending. "
            "If truncated is true, the end is missing: use a smaller limit."
        ),
        "annotations": MCP_READS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Optional max number of entries.",
                    "minimum": 0,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "health",
        "description": (
            "Check paihuo itself: its version, the number of targets of each kind, "
            "and whether Vibe Island is ok, missing (not installed), not_running "
            "(its app is not open: tell the user to open it) or in error. "
            "What it says about Vibe Island may be up to a minute old; targets asks "
            "Vibe Island at once and gives the names of the targets."
        ),
        "annotations": MCP_READS,
        "inputSchema": MCP_NO_INPUT,
    },
]


def map_strings(value, func):
    """A copy of a JSON value with func() applied to every string in it."""
    if isinstance(value, str):
        return func(value)
    if isinstance(value, list):
        return [map_strings(item, func) for item in value]
    if isinstance(value, dict):
        return {func(key): map_strings(item, func) for key, item in value.items()}
    return value


def _parse_int_arg(value, name, default, min_val, max_val=None):
    if value is None or value == "":
        return default, None
    if isinstance(value, bool):
        return None, "%s must be an integer" % name
    if isinstance(value, int):
        num = value
    elif isinstance(value, str) and is_uint(value.strip()):
        num = int(value.strip())
    else:
        return None, "%s must be an integer" % name
    if num < min_val:
        return None, "%s must be >= %d" % (name, min_val)
    if max_val is not None and num > max_val:
        num = max_val
    return num, None


def _parse_strict_int(value, name, default, min_val, max_val):
    if value is None:
        return default, None
    if isinstance(value, bool):
        return None, "%s must be an integer" % name
    if isinstance(value, int):
        num = value
    elif isinstance(value, str) and value.strip() and is_uint(value.strip()):
        num = int(value.strip())
    else:
        return None, "%s must be an integer" % name
    if num < min_val or num > max_val:
        return None, "%s must be between %d and %d" % (name, min_val, max_val)
    return num, None


def exec_merged(args, empty, merge):
    """Island rows plus our own; our own do not depend on Island."""
    nothing = json.dumps(empty)
    if not island_installed():
        return 200, {
            "exit_code": 0,
            "stdout": merge(nothing),
            "stderr": "",
            "island": "missing",
        }
    code, stdout, stderr, timed_out = run_island(args, clip_output=False)
    closed = {}
    if timed_out:
        closed = island_closed()
        if not closed:
            return 504, {
                "exit_code": code,
                "stdout": clip(stdout),
                "stderr": stderr,
                "error": "timeout",
            }
        stdout = ""  # It may be cut off anywhere.
    payload = {"exit_code": code, "stderr": stderr}
    failed = code != 0
    try:
        payload["stdout"] = merge(stdout)
    except (ValueError, TypeError):
        payload["stdout"] = merge(nothing)
        if stdout.strip():
            note = "unexpected island output: " + stdout
            payload["stderr"] = clip("\n".join(filter(None, [stderr, note])))
        failed = True
    if failed:
        payload.update(closed or island_closed() or {"island": "error"})
    return 200, payload


def exec_targets(hop=False):
    plugins = load_plugins()
    exp_rows, exp_problems = collect_experimental_targets()

    def merge(out):
        return merge_local_targets_stdout(
            simplify_targets_stdout(out), plugins, experimental_rows=exp_rows
        )

    def own():
        status, payload = exec_merged(["start", "--list"], {"targets": []}, merge)
        if status == 200:
            if plugins:
                states = {plugin["name"]: plugin.get("problem", "ok") for plugin in plugins}
                payload = dict(payload, plugins=states)
            if exp_problems:
                payload = dict(payload, experimental=exp_problems)
        return status, payload

    return with_nodes("/targets", hop, own)


def exec_sessions(hop=False):
    def merge(out):
        return merge_local_sessions_stdout(simplify_sessions_stdout(out))

    empty = {"sessions": []}
    return with_nodes("/sessions", hop, lambda: exec_merged(["sessions"], empty, merge))


def exec_pending(hop=False):
    def merge(out):
        out = merge_local_sessions_stdout(simplify_sessions_stdout(out))
        return filter_pending_sessions_stdout(out)

    empty = {"sessions": []}
    return with_nodes("/pending", hop, lambda: exec_merged(["sessions"], empty, merge))


def with_dispatch(payload, sid, target, run, extra=None):
    """The answer to a /start whose session is one of ours from now on."""
    try:
        record_dispatch(sid, target, run, extra)
    except OSError as exc:
        return dict(payload, registry_error=clip(str(exc)))
    return dict(payload, sid=sid, **({"run": run} if run else {}))


def exec_start(body, hop=False, batch_yield=False, wait_default=WAIT_DEFAULT_SEC):
    if not isinstance(body, dict):
        return 400, {"error": "JSON object required"}
    if DISPATCH_PAUSED.is_set():
        return 503, {"error": "dispatch paused", "code": "dispatch_paused"}
    if "tasks" in body:
        return exec_start_batch(body, hop=hop, wait_default=wait_default)
    target = body.get("target")
    text = body.get("text")
    if not isinstance(target, str) or not target.strip():
        return 400, {"error": "target required"}
    route = find_route(target.strip(), hop)
    if route:
        return start_on_node(*route, target=target.strip(), body=body)
    if not isinstance(text, str) or text == "":
        return 400, {"error": "text required"}
    try:
        report, run, folder = task_options(body)
    except ValueError as exc:
        return 400, {"error": str(exc)}
    target = target.strip()
    if report and not (
        target == GEMINI_TARGET
        and gemini_web is not None
        and callable(getattr(gemini_web, "is_image_prompt", None))
        and gemini_web.is_image_prompt(text)
    ):
        text = add_report_suffix(text)
    model = body.get("model")
    effort = body.get("effort")
    if model is not None:
        if not isinstance(model, str) or not model:
            return 400, {"error": "model must be a string"}
    if effort is not None:
        if not isinstance(effort, str) or not effort:
            return 400, {"error": "effort must be a string"}
    if target.startswith("acp:"):
        status, payload = start_acp_session(
            target[4:], text, run, folder, batch_yield=batch_yield
        )
        return status, name_ignored(payload, body)
    if target.startswith("cli:"):
        status, payload = start_cli_session(target[4:], text, run, folder)
        return status, name_ignored(payload, body)
    if target.startswith("a2a:"):
        status, payload = start_a2a_session(target[4:], text, run)
        return status, name_ignored(payload, body, ("folder", "model", "effort"))
    if target == GROKBOT_TARGET or target.startswith("grokbot:"):
        if target != GROKBOT_TARGET:
            return 400, {"error": "unknown grokbot target"}
        status, payload = start_grokbot_session(text, run, model)
        return status, name_ignored(payload, body, ("folder", "effort"))
    if target == GEMINI_TARGET or target.startswith("gemini:"):
        if target != GEMINI_TARGET:
            return 400, {"error": "unknown gemini target"}
        status, payload = start_gemini_session(text, run, model=model, effort=effort)
        return status, name_ignored(payload, body, ("folder",))
    if target == DOUBAO_TARGET or target.startswith("doubao:"):
        if target != DOUBAO_TARGET:
            return 400, {"error": "unknown doubao target"}
        status, payload = start_doubao_session(text, run)
        return status, name_ignored(payload, body, ("folder", "model", "effort"))
    name, colon, rest = target.partition(":")
    plugin = find_plugin(name) if colon else None
    if plugin:
        return start_plugin_session(
            plugin, rest, text, run, body, batch_yield=batch_yield
        )
    args = ["start", target, text]
    if folder is not None:
        args.extend(["--folder", folder])
    if model is not None:
        args.extend(["--model", model])
    if effort is not None:
        args.extend(["--effort", effort])
    code, stdout, stderr, timed_out = run_island(args, clip_output=False)
    payload = clipped_payload(code, stdout, stderr)
    if code != 0:
        payload.update(island_closed())
    if timed_out:
        payload["error"] = "timeout"
        return 504, payload
    sid = parse_start_sid(stdout) if code == 0 else None
    if sid:
        payload = with_dispatch(payload, sid, target, run)
    return 200, payload


def exec_wait_sid(sid, timeout_s, hop=False):
    route = session_route(sid, hop)
    if route:
        return wait_on_node(*route, timeout_s=timeout_s)
    problem = local_sid_error(sid)
    if problem is not None:
        return problem
    began = time.monotonic()
    deadline = began + timeout_s
    last_sid = sid
    last_activity = None
    while True:
        row, err, detail = lookup_session(sid, began)
        if err == "missing":
            return 404, {"error": "sid not found"}
        if err == "timeout":
            return 504, {"error": "timeout", "stderr": detail, **island_closed()}
        if err:
            answer = {"error": "sessions failed", "stderr": clip(detail)}
            return 502, dict(answer, **island_closed())
        last_sid = row.get("sid") or sid
        last_activity = row.get("activity")
        if last_activity in WAIT_DONE:
            return 200, {
                "sid": last_sid,
                "activity": last_activity,
                "timed_out": False,
                **details(row),
            }
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return 200, {
                "sid": last_sid,
                "activity": last_activity,
                "timed_out": True,
                **details(row),
            }
        time.sleep(min(WAIT_POLL_SEC, remaining))


def own_run_rows(sids, with_island, last_seen, since):
    """The rows of the sessions of a run on this machine, by sid.

    Returns (rows, None), or (None, the refusal) if Island did not answer.
    """
    rows = []
    asked = time.monotonic()
    if with_island:
        code, stdout, stderr, timed_out = island_sessions(since)
        if timed_out:
            answer = {"error": "timeout", "stderr": stderr}
            return None, (504, dict(answer, **island_closed()))
        problem = stderr or stdout
        if code == 0:
            problem = "failed to parse sessions"
            try:
                _data, rows = parse_sessions_rows(stdout)
                problem = None
            except (ValueError, json.JSONDecodeError, TypeError):
                pass
        if problem is not None:
            answer = {"error": "sessions failed", "stderr": clip(problem)}
            return None, (502, dict(answer, **island_closed()))
    rows = rows + local_session_rows(include_archived=True)
    found = {}
    for sid in sids:
        row = match_session_row(rows, sid)
        activity = row.get("activity") if row is not None else None
        now = time.monotonic()
        if row is not None:
            last_seen[sid] = now
        elif now - last_seen[sid] >= WAIT_MISSING_SEC:
            # Archived or closed in Island: it will never report done.
            activity = "missing"
        row = {"sid": sid, "activity": activity, **details_elsewhere(row or {})}
        found[sid] = not_from_before(row, asked)
    return found, None


def exec_wait_run(run, timeout_s, hop=False):
    sids = run_sids(run)
    if not sids:
        return 404, {"error": "run not found"}
    began = time.monotonic()
    deadline = began + timeout_s
    sessions = load_registry()["sessions"]
    remote = [sid for sid in sids if is_node_entry(sessions.get(sid))]
    if remote and hop:
        raise NodeError(400, "no second hop")
    own = [sid for sid in sids if sid not in remote]
    with_island = not all(resolve_local_sid(sid) for sid in own)
    last_seen = dict.fromkeys(own, began)
    own_rows, refusal = own_run_rows(own, with_island, last_seen, began)
    if refusal:
        return refusal
    # Not before: after a refusal the threads would go on without us. If Island
    # took all of the time, the nodes get a second all the same.
    watch = NodeWatch(remote, max(deadline, time.monotonic() + 1))
    look_again = time.monotonic() + WAIT_POLL_SEC
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                watch.take_last_answers()
            rows = dict(own_rows, **watch.rows)
            timed_out = not all(rows[sid]["activity"] in RUN_DONE for sid in sids)
            if remaining <= 0 or not timed_out:
                last_rows = [rows[sid] for sid in sids]
                return 200, {"run": run, "sessions": last_rows, "timed_out": timed_out}
            watch.news.wait(min(look_again, deadline) - time.monotonic())
            watch.news.clear()
            if time.monotonic() >= min(look_again, deadline):
                own_rows, refusal = own_run_rows(own, with_island, last_seen, began)
                if refusal:
                    return refusal
                look_again = time.monotonic() + WAIT_POLL_SEC
    finally:
        watch.closed = True


def parse_bool_flag(value, name):
    """Parse an explicit boolean flag value; returns (bool_val, error_or_None)."""
    if isinstance(value, bool):
        return value, None
    if isinstance(value, int) and value in (0, 1):
        return bool(value), None
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes"):
            return True, None
        if low in ("0", "false", "no"):
            return False, None
    return None, "%s must be a boolean" % name


def is_fail_result(text):
    if not isinstance(text, str):
        return False
    stripped = text.strip()
    return (
        stripped == "FAIL"
        or stripped.startswith("FAIL ")
        or stripped.startswith("FAIL:")
    )


def classify_branch_status(activity, result="", error="", timed_out=False):
    if timed_out:
        return "timed_out"
    if activity == "queued":
        return "queued"
    if error:
        return "failed"
    if activity in ("failed", "missing"):
        return "failed"
    if activity in ("done", "waiting_for_input"):
        return "failed" if is_fail_result(result) else "ok"
    return "running"


def normalize_result_line(text):
    return one_line(text or "")[:FANOUT_RESULT_MAX]


def build_fanin_counts(rows):
    counts = {
        "total": len(rows),
        "ok": 0,
        "failed": 0,
        "timed_out": 0,
        "running": 0,
        "queued": 0,
    }
    for row in rows:
        status = row.get("status")
        if status in counts and status != "total":
            counts[status] += 1
    return counts


def format_fanin_summary(rows, counts):
    header_parts = ["%d/%d ok" % (counts["ok"], counts["total"])]
    for key in ("failed", "timed_out", "running", "queued"):
        if counts.get(key):
            header_parts.append("%d %s" % (counts[key], key))
    header = ", ".join(header_parts)
    lines = [header]
    used = len(header)
    for index, row in enumerate(rows):
        branch_id = row.get("id")
        target = row.get("target")
        sid = row.get("sid")
        if branch_id and target:
            label = "%s (%s)" % (branch_id, target)
        elif branch_id:
            label = branch_id
        elif target and sid:
            label = "%s (%s)" % (target, sid)
        else:
            label = sid or target or "unknown"
        status = row.get("status") or "running"
        result = normalize_result_line(row.get("result"))
        error = one_line(row.get("error") or "")
        attention = one_line(row.get("attention") or "")
        if result:
            note = result
        elif error:
            note = error
        elif attention:
            note = "attention: " + attention
        elif status == "ok":
            note = "(no RESULT: line; use show for full output)"
        else:
            note = status
        note = note[:FANOUT_SUMMARY_LINE_MAX]
        line = "- [%s] %s: %s" % (status, label, note)
        remaining = len(rows) - index
        if used + 1 + len(line) > FANOUT_SUMMARY_MAX:
            word = "branch" if remaining == 1 else "branches"
            tail = "\n... (%d more %s; see sessions)" % (remaining, word)
            if used + len(tail) <= FANOUT_SUMMARY_MAX:
                lines.append(tail[1:])
                break
            return "\n".join(lines)[:FANOUT_SUMMARY_MAX]
        after = remaining - 1
        if after > 0:
            word = "branch" if after == 1 else "branches"
            reserve = len("\n... (%d more %s; see sessions)" % (after, word))
            if used + 1 + len(line) + reserve > FANOUT_SUMMARY_MAX:
                cur_word = "branch" if remaining == 1 else "branches"
                tail = "\n... (%d more %s; see sessions)" % (remaining, cur_word)
                if used + len(tail) <= FANOUT_SUMMARY_MAX:
                    lines.append(tail[1:])
                    break
                return "\n".join(lines)[:FANOUT_SUMMARY_MAX]
        lines.append(line)
        used += 1 + len(line)
    return "\n".join(lines)[:FANOUT_SUMMARY_MAX]


def send_elsewhere(sid, send, steer=False):
    """send() a message to a session on a node or in Vibe Island, and remember it.

    They know only the conclusion of the latest turn, and a message may begin one.
    So from now on nobody may take that for the one of the turn before: not only
    when the answer is here, because the next turn may be over by then.
    """
    # How many are on their way, and when the last one of either kind was taken.
    never = {"on their way": 0, "plain": float("-inf"), "steer": float("-inf")}
    with MESSAGES_LOCK:
        noted = MESSAGES.setdefault(sid, dict(never))
        noted["on their way"] += 1
    taken = True
    try:
        status, payload = send()
        refused = 400 <= status < 500 or status == 503 or payload.get("exit_code")
        taken = status == 504 or not refused  # After a timeout nobody knows.
        return status, payload
    except NodeError as exc:
        taken = exc.status >= 500 and exc.payload["error"] not in NODE_DID_NOTHING
        raise
    finally:
        with MESSAGES_LOCK:
            noted["on their way"] -= 1
            if taken:
                noted["steer" if steer else "plain"] = time.monotonic()
            elif noted == never:
                del MESSAGES[sid]


def same_session(one, other):
    """Whether two sids may name one session: a beginning is enough, as in match_session_row()."""
    one, other = sorted((one, other), key=len)
    return one == other or (len(one.split("/", 1)[-1]) >= 6 and other.startswith(one))


def got_message(sid, since, over=None):
    """Whether a message has gone into a session elsewhere since then, or is on its way.

    With `steer` it goes into the turn that runs, and that one is still the turn of
    its task. So for a task such a message counts only since the turn was `over`.
    """
    over = since if over is None else over
    with MESSAGES_LOCK:
        return any(
            same_session(known, sid)
            and (noted["on their way"] or noted["plain"] >= since or noted["steer"] >= over)
            for known, noted in MESSAGES.items()
        )


def not_from_before(row, asked):
    """The row of a session elsewhere, by an answer that was `asked` for then.

    If a message has come since, the answer may be from before it: it does not show
    that the turn is over, and somebody has to ask again.
    """
    late = row["activity"] in WAIT_DONE and got_message(row["sid"], asked)
    return dict(row, activity=None) if late else row


ANOTHER_MESSAGE = {"error": "another message has gone into the session"}


def no_conclusion(payload):
    """The fields of a row whose turn is over, but nobody can say how it went."""
    reason = one_line(payload.get("error"))[:NODE_REASON_MAX] or "show failed"
    way = "wait again, or use show with extract=result"
    if payload is ANOTHER_MESSAGE:
        way = "wait with sids, or use show with extract=result, for that of the latest turn"
    error = "the turn is over, but its conclusion could not be fetched: %s (%s)"
    return {
        "result": "",
        "error": error % (way, reason),
        "stderr": clip(payload.get("stderr")),
    }


def ask_for_result(sid, limit):
    """`show` with extract=result, from the node that has the session or from Vibe Island."""
    route = session_route(sid, False)
    if route is None:
        return exec_show_extract_result(sid)
    node, name = route
    path = "/show?" + urlencode({"sid": name, "extract": "result"})
    status, payload = ask_node(node, "GET", path, limit)
    if status == 200 and not isinstance(payload.get("found"), bool):
        problem = "it does not say whether there is a conclusion"
        raise NodeError(502, "invalid answer from node", node, problem)
    return status, payload


def fetch_result(sid, deadline, since, over=None):
    """What the conclusion of a turn that is over adds to its row.

    The node or Vibe Island may be restarting just now, so an error is asked about
    again until the deadline. A slow answer may take all of the time. If the session
    has got a message in the meantime, the conclusion may be that of a later turn.
    """
    while True:
        try:
            status, payload = ask_for_result(sid, max(1, deadline - time.monotonic()))
            again = status == 200 or status >= 500
        except NodeError as exc:
            status, payload, again = exc.status, exc.payload, exc.again
        except (OSError, ValueError, RuntimeError) as exc:
            status, payload, again = 500, {"error": str(exc)}, True
        if got_message(sid, since, over):
            return no_conclusion(ANOTHER_MESSAGE)
        # Vibe Island may have failed, which is a 200 as well.
        if status == 200 and (payload.get("found") or not payload.get("exit_code")):
            return {"result": normalize_result_line(payload.get("result"))}
        again = again and time.monotonic() + NODE_RETRY_SEC < deadline
        if not again or STOPPING.wait(NODE_RETRY_SEC):
            return no_conclusion(payload)


def fetch_node_results(asked, deadline):
    """`asked` has for each sid the time of the question that showed the end of its turn."""
    late = no_conclusion({"error": "no answer from node"})
    results = dict.fromkeys(asked, late)

    def fetch(sid):
        results[sid] = fetch_result(sid, deadline, asked[sid])

    threads = [threading.Thread(target=fetch, args=(sid,), daemon=True) for sid in asked]
    for thread in threads:
        thread.start()
    for thread in threads:  # The last question has a second.
        thread.join(max(0.0, deadline + 1 - time.monotonic()))
    return dict(results)


def get_batch_run(run):
    with BATCH_RUNS_LOCK:
        return BATCH_RUNS.get(run)


def cancel_all_batches(reason):
    with BATCH_RUNS_LOCK:
        batches = list(BATCH_RUNS.values())
    for batch in batches:
        batch.cancel(reason)


def _prune_batch_runs_locked():
    if len(BATCH_RUNS) < FANOUT_HISTORY_MAX:
        return
    finished = sorted(
        (b for b in BATCH_RUNS.values() if b.done.is_set()),
        key=lambda b: b.created,
    )
    for batch in finished:
        if len(BATCH_RUNS) < FANOUT_HISTORY_MAX:
            break
        BATCH_RUNS.pop(batch.run, None)


class BatchRun(object):
    """Concurrent fan-out scheduler bounded by max_concurrent with per-task isolation."""

    def __init__(self, run, specs, max_concurrent, hop):
        self.run = run
        self.max_concurrent = max_concurrent
        self.hop = hop
        self.created = time.monotonic()
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.cancelled = threading.Event()
        self.cancel_reason = ""
        self._next_index = 0
        self._remaining = len(specs)
        self._ends = {}  # sid of ours -> the end of its first turn, once the next one has begun
        self.tasks = []
        for spec in specs:
            self.tasks.append(
                {
                    "id": spec["id"],
                    "target": spec["target"],
                    "body": spec["body"],
                    "timeout": spec["timeout"],
                    "sid": None,
                    "activity": "queued",
                    "status": "queued",
                    "result": "",
                    "duration_sec": None,
                    "process_exit_code": None,
                    "attention": "",
                    "error": "",
                    "stderr": "",
                    "ignored": None,
                    "began": None,
                    "timed_out": False,
                    "finished": False,
                    "no_conclusion": False,
                    "over": None,
                    "ended": None,
                }
            )
        if not self.tasks:
            self.done.set()

    def start(self):
        workers = min(self.max_concurrent, len(self.tasks))
        for _ in range(workers):
            threading.Thread(target=self._worker, daemon=True).start()

    def cancel(self, reason):
        with self.lock:
            if not self.cancel_reason:
                self.cancel_reason = reason
        self.cancelled.set()
        with DISPATCH_GATE_COND:
            DISPATCH_GATE_COND.notify_all()

    def _wait_while_paused(self):
        """Hold queued batch tasks while local dispatch is paused."""
        with DISPATCH_GATE_COND:
            while (
                DISPATCH_PAUSED.is_set()
                and not self.cancelled.is_set()
                and not STOPPING.is_set()
            ):
                DISPATCH_GATE_COND.wait()

    def keep_end(self, sid, state):
        """A session of ours begins its next turn, and this is how the last one has ended."""
        if state["activity"] in WAIT_DONE:
            state = dict(state, result=normalize_result_line(state["result"]))
            self._ends.setdefault(sid, state)

    def _state(self, sid, entry):
        """What the turn of a task is doing, or how it has ended. A later one does not count."""
        state = local_state(sid, entry)  # First: the next turn may begin at any moment.
        return self._ends.get(sid, state)

    def _set_task(self, idx, **fields):
        with self.lock:
            self.tasks[idx].update(fields)

    def _finish_task(self, idx):
        with self.lock:
            task = self.tasks[idx]
            if task["finished"]:
                return
            task["status"] = classify_branch_status(
                task["activity"],
                task["result"],
                task["error"],
                timed_out=task["timed_out"],
            )
            task["finished"] = True
            self._remaining -= 1
            if self._remaining <= 0:
                self.done.set()

    def _mark_failed(self, idx, reason, activity="failed", stderr="", timed_out=False, duration_sec=None, exit_code=None):
        clean_reason = clip(one_line(reason)) or "failed"
        updates = {
            "activity": activity,
            "error": clean_reason,
            "result": normalize_result_line("FAIL " + clean_reason),
            "timed_out": timed_out,
        }
        if stderr:
            updates["stderr"] = clip(stderr)
        if duration_sec is not None:
            updates["duration_sec"] = duration_sec
        if exit_code is not None:
            updates["process_exit_code"] = exit_code
        self._set_task(idx, **updates)

    def _turn_is_over(self, idx, sid, row, asked):
        """Take what a node or Vibe Island says of a task, `asked` for then. Is its turn over?"""
        fields = dict({"attention": ""}, **details_elsewhere(row))
        fields["activity"] = row.get("activity")
        self._set_task(idx, attention=fields["attention"])
        task = self.tasks[idx]
        if fields["activity"] in WAIT_DONE:
            if not task["ended"]:  # From now on, no message goes into this turn any more.
                self._set_task(idx, ended=fields, over=time.monotonic())
            if got_message(sid, asked):
                return False  # This may be from before the message, so it has to be asked again.
            # Since the start: a message may have come before anybody saw the end of the turn.
            deadline = time.monotonic() + FANOUT_FETCH_SEC
            found = fetch_result(sid, deadline, self.created, task["over"])
            self._set_task(idx, no_conclusion="error" in found, **fields, **found)
            return True
        if task["ended"] and fields["activity"] is not None:  # It runs again: that is the next turn.
            self._set_task(idx, **task["ended"], **no_conclusion(ANOTHER_MESSAGE))
            return True
        return False

    def _worker(self):
        while True:
            with self.lock:
                if self._next_index >= len(self.tasks):
                    return
                idx = self._next_index
                self._next_index += 1
            try:
                self._run_task(idx)
            except Exception as exc:
                self._mark_failed(idx, "internal error: %s" % exc)
            finally:
                self._finish_task(idx)

    def _start_with_backpressure(self, idx, body, timeout_cap):
        admit_remaining = float(
            timeout_cap if timeout_cap is not None else FANOUT_SLOT_WAIT_SEC
        )
        while True:
            self._wait_while_paused()
            if self.cancelled.is_set() or STOPPING.is_set():
                reason = self.cancel_reason or "paihuo is stopping"
                self._mark_failed(idx, reason)
                return None
            attempt_start = time.monotonic()
            try:
                status, payload = exec_start(body, hop=self.hop, batch_yield=True)
            except NodeError as exc:
                status, payload = exc.status, exc.payload
            if status == 200:
                # Of a node only such a sid is recorded, too.
                if is_remote_id(payload.get("sid")):
                    return payload
                reason = (
                    payload.get("stderr")
                    or payload.get("stdout")
                    or payload.get("error")
                    or "start failed"
                )
                self._mark_failed(
                    idx,
                    reason,
                    stderr=payload.get("stderr") or "",
                )
                return None
            if (
                status == 503
                and payload.get("code") == "dispatch_paused"
                and not payload.get("node")
                and not self.cancelled.is_set()
                and not STOPPING.is_set()
            ):
                continue
            if status == 429 and not self.cancelled.is_set() and not STOPPING.is_set():
                admit_remaining -= max(0.0, time.monotonic() - attempt_start)
                if admit_remaining > 0:
                    delay = NODE_RETRY_SEC if payload.get("node") else FANOUT_POLL_SEC
                    wait_for = min(delay, admit_remaining)
                    wait_start = time.monotonic()
                    with DISPATCH_GATE_COND:
                        if (
                            not DISPATCH_PAUSED.is_set()
                            and not self.cancelled.is_set()
                            and not STOPPING.is_set()
                        ):
                            DISPATCH_GATE_COND.wait(wait_for)
                    admit_remaining -= max(0.0, time.monotonic() - wait_start)
                    continue
                err = one_line(payload.get("error") or "concurrency limit")
                reason = "concurrency limit timeout: %s" % err
                self._mark_failed(
                    idx,
                    reason,
                    timed_out=(timeout_cap is not None),
                )
                return None
            reason = (
                payload.get("error")
                or payload.get("stderr")
                or ("start failed (HTTP %d)" % status)
            )
            self._mark_failed(idx, reason, stderr=payload.get("stderr") or "")
            return None

    def _run_task(self, idx):
        with self.lock:
            body = dict(self.tasks[idx]["body"])
            timeout_cap = self.tasks[idx]["timeout"]
        payload = self._start_with_backpressure(idx, body, timeout_cap)
        if payload is None:
            return
        sid = payload["sid"]
        ignored = payload.get("ignored")
        ignored = ignored if isinstance(ignored, list) else []
        began = time.monotonic()
        self._set_task(
            idx,
            sid=sid,
            status="running",
            activity="processing",
            began=began,
            ignored=[key for key in PLUGIN_OPTIONS if key in ignored],
        )
        task_deadline = (began + timeout_cap) if timeout_cap is not None else None
        real_local = resolve_local_sid(sid)
        if real_local:
            self._wait_local(idx, real_local, began, task_deadline, timeout_cap)
            return
        try:
            route = session_route(sid, False)
        except NodeError as exc:
            reason = exc.payload.get("error") or "node is gone"
            self._mark_failed(
                idx, reason, duration_sec=round(time.monotonic() - began, 1)
            )
            return
        if route is not None:
            self._wait_remote(idx, sid, route, began, task_deadline, timeout_cap)
            return
        self._wait_island(idx, sid, began, task_deadline, timeout_cap)

    def _stop_quietly(self, sid, remote=False):
        try:
            if remote:
                post_to_node("/stop", sid, False)
            else:
                exec_stop({"sid": sid}, hop=False)
        except (NodeError, OSError, ValueError, RuntimeError) as exc:
            sys.stderr.write("batch stop %s failed: %s\n" % (sid, exc))

    def _wait_local(self, idx, sid, began, deadline, timeout_cap):
        while True:
            entry = registry_session(sid)
            if entry is None:
                self._mark_failed(
                    idx,
                    "sid not found",
                    activity="missing",
                    duration_sec=round(time.monotonic() - began, 1),
                )
                return
            state = self._state(sid, entry)
            activity = state.get("activity")
            if activity in WAIT_DONE:
                self._set_task(
                    idx,
                    activity=activity,
                    result=normalize_result_line(state.get("result")),
                    duration_sec=state.get("duration_sec"),
                    process_exit_code=state.get("process_exit_code"),
                    attention=state.get("attention") or "",
                )
                return
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                # Re-check once before stopping in case the task finished right at the deadline.
                latest_entry = registry_session(sid) or {}
                latest = self._state(sid, latest_entry)
                if latest.get("activity") in WAIT_DONE:
                    self._set_task(
                        idx,
                        activity=latest.get("activity"),
                        result=normalize_result_line(latest.get("result")),
                        duration_sec=latest.get("duration_sec"),
                        process_exit_code=latest.get("process_exit_code"),
                        attention=latest.get("attention") or "",
                    )
                    return
                self._stop_quietly(sid, remote=False)
                after = local_state(sid, registry_session(sid) or {})
                reason = "task timeout after %ds" % timeout_cap
                self._mark_failed(
                    idx,
                    reason,
                    timed_out=True,
                    duration_sec=round(time.monotonic() - began, 1),
                    exit_code=after.get("process_exit_code"),
                )
                return
            step = FANOUT_POLL_SEC if deadline is None else min(FANOUT_POLL_SEC, deadline - now)
            event = live_done_event(sid)
            if event is not None:
                event.wait(step)
            else:
                self.cancelled.wait(step)

    def _wait_remote(self, idx, sid, route, began, deadline, timeout_cap):
        node, name = route
        error_since = None
        lost_since = None
        while True:
            if self.cancelled.is_set() or STOPPING.is_set():
                reason = self.cancel_reason or "paihuo is stopping"
                self._mark_failed(
                    idx, reason, duration_sec=round(time.monotonic() - began, 1)
                )
                return
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                self._stop_quietly(sid, remote=True)
                reason = "task timeout after %ds" % timeout_cap
                self._mark_failed(
                    idx,
                    reason,
                    timed_out=True,
                    duration_sec=round(time.monotonic() - began, 1),
                )
                return
            window_end = deadline if deadline is not None else now + WAIT_DEFAULT_SEC
            asked = now
            for status, payload, again in node_waits(node, name, window_end):
                if self.cancelled.is_set() or STOPPING.is_set():
                    reason = self.cancel_reason or "paihuo is stopping"
                    self._mark_failed(
                        idx, reason, duration_sec=round(time.monotonic() - began, 1)
                    )
                    return
                if status == 200:
                    error_since = None
                    lost_since = None
                    if self._turn_is_over(idx, sid, payload, asked):
                        return
                elif status == 404 and payload.get("error") == "sid not found":
                    cur = time.monotonic()
                    lost_since = lost_since or cur
                    if LOCAL_SID.fullmatch(name) or cur - lost_since >= WAIT_MISSING_SEC:
                        self._mark_failed(
                            idx,
                            "sid not found",
                            activity="missing",
                            duration_sec=round(cur - began, 1),
                        )
                        return
                # Without `node` it is an error of the node itself: a 5xx may
                # pass, such as the one for its Vibe Island.
                elif status == 410 or not (
                    again or (status >= 500 and "node" not in payload)
                ):
                    reason = payload.get("error") or ("HTTP %d" % status)
                    self._mark_failed(
                        idx,
                        reason,
                        stderr=payload.get("stderr") or "",
                        duration_sec=round(time.monotonic() - began, 1),
                    )
                    return
                else:
                    cur = time.monotonic()
                    error_since = error_since or cur
                    if cur - error_since >= FANOUT_NODE_ERROR_SEC:
                        reason = payload.get("error") or "no answer from node"
                        self._mark_failed(
                            idx,
                            reason,
                            stderr=payload.get("stderr") or "",
                            duration_sec=round(cur - began, 1),
                        )
                        return
                if deadline is not None and time.monotonic() >= deadline:
                    self._stop_quietly(sid, remote=True)
                    reason = "task timeout after %ds" % timeout_cap
                    self._mark_failed(
                        idx,
                        reason,
                        timed_out=True,
                        duration_sec=round(time.monotonic() - began, 1),
                    )
                    return
                asked = time.monotonic()

    def _wait_island(self, idx, sid, began, deadline, timeout_cap):
        last_seen = looked = began
        error_since = None
        while True:
            if self.cancelled.is_set() or STOPPING.is_set():
                reason = self.cancel_reason or "paihuo is stopping"
                self._mark_failed(
                    idx, reason, duration_sec=round(time.monotonic() - began, 1)
                )
                return
            asked = time.monotonic()
            row, err, detail = lookup_session(sid, began)
            now = time.monotonic()
            before, looked = looked, now
            error_since = (error_since or now) if err and err != "missing" else None
            if err == "missing":
                if now - last_seen >= WAIT_MISSING_SEC:
                    self._mark_failed(
                        idx,
                        "sid not found",
                        activity="missing",
                        duration_sec=round(now - began, 1),
                    )
                    return
            elif err:
                last_seen += now - before  # It did not say that the session is gone.
                if now - error_since >= FANOUT_NODE_ERROR_SEC:
                    reason = detail or err
                    if err == "timeout":
                        reason = "island timeout"
                    self._mark_failed(
                        idx,
                        reason,
                        stderr=detail or "",
                        duration_sec=round(now - began, 1),
                    )
                    return
            else:
                last_seen = now
                if self._turn_is_over(idx, sid, row, asked):
                    return
            if deadline is not None and now >= deadline:
                self._stop_quietly(sid, remote=False)
                reason = "task timeout after %ds" % timeout_cap
                self._mark_failed(
                    idx,
                    reason,
                    timed_out=True,
                    duration_sec=round(time.monotonic() - began, 1),
                )
                return
            step = WAIT_POLL_SEC if deadline is None else min(WAIT_POLL_SEC, deadline - now)
            self.cancelled.wait(max(0.0, step))

    def initial_payload(self):
        with self.lock:
            tasks = [
                {
                    "id": t["id"],
                    "target": t["target"],
                    "sid": t["sid"],
                    "status": t["status"],
                }
                for t in self.tasks
            ]
        return {
            "run": self.run,
            "max_concurrent": self.max_concurrent,
            "counts": build_fanin_counts(tasks),
            "tasks": tasks,
        }

    def snapshot(self, summary=True):
        now = time.monotonic()
        with self.lock:
            rows = []
            for t in self.tasks:
                duration = t["duration_sec"]
                if duration is None and t["began"] is not None and not t["finished"]:
                    duration = round(now - t["began"], 1)
                row = {
                    "id": t["id"],
                    "sid": t["sid"],
                    "target": t["target"],
                    "activity": t["activity"],
                    "status": t["status"],
                    "result": t["result"],
                    "duration_sec": duration,
                    "process_exit_code": t["process_exit_code"],
                }
                if t["attention"]:
                    row["attention"] = t["attention"]
                if t["error"]:
                    row["error"] = t["error"]
                if t["stderr"]:
                    row["stderr"] = t["stderr"]
                if t["ignored"]:
                    row["ignored"] = t["ignored"]
                rows.append(row)
            timed_out = any(not t["finished"] for t in self.tasks)
        payload = {
            "run": self.run,
            "max_concurrent": self.max_concurrent,
            "sessions": rows,
            "timed_out": timed_out,
        }
        if summary:
            counts = build_fanin_counts(rows)
            payload["counts"] = counts
            payload["summary"] = format_fanin_summary(rows, counts)
        return payload

    def has_remote(self):
        with self.lock:
            targets = [t["target"] for t in self.tasks]
            sids = [t["sid"] for t in self.tasks if t["sid"]]
        for target in targets:
            if find_route(target, False) is not None:
                return True
        if sids:
            sessions = load_registry().get("sessions") or {}
            if any(is_node_entry(sessions.get(sid)) for sid in sids):
                return True
        return False

    def _fetch_again(self, timeout_s):
        """Ask once more for the conclusions that did not come."""
        with self.lock:
            tasks = {t["sid"]: t for t in self.tasks if t["no_conclusion"]}
            for sid, task in list(tasks.items()):
                if got_message(sid, self.created, task["over"]):
                    tasks.pop(sid).update(no_conclusion(ANOTHER_MESSAGE))
        if not tasks:
            return
        # Not only for the conclusion: a message from elsewhere shows in the activity.
        _status, answer = exec_wait_sids(list(tasks), timeout_s)
        blank = {"attention": "", "error": "", "stderr": ""}
        with self.lock:
            for row in answer["sessions"]:
                task, activity = tasks[row["sid"]], row["activity"]
                if not task["no_conclusion"]:
                    continue  # Somebody else was faster.
                runs = activity is not None and activity not in RUN_DONE
                if runs or got_message(row["sid"], self.created, task["over"]):
                    # If it runs again, nobody can see that later: this is for good.
                    task.update(no_conclusion(ANOTHER_MESSAGE), no_conclusion=not runs)
                # A FAIL with an error says only that nobody could be asked, not how it went.
                elif activity in WAIT_DONE and not (row.get("error") and row["result"]):
                    task.update(dict(blank, no_conclusion="error" in row), **row)

    def wait(self, timeout_s, summary=True):
        deadline = time.monotonic() + timeout_s
        # In a thread, because the answer may come long after our timeout. Then it
        # is there for the next one who waits.
        args = (min(timeout_s, FANOUT_FETCH_SEC),)
        thread = threading.Thread(target=self._fetch_again, args=args, daemon=True)
        thread.start()
        thread.join(timeout_s)
        self.done.wait(max(0.0, deadline - time.monotonic()))
        return 200, self.snapshot(summary=summary)


def exec_wait_batch(run, timeout_s, summary=True, hop=False):
    batch = get_batch_run(run)
    if batch is None:
        return 404, {"error": "run not found"}
    if hop and batch.has_remote():
        raise NodeError(400, "no second hop")
    return batch.wait(timeout_s, summary=summary)


def _validate_batch_spec(body, wait_default):
    if "target" in body and body.get("target") is not None:
        return None, (400, {"error": "provide target or tasks, not both"})
    raw_tasks = body.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        return None, (400, {"error": "tasks must be a non-empty list"})
    if len(raw_tasks) > FANOUT_MAX_TASKS:
        return None, (400, {"error": "at most %d tasks allowed" % FANOUT_MAX_TASKS})

    default_text = body.get("text")
    if default_text is not None and (not isinstance(default_text, str) or default_text == ""):
        return None, (400, {"error": "text must be a non-empty string"})
    default_folder = body.get("folder")
    if default_folder is not None and (not isinstance(default_folder, str) or not default_folder):
        return None, (400, {"error": "folder must be a string"})
    default_model = body.get("model")
    if default_model is not None and (not isinstance(default_model, str) or not default_model):
        return None, (400, {"error": "model must be a string"})
    default_effort = body.get("effort")
    if default_effort is not None and (not isinstance(default_effort, str) or not default_effort):
        return None, (400, {"error": "effort must be a string"})
    default_report = body.get("report")
    if default_report is not None:
        default_report, err = parse_bool_flag(default_report, "report")
        if err:
            return None, (400, {"error": err})
    try:
        explicit_run = task_run(body)
    except ValueError as exc:
        return None, (400, {"error": str(exc)})

    max_concurrent, err = _parse_strict_int(
        body.get("max_concurrent"),
        "max_concurrent",
        FANOUT_DEFAULT_CONCURRENT,
        1,
        FANOUT_MAX_CONCURRENT,
    )
    if err:
        return None, (400, {"error": err})
    default_task_timeout, err = _parse_strict_int(
        body.get("task_timeout"),
        "task_timeout",
        None,
        1,
        TARGET_TIMEOUT_MAX_SEC,
    )
    if err:
        return None, (400, {"error": err})
    wait_flag = False
    if body.get("wait") is not None:
        wait_flag, err = parse_bool_flag(body.get("wait"), "wait")
        if err:
            return None, (400, {"error": err})
    wait_timeout, err = _parse_int_arg(
        body.get("timeout"),
        "timeout",
        wait_default,
        1,
        WAIT_MAX_SEC,
    )
    if err:
        return None, (400, {"error": err})

    used_ids = set()
    for item in raw_tasks:
        if not isinstance(item, dict):
            return None, (400, {"error": "each task must be an object"})
        raw_id = item.get("id")
        if raw_id is not None:
            if not isinstance(raw_id, str) or not raw_id.strip():
                return None, (400, {"error": "task id must be a non-empty string"})
            clean_id = raw_id.strip()
            if len(clean_id) > FANOUT_ID_MAX:
                return None, (400, {"error": "task id too long"})
            if clean_id in used_ids:
                return None, (400, {"error": "duplicate task id: %s" % clean_id})
            used_ids.add(clean_id)

    specs = []
    auto_seq = 1
    for item in raw_tasks:
        target = item.get("target")
        if not isinstance(target, str) or not target.strip():
            return None, (400, {"error": "task target required"})
        target = target.strip()
        text = item.get("text") if "text" in item and item.get("text") is not None else default_text
        if not isinstance(text, str) or text == "":
            return None, (400, {"error": "task text required"})
        raw_id = item.get("id")
        if raw_id is not None:
            branch_id = raw_id.strip()
        else:
            while ("t%d" % auto_seq) in used_ids:
                auto_seq += 1
            branch_id = "t%d" % auto_seq
            used_ids.add(branch_id)
            auto_seq += 1
        task_body = {"target": target, "text": text}
        folder = item.get("folder") if "folder" in item and item.get("folder") is not None else default_folder
        if folder is not None:
            if not isinstance(folder, str) or not folder:
                return None, (400, {"error": "folder must be a string"})
            task_body["folder"] = folder
        model = item.get("model") if "model" in item and item.get("model") is not None else default_model
        if model is not None:
            if not isinstance(model, str) or not model:
                return None, (400, {"error": "model must be a string"})
            task_body["model"] = model
        effort = item.get("effort") if "effort" in item and item.get("effort") is not None else default_effort
        if effort is not None:
            if not isinstance(effort, str) or not effort:
                return None, (400, {"error": "effort must be a string"})
            task_body["effort"] = effort
        report = item.get("report") if "report" in item and item.get("report") is not None else default_report
        if report is not None:
            report, err = parse_bool_flag(report, "report")
            if err:
                return None, (400, {"error": err})
            task_body["report"] = report
        item_timeout, err = _parse_strict_int(
            item.get("timeout"),
            "timeout",
            default_task_timeout,
            1,
            TARGET_TIMEOUT_MAX_SEC,
        )
        if err:
            return None, (400, {"error": err})
        specs.append(
            {
                "id": branch_id,
                "target": target,
                "body": task_body,
                "timeout": item_timeout,
            }
        )

    return {
        "run": explicit_run,
        "specs": specs,
        "max_concurrent": max_concurrent,
        "wait": wait_flag,
        "timeout": wait_timeout,
    }, None


def exec_start_batch(body, hop=False, wait_default=WAIT_DEFAULT_SEC):
    if STOPPING.is_set():
        return 503, {"error": "paihuo is stopping"}
    if DISPATCH_PAUSED.is_set():
        return 503, {"error": "dispatch paused", "code": "dispatch_paused"}
    parsed, refusal = _validate_batch_spec(body, wait_default)
    if refusal is not None:
        return refusal
    existing_runs = load_registry().get("runs") or {}
    with BATCH_RUNS_LOCK:
        _prune_batch_runs_locked()
        active = sum(1 for b in BATCH_RUNS.values() if not b.done.is_set())
        if active >= FANOUT_MAX_ACTIVE_BATCHES:
            return 429, {"error": "fanout concurrency limit"}
        run = parsed["run"]
        if run:
            if run in BATCH_RUNS or run in existing_runs:
                return 409, {"error": "run already exists"}
        else:
            run = "run-" + uuid.uuid4().hex[:12]
            while run in BATCH_RUNS or run in existing_runs:
                run = "run-" + uuid.uuid4().hex[:12]
        for spec in parsed["specs"]:
            spec["body"]["run"] = run
        batch = BatchRun(run, parsed["specs"], parsed["max_concurrent"], hop)
        BATCH_RUNS[run] = batch
    batch.start()
    if parsed["wait"]:
        return batch.wait(parsed["timeout"], summary=True)
    return 200, batch.initial_payload()


def exec_wait_sids(sids, timeout_s, hop=False, summary=True):
    if len(sids) > FANOUT_MAX_TASKS:
        return 400, {"error": "at most %d sids allowed" % FANOUT_MAX_TASKS}
    deduped = []
    seen = set()
    for raw in sids:
        if not isinstance(raw, str) or not raw.strip():
            return 400, {"error": "sids must contain non-empty strings"}
        clean = raw.strip()
        if clean not in seen:
            seen.add(clean)
            deduped.append(clean)
    if not deduped:
        return 400, {"error": "sids required"}

    reg_sessions = load_registry().get("sessions") or {}
    isolated = {}
    remote = []
    local_map = {}
    island = []

    for sid in deduped:
        try:
            route = session_route(sid, hop)
        except NodeError as exc:
            if exc.status == 400:
                raise
            reason = one_line(exc.payload.get("error") or "node is gone")
            isolated[sid] = {
                "sid": sid,
                "activity": "failed",
                "duration_sec": None,
                "process_exit_code": None,
                "error": reason,
                "result": normalize_result_line("FAIL " + reason),
            }
            continue
        if route is not None:
            remote.append(sid)
            continue
        problem = local_sid_error(sid)
        if problem is not None:
            p_status, p_payload = problem
            reason = one_line(p_payload.get("error") or "sid not found")
            isolated[sid] = {
                "sid": sid,
                "activity": "missing" if p_status == 404 else "failed",
                "duration_sec": None,
                "process_exit_code": None,
                "error": reason,
                "result": normalize_result_line("FAIL " + reason),
            }
            continue
        real_local = resolve_local_sid(sid)
        if real_local:
            local_map[sid] = real_local
        else:
            island.append(sid)

    began = time.monotonic()
    deadline = began + timeout_s
    last_seen = dict.fromkeys(island, began)
    island_active = list(island)
    island_asked = {}
    island_rows = {}
    local_rows = {}
    island_look_at = island_looked = began

    def poll_local():
        for sid, real in local_map.items():
            entry = registry_session(real)
            if entry is None:
                local_rows[sid] = {
                    "sid": sid,
                    "activity": "missing",
                    "duration_sec": None,
                    "process_exit_code": None,
                    "error": "sid not found",
                    "result": "FAIL sid not found",
                }
            else:
                local_rows[sid] = local_row(real, entry)

    def poll_island():
        nonlocal island_active, island_look_at, island_looked
        if not island_active:
            return
        asked = time.monotonic()
        found, refusal = own_run_rows(island_active, True, last_seen, began)
        now = time.monotonic()
        before, island_looked = island_looked, now
        island_look_at = now + WAIT_POLL_SEC
        if refusal:
            status, r_payload = refusal
            if status == 504 and island_look_at + (now - asked) > deadline:
                island_look_at = float("inf")  # It would take as long, so not once more.
            island_state = r_payload.get("island")
            if island_state == "not_running":
                reason = "island not running"
            elif island_state == "missing":
                reason = "island missing"
            else:
                reason = one_line(r_payload.get("error") or "sessions failed")
            stderr = clip(r_payload.get("stderr") or "")
            # The session may go on, so ask again, as with a node. But an Island
            # that is not there will not answer later either.
            over = not island_installed()
            for isl_sid in island_active:
                row = {
                    "sid": isl_sid,
                    "activity": "failed" if over else None,
                    "duration_sec": None,
                    "process_exit_code": None,
                    "error": reason,
                    "result": normalize_result_line("FAIL " + reason) if over else "",
                }
                if stderr:
                    row["stderr"] = stderr
                island_rows[isl_sid] = row
                last_seen[isl_sid] += now - before
            if over:
                island_active = []
            return
        for isl_sid in island_active:
            island_rows[isl_sid] = found[isl_sid]
            island_asked[isl_sid] = asked
        island_active = [
            isl_sid
            for isl_sid in island_active
            if island_rows[isl_sid].get("activity") not in RUN_DONE
        ]

    def current_row(sid):
        if sid in isolated:
            return isolated[sid]
        if sid in local_rows:
            return local_rows[sid]
        if sid in island_rows:
            return island_rows[sid]
        if watch is not None and sid in watch.rows:
            return watch.rows[sid]
        return {"sid": sid, "activity": None, "duration_sec": None, "process_exit_code": None}

    def is_terminal(sid):
        if sid in isolated:
            return True
        return current_row(sid).get("activity") in RUN_DONE

    poll_local()
    poll_island()
    watch = NodeWatch(remote, max(deadline, time.monotonic() + 1)) if remote else None
    try:
        while True:
            remaining = deadline - time.monotonic()
            if watch is not None and remaining <= 0 and not all(is_terminal(sid) for sid in deduped):
                watch.take_last_answers()
            all_done = all(is_terminal(sid) for sid in deduped)
            if remaining <= 0 or all_done:
                break
            next_island = island_look_at if island_active else deadline
            step = max(0.0, min(FANOUT_POLL_SEC, next_island - time.monotonic(), remaining))
            if watch is not None:
                watch.news.wait(step)
                watch.news.clear()
            else:
                ev = None
                for sid in local_map:
                    if not is_terminal(sid):
                        ev = live_done_event(local_map[sid])
                        if ev is not None:
                            break
                if ev is not None:
                    ev.wait(step)
                else:
                    time.sleep(step)
            poll_local()
            if island_active and time.monotonic() >= island_look_at:
                poll_island()
        merged = {sid: current_row(sid) for sid in deduped}
        all_done = all(is_terminal(sid) for sid in deduped)
    finally:
        if watch is not None:
            watch.closed = True

    if summary:
        until = time.monotonic() + FANOUT_FETCH_SEC  # For all of them together.
        done_remote = {
            sid: watch.asked[sid]
            for sid in remote
            if merged[sid].get("activity") in WAIT_DONE
        }
        for sid, found in fetch_node_results(done_remote, until).items():
            merged[sid] = dict(merged[sid], **found)
        for isl_sid in [s for s in island if not merged[s].get("error")]:
            if merged[isl_sid].get("activity") in WAIT_DONE:
                found = fetch_result(isl_sid, until, island_asked[isl_sid])
                merged[isl_sid] = dict(merged[isl_sid], **found)

    out_rows = []
    for sid in deduped:
        raw = merged[sid]
        reg_entry = reg_sessions.get(sid) or reg_sessions.get(local_map.get(sid))
        target = raw.get("target") or raw.get("agent")
        if not target and isinstance(reg_entry, dict):
            target = reg_entry.get("target")
        row = {
            "sid": raw.get("sid") or sid,
            "activity": raw.get("activity"),
            "duration_sec": raw.get("duration_sec"),
            "process_exit_code": raw.get("process_exit_code"),
        }
        if target:
            row["target"] = target
        if attention_nonempty(raw.get("attention")):
            row["attention"] = raw["attention"]
        if raw.get("error"):
            row["error"] = raw["error"]
        if raw.get("stderr"):
            row["stderr"] = raw["stderr"]
        if summary:
            row["result"] = normalize_result_line(raw.get("result"))
            row["status"] = classify_branch_status(
                row["activity"],
                row["result"],
                row.get("error") or "",
                timed_out=False,
            )
        out_rows.append(row)

    payload = {"sessions": out_rows, "timed_out": not all_done}
    if summary:
        counts = build_fanin_counts(out_rows)
        payload["counts"] = counts
        payload["summary"] = format_fanin_summary(out_rows, counts)
    return 200, payload


def exec_wait_run_summary(run, timeout_s, hop=False):
    sids = run_sids(run)
    if not sids:
        return 404, {"error": "run not found"}
    status, payload = exec_wait_sids(sids, timeout_s, hop=hop, summary=True)
    if status == 200:
        payload = dict(payload, run=run)
    return status, payload


def exec_show_extract_result(sid):
    local_sid = resolve_local_sid(sid)
    if local_sid:
        entry = registry_session(local_sid) or {}
        # The last line of a command that still runs may be half written.
        # Asked first: if it ends in between, `state` is the finished one.
        unfinished = is_cli_entry(entry) and live_state(local_sid) is not None
        state = local_state(local_sid, entry)
        found = state["result"]
        if state["activity"] == "processing" and not unfinished:
            found = extract_result_from_text(read_acp_log(local_sid))
        payload = {
            "exit_code": 0,
            "found": found is not None,
            "result": found if found is not None else "",
            "stderr": "",
            **details(state),
        }
        files = ended_entry(local_sid, entry).get("files")
        if isinstance(files, list) and files and state["activity"] != "processing":
            clean_files = [p for p in files if isinstance(p, str) and p]
            if clean_files:
                payload["files"] = clean_files
        return 200, payload
    problem = local_sid_error(sid)
    if problem is not None:
        return problem
    code, stdout, stderr, timed_out = run_island(
        ["show", sid, "--limit", str(SHOW_EXTRACT_LIMIT)],
        clip_output=False,
    )
    closed = island_closed() if code != 0 else {}
    if timed_out:
        return 504, {
            "exit_code": code,
            "stdout": "",
            "stderr": stderr,
            "error": "timeout",
            "found": False,
            "result": "",
            **details({}),
            **closed,
        }
    found = None
    if code == 0:
        try:
            found = extract_result_from_show(stdout)
        except (ValueError, json.JSONDecodeError, TypeError, KeyError):
            # Not the same as a turn without a conclusion.
            code, stderr = 1, stderr or "failed to parse show"
    return 200, {
        "exit_code": code,
        "found": found is not None,
        "result": found if found is not None else "",
        "stderr": clip(stderr),
        **details({}),
        **closed,
    }


def exec_show_response(sid, limit, offset):
    numbers = details(lookup_local_session_row(sid) or {})
    local_stdout = local_show_stdout(
        sid, SHOW_DEFAULT_LIMIT if limit is None else limit, offset
    )
    if local_stdout is not None:
        return 200, {"exit_code": 0, "stdout": local_stdout, "stderr": "", **numbers}
    problem = local_sid_error(sid)
    if problem is not None:
        return problem
    if offset and limit is None:
        limit = SHOW_DEFAULT_LIMIT
    args = ["show", sid]
    if limit is not None:
        args.extend(["--limit", str(limit + offset)])
    code, stdout, stderr, timed_out = run_island(args, clip_output=False)
    payload = dict(clipped_payload(code, stdout, stderr), **numbers)
    if code != 0:
        payload.update(island_closed())
    if timed_out:
        payload["error"] = "timeout"
        return 504, payload
    try:
        data = json.loads(stdout)
        if isinstance(data, dict) and code == 0:
            if limit is not None and isinstance(data.get("items"), list):
                data["items"] = slice_items(data["items"], limit, offset)
            payload = {
                "exit_code": code,
                "stdout": fit_show_json(data),
                "stderr": clip(stderr),
                **numbers,
            }
    except ValueError:
        pass
    return 200, payload


def exec_show(sid, limit=None, offset=0, extract="", hop=False):
    if not isinstance(sid, str) or not sid.strip():
        return 400, {"error": "sid required"}
    sid = sid.strip()
    answer = show_on_node(sid, hop, limit, offset, extract)
    if answer:
        return answer
    if extract:
        if extract != "result":
            return 400, {"error": "extract must be result"}
        return exec_show_extract_result(sid)
    return exec_show_response(sid, limit, offset)


def exec_island(args, timeout=TIMEOUT_SEC):
    code, stdout, stderr, timed_out = run_island(
        args, timeout=timeout, clip_output=False
    )
    payload = clipped_payload(code, stdout, stderr)
    if code != 0:
        payload.update(island_closed())
    if timed_out:
        payload["error"] = "timeout"
        return 504, payload
    return 200, payload


def exec_send(body, hop=False):
    sid = body.get("sid")
    text = body.get("text")
    if not isinstance(sid, str) or not sid.strip():
        return 400, {"error": "sid required"}
    if not isinstance(text, str) or text == "":
        return 400, {"error": "text required"}
    model = body.get("model")
    effort = body.get("effort")
    if model is not None and (not isinstance(model, str) or not model):
        return 400, {"error": "model must be a string"}
    if effort is not None and (not isinstance(effort, str) or not effort):
        return 400, {"error": "effort must be a string"}
    sid = sid.strip()
    fields = {key: body[key] for key in ("text", "steer", "model", "effort") if key in body}
    answer = post_to_node("/send", sid, hop, fields, NODE_MAY_RUN)
    if answer:
        return answer
    for send in (acp_send, cli_send, remote_send, grokbot_send, gemini_send, doubao_send):
        if send is gemini_send:
            reply = send(sid, text, model=model, effort=effort)
        else:
            reply = send(sid, text)
        if reply is not None:
            return reply
    # Not before: the clean-up may just have removed the session.
    problem = local_sid_error(sid)
    if problem is not None:
        return problem
    args = ["send", sid, text]
    steer = truthy(body.get("steer"))
    if steer:
        args.append("--steer")
    return send_elsewhere(sid, lambda: exec_island(args), steer)


def exec_stop(body, hop=False):
    sid = body.get("sid")
    if not isinstance(sid, str) or not sid.strip():
        return 400, {"error": "sid required"}
    sid = sid.strip()
    answer = post_to_node("/stop", sid, hop)
    if answer:
        return answer
    problem = local_sid_error(sid)
    if problem is not None:
        return problem
    for stop in (acp_stop, cli_stop, remote_stop, grokbot_stop, gemini_stop, doubao_stop):
        reply = stop(sid)
        if reply is not None:
            return reply
    return exec_island(["stop", sid])


def exec_archive(body, hop=False):
    sid = body.get("sid")
    if not isinstance(sid, str) or not sid.strip():
        return 400, {"error": "sid required"}
    sid = sid.strip()
    answer = post_to_node("/archive", sid, hop) or local_sid_error(sid)
    return answer or archive_local(sid) or exec_island(["archive", sid])


def exec_open(body, hop=False):
    sid = body.get("sid")
    if not isinstance(sid, str) or not sid.strip():
        return 400, {"error": "sid required"}
    sid = sid.strip()
    answer = post_to_node("/open", sid, hop)
    if answer and answer[0] == 404 and answer[1].get("error") == "not found":
        # That is about the route. Without the session it would be "sid not found".
        return 404, dict(answer[1], error="node has no /open: update paihuo there")
    answer = answer or local_sid_error(sid) or cli_open(sid)
    return answer or (400, {"error": "only cli sessions can open"})


def exec_resume(command, body, hop=False):
    """`command` is resume or restart. Only Island can do that."""
    sid = body.get("sid")
    if not isinstance(sid, str) or not sid.strip():
        return 400, {"error": "sid required"}
    sid = sid.strip()
    answer = post_to_node("/" + command, sid, hop) or local_sid_error(sid)
    if answer:
        return answer
    for kind, resolve in (
        ("acp", resolve_acp_sid),
        ("cli", resolve_cli_sid),
        ("a2a", resolve_a2a_sid),
        ("grokbot", resolve_grokbot_sid),
        ("gemini", resolve_gemini_sid),
        ("doubao", resolve_doubao_sid),
    ):
        if resolve(sid):
            return 400, {"error": kind + " session cannot resume or restart"}
    return exec_island([command, sid])


def exec_earlier(limit):
    limit, err = _parse_int_arg(limit, "limit", EARLIER_DEFAULT, 1, EARLIER_MAX)
    if err:
        return 400, {"error": err}
    return exec_island(["earlier", "--limit", str(limit)])


def exec_find(query, timeout):
    if not isinstance(query, str) or not query.strip():
        return 400, {"error": "q required"}
    timeout_s, err = _parse_int_arg(
        timeout, "timeout", FIND_DEFAULT_SEC, 1, WAIT_MAX_SEC
    )
    if err:
        return 400, {"error": err}
    args = ["find", query, "--timeout", str(timeout_s)]
    return exec_island(args, timeout=max(TIMEOUT_SEC, timeout_s + 5))


def exec_tasks(pending):
    return exec_island(["tasks"] + (["--pending"] if truthy(pending) else []))


def exec_inbox(limit):
    number, err = _parse_int_arg(limit, "limit", None, 0)
    if err:
        return 400, {"error": err}
    # Without a maximum of our own, Island gets the number as it was written.
    args = [] if number is None else ["--limit", str(limit).strip()]
    return exec_island(["inbox"] + args)


def _mcp_error(req_id, code, message, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _mcp_result(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _unwrapped(payload):
    """The JSON object in `stdout`, together with the fields next to it."""
    data = parse_json(payload.get("stdout"), strict=True)
    if not isinstance(data, dict):
        return payload
    rest = {k: v for k, v in payload.items() if k not in ("exit_code", "stdout")}
    if not rest.get("stderr"):
        rest.pop("stderr", None)
    return dict(data, **rest)


def _mcp_tool_result(status, payload, unwrap_stdout=False, check_exit=True):
    is_error = status >= 400
    if check_exit and (payload.get("error") or payload.get("exit_code")):
        is_error = True
    out = _unwrapped(payload) if unwrap_stdout and not is_error else payload
    text = json.dumps(out, ensure_ascii=False)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def _mcp_call_tool(name, arguments, hop):
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return None, (-32602, "arguments must be an object")

    if name in ("targets", "sessions", "pending"):
        lists = {
            "targets": exec_targets,
            "sessions": exec_sessions,
            "pending": exec_pending,
        }
        status, payload = lists[name](hop)
        # The exit code is that of Island; our own rows are there anyway.
        result = _mcp_tool_result(
            status, payload, unwrap_stdout=True, check_exit=False
        )
        return result, None

    if name == "start":
        if "tasks" in arguments:
            status, payload = exec_start_batch(
                arguments, hop, wait_default=MCP_WAIT_DEFAULT_SEC
            )
        else:
            status, payload = exec_start(arguments, hop)
        return _mcp_tool_result(status, payload, unwrap_stdout=False), None

    if name == "wait":
        sid_raw = arguments.get("sid")
        run_raw = arguments.get("run")
        sids_raw = arguments.get("sids")
        summary_raw = arguments.get("summary")
        if sid_raw is not None and not isinstance(sid_raw, str):
            return _mcp_tool_result(400, {"error": "sid must be a string"}), None
        if run_raw is not None and not isinstance(run_raw, str):
            return _mcp_tool_result(400, {"error": "run must be a string"}), None
        sid = sid_raw.strip() if isinstance(sid_raw, str) else ""
        run = run_raw.strip() if isinstance(run_raw, str) else ""
        sids = None
        if sids_raw is not None:
            if not isinstance(sids_raw, list) or not sids_raw:
                return (
                    _mcp_tool_result(400, {"error": "sids must be a non-empty list"}),
                    None,
                )
            if not all(isinstance(item, str) and item.strip() for item in sids_raw):
                return (
                    _mcp_tool_result(
                        400, {"error": "sids must contain non-empty strings"}
                    ),
                    None,
                )
            sids = [item.strip() for item in sids_raw]
        selectors = sum(1 for val in (sid, sids, run) if val)
        if selectors == 0:
            return _mcp_tool_result(400, {"error": "sid or run required"}), None
        if selectors > 1:
            return (
                _mcp_tool_result(
                    400, {"error": "provide sid, sids, or run, not multiple"}
                ),
                None,
            )
        summary_opt = None
        if summary_raw is not None:
            summary_opt, err = parse_bool_flag(summary_raw, "summary")
            if err:
                return _mcp_tool_result(400, {"error": err}), None
        timeout_s, err = _parse_int_arg(
            arguments.get("timeout"), "timeout", MCP_WAIT_DEFAULT_SEC, 1, WAIT_MAX_SEC
        )
        if err:
            return _mcp_tool_result(400, {"error": err}), None
        if sids is not None:
            status, payload = exec_wait_sids(
                sids, timeout_s, hop, summary=(summary_opt is not False)
            )
        elif run:
            if get_batch_run(run) is not None:
                status, payload = exec_wait_batch(
                    run, timeout_s, summary=(summary_opt is not False), hop=hop
                )
            elif summary_opt is True:
                status, payload = exec_wait_run_summary(run, timeout_s, hop)
            else:
                status, payload = exec_wait_run(run, timeout_s, hop)
        else:
            status, payload = exec_wait_sid(sid, timeout_s, hop)
        return _mcp_tool_result(status, payload, unwrap_stdout=False), None

    if name == "show":
        sid = arguments.get("sid")
        if not isinstance(sid, str) or not sid.strip():
            return _mcp_tool_result(400, {"error": "sid required"}), None
        extract_raw = arguments.get("extract")
        extract = ""
        limit, err = _parse_int_arg(arguments.get("limit"), "limit", None, 0)
        if err:
            return _mcp_tool_result(400, {"error": err}), None
        offset, err = _parse_int_arg(arguments.get("offset"), "offset", 0, 0)
        if err:
            return _mcp_tool_result(400, {"error": err}), None
        if extract_raw is not None:
            if not isinstance(extract_raw, str):
                return _mcp_tool_result(400, {"error": "extract must be result"}), None
            extract = extract_raw.strip()
        status, payload = exec_show(sid, limit, offset, extract, hop)
        return _mcp_tool_result(status, payload, unwrap_stdout=(not extract)), None

    if name == "send":
        status, payload = exec_send(arguments, hop)
        return _mcp_tool_result(status, payload), None

    if name == "stop":
        status, payload = exec_stop(arguments, hop)
        return _mcp_tool_result(status, payload), None

    if name == "archive":
        answer = exec_archive(arguments, hop)
    elif name == "open":
        answer = exec_open(arguments, hop)
    elif name in ("resume", "restart"):
        answer = exec_resume(name, arguments, hop)
    elif name == "usage":
        answer = exec_island(["usage"])
    elif name == "earlier":
        answer = exec_earlier(arguments.get("limit"))
    elif name == "find":
        answer = exec_find(arguments.get("q"), arguments.get("timeout"))
    elif name == "tasks":
        answer = exec_tasks(arguments.get("pending"))
    elif name == "inbox":
        answer = exec_inbox(arguments.get("limit"))
    elif name == "health":
        answer = 200, health_payload()
    else:
        return None, (-32602, "Unknown tool: %s" % name)
    return _mcp_tool_result(*answer, unwrap_stdout=True), None


def handle_mcp_message(msg, hop=False):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _mcp_error(None, -32600, "Invalid Request")
    has_id = "id" in msg
    req_id = msg.get("id")
    method = msg.get("method")
    if "method" not in msg and ("result" in msg or "error" in msg):
        return None  # A response, although we never ask the client anything.
    if not isinstance(method, str):
        return _mcp_error(req_id if has_id else None, -32600, "Invalid Request")
    params = msg.get("params")
    if params is None:
        params = {}

    if not has_id:
        return None

    if method == "initialize":
        client_ver = (
            params.get("protocolVersion") if isinstance(params, dict) else None
        )
        protocol_ver = (
            client_ver
            if isinstance(client_ver, str) and client_ver in MCP_SUPPORTED_VERSIONS
            else MCP_DEFAULT_VERSION
        )
        return _mcp_result(
            req_id,
            {
                "protocolVersion": protocol_ver,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": MCP_SERVER_INFO,
            },
        )

    if method == "ping":
        return _mcp_result(req_id, {})

    if method == "tools/list":
        return _mcp_result(req_id, {"tools": MCP_TOOLS})

    if method == "tools/call":
        if not isinstance(params, dict):
            return _mcp_error(req_id, -32602, "Invalid params")
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            return _mcp_error(req_id, -32602, "Tool name required")
        try:
            result, err = _mcp_call_tool(tool_name, params.get("arguments"), hop)
        except NodeError as exc:
            result, err = _mcp_tool_result(exc.status, exc.payload), None
        if err is not None:
            return _mcp_error(req_id, err[0], err[1])
        return _mcp_result(req_id, result)

    return _mcp_error(req_id, -32601, "Method not found: %s" % method)


def answer_mcp_message(msg, hop=False):
    """handle_mcp_message(), but an unexpected error becomes an answer too."""
    try:
        return handle_mcp_message(msg, hop)
    except Exception:
        sys.stderr.write(traceback.format_exc())
        return _mcp_error(msg.get("id"), -32603, "Internal error")


def ask_island_health():
    """Island's state and number of targets, by the same rules as /targets."""
    # Anyone can call this again and again, so a timeout must leave nothing behind.
    code, stdout, _stderr, _timed_out = run_island(
        ["start", "--list"],
        timeout=HEALTH_ISLAND_SEC,
        clip_output=False,
        own_group=True,
    )
    if code == 0:
        try:
            data = json.loads(simplify_targets_stdout(stdout))
            return "ok", len(data["targets"])
        except (ValueError, TypeError, RecursionError):
            pass
    return island_closed().get("island", "error"), None


def island_health():
    """The last answer of ask_island_health(), renewed when it gets old.

    /health needs no key, so its callers must not start a process each. One of
    them asks Island. The others get the last answer, or wait for the new one
    if there is none or it is too old to be of use. If the app was closed, it may
    be opened at any moment; to look at that is quick, even if Island hangs.
    """
    global ISLAND_HEALTH, ISLAND_LOOKED
    if not island_installed():
        return "missing", None
    when, answer = ISLAND_HEALTH
    too_old = time.monotonic() - when >= HEALTH_OLD_SEC
    if not HEALTH_LOCK.acquire(blocking=too_old):
        return answer
    try:
        when, answer = ISLAND_HEALTH
        now = time.monotonic()
        renew = now - when >= HEALTH_CACHE_SEC
        look = now - ISLAND_LOOKED >= HEALTH_LOOK_SEC
        if (renew or look) and answer == ("not_running", None):
            ISLAND_LOOKED = now
            renew = renew or not island_closed()
        if renew:
            answer = ask_island_health()
            when = time.monotonic()
            if answer[0] == "error" and when - ISLAND_LOOKED < HEALTH_CACHE_SEC:
                # The app was just opened and may need a moment: ask again soon.
                when -= HEALTH_CACHE_SEC - HEALTH_LOOK_SEC
            ISLAND_HEALTH = (when, answer)
        return answer
    finally:
        HEALTH_LOCK.release()


def count_targets(path, load):
    try:
        # load() would create a missing file; without a key nothing is written.
        return len(load()) if os.path.exists(path) else 0
    except (OSError, ValueError, RecursionError):
        return 0  # A bad targets file must not make paihuo look dead.


def health_payload():
    """Counts only: anyone who reaches the port can read this."""
    state, count = island_health()
    exp_statuses = probe_experimental_statuses()
    hint = {"hint": ISLAND_HINT} if state == "not_running" else {}
    return {
        "status": "ok",
        "version": VERSION,
        "targets": {
            "island": count,
            "acp": count_targets(ACP_TARGETS_PATH, load_acp_targets),
            "cli": count_targets(CLI_TARGETS_PATH, load_cli_targets),
            "a2a": count_targets(A2A_TARGETS_PATH, load_a2a_targets),
            "grokbot": int(exp_statuses.get("grokbot", ("absent", ""))[0] == "ok"),
            "gemini": int(exp_statuses.get("gemini", ("absent", ""))[0] == "ok"),
            "doubao": int(exp_statuses.get("doubao", ("absent", ""))[0] == "ok"),
            "plugins": count_targets(PLUGINS_PATH, plugin_target_rows),
            "nodes": count_targets(NODES_PATH, load_nodes),
        },
        "island": state,
        "paused": DISPATCH_PAUSED.is_set(),
        **hint,
    }


# A2A server (https://a2a-protocol.org): every acp: and cli: target has an Agent
# Card and a JSON-RPC endpoint under /a2a/<target>/. One turn is one task. Both
# versions in use are spoken; the name of the method tells them apart.
A2A_CALL_ENDS = ("", "/")
A2A_CARD_ENDS = ("", "/", "/.well-known/agent-card.json", "/.well-known/agent.json")
A2A_NO_TARGET = "unknown A2A target: use /a2a/acp:<name>/ or /a2a/cli:<name>/"
A2A_VERSION = re.compile(r"(?:0\.3|1\.[0-9]+)(?:\.[0-9]+)?")
A2A_CONTEXT = re.compile(r"[!-~]{1,256}")
HOST_HEADER = re.compile(r"(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+)(?::[0-9]{1,5})?")
CHUNK_HEAD = re.compile(rb"([0-9A-Fa-f]{1,16})[ \t]*(?:;[^\r\n]*)?\r\n")
CHUNK_LINE_MAX = 4096
A2A_DROP_MAX = 10_000_000
A2A_TEXT_MAX = 100_000
A2A_REASON_MAX = 300
A2A_PAGE_DEFAULT = 50
A2A_PAGE_MAX = 100
A2A_KEEP_ALIVE_SEC = 2
A2A_SETTLE_SEC = 2
A2A_LAST_ANSWER_SEC = 2
A2A_STARTING = set()  # (target, contextId) of each message that is being started
A2A_STARTING_LOCK = threading.Lock()
A2A_CALLS = set()  # the threads that still owe a client its answer
A2A_NO_MEMORY = "new session: the agent does not remember the earlier tasks"
A2A_NO_TEXT = "The agent finished without any text."
A2A_CANCELED = "The task was canceled."
A2A_STATES = (
    "submitted",
    "working",
    "input_required",
    "auth_required",
    "completed",
    "failed",
    "canceled",
    "rejected",
)
A2A_CODES = {
    "PARSE_ERROR": -32700,
    "INVALID_REQUEST": -32600,
    "METHOD_NOT_FOUND": -32601,
    "INVALID_PARAMS": -32602,
    "INTERNAL_ERROR": -32603,
    "TASK_NOT_FOUND": -32001,
    "TASK_NOT_CANCELABLE": -32002,
    "PUSH_NOTIFICATION_NOT_SUPPORTED": -32003,
    "UNSUPPORTED_OPERATION": -32004,
    "CONTENT_TYPE_NOT_SUPPORTED": -32005,
    "EXTENDED_AGENT_CARD_NOT_CONFIGURED": -32007,
    "VERSION_NOT_SUPPORTED": -32009,
}
A2A_JSON_NAMES = {
    str: "string",
    bool: "boolean",
    int: "integer",
    dict: "object",
    list: "array",
}


class A2aError(Exception):
    """A refusal that goes back to the client as a JSON-RPC error."""

    def __init__(self, reason, message, violation=None):
        Exception.__init__(self, message)
        self.reason = reason
        self.violation = violation

    def payload(self):
        code = A2A_CODES[self.reason]
        error = {"code": code, "message": str(self)}
        detail = None
        if self.violation:
            detail = {
                "@type": "type.googleapis.com/google.rpc.BadRequest",
                "fieldViolations": [self.violation],
            }
        elif code > -32100:  # One of A2A's own.
            detail = {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": self.reason,
                "domain": "a2a-protocol.org",
            }
        return dict(error, data=[detail]) if detail else error


def a2a_invalid(field, problem):
    message = "Invalid params: %s %s" % (field, problem)
    return A2aError(
        "INVALID_PARAMS", message, {"field": field, "description": problem}
    )


def a2a_get(data, path, kind, needed=False):
    """The field at the end of `path`, or None if it is missing or null."""
    value = data.get(path.rpartition(".")[2])
    if value is None and not needed:
        return None
    if type(value) is not kind or (needed and not value):
        name = ("non-empty JSON " if needed else "JSON ") + A2A_JSON_NAMES[kind]
        raise a2a_invalid(path, "must be a " + name)
    return value


def a2a_target(path, ends):
    """The configured target that /a2a/<target><end> names, or None."""
    start, _slash, rest = path.partition("/a2a/")
    name, slash, end = rest.partition("/")
    target = unquote(name)
    kind, _colon, name = target.partition(":")
    config, find = {
        "acp": (ACP_TARGETS_PATH, find_acp_target),
        "cli": (CLI_TARGETS_PATH, find_cli_target),
    }.get(kind, ("", None))
    if start or slash + end not in ends or find is None:
        return None
    # find() would create a missing file; without a key nothing is written.
    if not os.path.exists(config) or find(name) is None:
        return None
    return target


def a2a_card(target, origin):
    """The Agent Card. Anyone may read it, so it says nothing about the config.

    It holds the fields of 1.0 and of 0.3; their names do not collide.
    """
    url = "%s/a2a/%s/" % (origin, quote(target, safe=":"))
    memory = "Use the same contextId to continue the conversation."
    if target.startswith("cli:") and "resume" not in cli_target_of({"target": target}):
        memory = "Every message starts a new run without memory of earlier ones."
    return {
        "name": "paihuo " + target,
        "description": "Runs a task with the local agent %s through paihuo. "
        "Text in, text out. A task can take several minutes." % target,
        "version": VERSION,
        "supportedInterfaces": [
            {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": version}
            for version in ("1.0", "0.3")
        ],
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "extendedAgentCard": False,
        },
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [
            {
                "id": "run-task",
                "name": "Run a task",
                "description": "Send the task as text. " + memory,
                "tags": ["agent", "task"],
            }
        ],
        "securitySchemes": {
            "bearer": {
                "httpAuthSecurityScheme": {"scheme": "Bearer"},
                "type": "http",
                "scheme": "bearer",
            }
        },
        "securityRequirements": [{"schemes": {"bearer": {"list": []}}}],
        "url": url,
        "preferredTransport": "JSONRPC",
        "protocolVersion": "0.3.0",
        "security": [{"bearer": []}],
    }


def a2a_turns(entry):
    """What became of each turn, oldest first; empty if A2A did not start it."""
    inbound = entry.get("inbound") if isinstance(entry, dict) else None
    return inbound["turns"] if inbound else []


def a2a_task_id(sid, number):
    return sid if number == 1 else "%s.%d" % (sid, number)


def a2a_log_names(sid, entry):
    """Names of the logs that keep_a2a_log() may have set aside."""
    return ["%s.%d" % (sid, n + 1) for n in range(len(a2a_turns(entry)))]


def keep_a2a_log(sid):
    """Set the log of the last turn aside before the next one empties it."""
    for name in a2a_log_names(sid, registry_session(sid))[-1:]:
        # It is there already if the next turn could not be recorded.
        if os.path.exists(acp_log_path(sid)) and not os.path.exists(acp_log_path(name)):
            os.replace(acp_log_path(sid), acp_log_path(name))


def a2a_text(sid, number, entry):
    """What the agent wrote in one turn, without the JSON around it."""
    turns, kept = a2a_turns(entry), a2a_log_names(sid, entry)[number - 1]
    # What comes later, from a child left behind for example, is not part of it.
    size = turns[number - 1].get("size", -1)
    # In this order: the next turn may move the log in between.
    text = read_acp_log(sid, size) if number == len(turns) else ""
    if os.path.exists(acp_log_path(kept)):
        text = read_acp_log(kept, size)
    # As it was then: the entry has that of the latest turn.
    extract = turns[number - 1].get("extract", entry.get("extract"))
    kind, path = parse_cli_extract(extract)
    if kind == "json-field":
        try:
            target = {"extract_kind": kind, "extract_path": path}
            text = extract_cli_conclusion(text, target) or text
        except RecursionError:
            pass
    return text.strip()


def a2a_state(sid, entry):
    """The state of the turn that this entry has just recorded."""
    activity, result = entry.get("activity"), str(entry.get("result") or "")
    cli = is_cli_entry(entry)
    if activity == "processing":
        return "working"
    if activity == "failed":
        return "failed"
    # An ACP turn that comes to its own end is "waiting_for_input".
    if result == FAIL_STOPPED or (activity == "done" and not cli):
        return "canceled"
    if cli and result.startswith("FAIL"):
        # A command may well succeed and still end with a line like "FAIL: 0".
        try:
            text = a2a_text(sid, len(a2a_turns(entry)), entry)
            result = extract_result_from_text(text) or ""
        except OSError:
            result = ""
    return "failed" if result.startswith("FAIL") else "completed"


def track_a2a_turn(sid, entry):
    """Note that a turn has begun or ended, if the session comes from A2A.

    Its state is settled now: later an idle session becomes "done" too. A task
    that is over never changes again.
    """
    if not entry.get("inbound"):
        return
    turns = a2a_turns(entry)
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    turn = {
        "state": a2a_state(sid, entry),
        "result": str(entry.get("result") or ""),
        "changed": now.replace("+00:00", "Z"),
    }
    if turn["state"] == "working":
        turns.append(turn)
    elif turns[-1]["state"] == "working":
        turns[-1] = dict(turn, size=log_size(sid), extract=entry.get("extract"))


def a2a_sessions(target):
    """(sid, entry) of the sessions A2A started for a target, newest first."""
    sessions = load_registry()["sessions"].items()
    rows = [(sid, e) for sid, e in sessions if a2a_turns(e) and e["target"] == target]
    return rows[::-1]


def find_a2a_task(target, task_id):
    """(sid, number of the turn, registry entry) of a task of this target."""
    sid = task_id.partition(".")[0]
    entry = registry_session(sid) or {}
    if entry.get("target") == target:
        for number in range(1, len(a2a_turns(entry)) + 1):
            if task_id == a2a_task_id(sid, number):
                return sid, number, entry
    raise A2aError("TASK_NOT_FOUND", "Task not found")


def a2a_parts(text, old):
    return [{"kind": "text", "text": text} if old else {"text": text}]


def a2a_task(sid, number, entry, old=False, full=True):
    """The Task object, in the format of 0.3 if `old`; without texts unless `full`.

    A task that failed has no artifact: a client shows the first text it finds,
    and half an answer would hide the reason.
    """
    turn, context = a2a_turns(entry)[number - 1], entry["inbound"]["context"]
    task_id, state = a2a_task_id(sid, number), turn["state"]
    text = a2a_text(sid, number, entry) if full and state != "working" else ""
    cut = len(text) - A2A_TEXT_MAX
    if cut > 0:
        text = "[paihuo: the first %d characters were cut]\n%s" % (cut, text[cut:])
    status = {
        "state": state if old else "TASK_STATE_" + state.upper(),
        "timestamp": turn["changed"],
    }
    task = {"id": task_id, "contextId": context, "status": status}
    note = ""
    if state in ("failed", "canceled"):
        reason = A2A_CANCELED if state == "canceled" else turn["result"]
        note = reason + "\n\n" + text if text else reason
    elif state == "completed" and text:
        output = {"artifactId": "output", "name": "output"}
        task["artifacts"] = [dict(output, parts=a2a_parts(text, old))]
    elif state == "completed" and full:
        note = A2A_NO_TEXT
    if note:
        status["message"] = {
            "messageId": task_id + "-status",
            "taskId": task_id,
            "contextId": context,
            "role": "agent" if old else "ROLE_AGENT",
            "parts": a2a_parts(note, old),
        }
    own = {"sid": sid, "result": turn["result"]}
    if number == 1 and entry["inbound"].get("note"):
        own["note"] = entry["inbound"]["note"]
    task["metadata"] = {"paihuo": own}
    if old:
        task["kind"] = "task"
        if note:
            status["message"]["kind"] = "message"
    return task


def a2a_check_history(data, path):
    """paihuo keeps no prompts, so it never has a history to return."""
    if (a2a_get(data, path, int) or 0) < 0:
        raise a2a_invalid(path, "must not be negative")


def a2a_prompt(message):
    """The text of a message; paihuo can pass nothing else on."""
    texts = []
    for part in a2a_get(message, "message.parts", list, needed=True):
        kinds = ("text", "raw", "url", "data", "file")
        kinds = [k for k in kinds if isinstance(part, dict) and part.get(k) is not None]
        if len(kinds) != 1:
            raise a2a_invalid("message.parts", "must hold objects with one content each")
        if kinds != ["text"]:
            raise A2aError("CONTENT_TYPE_NOT_SUPPORTED", "Only text parts are supported")
        texts.append(a2a_get(part, "message.parts.text", str))
    text = clean_text("\n".join(texts))
    if not text.strip():
        raise a2a_invalid("message.parts", "must hold some text")
    return text


def a2a_context(target, message):
    """The contextId of a message. A new one if it has none."""
    context = a2a_get(message, "message.contextId", str)
    task_id = a2a_get(message, "message.taskId", str)
    if context and not A2A_CONTEXT.fullmatch(context):
        raise a2a_invalid(
            "message.contextId", "must be 1 to 256 ASCII characters without spaces"
        )
    if not task_id:
        return context or str(uuid.uuid4())
    _sid, number, entry = find_a2a_task(target, task_id)
    known = entry["inbound"]["context"]
    if context and context != known:
        raise a2a_invalid("message.contextId", "is not the context of this task")
    # Only a task that asks for input takes messages, and none here does.
    if a2a_turns(entry)[number - 1]["state"] == "working":
        raise A2aError("UNSUPPORTED_OPERATION", "The task is still running")
    raise A2aError(
        "UNSUPPORTED_OPERATION",
        "The task is finished; send without taskId to continue context " + known,
    )


def a2a_dispatch(target, context, text, run, folder):
    """Start the next turn of a conversation and return the id of its task."""
    key = (target, context)
    with A2A_STARTING_LOCK:
        if key in A2A_STARTING:
            problem = "Another message in this context is being started"
            raise A2aError("UNSUPPORTED_OPERATION", problem)
        A2A_STARTING.add(key)
    try:
        for sid, entry in a2a_sessions(target):
            if entry["inbound"]["context"] == context:
                return a2a_continue(sid, entry, text) or a2a_start(
                    target, {"context": context, "note": A2A_NO_MEMORY}, text, run, folder
                )
        return a2a_start(target, {"context": context}, text, run, folder)
    finally:
        A2A_STARTING.discard(key)


def a2a_continue(sid, entry, text):
    """Give a session its next turn. None if it is over."""
    status, payload, number = 409, None, 0
    if a2a_turns(entry)[-1]["state"] != "working":
        # The end of a turn is on record a moment before the next one may begin.
        a2a_wait(sid, A2A_SETTLE_SEC)
        turn = acp_next_turn(sid, text) or cli_next_turn(sid, text)
        status, payload, number = turn or (410, None, 0)
    if status in (429, 502, 503):
        # In a new session instead, the agent would have forgotten everything.
        raise a2a_failure(payload)
    if status == 409:
        # A native /send may have started another turn since `entry` was read.
        turns = a2a_turns(registry_session(sid))
        running = a2a_task_id(sid, len(turns))
        problem = "A task is still running in this context: " + running
        if payload and turns[-1]["state"] != "working":
            problem = payload["error"]  # That task is over: something else is in the way.
        raise A2aError("UNSUPPORTED_OPERATION", problem)
    return a2a_task_id(sid, number) if status == 200 else None


def a2a_start(target, inbound, text, run, folder):
    if DISPATCH_PAUSED.is_set():
        raise a2a_failure({"error": "dispatch paused"})
    start = start_acp_session if target.startswith("acp:") else start_cli_session
    status, payload = start(target[4:], text, run, folder, dict(inbound, turns=[]))
    if status == 200:
        return payload["sid"]
    name, _space, problem = payload["error"].partition(" ")
    if name == "folder":
        raise a2a_invalid("metadata.paihuo.folder", problem)
    raise a2a_failure(payload)


def a2a_failure(payload):
    reason = ": ".join(filter(None, [payload["error"], payload.get("stderr")]))
    return A2aError("INTERNAL_ERROR", " ".join(reason.split())[:A2A_REASON_MAX])


def a2a_wait(sid, limit=None):
    """Return when the running turn of a session is over."""
    with ACP_LIVE_LOCK:
        client = ACP_LIVE.get(sid)
    with CLI_LIVE_LOCK:
        job = CLI_LIVE.get(sid)
    if client is not None:
        client.turn_done.wait(limit)
    elif job is not None:
        job["done"].wait(limit)


def a2a_send(target, params, old):
    message = a2a_get(params, "message", dict, needed=True)
    a2a_get(message, "message.messageId", str, needed=True)
    if a2a_get(message, "message.role", str, needed=True) not in ("ROLE_USER", "user"):
        raise a2a_invalid("message.role", "must be ROLE_USER")
    text = a2a_prompt(message)
    config = a2a_get(params, "configuration", dict) or {}
    a2a_check_history(config, "configuration.historyLength")
    if config.get("taskPushNotificationConfig") or config.get("pushNotificationConfig"):
        raise A2aError(*A2A_NO_PUSH)
    if old:
        wait = a2a_get(config, "configuration.blocking", bool) is not False
    else:
        wait = not a2a_get(config, "configuration.returnImmediately", bool)
    extra = a2a_get(params, "metadata", dict) or {}
    extra = a2a_get(extra, "metadata.paihuo", dict) or {}
    try:
        report, run, folder = task_options(clean_strings(extra))
    except ValueError as exc:
        name, _space, problem = str(exc).partition(" ")
        raise a2a_invalid("metadata.paihuo." + name, problem)
    context = a2a_context(target, message)
    if report:
        text = add_report_suffix(text)
    task_id = a2a_dispatch(target, context, text, run, folder)
    if wait:
        a2a_wait(task_id.partition(".")[0])
    task = a2a_task(*find_a2a_task(target, task_id), old=old)
    return task if old else {"task": task}


def a2a_get_task(target, params, old):
    task_id = a2a_get(params, "id", str, needed=True)
    a2a_check_history(params, "historyLength")
    return a2a_task(*find_a2a_task(target, task_id), old=old)


def a2a_cancel(target, params, old):
    task_id = a2a_get(params, "id", str, needed=True)
    # Before the look at the task: later it could be the turn after this one.
    with ACP_LIVE_LOCK:
        client = ACP_LIVE.get(task_id.partition(".")[0])
    turn = client and client.turn_done
    with CLI_LIVE_LOCK:
        job = CLI_LIVE.get(task_id.partition(".")[0])
    sid, number, entry = find_a2a_task(target, task_id)
    running = a2a_turns(entry)[number - 1]["state"] == "working"
    if running:
        if client:
            if not client.stop(turn=turn):
                turn.wait()  # It is over, and its outcome is being recorded.
        elif job:
            stop_cli_job(sid, only=job)
        else:
            (acp_stop if target.startswith("acp:") else cli_stop)(sid)
        record_ends()
        sid, number, entry = find_a2a_task(target, task_id)
    state = a2a_turns(entry)[number - 1]["state"]
    if not running or state in ("completed", "failed"):
        raise A2aError("TASK_NOT_CANCELABLE", "The task is already " + state)
    return a2a_task(sid, number, entry, old=old)


def a2a_list(target, params, _old):
    context = a2a_get(params, "contextId", str)
    state = a2a_get(params, "status", str) or ""
    if state and state not in ["TASK_STATE_" + name.upper() for name in A2A_STATES]:
        raise a2a_invalid("status", "must be a TASK_STATE_ name")
    since = a2a_get(params, "statusTimestampAfter", str)
    if since and created_sec(since) is None:
        raise a2a_invalid("statusTimestampAfter", "must be an ISO 8601 time")
    size = a2a_get(params, "pageSize", int)
    size = A2A_PAGE_DEFAULT if size is None else size
    if not 1 <= size <= A2A_PAGE_MAX:
        raise a2a_invalid("pageSize", "must be from 1 to %d" % A2A_PAGE_MAX)
    a2a_check_history(params, "historyLength")
    full = bool(a2a_get(params, "includeArtifacts", bool))
    token = a2a_get(params, "pageToken", str) or ""
    # It names the last task of the page before.
    changed, _slash, last_id = token.partition("/")
    if token and (created_sec(changed) is None or not last_id):
        raise a2a_invalid("pageToken", "is not one that ListTasks returned")
    rows = []
    for sid, entry in a2a_sessions(target):
        if entry.get("archived") or context not in (None, "", entry["inbound"]["context"]):
            continue
        for number, turn in enumerate(a2a_turns(entry), 1):
            if state and state != "TASK_STATE_" + turn["state"].upper():
                continue
            if since and created_sec(turn["changed"]) < created_sec(since):
                continue
            rows.append((turn["changed"], a2a_task_id(sid, number), sid, number, entry))
    rows.sort(key=lambda row: row[:2], reverse=True)
    rest = [row for row in rows if not token or row[:2] < (changed, last_id)]
    page = rest[:size]
    return {
        "tasks": [a2a_task(*row[2:], full=full) for row in page],
        "nextPageToken": "/".join(page[-1][:2]) if len(rest) > size else "",
        "pageSize": size,
        "totalSize": len(rows),
    }


A2A_NO_STREAM = (
    "UNSUPPORTED_OPERATION",
    "Streaming is not supported; use SendMessage and GetTask",
)
A2A_NO_PUSH = (
    "PUSH_NOTIFICATION_NOT_SUPPORTED",
    "Push notifications are not supported; use GetTask",
)
A2A_NO_CARD = "There is no extended Agent Card"
A2A_METHODS = {
    "SendMessage": a2a_send,
    "message/send": a2a_send,
    "GetTask": a2a_get_task,
    "tasks/get": a2a_get_task,
    "CancelTask": a2a_cancel,
    "tasks/cancel": a2a_cancel,
    "ListTasks": a2a_list,
}
A2A_REFUSED = {
    "SendStreamingMessage": A2A_NO_STREAM,
    "message/stream": A2A_NO_STREAM,
    "SubscribeToTask": A2A_NO_STREAM,
    "tasks/resubscribe": A2A_NO_STREAM,
    "CreateTaskPushNotificationConfig": A2A_NO_PUSH,
    "tasks/pushNotificationConfig/set": A2A_NO_PUSH,
    "GetTaskPushNotificationConfig": A2A_NO_PUSH,
    "tasks/pushNotificationConfig/get": A2A_NO_PUSH,
    "ListTaskPushNotificationConfigs": A2A_NO_PUSH,
    "tasks/pushNotificationConfig/list": A2A_NO_PUSH,
    "DeleteTaskPushNotificationConfig": A2A_NO_PUSH,
    "tasks/pushNotificationConfig/delete": A2A_NO_PUSH,
    "GetExtendedAgentCard": ("UNSUPPORTED_OPERATION", A2A_NO_CARD),
    "agent/getAuthenticatedExtendedCard": (
        "EXTENDED_AGENT_CARD_NOT_CONFIGURED",
        A2A_NO_CARD,
    ),
}


def read_chunks(stream):
    """The body of a chunked request (RFC 9112, section 7.1).

    None if it is too large, empty if it is cut off or not valid.
    """
    body, left = bytearray(), A2A_DROP_MAX
    while True:
        line = stream.readline(CHUNK_LINE_MAX)
        head = CHUNK_HEAD.fullmatch(line)
        if head is None:
            return b""
        size = int(head.group(1), 16)
        left -= len(line) + size
        if left < 0:
            return None
        if size == 0:
            break
        piece = stream.read(size + 2)
        if piece[size:] != b"\r\n":
            return b""
        body += piece[:size]
    while line.strip() and left > 0:  # An empty line follows the trailer fields.
        line = stream.readline(CHUNK_LINE_MAX)
        left -= len(line)
    return bytes(body) if len(body) <= BODY_MAX else None


def a2a_envelope(call_id, **outcome):
    return dict({"jsonrpc": "2.0", "id": call_id}, **outcome)


def a2a_call(body, content_type):
    """The JSON object in a request body."""
    kind = content_type.partition(";")[0].strip().lower()
    if kind and kind != "application/json" and not kind.endswith("+json"):
        problem = "Content-Type must be application/json"
        raise A2aError("CONTENT_TYPE_NOT_SUPPORTED", problem)

    def refuse(name):
        raise ValueError(name + " is not JSON")

    try:
        call = json.loads(
            body.decode("utf-8"), parse_constant=refuse, parse_int=short_int
        )
    except (ValueError, RecursionError):
        raise A2aError("PARSE_ERROR", "Invalid JSON payload")
    if not isinstance(call, dict):
        raise A2aError("INVALID_REQUEST", "The request must be one JSON-RPC object")
    return call


def a2a_call_id(call):
    value = call.get("id")
    if value is None or type(value) in (str, int):
        return value
    if type(value) is float and abs(value) < float("inf"):
        return value
    raise A2aError("INVALID_REQUEST", "id must be a string, a number or null")


def a2a_result(target, call, version):
    method, params = call.get("method"), call.get("params")
    if call.get("jsonrpc") != "2.0" or not isinstance(method, str):
        problem = 'The request needs "jsonrpc": "2.0" and a method'
        raise A2aError("INVALID_REQUEST", problem)
    if version and not A2A_VERSION.fullmatch(version):
        problem = "This A2A version is not supported; use 1.0 or 0.3"
        raise A2aError("VERSION_NOT_SUPPORTED", problem)
    if method in A2A_REFUSED:
        raise A2aError(*A2A_REFUSED[method])
    if method not in A2A_METHODS:
        raise A2aError("METHOD_NOT_FOUND", "Method not found: %.100s" % method)
    if params is not None and not isinstance(params, dict):
        raise a2a_invalid("params", "must be a JSON object")
    return A2A_METHODS[method](target, params or {}, "/" in method)


def a2a_answer(target, body, content_type, version):
    """The JSON-RPC reply to one request. It never raises."""
    call_id = None
    try:
        call = a2a_call(body, content_type)
        call_id = a2a_call_id(call)
        return a2a_envelope(call_id, result=a2a_result(target, call, version))
    except A2aError as exc:
        return a2a_envelope(call_id, error=exc.payload())
    except Exception:
        sys.stderr.write(traceback.format_exc())
        error = A2aError("INTERNAL_ERROR", "Internal error")
        return a2a_envelope(call_id, error=error.payload())


# A2A client: an a2a: target is an agent that some other program offers over
# A2A, here or on another machine. A turn is one message; its task is asked for
# until it is over. Nothing from this machine goes out but the text and the token.
REMOTE_TURN_SEC = 600
REMOTE_MAX_CONCURRENT = 4
REMOTE_DISCOVER_SEC = 10
REMOTE_CONNECT_SEC = 10
REMOTE_CALL_SEC = 30
REMOTE_SETTLE_SEC = 1
REMOTE_CANCEL_SEC = 5
REMOTE_POLL_SEC = 1
REMOTE_POLL_MAX_SEC = 10
REMOTE_RETRIES = 5
REMOTE_CARD_MAX = 1_000_000
REMOTE_ANSWER_MAX = 5_000_000
REMOTE_ID_MAX = 1000
REMOTE_FIELD_MAX = 4000  # Of a text from outside that goes into registry.json.
REMOTE_HISTORY = 10
REMOTE_CARDS = ("/.well-known/agent-card.json", "/.well-known/agent.json")
REMOTE_NOT_SURE = "[paihuo: the remote agent did not confirm that it stopped]"
REMOTE_OLD_METHODS = {
    "SendMessage": "message/send",
    "GetTask": "tasks/get",
    "CancelTask": "tasks/cancel",
}
REMOTE_FAILS = {
    "failed": "",
    "rejected": "rejected",
    "auth_required": "auth required",
    "canceled": "canceled by the remote agent",
}
REMOTE_ENDS = ("completed", "failed", "rejected", "canceled")
REMOTE_LIVE = {}  # the running turn of each session
REMOTE_LOCK = threading.Lock()
TOKEN_WARNED = set()  # (kind, name) of each entry that stderr was told about
PRINTABLE = re.compile(r"[!-~]+")


def objects(value):
    """The JSON objects in a list; anything else in it is skipped."""
    items = value if isinstance(value, list) else []
    return [item for item in items if isinstance(item, dict)]


def one_line(value):
    return " ".join(str(value or "").split())


def join_texts(separator, *texts):
    return separator.join(filter(None, texts))


def is_remote_url(url):
    if not isinstance(url, str) or not PRINTABLE.fullmatch(url) or "#" in url:
        return False
    try:
        parts = urlsplit(url)
        if not parts.hostname or parts.port == 0:  # Any other bad port raises.
            return False
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and "@" not in parts.netloc


def read_entries(path):
    """The entries of a config file as they are, good or bad."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            entries = objects(json.load(fh))
    except (OSError, ValueError, RecursionError):
        return []
    names = [item.get("token_env") for item in entries]
    TOKEN_ENV_NAMES.update(name for name in names if isinstance(name, str))
    return entries


def remote_access(item):
    """The checked url, token_env, token_file and allow_http of a config entry.

    None if one of them is bad. At most one of the two for the token is set.
    """
    sources = [item.get(key) for key in ("token_env", "token_file")]
    given = [value for value in sources if value is not None]
    if len(given) > 1 or not all(isinstance(v, str) and v.strip() for v in given):
        return None
    allow_http = item.get("allow_http", False)
    if type(allow_http) is not bool or not is_remote_url(item.get("url")):
        return None
    return {
        "url": item["url"],
        "token_env": sources[0],
        "token_file": sources[1],
        "allow_http": allow_http,
    }


def load_a2a_targets():
    ensure_targets_file(A2A_TARGETS_PATH)
    out = []
    for item in read_entries(A2A_TARGETS_PATH):
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        if "token" in item:
            warn_of_token("a2a target", name.strip())
            continue
        access = remote_access(item)
        timeout = parse_target_timeout(item.get("timeout"), REMOTE_TURN_SEC)
        if access is None or timeout is None:
            continue
        out.append(dict(access, name=name.strip(), timeout=timeout))
    return out


def warn_of_token(kind, name):
    if (kind, name) not in TOKEN_WARNED:
        TOKEN_WARNED.add((kind, name))
        sys.stderr.write(
            "%s %r is ignored: a token does not belong in the file; "
            "use token_env or token_file\n" % (kind, name)
        )


def find_a2a_target(name):
    for item in load_a2a_targets():
        if item["name"] == name:
            return item
    return None


def remote_origin(url):
    parts = urlsplit(url)
    default = 443 if parts.scheme == "https" else 80
    return parts.scheme, parts.hostname, parts.port or default


def is_loopback(host):
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class RemoteError(Exception):
    """Why a remote agent gave no usable answer. `again`: another try may help.

    `how` is "refused" if the agent surely did nothing with the request, "lost"
    if the connection broke before the answer, "late" if the answer took too long.
    """

    def __init__(self, reason, code=None, again=False, how=""):
        Exception.__init__(self, reason)
        self.code = code
        self.again = again
        self.how = how


def read_token(target):
    """The configured token, or None.

    Errors do not quote the config: it may hold the token in the wrong field.
    """
    if target["token_env"]:
        token = (os.environ.get(target["token_env"]) or "").strip()
        problem = "the environment variable named in token_env is not set"
    elif target["token_file"]:
        try:
            path = os.path.join(BASE_DIR, os.path.expanduser(target["token_file"]))
            with open(path, encoding="utf-8", errors="replace") as fh:
                token = fh.readline().strip()
        except (OSError, ValueError) as exc:
            reason = getattr(exc, "strerror", None) or exc
            raise RemoteError("token_file cannot be read: %s" % reason)
        problem = "token_file is empty"
    else:
        return None
    if not token:
        raise RemoteError(problem)
    if not PRINTABLE.fullmatch(token):
        raise RemoteError("the token has characters that cannot be sent")
    return token


def remote_token(target):
    """The token for a target, or None. RemoteError if it must not go out."""
    token = read_token(target)
    scheme, host, _port = remote_origin(target["url"])
    if token is None or is_loopback(host):
        return token
    path = os.path.join(BASE_DIR, os.path.expanduser(target["token_file"] or ""))
    if token == API_KEY or same_file(path, KEY_PATH):
        raise RemoteError("the token is the key of this paihuo, which stays here")
    if scheme != "https" and not target["allow_http"]:
        raise RemoteError(
            "a token does not go to another machine over plain http; "
            "use https, or set allow_http if the network itself is encrypted"
        )
    return token


def without_token(text, token):
    """Clean text to show or to keep. An agent may repeat what it was sent."""
    if token:
        # The others are how it looks in JSON.
        in_json = [json.dumps(token, ensure_ascii=way)[1:-1] for way in (True, False)]
        for shape in [token] + in_json:
            text = text.replace(shape, "[token]")
    return clean_text(text)


def short_int(digits):
    """For JSON: Python 3.9 needs minutes for a long one, and all else waits."""
    if len(digits) > DIGITS_MAX:
        raise ValueError("a number is too long")
    return int(digits)


def network_reason(exc):
    if isinstance(exc, socket.timeout):
        return "timed out"
    if isinstance(exc, http.client.HTTPException) and not isinstance(exc, OSError):
        return "broken HTTP"  # Its text would be that of the agent.
    return getattr(exc, "strerror", None) or str(exc)


def check_status(status):
    if 200 <= status < 300:
        return
    problem = "HTTP %d" % status
    if status in (401, 403):
        problem = "auth rejected (%s)" % problem
    elif 300 <= status < 400:
        problem = "redirect to another address is not followed (%s)" % problem
    # After another 5xx nobody knows how far the agent has got.
    how = "refused" if status < 500 or status == 503 else ""
    raise RemoteError(problem, again=status == 429 or status >= 500, how=how)


def remote_offers(card):
    """(binding, version, interface) for each interface in an Agent Card.

    A card of 0.3 has them in other fields, and one card may have both.
    """
    offers = [(card.get("preferredTransport") or "JSONRPC", "0.3", card)]
    for item in objects(card.get("additionalInterfaces")):
        offers.append((item.get("transport"), "0.3", item))
    for item in objects(card.get("supportedInterfaces")):
        version = str(item.get("protocolVersion") or "1.0")
        # Only major and minor count; "0.3.0" is 0.3.
        version = ".".join(version.split(".")[:2])
        offers.append((item.get("protocolBinding"), version, item))
    return [offer for offer in offers if isinstance(offer[2].get("url"), str)]


def choose_interface(card, card_url):
    """How to talk to the agent of a card. Its url gives only the path.

    A card must not send the token to another machine, and many cards name an
    address that only the machine of the agent knows.
    """
    offers = remote_offers(card)
    usable = [o for o in offers if o[0] == "JSONRPC" and A2A_VERSION.fullmatch(o[1])]
    if not usable:
        names = dict.fromkeys("%s %s" % offer[:2] for offer in offers)
        raise RemoteError(
            "no JSON-RPC interface of version 1 or 0.3 (offered: %s)"
            % (one_line(", ".join(names)) or "none")
        )
    # 1.0, then another 1.x, then 0.3; the first one if there are several.
    best = min(usable, key=lambda offer: (offer[1] != "1.0", offer[1] == "0.3"))
    _binding, version, interface = best
    try:
        parts = urlsplit(urljoin(card_url, interface["url"]))
    except ValueError:
        raise RemoteError("invalid Agent Card: bad url")
    path = (parts.path or "/") + (parts.query and "?" + parts.query)
    if not path.startswith("/") or not PRINTABLE.fullmatch(path):
        raise RemoteError("invalid Agent Card: bad url")
    tenant = interface.get("tenant")
    tenant = tenant if isinstance(tenant, str) else ""
    chosen = {"path": path, "version": version, "tenant": tenant}
    for name, value in chosen.items():
        if len(value) > REMOTE_FIELD_MAX:
            raise RemoteError("invalid Agent Card: the %s is too long" % name)
    return chosen


def is_remote_id(value):
    return isinstance(value, str) and 0 < len(value) <= REMOTE_ID_MAX


def is_remote_task(value):
    # Without a status it has not begun yet; some servers answer so.
    status = value.get("status") or {}
    return is_remote_id(value.get("id")) and isinstance(status, dict)


def remote_answer(result):
    """The Task or Message in a result, in the format of 1.0 or 0.3."""
    result = result if isinstance(result, dict) else {}
    answer = result.get("task") or result.get("message") or result
    if isinstance(answer, dict):
        if is_remote_task(answer) or isinstance(answer.get("parts"), list):
            return answer
    raise RemoteError("invalid answer: neither a task nor a message")


def remote_state(answer):
    """One of A2A_STATES; a state that nobody knows means that it is running."""
    if not is_remote_task(answer):
        return "completed"
    state = (answer.get("status") or {}).get("state")
    state = str(state).lower().replace("-", "_")
    state = state.replace("task_state_", "")
    return state if state in A2A_STATES else "working"


def part_text(part):
    """What stands for a part that is not text."""
    if part.get("data") is not None:
        return json.dumps(part["data"], ensure_ascii=False, indent=2)
    held = part["file"] if isinstance(part.get("file"), dict) else part
    if not any(held.get(key) for key in ("raw", "url", "bytes", "uri")):
        return ""
    name = one_line(held.get("filename") or held.get("name"))
    kind = one_line(held.get("mediaType") or held.get("mimeType"))
    label = join_texts(" ", "file", name)
    return "[%s]" % join_texts(", ", label, kind, "not downloaded")


def join_pieces(pieces):
    """The text of neighboring text parts.

    An agent that streams its answer leaves a part for every piece of it. White
    space where two parts meet gives them away; other parts get their own lines,
    and a conclusion always does.
    """
    pieces = [piece for piece in pieces if piece]
    edges = zip(pieces, pieces[1:])
    streamed = any(a[-1].isspace() or b[0].isspace() for a, b in edges)
    text = ""
    for piece in pieces:
        own_line = not streamed or piece.startswith("RESULT:")
        if own_line and text and not text.endswith("\n"):
            text += "\n"
        text += piece
    return text


def parts_text(holder):
    """The text of a message or an artifact; "" if it says nothing."""
    parts = objects(holder.get("parts")) if isinstance(holder, dict) else []
    texts, pieces = [], []
    for part in parts:
        if isinstance(part.get("text"), str):
            pieces.append(part["text"])
        else:
            texts += [join_pieces(pieces), part_text(part)]
            pieces = []
    text = join_texts("\n", *texts, join_pieces(pieces))
    return text if text.strip() else ""


def history_text(task):
    """What the agent said last, unless the user has spoken since."""
    for message in reversed(objects(task.get("history"))):
        if message.get("role") not in ("ROLE_AGENT", "agent"):
            break
        text = parts_text(message)
        if text:
            return text
    return ""


def holds_lines(text, lines):
    return "\n%s\n" % lines.strip() in "\n%s\n" % text.strip()


def remote_text(answer, state):
    """(status message, output, all of the text) of a Task or Message."""
    if not is_remote_task(answer):
        return "", "", parts_text(answer)
    note = parts_text((answer.get("status") or {}).get("message"))
    output = join_texts("\n\n", *map(parts_text, objects(answer.get("artifacts"))))
    if state in ("submitted", "working"):
        text = output or note
    elif state != "completed":
        text = join_texts("\n\n", note, output)
    elif holds_lines(output, note):  # Some agents say it in both places.
        text = output
    else:
        text = join_texts("\n\n", output, note)
    return note, output, text or history_text(answer)


def fail_line(reason):
    return ("FAIL " + one_line(reason))[:A2A_REASON_MAX]


def failed_task(state, note, output):
    """The FAIL line of a task that did not succeed."""
    if state == "failed" and not note:
        lines = output.rstrip().splitlines()
        note = lines[-1] if lines else "the remote agent gave no reason"
    reason = extract_result_from_text(note) or ""
    if not reason.startswith("FAIL"):
        reason = note.strip().partition("\n\n")[0]
    reason = re.sub(r"^FAIL\b[ :]*", "", one_line(reason))
    return fail_line(join_texts(": ", REMOTE_FAILS[state], reason))


def finite(digits):
    """For JSON: NaN, Infinity and 1e999 are no numbers to strict readers."""
    number = float(digits)
    if not math.isfinite(number):
        raise ValueError("not a finite number")
    return number


def too_deep(value):
    """Whether lists and objects are nested in a JSON value beyond all sense."""
    level = [value]
    for _ in range(JSON_DEPTH_MAX):
        parts = [item for item in level if isinstance(item, list)]
        parts += [item.values() for item in level if isinstance(item, dict)]
        level = [item for part in parts for item in part]
        if not level:
            return False
    return True


def parse_json(raw, strict=False):
    """The JSON in a body or a text, or None if there is none.

    `strict` refuses what other code may fail to read or to write: numbers that
    are not finite, and very deep nesting.
    """
    numbers = {"parse_float": finite, "parse_constant": finite} if strict else {}
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        value = json.loads(text, parse_int=short_int, **numbers)
    except (TypeError, ValueError, RecursionError):
        return None
    return None if strict and too_deep(value) else value


def remote_headers(token, body, extra):
    headers = {"Accept": "application/json", "User-Agent": "paihuo/" + VERSION}
    headers.update(extra)
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    return headers


def remote_connect(url, limit):
    """A connection to the scheme, host and port of a url. It uses no proxy."""
    scheme, host, port = remote_origin(url)
    if scheme == "https":
        # It checks the certificate and the name.
        tls = ssl.create_default_context()
        conn = http.client.HTTPSConnection(host, port, timeout=limit, context=tls)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=limit)
    try:
        # Each address of the name gets a share, else each would get all of the time.
        places = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
        conn.timeout = limit / len(places)
        conn.connect()
    except (OSError, UnicodeError) as exc:  # UnicodeError: a bad host name.
        conn.close()
        reason = "cannot connect: " + network_reason(exc)
        raise RemoteError(reason, again=True, how="refused")
    return conn


def remote_exchange(conn, deadline, most, method, path, body, headers):
    """One request; returns (status, body). It follows no redirects.

    The deadline holds for the whole of it. The timeout of a socket alone would
    never end an answer that comes one byte at a time.
    """
    sock = conn.sock
    timer = threading.Timer(deadline - time.monotonic(), hang_up, (sock,))
    timer.daemon = True
    timer.start()
    try:
        sock.settimeout(max(deadline - time.monotonic(), 0.001))
        conn.request(method, path, body, headers)
        resp = conn.getresponse()
        # Not read(): it has no limit for a chunk with the size -1.
        room = bytearray(most + 1)
        raw = bytes(room[: resp.readinto(room)])
        if time.monotonic() >= deadline or (resp.length and len(raw) <= most):
            raise OSError("the answer is cut off")
    except (OSError, http.client.HTTPException) as exc:
        late = time.monotonic() >= deadline or isinstance(exc, socket.timeout)
        reason = "timed out" if late else network_reason(exc)
        how = "late" if late else "lost"
        raise RemoteError("no answer: " + reason, again=True, how=how)
    finally:
        timer.cancel()
        conn.close()
    if len(raw) > most:
        raise RemoteError("the answer is larger than %d bytes" % most)
    return resp.status, raw


def hang_up(sock):
    try:
        # Not that of SSLSocket: it takes TLS away from a thread that still reads.
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass


class RemoteTurn(object):
    """One turn of a conversation with a remote agent.

    `remote` is what the registry keeps for the next turn: the path, version and
    tenant of the interface, the context, the last task, and whether that task is
    `open`, which means that it has asked for input.
    """

    def __init__(self, sid):
        self.sid = sid
        self.caller = threading.current_thread()  # It answers whoever has sent the message.
        self.target = None
        self.token = None
        self.remote = None
        self.first = False
        self.question = None  # The text of one that this turn answers.
        self.over = False  # The agent has said that nothing runs any more.
        self.began = None
        self.pause = None
        self.text = None
        self.stop_fields = None
        self.socks = set()
        self.lock = threading.Lock()
        self.done = threading.Event()

    def state(self):
        return {
            "activity": "processing",
            "result": None,
            "duration_sec": time_spent(self.began),
            "process_exit_code": None,
        }

    def use(self, target):
        self.target = target
        self.token = remote_token(target)

    def discover(self):
        """Read the Agent Card and prepare a new conversation."""
        deadline = time.monotonic() + REMOTE_DISCOVER_SEC
        parts = urlsplit(self.target["url"])
        paths = [parts.path.rstrip("/") + end for end in REMOTE_CARDS]
        if parts.path.endswith(".json"):
            paths = [parts.path]
        for path in paths:
            url = parts._replace(path=path)
            where = path + (parts.query and "?" + parts.query)
            limit = deadline - time.monotonic()
            status, raw = self.http("GET", where, limit, REMOTE_CARD_MAX)
            if status != 404:
                break
        else:
            place = parts._replace(query="").geturl()
            raise RemoteError("no Agent Card under %s (HTTP 404)" % place)
        check_status(status)
        card = parse_json(raw)
        if not isinstance(card, dict):
            raise RemoteError("invalid Agent Card: not a JSON object")
        # An own context: it is what cancel() can look for without a task id.
        self.remote = dict(
            choose_interface(card, url.geturl()),
            url=self.target["url"],
            context=str(uuid.uuid4()),
            task="",
            open=False,
        )
        self.first = True

    def begin(self, text, record):
        """Start the turn, unless record() says that the session is over.

        RemoteError if the turn itself was stopped before that.
        """
        with self.lock:
            if self.done.is_set():
                raise RemoteError("stopped")
            if not record():
                return False
            self.began = time.monotonic()
            try:
                self.write_log("")
            except OSError:
                pass  # The next write fails as well, and then the turn does.
        threading.Thread(target=self.run, args=(text,), daemon=True).start()
        return True

    def time_left(self):
        return self.began + self.target["timeout"] - time.monotonic()

    def run(self, text):
        try:
            answer = self.send(text)
            self.question = None
            while not self.take(answer):
                answer = self.poll()
        except RemoteError as exc:
            if exc.how != "refused":
                self.question = None
            if self.time_left() > 0:
                self.fail(exc)
            else:
                # An agent that still waits for its answer has nothing to cancel.
                sure = self.question is not None or self.cancel()
                self.fail("timeout after %ds" % self.target["timeout"], sure)
        except RecursionError:
            self.fail("invalid answer: nested too deeply")
        except OSError as exc:
            self.fail("paihuo cannot write: %s" % exc.strerror, self.cancel())
        except Exception:
            sys.stderr.write(without_token(traceback.format_exc(), self.token))
            self.fail("internal error")

    def send(self, text):
        old, remote = self.remote["version"] == "0.3", self.remote
        message = {
            "messageId": str(uuid.uuid4()),
            "role": "user" if old else "ROLE_USER",
            "parts": a2a_parts(text, old),
        }
        if old:
            message["kind"] = "message"
        if remote["context"]:
            message["contextId"] = remote["context"]
        if remote["task"]:
            message["taskId"] = remote["task"]
        config = {"blocking": False} if old else {"returnImmediately": True}
        config["historyLength"] = REMOTE_HISTORY
        params = {"message": message, "configuration": config}
        try:
            # An agent may still hold the request until it has finished.
            return self.call("SendMessage", params, self.time_left())
        except RemoteError as exc:
            if exc.code != A2A_CODES["INVALID_PARAMS"] or not self.first:
                raise
        # Some agents know only contexts of their own. This error came before any
        # work; after others the message is never sent again, it could run twice.
        self.first = False
        self.remote = dict(remote, context="")
        return self.send(text)

    def poll(self):
        """Ask for the task again, after a pause that grows every time."""
        left, patience = REMOTE_RETRIES, REMOTE_CALL_SEC
        while True:
            pause = self.pause or REMOTE_POLL_SEC
            self.pause = min(pause * 1.5, REMOTE_POLL_MAX_SEC)
            self.done.wait(max(0, min(pause, self.time_left())))
            params = {"id": self.remote["task"], "historyLength": REMOTE_HISTORY}
            limit = min(patience, self.time_left())
            try:
                return self.call("GetTask", params, limit)
            except RemoteError as exc:
                if exc.code == A2A_CODES["TASK_NOT_FOUND"]:
                    raise RemoteError("the remote agent no longer knows the task")
                if exc.how == "late":
                    # It may be busy with this very task, so only the time limit
                    # of the turn counts. Tries that wait longer do not pile up.
                    patience *= 2
                elif not exc.again or not left:
                    raise
                else:
                    left -= 1

    def take(self, result):
        """Keep what the agent says. False if it is still working."""
        answer = remote_answer(result)
        state = remote_state(answer)
        note, output, text = [
            without_token(said, self.token) for said in remote_text(answer, state)
        ]
        before = self.remote
        remote = dict(before, open=state == "input_required")
        if is_remote_task(answer):
            remote["task"] = answer["id"]
        if is_remote_id(answer.get("contextId")):
            remote["context"] = answer["contextId"]
        try:
            self.show(text)
        finally:
            # In this order: a /stop waits for the task, and then ends the turn.
            self.over = state in REMOTE_ENDS
            self.remote = remote
        if remote != before:
            update_registry_session(self.sid, {"remote": remote})
        if state in ("submitted", "working"):
            return False
        preview = {"preview": text[:80]} if text else {}
        if state == "completed":
            result = extract_result_from_text(text)
            result = result and result[:REMOTE_FIELD_MAX]
            self.finish(dict(preview, activity="waiting_for_input", result=result))
        elif state == "input_required":
            fields = dict(preview, activity="waiting_for_input", result=None)
            self.finish(dict(fields, attention="input-required"))
        else:
            sure = state != "auth_required" or self.cancel()
            result = failed_task(state, note, output)
            self.finish(dict(preview, activity="failed", result=result), sure)
        return True

    def show(self, text):
        with self.lock:
            if text != self.text and not self.done.is_set():
                self.write_log(text)

    def write_log(self, text):
        data = text.encode("utf-8")
        if len(data) > ACP_TURN_MAX:
            data = data[:ACP_TURN_MAX]
            text = data.decode("utf-8", "ignore") + "\n[truncated at 2MB]\n"
        with open_private(acp_log_path(self.sid), os.O_TRUNC) as fh:
            fh.write(text)
        self.text = text

    def end_log(self, text, sure):
        """Leave `text` in the log, and a last line if the agent may still work."""
        if not sure:
            lines = [text.rstrip("\n")] if text else []
            text = "\n".join(lines + [REMOTE_NOT_SURE, ""])
        try:
            if text != self.text:
                self.write_log(text)
        except OSError as exc:
            sys.stderr.write("cannot write a log: %s\n" % exc)

    def fail(self, reason, sure=True):
        if self.stop_fields is not None:
            return  # stop() goes on: it cancels the task.
        reason = without_token(str(reason), self.token)
        fields = {"activity": "failed", "result": fail_line(reason)}
        if self.question is not None:
            # The agent did not take the answer, so it can be given again.
            remote = dict(self.remote, open=True)
            fields.update(attention="input-required", remote=remote)
        self.finish(fields, sure, self.question)

    def finish(self, fields, sure=True, text=None):
        """Record the end of the turn, once. A /stop has the last word."""
        with self.lock:
            if self.done.is_set():
                return
            fields = dict(
                {"attention": ""},
                settled=True,
                duration_sec=time_spent(self.began),
                process_exit_code=None,
                **(self.stop_fields or fields),
            )
            self.end_log(self.text if text is None else text, sure)
            try:
                record_end(self.sid, fields)
            except OSError as exc:
                sys.stderr.write("cannot record %s: %s\n" % (self.sid, exc))
            finally:
                self.leave()

    def leave(self):
        """Give the slot back and end what still runs."""
        with REMOTE_LOCK:
            if REMOTE_LIVE.get(self.sid) is self:
                del REMOTE_LIVE[self.sid]
        self.done.set()
        for sock in list(self.socks):
            hang_up(sock)

    def stop(self, reason=""):
        """End the turn. One cut short for `reason` is recorded as failed."""
        with self.lock:
            if self.stop_fields is None:
                self.stop_fields = {"activity": "done", "result": FAIL_STOPPED}
                if reason:
                    result = fail_line(reason)
                    self.stop_fields = {"activity": "failed", "result": result}
        # The answer to the message may be on its way, with the id to cancel.
        deadline = time.monotonic() + REMOTE_SETTLE_SEC
        while self.remote and not self.remote["task"] and time.monotonic() < deadline:
            if self.done.wait(0.05):
                return
        sure = False
        try:
            sure = self.cancel()
        finally:
            self.finish({}, sure)

    def cancel(self):
        """Ask the agent to stop. True if it says that nothing runs any more."""
        if self.remote is None or self.over:
            return True
        deadline = time.monotonic() + REMOTE_CANCEL_SEC
        known = self.remote["task"]
        tasks = [known] if known else self.find_tasks()
        sure = bool(tasks)
        for task in tasks:
            try:
                limit = deadline - time.monotonic()
                answer = remote_answer(self.call("CancelTask", {"id": task}, limit))
                sure = sure and remote_state(answer) in REMOTE_ENDS
            except (RemoteError, RecursionError):
                sure = False
        return sure or self.over  # It may have ended by itself meanwhile.

    def find_tasks(self):
        """The unfinished tasks of an agent that still holds the request.

        Their ids are not known then. Version 0.3 has no such list, and without
        a context it would hold the tasks of others.
        """
        context = self.remote["context"]
        if not context or self.remote["version"] == "0.3":
            return []
        try:
            params = {"contextId": context}
            found = self.call("ListTasks", params, REMOTE_CANCEL_SEC / 2)
        except (RemoteError, RecursionError):
            return []
        tasks = objects(found.get("tasks")) if isinstance(found, dict) else []
        return [
            task["id"]
            for task in tasks
            if is_remote_task(task)
            and task.get("contextId") == context
            and remote_state(task) not in REMOTE_ENDS
        ]

    def call(self, method, params, limit):
        """The result of one JSON-RPC request."""
        if self.remote["tenant"]:
            params = dict(params, tenant=self.remote["tenant"])
        if self.remote["version"] == "0.3":
            method = REMOTE_OLD_METHODS[method]
        call_id = str(uuid.uuid4())
        body = json_bytes(a2a_envelope(call_id, method=method, params=params))
        try:
            path = self.remote["path"]
            status, raw = self.http("POST", path, limit, REMOTE_ANSWER_MAX, body)
        except RemoteError as exc:
            if exc.how not in ("lost", "late"):
                raise
            problem = "%s; the remote agent may still be working" % exc
            raise RemoteError(problem, again=exc.again, how=exc.how)
        reply = parse_json(raw)
        known = isinstance(reply, dict) and reply.get("jsonrpc") == "2.0"
        error = reply.get("error") if known else None
        if isinstance(error, dict) and status not in (401, 403):
            code = error.get("code")
            problem = "%s (%s)" % (one_line(error.get("message")) or "error", code)
            again = status == 429 or status >= 500
            how = "refused" if status in (429, 503) else ""
            raise RemoteError(problem, code, again, how)
        check_status(status)
        if reply is None:
            raise RemoteError("invalid answer: not JSON")
        if not known or reply.get("id") != call_id or "result" not in reply:
            raise RemoteError("invalid answer: not a reply to this request")
        return reply["result"]

    def http(self, method, path, limit, most, body=None):
        """One request within `limit` seconds; returns (status, body)."""
        deadline = time.monotonic() + limit
        if limit <= 0:
            raise RemoteError("no answer: timed out", how="refused")
        version = self.remote["version"] if self.remote else "1.0"
        headers = remote_headers(self.token, body, {"A2A-Version": version})
        conn = self.connect(min(limit, REMOTE_CONNECT_SEC))
        sock = conn.sock
        try:
            return remote_exchange(conn, deadline, most, method, path, body, headers)
        finally:
            self.socks.discard(sock)

    def connect(self, limit):
        """A connection that leave() can end."""
        conn = remote_connect(self.target["url"], limit)
        with self.lock:
            if not self.done.is_set():
                self.socks.add(conn.sock)
                return conn
        conn.close()
        raise RemoteError("stopped")


def live_remote(sid):
    with REMOTE_LOCK:
        return REMOTE_LIVE.get(sid)


def admit_remote(turn):
    """Take one of the slots. Returns the refusal if that is not possible."""
    with REMOTE_LOCK:
        if turn.sid in REMOTE_LIVE:
            return 409, {"error": "a2a turn in progress"}
        if STOPPING.is_set() or len(REMOTE_LIVE) >= REMOTE_MAX_CONCURRENT:
            return no_slot("a2a")
        REMOTE_LIVE[turn.sid] = turn
    return None


def remote_failure(error, turn, exc):
    """The reply if a turn could not even begin."""
    if STOPPING.is_set():
        return no_slot("a2a")
    reason = clip(without_token(str(exc), turn.token))
    return 502, {"error": error, "stderr": reason, "exit_code": 1, "stdout": ""}


def start_a2a_session(name, text, run):
    target = find_a2a_target(name)
    if target is None:
        return 400, {"error": "unknown a2a target"}
    turn = RemoteTurn("a2a-" + str(uuid.uuid4()))
    refusal = admit_remote(turn)
    if refusal:
        return refusal

    def record():
        extra = {
            "kind": "a2a",
            "activity": "processing",
            "result": "",
            "preview": text[:80],
            "expired": False,
            "remote": turn.remote,
        }
        return record_dispatch(turn.sid, "a2a:" + name, run, extra=extra)

    try:
        turn.use(target)
        turn.discover()
        turn.begin(text, record)
    except (RemoteError, OSError) as exc:
        return remote_failure("a2a start failed", turn, exc)
    finally:
        if turn.began is None:
            turn.leave()
    return started(turn.sid, run)


def remote_target(entry):
    """The target of a session, None if it is gone or now names another machine."""
    target = find_a2a_target(entry["target"][4:])
    if target and remote_origin(target["url"]) == remote_origin(entry["remote"]["url"]):
        return target
    return None


def continue_entry(sid, fields):
    """Record the next turn. None if a /stop or the clean-up has come before it."""

    def mutate(data):
        entry = data["sessions"].get(sid) or {"expired": True}
        return None if entry.get("expired") else change_entry(data, sid, fields)

    return with_registry(mutate)


def remote_send(sid, text):
    expired = 410, {"error": "a2a session expired"}
    real = resolve_a2a_sid(sid)
    if real is None:
        return None
    turn = RemoteTurn(real)
    refusal = admit_remote(turn)
    if refusal:
        return refusal
    try:
        # Only now: until it had the slot, another turn could change the entry.
        record_ends()
        entry = registry_session(real) or {"expired": True}
        if entry.get("expired"):
            return expired
        target = remote_target(entry)
        if target is None:
            return 410, {"error": "a2a target is gone"}
        turn.use(target)
        turn.remote = dict(entry["remote"], open=False)
        if entry["remote"]["open"]:
            turn.question = read_acp_log(real)
        else:
            turn.remote["task"] = ""  # A task that is over takes no messages.
        fields = {
            "activity": "processing",
            "attention": "",
            "result": "",
            "settled": False,
            "duration_sec": None,
            "remote": turn.remote,
        }
        if not turn.begin(text, lambda: continue_entry(real, fields)):
            return expired
    except RemoteError as exc:
        return remote_failure("a2a send failed", turn, exc)
    finally:
        if turn.began is None:
            turn.leave()
    return 200, {"exit_code": 0, "stdout": "", "stderr": "", "sid": real}


def remote_stop(sid):
    """End the running turn and the conversation. An open question is withdrawn."""
    real = resolve_a2a_sid(sid)
    if real is None:
        return None
    turn = live_remote(real)
    if turn is not None:
        turn.stop()
    entry = registry_session(real) or {}
    settle_entry(real, attention="")
    turn = live_remote(real)  # A /send may have been faster than that.
    if turn is not None:
        turn.stop()
    elif entry.get("remote", {}).get("open"):
        withdraw_question(real, entry)
    return 200, {"exit_code": 0, "stdout": "", "stderr": ""}


def withdraw_question(sid, entry):
    """Cancel a task that waits for an answer, if its agent lets us."""
    update_registry_session(sid, {"remote": dict(entry["remote"], open=False)})
    turn, target = RemoteTurn(sid), remote_target(entry)
    turn.remote = entry["remote"]
    turn.text = read_acp_log(sid)
    sure = False
    try:
        if target:
            turn.use(target)
            sure = turn.cancel()
    except RemoteError:
        pass
    with REGISTRY_THREAD_LOCK:
        # The clean-up may have come before it. Nobody would find a log after that.
        entry = registry_session(sid)
        if entry and not entry.get("removed"):
            turn.end_log(turn.text, sure)


# Plugins: a plugin is a folder with a program that speaks ACP and a manifest that
# says what it offers. Its sessions are ACP sessions. plugins.json lists the plugins
# that the user trusts; nothing else in plugins/ is ever started. What an author
# has to know is in docs/plugins.md.
PLUGIN_API = 1
PLUGIN_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
PLUGIN_NAME_RULE = "1 to 32 of a-z, 0-9 and -, with a letter first"
PLUGIN_TARGET = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
PLUGIN_RESERVED = ("acp", "cli", "a2a", "grokbot", "gemini", "doubao", "island", "paihuo")
PLUGIN_VERSION_MAX = 40
PLUGIN_OPTIONS = ("folder", "model", "effort")
PLUGIN_FIELDS = (
    "api",
    "name",
    "version",
    "about",
    "cmd",
    "args",
    "targets",
    "accepts",
    "multi_turn",
    "concurrent",
    "env",
    "files",
)
PLUGINS_PROBLEM = None  # What stderr was last told about plugins.json.
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
PLUGIN_ENV = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR", "TZ") + (
    # On Linux they say where the screen and the apps of the user are. Without
    # them a plugin could not open a window or drive a desktop app.
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
)


def plugin_env(declared):
    """The environment of a plugin: the basic names and those it declares.

    Never a token that child_env() holds back, and no setting of paihuo itself.
    """
    wanted = set(PLUGIN_ENV).union(declared)
    return {
        name: value
        for name, value in child_env().items()
        if (name in wanted or name.startswith("LC_")) and not name.startswith("PAIHUO_")
    }


def is_text(value):
    """Whether a value can be a program or an argument."""
    return isinstance(value, str) and "\0" not in value


def is_list_of(value, check):
    """Whether a value is a list without an item that check() refuses, or left out."""
    return value is None or (isinstance(value, list) and all(map(check, value)))


def matches(pattern):
    return lambda value: isinstance(value, str) and bool(pattern.fullmatch(value))


def shown(value):
    """A value of a manifest for a message."""
    if isinstance(value, (list, dict)):
        return "not a number or a text"
    return "missing" if value is None else json.dumps(value, ensure_ascii=False)[:60]


def is_short_text(value):
    ok = isinstance(value, str) and value.strip() and value.isprintable()
    return bool(ok) and len(value) <= PLUGIN_VERSION_MAX


def are_plugin_targets(value):
    ok = value is not None and is_list_of(value, matches(PLUGIN_TARGET))
    return ok and 0 < len(value) == len(set(value))


def manifest_problems(data, called=None):
    """Everything that is wrong with a manifest, in words.

    `called` is the name the plugin has to have, if that is known.
    """
    api, name, cmd = (data.get(key) for key in ("api", "name", "cmd"))
    good_name = matches(PLUGIN_NAME)(name)
    concurrent = data.get("concurrent")
    checks = (
        (
            type(api) is int and api == PLUGIN_API,
            "api is %s, but this paihuo knows only %d" % (shown(api), PLUGIN_API),
        ),
        (good_name, "name must be " + PLUGIN_NAME_RULE),
        (name not in PLUGIN_RESERVED, "the name %s is reserved" % shown(name)),
        (
            not good_name or called in (None, name),
            "the name is %s, but its folder is called %s" % (shown(name), called),
        ),
        (
            is_short_text(data.get("version")),
            "version must be a text of 1 to %d characters" % PLUGIN_VERSION_MAX,
        ),
        (isinstance(data.get("about", ""), (str, type(None))), "about must be a text"),
        (is_text(cmd) and cmd.strip(), "cmd must be the program to start"),
        (is_list_of(data.get("args"), is_text), "args must be a list of texts"),
        (
            are_plugin_targets(data.get("targets")),
            "targets must be a list of one or more names, all different, each "
            "1 to 64 of A-Z, a-z, 0-9 and . _ - with a letter or a digit first",
        ),
        (
            is_list_of(data.get("accepts"), lambda value: value in PLUGIN_OPTIONS),
            "accepts must be a list of names out of " + ", ".join(PLUGIN_OPTIONS),
        ),
        (
            isinstance(data.get("multi_turn"), (bool, type(None))),
            "multi_turn must be true or false",
        ),
        (
            concurrent is None or (type(concurrent) is int and concurrent >= 1),
            "concurrent must be a whole number from 1",
        ),
        (
            is_list_of(data.get("env"), matches(ENV_NAME)),
            "env must be a list of names of environment variables",
        ),
        (
            isinstance(data.get("files"), (bool, type(None))),
            "files must be true or false",
        ),
    )
    return [words for ok, words in checks if not ok]


def read_json_file(path):
    """(data, None), or (None, what is wrong with the file, in words)."""
    name = os.path.basename(path)
    if os.path.exists(path) and not os.path.isfile(path):
        return None, name + " is not a file"  # To open a pipe could take for ever.
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh, parse_int=short_int), None
    except OSError as exc:
        return None, "%s cannot be read: %s" % (name, exc.strerror)
    except (ValueError, RecursionError) as exc:
        return None, "%s is not valid JSON: %s" % (name, one_line(exc))


def read_manifest(folder, shown_as, called=None):
    """The manifest in a folder, and everything that is wrong with it, in words."""
    path = os.path.join(folder, "plugin.json")
    if not os.path.lexists(path):
        return {}, ["there is no %s" % os.path.join(shown_as, "plugin.json")]
    data, problem = read_json_file(path)
    if problem:
        return {}, [problem]
    if not isinstance(data, dict):
        return {}, ["plugin.json has to hold a JSON object"]
    return data, manifest_problems(data, called)


def plugin_config(data, folder, permission, timeout):
    """What AcpClient and /start need of a manifest without problems."""
    once = data.get("multi_turn") is False
    return {
        "name": data["name"],
        "plugin": data["name"],
        "version": data["version"],
        "cmd": resolve_acp_exec_path(data["cmd"], folder),
        "args": [resolve_acp_exec_path(a, folder) for a in data.get("args") or []],
        "targets": data["targets"],
        "accepts": data.get("accepts") or [],
        "multi_turn": not once,
        "concurrent": data.get("concurrent"),
        "env": data.get("env") or [],
        "files": data.get("files") is True,
        "permission": permission,
        "timeout": timeout,
    }


def load_plugin(name, entry):
    """A plugin that plugins.json lists, or its name and the `problem` it has."""
    problems = []
    permission = entry.get("permission")
    if permission not in ("work", "readonly"):
        problems.append("permission in plugins.json must be work or readonly")
    timeout = parse_target_timeout(entry.get("timeout"), ACP_TURN_HARD_SEC)
    if timeout is None:
        problems.append(
            "timeout in plugins.json must be a whole number of seconds from 1 to %d"
            % TARGET_TIMEOUT_MAX_SEC
        )
    data, folder = {}, os.path.join(PLUGINS_DIR, name)
    if PLUGIN_NAME.fullmatch(name):
        data, more = read_manifest(folder, "plugins/" + name, name)
        problems += more
    else:
        problems.append("name in plugins.json must be " + PLUGIN_NAME_RULE)
    if problems:
        return {"name": name, "problem": "; ".join(problems)}
    return plugin_config(data, folder, permission, timeout)


def load_plugins():
    """Every plugin in plugins.json; one that cannot be used has a `problem`.

    stderr is told, once, what is wrong with the list itself.
    """
    global PLUGINS_PROBLEM
    ensure_targets_file(PLUGINS_PATH)
    entries, problem = read_json_file(PLUGINS_PATH)
    if not problem and not isinstance(entries, list):
        entries, problem = None, "plugins.json has to hold a list"
    out = {}
    for entry in entries or []:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not name.strip():
            problem = 'every entry in plugins.json needs a "name"'
            continue
        name = name.strip()
        if name in out:
            # Which of the two permissions counts would be a guess.
            out[name] = {"name": name, "problem": "plugins.json lists it twice"}
        else:
            out[name] = load_plugin(name, entry)
    if problem and problem != PLUGINS_PROBLEM:
        sys.stderr.write(problem + "\n")
    PLUGINS_PROBLEM = problem
    return list(out.values())


def find_plugin(name):
    for plugin in load_plugins():
        if plugin["name"] == name:
            return plugin
    return None


def plugin_target_rows(plugins=None):
    rows = []
    for plugin in load_plugins() if plugins is None else plugins:
        items = [{"name": name} for name in plugin.get("targets", ())]
        rows += target_rows(plugin["name"], items)
    return rows


def plugin_target(plugin, name, options):
    """One target of a plugin for AcpClient. The options are what a task sets."""
    return dict(plugin, meta={"paihuo": {"target": name, **options}})


def plugin_label(plugin):
    return "%s %s" % (plugin["name"], plugin["version"])


def plugin_refusal(plugin):
    if plugin.get("problem"):
        problem = clip(plugin["problem"])
        return 400, {"error": "plugin cannot be used", "stderr": problem}
    return None


def start_plugin_session(plugin, name, text, run, body, batch_yield=False):
    """/start with a target of a plugin: an ACP session with a few rules more."""
    refusal = plugin_refusal(plugin)
    if refusal:
        return refusal
    if name not in plugin["targets"]:
        return 400, {"error": "unknown %s target" % plugin["name"]}
    options, unused = {}, []
    for key in PLUGIN_OPTIONS:
        if key not in plugin["accepts"]:
            unused.append(key)
        elif body.get(key):
            options[key] = body[key]
    folder = options.pop("folder", None)
    # With the options, because an agent that opens the session again needs them.
    extra = dict(options, plugin=plugin_label(plugin))
    if not plugin["multi_turn"]:
        extra["multi_turn"] = False
    target = plugin_target(plugin, name, options)
    status, payload = open_acp_session(
        plugin["name"] + ":" + name,
        target,
        text,
        run,
        folder,
        extra,
        batch_yield=batch_yield,
    )
    return status, name_ignored(payload, body, unused)


class PluginCheck(AcpClient):
    """A session with a plugin that tells its author what goes on.

    The rest is the code of real sessions, so that a check cannot be wrong
    about what paihuo does.
    """

    # All of it, so that no value of a variable in it is cut in two: see hide().
    stderr_keep = ACP_STDERR_MAX
    ending = False  # A signal sets it for the class: see check_plugin_command().

    def __init__(self, target, folder, report):
        AcpClient.__init__(self, "acp-check", target, folder)
        self.report = report
        self.talker = None  # The thread of talk().
        self.cut_off = False  # By a signal.
        self.strays = 0  # Lines on stdout that are no messages.
        self.stop_reason = None
        self.ended = None  # How: "itself", "asked" or "forced".

    def talk(self, prompt, multi_turn):
        """Everything before the end of the plugin, in a thread of its own.

        Raises KeyboardInterrupt if a signal comes first. The signal handler must
        not raise it: in the middle of a wait that would break a lock.
        """
        trouble = []

        def work():
            try:
                self.start_process()
                self.initialize_and_new()
                if prompt is not None:
                    check_turn(self, prompt, multi_turn)
            except BaseException as exc:
                trouble.append(exc)

        self.talker = threading.Thread(target=work, daemon=True)
        self.talker.start()
        while self.talker.is_alive():
            if self.ending:
                self.cut_off = True
                raise KeyboardInterrupt
            self.talker.join(0.02)
        if trouble:
            raise trouble[0]

    def say(self, mark, text):
        if not self.cut_off:  # Else it is no fault of the plugin.
            self.report.say(mark, text)

    def last_errors(self):
        return ""  # check_session() says it, once.

    def request(self, method, params, timeout):
        answer = AcpClient.request(self, method, params, timeout)
        self.say("ok", "%s: %s" % (method, json.dumps(answer, ensure_ascii=False)))
        return answer

    def _read_line(self, line):
        try:
            is_message = isinstance(json.loads(line.decode("utf-8")), dict)
        except ValueError:
            is_message = False
        if line.strip() and not is_message:
            self.strays += 1
        AcpClient._read_line(self, line)

    def _handle_agent_request(self, msg):
        method = one_line(msg.get("method"))
        if method == "session/request_permission":
            self.say("note", "it asks for a permission; the check gives none")
        else:
            self.say("note", "it asks for %s, which paihuo does not offer" % method)
        AcpClient._handle_agent_request(self, msg)

    def _take_file(self, content):
        listed = AcpClient._take_file(self, content)
        uri = one_line(content.get("uri"))
        if listed:
            self.say("ok", "file: " + uri)
        else:
            why = (
                'plugin.json needs "files": true, and the file has to be in '
                "_meta.paihuo.files; for the address and the limits see "
                '"Handing back files" in docs/plugins.md'
            )
            self.say("FAIL", "%s: %s" % (uri, why))
        return listed

    def _turn_fields(self, result):
        if isinstance(result, dict):
            self.stop_reason = result.get("stopReason")
        return AcpClient._turn_fields(self, result)

    def _check_agent(self, waiter):
        if self.cut_off:
            raise KeyboardInterrupt  # run_prompt() lets it pass and reads no log.
        AcpClient._check_agent(self, waiter)

    def kill(self):
        if self.proc is not None and self.ended is None:
            self._take_over()
            if self.proc.poll() is not None:
                self.ended = "itself"
            else:
                self.ended = "asked" if kill_process_group(self.proc) else "forced"
        AcpClient.kill(self)


class CheckReport(object):
    """Prints what a check finds, and counts what has to be fixed."""

    def __init__(self):
        self.failures = 0
        self.secrets = []

    def hide(self, names):
        """Print no value of these variables. A very short one is no secret."""
        values = [os.environ.get(name) or "" for name in names]
        # A RESULT: line may have only one line of a value.
        values += [line for value in values for line in value.splitlines()]
        values = {value for value in values if len(value) >= 4}
        # The longest first: a value may be a part of another one.
        self.secrets = sorted(values, key=len, reverse=True)

    def without_secrets(self, text):
        for secret in self.secrets:
            text = without_token(text, secret)
        return text

    def say(self, mark, text):
        self.failures += mark == "FAIL"
        text = self.without_secrets(text)
        lines = clean_text(clip(text)).splitlines() or [""]
        print("%-5s %s" % (mark, "\n      ".join(lines)), flush=True)


def check_manifest(folder, report):
    """Say everything about the manifest in a folder and return it."""
    # Elsewhere the folder may have any name, such as that of a repository.
    here = same_file(os.path.dirname(folder), PLUGINS_DIR)
    called = os.path.basename(folder)
    data, problems = read_manifest(folder, folder, called if here else None)
    names = data.get("env")
    names = list(filter(matches(ENV_NAME), names if isinstance(names, list) else []))
    report.hide(names)
    for problem in problems:
        report.say("FAIL", problem)
    if not problems:
        about = data["name"], data["version"], ", ".join(data["targets"])
        words = "plugin.json: %s %s, targets: %s" % about
        report.say("ok", "\n".join(filter(None, [words, data.get("about")])))
        for value in data.get("args") or []:
            path = resolve_acp_exec_path(value, folder)
            if path != value.strip() and not os.path.exists(path):
                words = "%s in args is taken for a path, but there is no %s"
                report.say("note", words % (json.dumps(value, ensure_ascii=False), path))
    for field in sorted(set(data) - set(PLUGIN_FIELDS)):
        report.say("note", "%s in plugin.json means nothing to this paihuo" % field)
    if not problems and called != data["name"]:
        report.say("note", "in plugins/ its folder has to be called " + data["name"])
    given = plugin_env(names)
    for name in names:
        if name not in os.environ:
            report.say("note", "%s in env is not set here" % name)
        elif name not in given:
            report.say("note", "%s in env is one that no plugin ever gets" % name)
    return data


def check_turn(client, prompt, multi_turn):
    """One turn, as after /start."""
    client.run_prompt(prompt)
    say = client.say
    text = read_acp_log(client.sid)
    if text:
        say("text", text)
    if client.activity == "failed":
        say("FAIL", "the turn failed: " + client.result[len("FAIL ") :])
        return
    how = "the turn ended with %s after %s s"
    say("ok", how % (shown(client.stop_reason), client.duration))
    if client.stop_reason not in ("end_turn", "cancelled") + ACP_CUT_SHORT:
        say("FAIL", "the answer to session/prompt needs a stopReason, mostly end_turn")
    cut_short = client.stop_reason in ACP_CUT_SHORT
    if not text and not cut_short:
        say("FAIL", "no text came: send it in session/update before that answer")
    found = extract_result_from_text(text)
    if found is not None:
        say("ok", "RESULT: " + found)
    elif cut_short:
        say("note", 'no RESULT: line, so the result is "%s"' % client.result)
    else:
        say("note", 'no RESULT: line; a task with "report": true asks for one')
    try:
        client.proc.wait(timeout=1 if multi_turn else 0)
    except subprocess.TimeoutExpired:
        return
    if multi_turn:
        say("FAIL", "it ended after the turn; then multi_turn has to be false")


def check_session(plugin, name, prompt, folder, report):
    """Start a plugin in a folder, talk to it as paihuo does, and end it."""
    # The check ends it, so that it can say how that went.
    target = dict(plugin_target(plugin, name, {}), multi_turn=True)
    client = PluginCheck(target, folder, report)
    try:
        client.talk(prompt, plugin["multi_turn"])
    except KeyboardInterrupt:
        report.say("FAIL", "the check was ended before it was done")
        return
    except Exception as exc:
        reason = "it did not get ready: " + client.describe(exc)
        if isinstance(exc, TimeoutError):
            reason += "; an answer is one line of JSON, and it has to be flushed"
        report.say("FAIL", reason)
        return
    finally:
        client.kill()
        client.talker.join(5)  # Else it could still write into the folder.
        for thread in (client.reader, client.err_reader):
            if thread is not None:
                thread.join(5)
        errors = AcpClient.last_errors(client)
        if errors:
            errors = report.without_secrets(errors)[-ACP_STDERR_TAIL:]
            words = "it wrote to stderr, which paihuo keeps in logs/:\n"
            report.say("note", words + errors)
    if client.strays:
        words = "%d lines on stdout were no messages; notes for people go to stderr"
        report.say("note", words % client.strays)
    if client.ended == "forced":
        report.say("FAIL", "it went on after SIGTERM, so that paihuo had to kill it")
    elif client.ended == "asked":
        report.say("ok", "the process ended when it was told to stop")
    elif prompt is None:
        report.say("FAIL", "it ended by itself before it was given a task")


def check_plugin(folder, name=None, prompt=None):
    """Try a plugin for its author. Returns 0 if it is fine, else 1.

    It needs no key, no plugins.json and no running paihuo, and what a session
    leaves behind goes away with a temporary folder.
    """
    global LOGS_DIR, REGISTRY_PATH
    report = CheckReport()
    folder = os.path.abspath(os.path.expanduser(folder))
    data = check_manifest(folder, report)
    if not report.failures:
        # The user has not decided about a permission yet, so it gets none.
        plugin = plugin_config(data, folder, "readonly", ACP_TURN_HARD_SEC)
        if name is not None and name not in plugin["targets"]:
            report.say("FAIL", "plugin.json has no target " + shown(name))
        else:
            with tempfile.TemporaryDirectory(prefix="paihuo-check-") as base:
                base = os.path.realpath(base)
                LOGS_DIR = os.path.join(base, "logs")
                REGISTRY_PATH = os.path.join(base, "registry.json")
                work = os.path.join(base, "workspace")
                os.mkdir(work)
                name = name or plugin["targets"][0]
                check_session(plugin, name, prompt, work, report)
    if report.failures:
        print("\nNot ready: %d to fix, see FAIL above." % report.failures)
        return 1
    print('\nReady to use. The README says how to enable it, see "Plugins".')
    return 0


def check_plugin_command(args):
    parser = argparse.ArgumentParser(
        prog="paihuo.py",
        allow_abbrev=False,
        description="Without arguments, paihuo starts its server.",
    )
    parser.add_argument(
        "--check-plugin", metavar="FOLDER", required=True, help="check a plugin instead"
    )
    parser.add_argument("--target", help="the target to try; without it, the first one")
    parser.add_argument("--prompt", help="also do one turn with this text")

    def refuse(message):
        raise SystemExit(parser.format_usage() + message)

    parser.error = refuse
    options = parser.parse_args(args)
    sys.stdout.reconfigure(errors="replace")  # A plugin may say what cannot be shown.
    signals = end_signals()

    def end(_signum, _frame):
        PluginCheck.ending = True  # No exception: see PluginCheck.talk().

    for signum in signals:
        signal.signal(signum, end)
    try:
        return check_plugin(options.check_plugin, options.target, options.prompt)
    finally:
        # A window that is closed can send two. The second one must not disturb
        # the end of Python either, which goes back to the default handlers.
        signal.pthread_sigmask(signal.SIG_BLOCK, signals)


# Nodes: a node is the paihuo of another machine. A target or a sid with its name
# in front goes there; this paihuo passes the question and the answer on. Every
# question has HOP_HEADER, and a paihuo that is asked with it uses only what is its
# own. So two machines can have each other in their config.
HOP_HEADER = "X-Paihuo-Hop"
NODE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
JSON_ESCAPE = re.compile(r'\\(?:u([0-9A-Fa-f]{4})|(["\\/]))')
NODE_LIST_SEC = 5
NODE_CALL_SEC = 90  # Longer than a node waits for its own Island.
NODE_WAIT_SEC = 25
NODE_GRACE_SEC = 3  # For the way of an answer, when the caller's time is up.
NODE_RETRY_SEC = 1
NODE_REASON_MAX = 300
NODE_VALUES_MAX = 500_000  # In one answer. A list of sessions of 5 MB has fewer.
NODE_START_FIELDS = ("text", "report", "folder", "model", "effort")
NODE_MAY_RUN = "the task may be running all the same: /sessions shows it"
NODE_DID_NOTHING = ("node unreachable", "node refused the key")


class NodeError(Exception):
    """The answer if a node gave none that can be passed on.

    `again` means that another try may help in a moment.
    """

    def __init__(self, status, error, node=None, reason="", again=False):
        Exception.__init__(self, error)
        self.status = status
        self.payload = {"error": error}
        if node:
            self.payload["node"] = node["name"]
        if reason:
            self.payload["stderr"] = clip(reason)
        self.again = again

    def in_words(self):
        words = join_texts(": ", self.payload["error"], self.payload.get("stderr"))
        return one_line(words)[:NODE_REASON_MAX]


def load_nodes():
    ensure_targets_file(NODES_PATH)
    out = {}
    for item in read_entries(NODES_PATH):
        name = item.get("name")
        if not isinstance(name, str) or not NODE_NAME.fullmatch(name):
            continue
        if "token" in item or "key" in item:
            warn_of_token("node", name)
            continue
        access = remote_access(item)
        # Every paihuo needs its key, and a query has no meaning here.
        if access is None or "?" in access["url"] or name in out:
            continue
        if access["token_env"] or access["token_file"]:
            out[name] = dict(access, name=name)
    return list(out.values())


def find_route(name, hop):
    """(node, name there) if a target or sid begins with a node, else None."""
    first, slash, rest = name.partition("/")
    nodes = load_nodes() if slash else []
    for node in nodes:
        if node["name"] == first:
            if hop:
                raise NodeError(400, "no second hop")
            return node, rest
    return None


def session_route(sid, hop):
    """Like find_route(), but a session of a node that is gone is not one of ours."""
    route = find_route(sid, hop)
    if route is None and "/" in sid:
        for key, entry in load_registry()["sessions"].items():
            if is_node_entry(entry) and (key == sid or key.startswith(sid)):
                raise NodeError(410, "node is gone")
    return route


def unescaped(found):
    return found.group(2) or chr(int(found.group(1), 16))


def without_key(answer, key):
    """The answer of a node without its key.

    A text in it may be JSON, and a reader of that sees what is escaped there.
    """

    def clean(text):
        text = without_token(text, key)
        plain = JSON_ESCAPE.sub(unescaped, text)
        return plain.replace(key, "[token]") if key in plain else text

    return map_strings(answer, clean)


def read_answer(status, raw, key):
    """The JSON object in an answer of a node. RemoteError if there is none."""
    if 300 <= status < 400:
        raise RemoteError("a redirect is not followed (HTTP %d)" % status)
    if status != 200 and not 400 <= status < 600:
        raise RemoteError("not a status of paihuo (HTTP %d)" % status)
    # Millions of tiny values would keep all other requests waiting. \u002c is a
    # comma as well.
    if raw.count(b",") + raw.count(b"\\u002") > NODE_VALUES_MAX:
        raise RemoteError("more than %d values" % NODE_VALUES_MAX)
    answer = parse_json(raw, strict=True)
    if not isinstance(answer, dict):
        # A proxy such as Tailscale Serve says 502 while paihuo restarts there.
        problem = "not a JSON object (HTTP %d)" % status
        raise RemoteError(problem, again=status >= 500)
    return without_key(answer, key)


def ask_node(
    node, method, path, limit, body=None, not_sure="", connect=REMOTE_CONNECT_SEC
):
    """One question to a node, never repeated; returns (status, JSON object).

    `not_sure` is for the reader of an error after the question went out.
    `connect` is how much of the time may go into the connection.
    """
    deadline = time.monotonic() + limit
    try:
        body = None if body is None else json_bytes(body)
    except RecursionError:  # Python can read somewhat deeper JSON than it can write.
        raise NodeError(400, "invalid json")
    key = None
    try:
        key = remote_token(node)
        conn = remote_connect(node["url"], min(limit, connect))
    except RemoteError as exc:
        reason = without_token(str(exc), key)
        raise NodeError(502, "node unreachable", node, reason, exc.again)
    path = urlsplit(node["url"]).path.rstrip("/") + path
    headers = remote_headers(key, body, {HOP_HEADER: "1"})
    most = REMOTE_ANSWER_MAX
    try:
        status, raw = remote_exchange(conn, deadline, most, method, path, body, headers)
        if status == 401:
            raise NodeError(502, "node refused the key", node)
        return status, read_answer(status, raw, key)
    except RemoteError as exc:
        reason = without_token(str(exc), key).replace("no answer: ", "", 1)
        reason = join_texts("; ", reason, not_sure)
        if exc.how in ("lost", "late"):
            raise NodeError(504, "no answer from node", node, reason, exc.again)
        raise NodeError(502, "invalid answer from node", node, reason, exc.again)


def named_here(node, data):
    """A copy of a JSON object with its sid as it is called on this machine."""
    sid = data.get("sid")
    if not isinstance(sid, str) or not sid:
        return data
    return dict(data, sid=node["name"] + "/" + sid)


def pass_on(node, status, payload):
    """The answer of a node as this paihuo gives it."""
    said = parse_json(payload.get("stdout"), strict=True)
    if isinstance(said, dict) and "sid" in said:
        payload = dict(payload, stdout=fit_show_json(named_here(node, said)))
    payload = named_here(node, payload)
    if not 200 <= status < 300:
        payload = dict(payload, node=node["name"])
    return status, payload


def start_on_node(node, name, target, body):
    """/start with a target of a node. The node checks all but the run."""
    try:
        run = task_run(body)
    except ValueError as exc:
        return 400, {"error": str(exc)}
    task = {key: body[key] for key in NODE_START_FIELDS if key in body}
    task["target"] = name
    status, payload = pass_on(
        node, *ask_node(node, "POST", "/start", NODE_CALL_SEC, task, NODE_MAY_RUN)
    )
    payload = dict(payload, node=node["name"])
    sid = payload.get("sid")
    if status == 200 and is_remote_id(sid):
        payload = with_dispatch(payload, sid, target, run, {"node": node["name"]})
    return status, payload


def details_elsewhere(said):
    """details() of what a node or Vibe Island says: anything, and a row has to stay small."""
    found = details(said)
    for key in ("duration_sec", "process_exit_code"):
        if type(found[key]) not in (int, float):
            found[key] = None
    if len(json.dumps(found.get("attention"))) > MAX_CHARS:
        found["attention"] = clip(found["attention"])
    return found


def post_to_node(path, sid, hop, fields=None, not_sure=""):
    """The answer of the node that has the session, None if this machine has it."""
    route = session_route(sid, hop)
    if route is None:
        return None
    node, name = route
    body = dict(fields or {}, sid=name)

    def ask():
        return ask_node(node, "POST", path, NODE_CALL_SEC, body, not_sure)

    # Only Vibe Island knows `steer`. With a session of paihuo it is a message like any other.
    steer = truthy(body.get("steer")) and not LOCAL_SID.fullmatch(name)
    answer = send_elsewhere(sid, ask, steer) if path == "/send" else ask()
    return pass_on(node, *answer)


def show_on_node(sid, hop, limit, offset, extract):
    route = session_route(sid, hop)
    if route is None:
        return None
    node, name = route
    query = {"sid": name, "limit": limit, "offset": offset or None, "extract": extract}
    query = {key: value for key, value in query.items() if value not in (None, "")}
    path = "/show?" + urlencode(query)
    return pass_on(node, *ask_node(node, "GET", path, NODE_CALL_SEC))


def node_waits(node, name, deadline):
    """Ask a node until the deadline, again and again, whether a session is over.

    Yields (status, payload, whether to ask again) after every try. One try is
    short, so that a connection that dies in silence costs little. If only the
    last one gets no answer, the node is slow, and what it said before counts.
    """
    known = None
    while True:
        asked = time.monotonic()
        left = deadline - asked
        seconds = max(1, int(min(left, NODE_WAIT_SEC) + 0.5))
        path = "/wait?" + urlencode({"sid": name, "timeout": seconds})
        limit = min(seconds + REMOTE_CONNECT_SEC, left + NODE_GRACE_SEC)
        connect = min(limit, REMOTE_CONNECT_SEC, max(1, left))
        try:
            status, payload = ask_node(node, "GET", path, limit, connect=connect)
            if status == 200 and "activity" not in payload:
                problem = "it does not say what the session does"
                raise NodeError(502, "invalid answer from node", node, problem)
            again = status == 200 and payload.get("timed_out") is True
        except NodeError as exc:
            status, payload, again = exc.status, exc.payload, exc.again
        now = time.monotonic()
        if status == 504 and again and known and now >= deadline:
            status, payload = 200, known
        known = payload if status == 200 else None
        yield status, payload, again
        now = time.monotonic()
        if status == 200 and deadline - now < 0.5:
            return
        time.sleep(max(0, min(deadline, asked + NODE_RETRY_SEC) - now))
        if time.monotonic() >= deadline:
            return


def wait_on_node(node, name, timeout_s):
    for status, payload, again in node_waits(node, name, time.monotonic() + timeout_s):
        if not again:
            break
    return pass_on(node, status, payload)


class NodeWatch(object):
    """The sessions of a run that are on nodes. A thread follows each of them."""

    def __init__(self, sids, deadline):
        self.deadline = deadline
        self.closed = False
        self.news = threading.Event()  # A session is over.
        self.asked = {}  # When the question went out whose answer is in the row.
        self.rows = {}
        self.threads = []
        for sid in sids:
            try:
                route = session_route(sid, False)
            except NodeError:
                route = None
            error = "no answer from node" if route else "node is gone"
            self.rows[sid] = self.row(sid, None, {"error": error})
            if route:
                args = (sid,) + route
                thread = threading.Thread(target=self.follow, args=args, daemon=True)
                self.threads.append(thread)
        for thread in self.threads:
            thread.start()

    @staticmethod
    def row(sid, activity, payload):
        said = {k: clip(payload[k]) for k in ("error", "stderr") if payload.get(k)}
        activity = activity and clip(activity)
        return {"sid": sid, "activity": activity, **details_elsewhere(payload), **said}

    def follow(self, sid, node, name):
        lost = None  # Since when the node does not know the session.
        asked = time.monotonic()
        for status, payload, _again in node_waits(node, name, self.deadline):
            if self.closed:
                return
            activity = payload.get("activity") if status == 200 else None
            if status == 404 and payload.get("error") == "sid not found":
                now, payload = time.monotonic(), {}
                lost = lost or now
                # Island may not list a session at once that has just begun.
                if LOCAL_SID.fullmatch(name) or now - lost >= WAIT_MISSING_SEC:
                    activity = "missing"
            else:
                lost = None
            self.asked[sid] = asked
            self.rows[sid] = row = not_from_before(self.row(sid, activity, payload), asked)
            if row["activity"] in RUN_DONE:
                self.news.set()
                return
            asked = time.monotonic()

    def take_last_answers(self):
        """The time is up, but the answers of the nodes may be on their way."""
        end = self.deadline + NODE_GRACE_SEC
        for thread in self.threads:
            thread.join(max(0, end - time.monotonic()))


def node_rows(node, path):
    """What a node lists under a path, with the names that this machine uses."""
    status, payload = ask_node(node, "GET", path, NODE_LIST_SEC)
    if status != 200:
        error = one_line(payload.get("error")) or "error"
        raise NodeError(status, "%s (HTTP %d)" % (error, status))
    kind, key = ("targets", "id") if path == "/targets" else ("sessions", "sid")
    said = parse_json(payload.get("stdout"), strict=True)
    if not isinstance(said, dict) or not isinstance(said.get(kind), list):
        raise NodeError(502, "invalid answer from node", node, "no list of " + kind)
    known = load_registry()["sessions"]
    out = []
    for row in objects(said[kind]):
        raw_id = row.get(key)
        if not is_remote_id(raw_id):
            continue
        name = node["name"] + "/" + raw_id
        row = dict(row, node=node["name"], **{key: name})
        if key == "id" and row.get("tier") not in ADAPTER_TIERS:
            row["tier"] = target_tier_for_id(raw_id)
        if key == "sid":
            entry = known.get(name)
            row["mine"] = is_node_entry(entry)
            row["run"] = entry.get("run") if row["mine"] else None
        out.append(row)
    return out


def ask_nodes(nodes, path):
    """Ask all nodes at the same time; returns a function that takes the answers.

    An answer is (rows, "ok") or ([], the reason in words), by name of the node.
    """
    deadline = time.monotonic() + NODE_LIST_SEC
    answers = {}

    def ask(node):
        try:
            answers[node["name"]] = node_rows(node, path), "ok"
        except NodeError as exc:
            answers[node["name"]] = [], exc.in_words()

    threads = [threading.Thread(target=ask, args=(n,), daemon=True) for n in nodes]
    for thread in threads:
        thread.start()

    def take():
        for thread in threads:
            thread.join(max(0, deadline - time.monotonic()))
        late = [], "no answer from node: timed out"
        return {node["name"]: answers.get(node["name"], late) for node in nodes}

    return take


def with_nodes(path, hop, own):
    """The answer of own() for a path, and after its rows those of the nodes."""
    nodes = [] if hop else load_nodes()
    take = ask_nodes(nodes, path)
    status, payload = own()
    if not nodes or status != 200:
        return status, payload
    answers = take()
    data = json.loads(payload["stdout"])
    kind = "targets" if path == "/targets" else "sessions"
    for rows, _state in answers.values():
        data[kind] = data[kind] + rows
    states = {name: state for name, (_rows, state) in answers.items()}
    stdout = json.dumps(data, ensure_ascii=False)
    return 200, dict(payload, stdout=stdout, nodes=states)


class Handler(BaseHTTPRequestHandler):
    server_version = "paihuo/" + VERSION
    sys_version = ""
    timeout = SOCKET_TIMEOUT_SEC  # socket reads and writes only, not /wait
    responded = False

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def parse_request(self):
        """Take UTF-8 in the address as if it were percent-encoded: curl does not do that.

        http.server takes each byte for a character, and some of them for spaces.
        """
        self.raw_requestline = re.sub(
            rb"[\x80-\xff]", lambda byte: b"%%%02X" % ord(byte[0]), self.raw_requestline
        )
        return super().parse_request()

    def _send(self, status, body, content_type, headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        length = {} if status == 204 else {"Content-Length": str(len(body))}
        self._send_head(status, content_type, dict(length, **(headers or {})))
        self.wfile.write(body)

    def _send_head(self, status, content_type, headers):
        self.responded = True
        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        for name, value in dict({"Cache-Control": "no-store"}, **headers).items():
            self.send_header(name, value)
        self.end_headers()

    def _send_json(self, status, payload, headers=None):
        self._send(status, json_bytes(payload), JSON_TYPE, headers)

    def _unauthorized(self):
        challenge = {"WWW-Authenticate": "Bearer"}
        self._send_json(401, {"error": "unauthorized"}, challenge)

    def _authorized(self):
        header = self.headers.get("Authorization") or ""
        scheme, _space, token = header.partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return False
        # http.server decodes header bytes as latin-1; compare the raw bytes.
        return hmac.compare_digest(
            token.encode("latin-1", "replace"), API_KEY.encode("utf-8")
        )

    def _read_json(self):
        raw = self._body()
        if raw is None:
            raise ValueError("body too large")
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"), parse_int=short_int)
        if not isinstance(data, dict):
            raise ValueError("JSON object required")
        return clean_strings(data)

    def _from_node(self):
        """Whether another paihuo asks. It gets only what is on this machine."""
        return self.headers.get(HOP_HEADER) is not None

    def _bad_local_sid(self, sid):
        """Answer for a local sid that cannot be used, instead of asking Island."""
        problem = local_sid_error(sid)
        if problem is None:
            return False
        self._send_json(*problem)
        return True

    def _show_extract_result(self, sid):
        status, payload = exec_show_extract_result(sid)
        self._send_json(status, payload)

    def _show_response(self, sid, limit, offset):
        status, payload = exec_show_response(sid, limit, offset)
        self._send_json(status, payload)

    def _mcp_admits(self):
        """Refuse a web page of another site; without Origin it is no web page.

        In DNS rebinding a page of http://evil.example gives that name our
        address, and Host and Origin agree. So they count only with https: we
        speak plain HTTP, and the name needs a certificate at a proxy that you
        run, such as Tailscale Serve, which passes on the Host of the client.
        """
        origin = self.headers.get("Origin")
        host = self.headers.get("Host") or ""
        if (
            origin is None
            or MCP_LOCAL_ORIGIN.fullmatch(origin)
            or (host and origin.lower() == "https://" + host.lower())
        ):
            return True
        self._send_json(403, _mcp_error(None, -32600, "Origin not allowed"))
        return False

    def _handle_mcp_post(self):
        raw = self._body()
        if not self._mcp_admits():
            return
        if raw is None:
            self._send_json(413, _mcp_error(None, -32600, "Body too large"))
            return
        if not raw:
            problem = "Empty or incomplete body"
            self._send_json(400, _mcp_error(None, -32700, problem))
            return
        try:
            data = json.loads(raw.decode("utf-8"), parse_int=short_int)
            data = map_strings(data, clean_text)
        except (ValueError, RecursionError):
            self._send_json(400, _mcp_error(None, -32700, "Parse error"))
            return
        # A newer client may name its own version until initialize has told it ours.
        first = isinstance(data, dict) and data.get("method") == "initialize"
        version = self.headers.get("MCP-Protocol-Version")
        if not first and version not in (None,) + MCP_SUPPORTED_VERSIONS:
            problem = "Unsupported MCP-Protocol-Version; supported: "
            problem += ", ".join(MCP_SUPPORTED_VERSIONS)
            self._send_json(400, _mcp_error(None, -32600, problem))
            return

        if isinstance(data, list):
            if not data:
                self._send_json(400, _mcp_error(None, -32600, "Invalid Request"))
                return
            responses = []
            for item in data:
                resp = answer_mcp_message(item, self._from_node())
                if resp is not None:
                    responses.append(resp)
            if not responses:
                self._send(202, b"", None)
                return
            self._send_json(200, responses)
            return

        if not isinstance(data, dict):
            self._send_json(400, _mcp_error(None, -32600, "Invalid Request"))
            return

        resp = answer_mcp_message(data, self._from_node())
        if resp is None:
            self._send(202, b"", None)
            return
        self._send_json(200, resp)

    def _a2a_card_response(self, path):
        """The public description of one target."""
        target = a2a_target(path, A2A_CARD_ENDS)
        if target is None:
            self._send_json(404, {"error": A2A_NO_TARGET})
            return
        card = a2a_card(target, self._own_origin())
        etag = hashlib.sha256(json_bytes(card)).hexdigest()[:32]
        headers = {"Cache-Control": "private, max-age=60", "ETag": '"%s"' % etag}
        self._send_json(200, card, headers)

    def _own_origin(self):
        """The address the client used, so that the card works through a proxy."""
        host = self.headers.get("Host") or ""
        if not HOST_HEADER.fullmatch(host):
            host = "%s:%d" % (HOST, self.server.server_address[1])
        # Tailscale Serve sets this header and keeps Host.
        https = self.headers.get("X-Forwarded-Proto") == "https"
        return ("https://" if https else "http://") + host

    def _body(self):
        """The whole request body, or None if it is too large.

        It is read before anything is refused: a client that is still sending
        sees a broken connection instead of an answer.
        """
        coding = self.headers.get("Transfer-Encoding") or ""
        if coding.strip().lower().endswith("chunked"):
            return read_chunks(self.rfile)
        length = self.headers.get("Content-Length") or ""
        length = int(length) if is_uint(length) else 0
        if length <= BODY_MAX:
            return self.rfile.read(length)
        left = min(length, A2A_DROP_MAX)
        while left > 0:
            piece = self.rfile.read(min(left, 65536))
            if not piece:
                break
            left -= len(piece)
        return None

    def _drop_body(self):
        """After an answer that did not wait for the body: take what still comes.

        Else the connection breaks, and a client that is still sending may never
        see the answer. The time is short, for the body may not come at all.
        """
        end = time.monotonic() + SOCKET_TIMEOUT_SEC
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(DROP_BODY_SEC)
            while time.monotonic() < end and self.rfile.read1(65536):
                pass
        except OSError:
            pass

    def _a2a_call_response(self, path, query):
        body = self._body()
        if not self._authorized():
            self._unauthorized()
            return
        target = a2a_target(path, A2A_CALL_ENDS)
        if target is None:
            self._send_json(404, {"error": A2A_NO_TARGET})
            return
        if body is None:
            problem = "The request is larger than %d bytes" % BODY_MAX
            error = A2aError("INVALID_REQUEST", problem)
            self._send_json(413, a2a_envelope(None, error=error.payload()))
            return
        version = self.headers.get("A2A-Version") or query.get("A2A-Version", [""])[0]
        kind = self.headers.get("Content-Type") or ""
        me = threading.current_thread()
        A2A_CALLS.add(me)
        try:
            self._answer_slowly(lambda: a2a_answer(target, body, kind, version))
        finally:
            A2A_CALLS.discard(me)

    def _answer_slowly(self, func):
        """Send what func() returns, and spaces before it for as long as it takes.

        Clients give up if they read nothing for some seconds. White space
        before JSON is legal. The length is not known then, so the end of the
        connection ends the body.
        """
        answer = []
        worker = threading.Thread(target=lambda: answer.append(func()), daemon=True)
        worker.start()
        worker.join(A2A_KEEP_ALIVE_SEC)
        while worker.is_alive():
            if not self.responded:
                self._send_head(200, JSON_TYPE, {})
            self.wfile.write(b" ")
            worker.join(A2A_KEEP_ALIVE_SEC)
        if self.responded:
            self.wfile.write(json_bytes(answer[0]))
        else:
            self._send_json(200, answer[0])

    def _run(self, route):
        try:
            route()
        except NodeError as exc:
            self._send_json(exc.status, exc.payload)

    def _guard(self, route):
        """Turn an unexpected error into a 500 instead of a dropped connection."""
        try:
            self._run(route)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except Exception:
            sys.stderr.write(traceback.format_exc())
            if not self.responded:
                self._send_json(500, {"error": "internal error"})

    def do_GET(self):
        self._guard(self._route_get)

    def do_POST(self):
        self._guard(self._route_post)

    def _events_response(self, qs):
        origin = self.headers.get("Origin")
        host = self.headers.get("Host") or ""
        if (
            origin is not None
            and not MCP_LOCAL_ORIGIN.fullmatch(origin)
            and not (host and origin.lower() == "https://" + host.lower())
        ):
            self._send_json(403, {"error": "Origin not allowed"})
            return
        once = (qs.get("once") or [""])[0].strip() in ("1", "true", "yes")
        keepalive = _sse_keepalive_sec()
        self.close_connection = True
        self._send_head(
            200,
            "text/event-stream; charset=utf-8",
            {
                "Cache-Control": "no-cache",
                "Connection": "close",
                "X-Accel-Buffering": "no",
            },
        )
        try:
            with EVENTS_COND:
                last_seq = EVENTS_SEQ
                reason = "snapshot"
            payload = events_snapshot_payload(last_seq, reason)
            self.wfile.write(b"event: status\ndata: " + json_bytes(payload) + b"\n\n")
            self.wfile.flush()
            if once:
                return
            while not STOPPING.is_set():
                with EVENTS_COND:
                    if EVENTS_SEQ == last_seq and not STOPPING.is_set():
                        EVENTS_COND.wait(timeout=keepalive)
                    if STOPPING.is_set():
                        break
                    cur_seq = EVENTS_SEQ
                    cur_reason = EVENTS_LAST_REASON
                if cur_seq > last_seq:
                    last_seq = cur_seq
                    payload = events_snapshot_payload(last_seq, cur_reason)
                    self.wfile.write(
                        b"event: status\ndata: " + json_bytes(payload) + b"\n\n"
                    )
                    self.wfile.flush()
                else:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def _route_get(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/health":
            self._send_json(200, health_payload())
            return
        if path.startswith(("/a2a/", "/.well-known/")):
            self._a2a_card_response(path)
            return

        if not self._authorized():
            self._unauthorized()
            return

        if path in ("/mcp", "/mcp/"):
            if not self._mcp_admits():
                return
            self._send_json(
                405,
                {"error": "SSE stream not supported on GET; use POST /mcp"},
                headers={"Allow": "POST, DELETE"},
            )
            return

        if path == "/events":
            self._events_response(qs)
            return
        if path == "/sessions":
            self._send_json(*exec_sessions(self._from_node()))
            return
        if path == "/pending":
            self._send_json(*exec_pending(self._from_node()))
            return
        if path == "/usage":
            self._send_json(*exec_island(["usage"]))
            return
        if path == "/earlier":
            limit = (qs.get("limit") or [""])[0].strip()
            self._send_json(*exec_earlier(limit))
            return
        if path == "/find":
            query = (qs.get("q") or [""])[0]
            timeout = (qs.get("timeout") or [""])[0].strip()
            self._send_json(*exec_find(query, timeout))
            return
        if path == "/wait":
            qs_all = parse_qs(parsed.query, keep_blank_values=True)
            sid_params = [v.strip() for v in qs_all.get("sid", [])]
            has_sids = "sids" in qs_all
            run = (qs.get("run") or [""])[0].strip()
            sids = None
            sid = ""
            if has_sids:
                if sid_params or run:
                    self._send_json(
                        400, {"error": "provide sid, sids, or run, not multiple"}
                    )
                    return
                raw_parts = []
                for entry in qs_all.get("sids", []):
                    raw_parts.extend(part.strip() for part in entry.split(","))
                if not raw_parts or not all(raw_parts):
                    self._send_json(
                        400,
                        {"error": "sids must be a non-empty comma-separated list"},
                    )
                    return
                sids = raw_parts
            elif len(sid_params) > 1:
                if run:
                    self._send_json(
                        400, {"error": "provide sid, sids, or run, not multiple"}
                    )
                    return
                if not all(sid_params):
                    self._send_json(
                        400, {"error": "sids must not contain empty values"}
                    )
                    return
                sids = sid_params
            else:
                sid = sid_params[0] if sid_params else ""
                if sid and run:
                    self._send_json(
                        400, {"error": "provide sid, sids, or run, not multiple"}
                    )
                    return
            if not sid and not sids and not run:
                self._send_json(400, {"error": "sid or run required"})
                return
            summary_opt = None
            if "summary" in qs_all:
                raw_summary = qs_all["summary"][-1]
                summary_opt, err = parse_bool_flag(raw_summary, "summary")
                if err:
                    self._send_json(400, {"error": err})
                    return
            timeout_raw = (qs.get("timeout") or [""])[0].strip()
            if not timeout_raw:
                timeout_s = WAIT_DEFAULT_SEC
            elif not is_uint(timeout_raw):
                self._send_json(400, {"error": "timeout must be an integer"})
                return
            else:
                timeout_s = int(timeout_raw)
                if timeout_s < 1:
                    self._send_json(400, {"error": "timeout must be >= 1"})
                    return
                if timeout_s > WAIT_MAX_SEC:
                    timeout_s = WAIT_MAX_SEC
            if sids is not None:
                self._send_json(
                    *exec_wait_sids(
                        sids,
                        timeout_s,
                        self._from_node(),
                        summary=(summary_opt is not False),
                    )
                )
                return
            if run:
                if get_batch_run(run) is not None:
                    self._send_json(
                        *exec_wait_batch(
                            run,
                            timeout_s,
                            summary=(summary_opt is not False),
                            hop=self._from_node(),
                        )
                    )
                    return
                if summary_opt is True:
                    self._send_json(
                        *exec_wait_run_summary(run, timeout_s, self._from_node())
                    )
                    return
                self._send_json(*exec_wait_run(run, timeout_s, self._from_node()))
                return
            self._send_json(*exec_wait_sid(sid, timeout_s, self._from_node()))
            return
        if path == "/targets":
            self._send_json(*exec_targets(self._from_node()))
            return
        if path == "/show":
            sid = (qs.get("sid") or [""])[0].strip()
            if not sid:
                self._send_json(400, {"error": "sid required"})
                return
            limit_raw = (qs.get("limit") or [""])[0].strip()
            offset_raw = (qs.get("offset") or [""])[0].strip()
            limit = None
            offset = 0
            if limit_raw:
                if not is_uint(limit_raw):
                    self._send_json(400, {"error": "limit must be an integer"})
                    return
                limit = int(limit_raw)
            if offset_raw:
                if not is_uint(offset_raw):
                    self._send_json(400, {"error": "offset must be an integer"})
                    return
                offset = int(offset_raw)
            extract = (qs.get("extract") or [""])[0].strip()
            answer = show_on_node(sid, self._from_node(), limit, offset, extract)
            if answer:
                self._send_json(*answer)
                return
            if self._bad_local_sid(sid):
                return
            if extract:
                if extract != "result":
                    self._send_json(400, {"error": "extract must be result"})
                    return
                self._show_extract_result(sid)
                return
            self._show_response(sid, limit, offset)
            return
        if path == "/tasks":
            pending = (qs.get("pending") or [""])[0]
            self._send_json(*exec_tasks(pending))
            return
        if path == "/inbox":
            limit = (qs.get("limit") or [""])[0].strip()
            self._send_json(*exec_inbox(limit))
            return

        self._send_json(404, {"error": "not found"})

    def _route_post(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path.startswith("/a2a/"):
            self._a2a_call_response(path, parse_qs(parsed.query))
            return

        if not self._authorized():
            self._unauthorized()
            self._drop_body()
            return

        if path in ("/mcp", "/mcp/"):
            self._handle_mcp_post()
            return

        try:
            body = self._read_json()
        except (ValueError, RecursionError):
            self._send_json(400, {"error": "invalid json"})
            return

        if path == "/start":
            status, payload = exec_start(body, self._from_node())
            self._send_json(status, payload)
            return

        if path == "/send":
            status, payload = exec_send(body, self._from_node())
            self._send_json(status, payload)
            return

        if path == "/archive":
            self._send_json(*exec_archive(body, self._from_node()))
            return

        if path == "/open":
            self._send_json(*exec_open(body, self._from_node()))
            return

        if path == "/stop":
            status, payload = exec_stop(body, self._from_node())
            self._send_json(status, payload)
            return

        if path == "/pause":
            if not isinstance(body, dict):
                self._send_json(400, {"error": "JSON object required"})
                return
            if "paused" in body:
                if not isinstance(body["paused"], bool):
                    self._send_json(400, {"error": "paused must be a boolean"})
                    return
                paused = body["paused"]
            else:
                paused = True
            self._send_json(200, set_dispatch_paused(paused))
            return

        if path == "/unpause":
            self._send_json(200, set_dispatch_paused(False))
            return

        if path in ("/resume", "/restart"):
            self._send_json(*exec_resume(path[1:], body, self._from_node()))
            return

        self._send_json(404, {"error": "not found"})

    def do_PUT(self):
        self._method_not_allowed()

    def do_DELETE(self):
        self._guard(self._route_delete)

    def _route_delete(self):
        path = urlparse(self.path).path
        if path in ("/mcp", "/mcp/"):
            if not self._authorized():
                self._unauthorized()
                return
            if self._mcp_admits():
                self._send(204, b"", None)
            return
        self._method_not_allowed()

    def do_PATCH(self):
        self._method_not_allowed()

    def _method_not_allowed(self):
        if urlparse(self.path).path != "/health" and not self._authorized():
            self._unauthorized()
            return
        self._send_json(405, {"error": "method not allowed"})


class Server(ThreadingHTTPServer):
    request_queue_size = 128  # With the default of 5, macOS refuses some of many.
    daemon_threads = True
    ending = False

    def server_bind(self):
        """Without the lookup of the host name, which takes half a minute on some Macs."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def service_actions(self):
        """Called between requests.

        Raised in the signal handler, the exception could be lost: Python drops
        it if it was just cleaning up an object.
        """
        if self.ending:
            raise SystemExit(0)

    def end(self, _signum, _frame):
        self.ending = True
        STOPPING.set()
        with DISPATCH_GATE_COND:
            DISPATCH_GATE_COND.notify_all()
        notify_events("stopping")


def listen_port():
    raw = os.environ.get("PAIHUO_PORT")
    if raw is None:
        return PORT
    if not is_uint(raw) or not 1 <= int(raw) <= 65535:
        raise SystemExit("PAIHUO_PORT must be a number from 1 to 65535, not %r" % raw)
    return int(raw)


def lock_folder():
    """Keep a second paihuo out: it would settle the sessions of this one.

    The lock lasts until the returned file is closed or the process ends.
    """
    lock = open_private(LOCK_PATH, 0)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("another paihuo is already running in " + BASE_DIR)
    return lock


def listen(port):
    try:
        return Server((HOST, port), Handler)
    except OSError as exc:
        raise SystemExit("cannot listen on %s:%s: %s" % (HOST, port, exc.strerror))


class Stderr(object):
    """Drops the lines that nobody takes: the disk of the service log may be full.

    An error there would cut off every request, for each of them has its line.
    """

    def __init__(self, stream):
        self.stream = stream

    def write(self, text):
        try:
            self.stream.write(text)
        except OSError:
            pass

    def flush(self):
        try:
            self.stream.flush()
        except OSError:
            pass


def end_signals():
    """The signals that end the program. nohup ignores SIGHUP; that has to stay so."""
    signals = [signal.SIGTERM, signal.SIGHUP, signal.SIGINT]
    return [s for s in signals if signal.getsignal(s) != signal.SIG_IGN]


def main():
    global FOLDER_ROOTS
    if CHECKING:
        raise SystemExit(check_plugin_command(sys.argv[1:]))
    sys.stderr = Stderr(sys.stderr)
    keep_days = read_keep_days()
    port = listen_port()
    FOLDER_ROOTS = read_folder_roots()
    _lock = lock_folder()
    ensure_logs_dir()
    ensure_targets_file(ACP_TARGETS_PATH)
    ensure_targets_file(CLI_TARGETS_PATH)
    load_a2a_targets()  # It creates the file, and warns of tokens in it.
    load_nodes()  # The same.
    load_plugins()  # It creates the file too, and warns of mistakes in it.
    httpd = listen(port)
    recover_sessions()
    if keep_days:
        remove_old_sessions(keep_days)
    start_acp_reaper(keep_days)
    signals = end_signals()
    for signum in signals:
        signal.signal(signum, httpd.end)
    if signal.SIGINT not in signals:
        # Still ignored here, but not by the agents: paihuo asks them to stop with it.
        signal.signal(signal.SIGINT, lambda _signum, _frame: None)
    sys.stderr.write("paihuo listening on http://%s:%s\n" % (HOST, port))
    try:
        httpd.serve_forever()
    finally:
        for signum in signals:
            signal.signal(signum, signal.SIG_IGN)
        httpd.server_close()
        stop_all("paihuo stopped")
        if httpd.ending:
            # All that the disk takes is saved, and stderr keeps nothing back. At its
            # own end, Python 3.9 can crash if a request is just starting a thread.
            os._exit(0)


if __name__ == "__main__":
    main()
