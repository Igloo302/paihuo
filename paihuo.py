#!/usr/bin/env python3
"""Minimal local HTTP wrapper around the Vibe Island CLI, ACP agents, and headless CLIs."""

from __future__ import annotations

import fcntl
import hmac
import importlib.util
import json
import os
import re
import secrets
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

VERSION = "0.1.0"
HOST = "127.0.0.1"
PORT = 8977
ISLAND = os.path.expanduser("~/.vibe-island/bin/island")
TIMEOUT_SEC = 60
MAX_CHARS = 6000
SHOW_DEFAULT_LIMIT = 20
WAIT_DEFAULT_SEC = 120
WAIT_MAX_SEC = 600
WAIT_POLL_SEC = 3
SOCKET_TIMEOUT_SEC = 30
WAIT_MISSING_SEC = 15
WAIT_DONE = ("waiting_for_input", "done", "failed")
HEALTH_ISLAND_SEC = 5
HEALTH_CACHE_SEC = 30
HEALTH_OLD_SEC = 60
HEALTH_LOCK = threading.Lock()
ISLAND_HEALTH = (float("-inf"), None)  # when Island answered, what it said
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
LOCAL_SID = re.compile(r"(?:acp|cli|grokbot|gemini)-[0-9a-z-]+")
CLEANUP_EVERY_SEC = 60 * 60
DAY_SEC = 24 * 60 * 60
KEEP_DAYS_MAX = 999999999
REGISTRY_THREAD_LOCK = threading.Lock()
LOCK_PATH = os.path.join(BASE_DIR, "paihuo.lock")
ACP_TARGETS_PATH = os.path.join(BASE_DIR, "acp-targets.json")
CLI_TARGETS_PATH = os.path.join(BASE_DIR, "cli-targets.json")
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
ACP_CANCEL_WAIT_SEC = 3
ACP_WRITE_SEC = 30
ACP_STDERR_MAX = 2_000_000
ACP_STDERR_TAIL = 2000
ACP_AUTH_REQUIRED = -32000
ACP_CUT_SHORT = ("refusal", "max_tokens", "max_turn_requests")
ACP_LIVE = {}
ACP_LIVE_LOCK = threading.Lock()
ACP_REAPER_STARTED = False
STOPPING = threading.Event()
FAIL_STOPPED = "FAIL stopped"


def resolve_acp_exec_path(value):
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
        return os.path.abspath(os.path.join(BASE_DIR, expanded))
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


API_KEY = load_or_create_key()


def clip(text):
    if text is None:
        return ""
    if not isinstance(text, str):
        text = text.decode("utf-8", "replace")
    if len(text) > MAX_CHARS:
        return text[:MAX_CHARS]
    return text


def is_uint(raw):
    """ASCII digits only: str.isdigit() also accepts characters int() rejects."""
    return UINT.fullmatch(raw) is not None


def clean_text(text):
    """Join split surrogate pairs; replace the ones left alone with U+FFFD."""
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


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
    """The two numbers that go with every session. An Island row has neither."""
    return {key: row.get(key) for key in ("duration_sec", "process_exit_code")}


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
            result = mutator(data)
            save_registry(data)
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


def lookup_island_session(sid):
    code, stdout, stderr, timed_out = run_island(["sessions"], clip_output=False)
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


def lookup_session(sid):
    row = lookup_local_session_row(sid)
    if row is not None:
        return row, None, ""
    if local_sid_error(sid):
        return None, "missing", ""
    return lookup_island_session(sid)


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
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def ensure_logs_dir():
    if not os.path.isdir(LOGS_DIR):
        os.makedirs(LOGS_DIR, 0o700)
    try:
        os.chmod(LOGS_DIR, 0o700)
    except OSError:
        pass


def ensure_acp_targets_file():
    if os.path.exists(ACP_TARGETS_PATH):
        return
    tmp_path = ACP_TARGETS_PATH + ".tmp"
    with open_private(tmp_path, os.O_TRUNC) as fh:
        fh.write("[]\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, ACP_TARGETS_PATH)


def parse_target_timeout(value, default):
    """The limit in whole seconds, `default` without one, None if it is bad."""
    if value is None:
        return default
    if type(value) is not int or not 1 <= value <= TARGET_TIMEOUT_MAX_SEC:
        return None
    return value


def load_acp_targets():
    ensure_acp_targets_file()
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


def acp_target_rows():
    rows = []
    for item in load_acp_targets():
        rows.append(
            {
                "id": "acp:" + item["name"],
                "label": item["name"],
                "agent": "acp",
                "agentKey": "acp",
                "folder": None,
            }
        )
    return rows


def merge_local_targets_stdout(stdout):
    data = json.loads(stdout)
    if not isinstance(data, dict):
        raise ValueError("unexpected targets payload")
    targets = data.get("targets")
    if not isinstance(targets, list):
        raise ValueError("targets is not a list")
    data["targets"] = (
        targets
        + acp_target_rows()
        + cli_target_rows()
        + grokbot_target_rows()
        + gemini_target_rows()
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


def is_local_entry(entry):
    """A session paihuo runs itself, as opposed to one that lives in Island."""
    return (
        is_acp_entry(entry)
        or is_cli_entry(entry)
        or is_grokbot_entry(entry)
        or is_gemini_entry(entry)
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


def resolve_local_sid(sid):
    return _resolve_sid(sid, is_local_entry)


def local_sid_error(sid):
    """Reject a local sid that names no session, or more than one."""
    if not sid.startswith(("acp-", "cli-", "grokbot-", "gemini-")) or resolve_local_sid(sid):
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
    """What a session with a live process is doing, or None without one."""
    with ACP_LIVE_LOCK:
        client = ACP_LIVE.get(sid)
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
        return bridge_job_state(job) if job is not None else None


def local_kind(entry):
    if is_cli_entry(entry):
        return "cli"
    if is_grokbot_entry(entry):
        return "grokbot"
    if is_gemini_entry(entry):
        return "gemini"
    return "acp"


def local_state(sid, entry):
    """activity, result and details; the result is None as long as there is none."""
    state = live_state(sid)
    if state is not None:
        return state
    if entry.get("activity") == "processing":
        # It ended after `entry` was read; the outcome is recorded before that.
        entry = registry_session(sid) or entry
    activity = entry.get("activity") or "done"
    result = conclusion(sid, entry) if activity != "processing" else None
    return dict(details(entry), activity=activity, result=result)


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
        "attention": "",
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


def update_registry_session(sid, fields):
    def mutate(data):
        entry = data["sessions"].get(sid)
        # A session stopped while it was still starting was never recorded.
        if isinstance(entry, dict):
            entry.update(fields)
        return entry

    return with_registry(mutate)


def acp_log_path(sid):
    return os.path.join(LOGS_DIR, sid + ".md")


def acp_stderr_path(sid):
    return os.path.join(LOGS_DIR, sid + ".stderr.log")


def read_acp_log(sid):
    try:
        with open(acp_log_path(sid), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except FileNotFoundError:
        return ""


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


def kill_process_group(proc):
    """SIGTERM the process group, then SIGKILL whatever is left of it."""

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
            return
        time.sleep(0.02)
    signal_group(signal.SIGKILL)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        sys.stderr.write("process %d did not exit\n" % proc.pid)


class AcpError(RuntimeError):
    """An error response from the agent. The session itself is still usable."""

    def __init__(self, error):
        error = error if isinstance(error, dict) else {"message": error}
        self.code = error.get("code")
        text = "acp error %s: %s" % (self.code, error.get("message"))
        if error.get("data"):
            text += " " + json.dumps(error["data"], ensure_ascii=False)
        RuntimeError.__init__(self, text)


class AcpClient(object):
    def __init__(self, sid, target, cwd):
        self.sid = sid
        self.target = target
        self.cwd = cwd
        self.permission = target["permission"]
        self.proc = None
        self.acp_session_id = None
        self.activity = "processing"
        self.expired = False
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

    def start_process(self):
        ensure_logs_dir()
        fd = os.open(
            acp_stderr_path(self.sid), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600
        )
        self.stderr_fh = os.fdopen(fd, "ab")
        cmd = [self.target["cmd"]] + list(self.target["args"])
        with self.lock:
            if self.closed:
                raise RuntimeError("session was stopped before it started")
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.cwd,
                start_new_session=True,
                bufsize=0,
            )
        os.set_blocking(self.proc.stdin.fileno(), False)
        self.reader = threading.Thread(target=self._read_stdout, daemon=True)
        self.err_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self.reader.start()
        self.err_reader.start()

    def _read_stderr(self):
        written = 0
        try:
            while True:
                chunk = self.proc.stderr.read(4096)
                if not chunk:
                    break
                self.stderr_tail = (self.stderr_tail + chunk)[-ACP_STDERR_TAIL:]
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
            settle_entry(self.sid, process_exit_code=self.exit_code)
        finally:
            drop_live_acp(self.sid)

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
        if msg.get("method") != "session/update":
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
        text = chunk_text(update)
        if not text:
            return
        self._append_turn_text(text, update.get("messageId"))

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
            if self.cancelled:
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

    def initialize_and_new(self):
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
        result = self.request(
            "session/new",
            {"cwd": self.cwd, "mcpServers": []},
            ACP_INIT_TIMEOUT_SEC,
        )
        if not isinstance(result, dict) or not isinstance(result.get("sessionId"), str):
            raise RuntimeError("session/new missing sessionId")
        self.acp_session_id = result.get("sessionId")
        self.began = time.monotonic()  # The first turn follows at once.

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
        """Claim the session for one turn, or return False if it is not idle.

        Runs in the request thread, so /wait and /show called right after /send
        already see the new turn.
        """
        with self.lock:
            if self.closed or self.activity == "processing":
                return False
            previous = self.activity, self.duration
            self.activity = "processing"
            self.began = self.last_active = time.monotonic()
            self.duration = None
            self.turn_done = threading.Event()
            self.turn_bytes = 0
            self.turn_truncated = False
            self.half_pair = ""
            self.at_line_start = True
            self.message_id = None
            self.tool_since_text = False
            self.open_tools.clear()
        try:
            with open_private(acp_log_path(self.sid), os.O_TRUNC):
                pass
            update_registry_session(
                self.sid,
                {
                    "activity": "processing",
                    "expired": False,
                    "result": "",
                    "settled": False,
                    "duration_sec": None,
                },
            )
        except OSError:
            with self.lock:
                self.activity, self.duration = previous
            raise
        return True

    def run_prompt(self, text):
        turn_done = self.turn_done
        lost = False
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
        try:
            if lost:
                self._cancel()
                self.kill()
            self._finish_turn(fields, lost)
            if self.eof and not lost:
                self.retire()
        finally:
            turn_done.set()

    def _finish_turn(self, fields, lost):
        """Record the outcome, then publish it.

        /wait reads self.activity, so the registry has to be written first, and
        a lost session has to have left its slot.
        """
        try:
            update_registry_session(self.sid, self._outcome(fields))
        except OSError as exc:
            sys.stderr.write("cannot record %s: %s\n" % (self.sid, exc))
        finally:
            if lost:
                drop_live_acp(self.sid)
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
        if "result" in fields:
            result = conclusion(self.sid, fields)
            self.result = fields["result"] = result and clean_text(result)
            fields["settled"] = True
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
        tail = self.stderr_tail.decode("utf-8", "replace").strip()
        message = "%s (exit code %s)" % (message, self.proc.returncode)
        return message + "\n" + tail if tail else message

    def _prompt_with_timeouts(self, text):
        with self.lock:
            msg_id = self.next_id
            self.next_id += 1
            waiter = {"event": threading.Event(), "response": None}
            self.pending[msg_id] = waiter
        self.last_rx = time.monotonic()
        start = time.monotonic()
        limit = self.target["timeout"]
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
        if self.stderr_fh:
            try:
                self.stderr_fh.close()
            except OSError:
                pass
        self.stderr_fh = None
        # The process is dead, so a blocked write has failed and freed the lock.
        if self.proc is not None and self.write_lock.acquire(timeout=1):
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            finally:
                self.write_lock.release()

    def stop(self, reason=""):
        """End the session. A turn cut short for `reason` is recorded as failed."""
        with self.lock:
            self.closed = True
            busy = self.activity == "processing"
            if self.stop_fields is None:
                failed = self.activity == "failed" or (busy and reason)
                activity = "failed" if failed else "done"
                self.stop_fields = {"activity": activity, "expired": True}
                if busy:
                    result = "FAIL " + reason if reason else FAIL_STOPPED
                    self.stop_fields["result"] = result
        if busy:
            self._cancel()
        self.kill()
        if busy:
            self.turn_done.wait(1)
        self._end_turn()
        try:
            update_registry_session(self.sid, self._outcome(self.stop_fields))
        finally:
            drop_live_acp(self.sid)
            with self.lock:
                self.activity = self.stop_fields["activity"]

    def close_if_failed(self):
        """Close the session to new turns if its last turn failed."""
        with self.lock:
            if self.closed or self.activity != "failed":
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


def admit_live_acp(client):
    """Take one of the ACP slots before the slow start, so starts cannot race.

    A session whose last turn failed can still be used, but not at the cost of
    new work: the one idle for longest makes room.
    """
    with ACP_LIVE_LOCK:
        if STOPPING.is_set():
            return False
        retired = None
        if len(ACP_LIVE) >= ACP_MAX_CONCURRENT:
            by_age = sorted(ACP_LIVE.values(), key=lambda c: c.last_active)
            retired = next((c for c in by_age if c.close_if_failed()), None)
            if retired is None:
                return False
            del ACP_LIVE[retired.sid]
        ACP_LIVE[client.sid] = client
    if retired is not None:
        retired.retire()
    return True


def no_slot(kind):
    if STOPPING.is_set():
        return 503, {"error": "paihuo is stopping"}
    return 429, {"error": kind + " concurrency limit"}


def get_live_acp(sid):
    real = resolve_acp_sid(sid) or sid
    with ACP_LIVE_LOCK:
        return ACP_LIVE.get(real), real


def drop_live_acp(sid):
    with ACP_LIVE_LOCK:
        ACP_LIVE.pop(sid, None)


def settle_entry(sid, **fields):
    """Mark a finished session as expired; a failed one stays failed."""
    entry = registry_session(sid) or {}
    fields["expired"] = True
    if entry.get("activity") != "failed":
        fields["activity"] = "done"
    update_registry_session(sid, fields)


def reap_acp_idle():
    now = time.monotonic()
    with ACP_LIVE_LOCK:
        clients = list(ACP_LIVE.values())
    for client in clients:
        if client.close_if_idle(now):
            client.retire()


def acp_reaper_loop(keep_days):
    cleaned = time.monotonic()
    while True:
        time.sleep(REAP_EVERY_SEC)
        try:
            reap_acp_idle()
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
    """Settle sessions whose process went away with the previous paihuo."""

    def mutate(data):
        for sid, entry in data["sessions"].items():
            if not is_local_entry(entry):
                continue
            if not entry.get("expired"):
                entry["expired"] = True
                if entry.get("activity") == "processing":
                    entry["activity"] = "failed"
                    entry["result"] = "FAIL paihuo restarted"
                elif entry.get("activity") != "failed":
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
    """A finished ACP or CLI session that nothing will write to again.

    Its sid becomes a file name, so it has to look like one paihuo made.
    """
    return (
        LOCAL_SID.fullmatch(sid) is not None
        and is_local_entry(entry)
        and bool(entry.get("expired"))
        and live_state(sid) is None
    )


def last_activity(sid, entry):
    """Epoch seconds of the start or the last log write, whichever is later."""
    try:
        at = datetime.strptime(entry.get("at"), "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return float("inf")  # Unknown, so never old enough to remove.
    times = [at.replace(tzinfo=timezone.utc).timestamp()]
    for path in (acp_log_path(sid), acp_stderr_path(sid)):
        try:
            times.append(os.lstat(path).st_mtime)
        except OSError:
            pass
    return max(times)


def remove_logs(sid):
    """Delete both logs of a session. False if one of them is still there."""
    gone = True
    for path in (acp_log_path(sid), acp_stderr_path(sid)):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            gone = False
            sys.stderr.write("cannot remove old log: %s\n" % exc)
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


def remove_old_sessions(keep_days):
    """Remove finished sessions without activity in the last keep_days days.

    The logs go first. If paihuo dies in between, the entry is still there and
    the next pass removes it; the other way round nothing would find the logs.
    """
    oldest = time.time() - keep_days * DAY_SEC
    old = [
        sid
        for sid, entry in load_registry()["sessions"].items()
        if is_over(sid, entry) and last_activity(sid, entry) < oldest
    ]
    gone = {sid for sid in old if remove_logs(sid)}
    if not gone:
        return
    try:
        forget_sessions(gone)
    except OSError as exc:
        sys.stderr.write("cannot forget old sessions: %s\n" % exc)


def stop_all(reason):
    """End every local session or job, side by side, and start no more."""
    STOPPING.set()
    with ACP_LIVE_LOCK:
        clients = list(ACP_LIVE.values())
    with CLI_LIVE_LOCK:
        jobs = list(CLI_LIVE)
    with GROKBOT_LIVE_LOCK:
        grok_jobs = list(GROKBOT_LIVE)
    with GEMINI_LIVE_LOCK:
        gemini_jobs = list(GEMINI_LIVE)
    calls = [(client.stop, (reason,)) for client in clients]
    calls += [(stop_cli_job, (sid, reason)) for sid in jobs]
    calls += [(stop_grokbot_job, (sid, reason)) for sid in grok_jobs]
    calls += [(stop_gemini_job, (sid, reason)) for sid in gemini_jobs]
    threads = [
        threading.Thread(target=func, args=args, daemon=True) for func, args in calls
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


FOLDER_MAX_CHARS = 4096
NO_FOLDER = "folder must be an existing directory"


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
    if FOLDER_ROOTS is not None:
        return any(names_below(root, path) is not None for root in FOLDER_ROOTS)
    home = os.path.expanduser("~")
    names = names_below(home, path)
    # Hidden folders and Library hold credentials, and home holds them all.
    if not names or names[0].startswith("."):
        return False
    return not same_file(os.path.join(home, names[0]), os.path.join(home, "Library"))


def exposes_paihuo(path):
    """True inside BASE_DIR, except in the workspace, and in every folder above it."""
    if names_below(path, os.path.realpath(BASE_DIR)) is not None:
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
            "except in workspace/, or in a folder above it"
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


def start_acp_session(name, text, run, folder):
    target = find_acp_target(name)
    if target is None:
        return 400, {"error": "unknown acp target"}
    cwd, refusal = agent_folder(folder)
    if refusal:
        return refusal
    sid = "acp-" + str(uuid.uuid4())
    client = AcpClient(sid, target, cwd)
    if not admit_live_acp(client):
        return no_slot("acp")
    try:
        client.start_process()
        client.initialize_and_new()
        record_dispatch(
            sid,
            "acp:" + name,
            run,
            extra={
                "kind": "acp",
                "folder": cwd,
                "activity": "processing",
                "result": "",
                "preview": text[:80],
                "expired": False,
                "permission": target["permission"],
            },
        )
    except Exception as exc:
        drop_live_acp(sid)
        reason = client.describe(exc)
        client.kill()
        return 502, {
            "error": "acp start failed",
            "stderr": clip(reason),
            "exit_code": 1,
            "stdout": "",
        }
    worker = threading.Thread(target=client.run_prompt, args=(text,), daemon=True)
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


def local_show_stdout(sid, limit, offset):
    real = resolve_local_sid(sid)
    if not real:
        return None
    text = read_acp_log(real)
    items = []
    if text:
        for line in text.splitlines():
            items.append({"text": line})
        if not items:
            items.append({"text": text})
    items = slice_items(items, limit, offset)
    return fit_show_json({"sid": real, "markdown": text, "items": items})


def acp_send(sid, text):
    client, real = get_live_acp(sid)
    entry = registry_session(real) if real else None
    if not is_acp_entry(entry) and client is None:
        return None
    if client is None or (isinstance(entry, dict) and entry.get("expired")):
        return 410, {"error": "acp session expired"}
    if client.proc is None or client.proc.poll() is not None:
        return 410, {"error": "acp session expired"}
    if not client.begin_turn():
        if client.closed:
            return 410, {"error": "acp session expired"}
        return 409, {"error": "acp turn in progress"}
    worker = threading.Thread(target=client.run_prompt, args=(text,), daemon=True)
    worker.start()
    return 200, {"exit_code": 0, "stdout": "", "stderr": "", "sid": real}


def acp_stop(sid):
    client, real = get_live_acp(sid)
    entry = registry_session(real) if real else None
    if client is None and not is_acp_entry(entry):
        return None
    if client is not None:
        client.stop()
    else:
        settle_entry(real)
    return 200, {"exit_code": 0, "stdout": "", "stderr": ""}


def archive_local(sid):
    """End the session if needed and hide it from /sessions. Its log stays."""
    real = resolve_local_sid(sid)
    if real is None:
        return None
    client, _real = get_live_acp(real)
    if client is not None:
        client.stop()
    stop_cli_job(real)
    stop_grokbot_job(real)
    stop_gemini_job(real)
    update_registry_session(real, {"archived": True, "expired": True})
    return 200, {"exit_code": 0, "stdout": "", "stderr": ""}


CLI_TURN_HARD_SEC = 600
CLI_MAX_CONCURRENT = 4
CLI_CHILD_WAIT_SEC = 1
CLI_STOP_WAIT_SEC = 3
CLI_RESULT_MAX = 300
CLI_NO_EXTRACT = "FAIL extract"
CLI_LIVE = {}
CLI_LIVE_LOCK = threading.Lock()


def _load_bridge_module(name):
    path = os.path.join(BASE_DIR, name + ".py")
    if not os.path.exists(path):
        return None
    mod_name = "paihuo_bridge_%s_%s" % (name, uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


grokbot_desktop = _load_bridge_module("grokbot_desktop")
gemini_web = _load_bridge_module("gemini_web")

GROKBOT_TARGET = "grokbot:desktop"
GROKBOT_TURN_HARD_SEC = 600
GROKBOT_MAX_CONCURRENT = 1
GROKBOT_LIVE = {}
GROKBOT_LIVE_LOCK = threading.Lock()

GEMINI_TARGET = "gemini:web"
GEMINI_TURN_HARD_SEC = 600
GEMINI_MAX_CONCURRENT = 1
GEMINI_LIVE = {}
GEMINI_LIVE_LOCK = threading.Lock()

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
    if looks_like_path and not raw.startswith("@") and "{prompt}" not in raw:
        return os.path.abspath(os.path.join(BASE_DIR, expanded))
    return raw


def ensure_cli_targets_file():
    if os.path.exists(CLI_TARGETS_PATH):
        return
    tmp_path = CLI_TARGETS_PATH + ".tmp"
    with open_private(tmp_path, os.O_TRUNC) as fh:
        fh.write("[]\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, CLI_TARGETS_PATH)


def parse_cli_extract(value):
    if value == "last-line":
        return "last-line", None
    if isinstance(value, str) and value.startswith("json-field:"):
        path = value[len("json-field:") :].strip()
        if path:
            return "json-field", path
    return None, None


def load_cli_targets():
    ensure_cli_targets_file()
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
        out.append(
            {
                "name": name.strip(),
                "cmd": resolve_cli_exec_path(cmd.strip()),
                "args": [resolve_cli_exec_path(a) for a in args],
                "extract": extract,
                "extract_kind": kind,
                "extract_path": path,
                "timeout": timeout,
            }
        )
    return out


def find_cli_target(name):
    for item in load_cli_targets():
        if item["name"] == name:
            return item
    return None


def cli_target_rows():
    rows = []
    for item in load_cli_targets():
        rows.append(
            {
                "id": "cli:" + item["name"],
                "label": item["name"],
                "agent": "cli",
                "agentKey": "cli",
                "folder": None,
            }
        )
    return rows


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
        payload = None
        stripped = text.strip()
        try:
            payload = json.loads(stripped)
        except (ValueError, json.JSONDecodeError, TypeError):
            for line in reversed(stripped.splitlines()):
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                    break
                except (ValueError, json.JSONDecodeError, TypeError):
                    payload = None
        if payload is None:
            return None
        value = json_field_value(payload, target.get("extract_path") or "")
        if isinstance(value, str):
            value = value.strip()
        return value or None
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


def run_cli_job(sid, target, prompt, cwd):
    with CLI_LIVE_LOCK:
        job = CLI_LIVE[sid]
    try:
        try:
            code, timed_out = run_cli_process(sid, job, target, prompt, cwd)
            stdout, stderr = read_acp_log(sid), read_cli_stderr(sid)
            fields = cli_outcome(job, target, code, stdout, stderr, timed_out)
            fields["result"] = conclusion(sid, dict(fields, kind="cli"))
        except OSError as exc:
            fields = {"activity": "failed", "result": "FAIL log error: %s" % exc}
        proc = job["proc"]
        fields["duration_sec"] = job["duration"]
        fields["process_exit_code"] = proc.returncode if proc is not None else None
        update_registry_session(sid, dict(fields, expired=True, settled=True))
    except OSError as exc:
        sys.stderr.write("cannot record %s: %s\n" % (sid, exc))
    finally:
        with CLI_LIVE_LOCK:
            CLI_LIVE.pop(sid, None)
        job["done"].set()


def run_cli_process(sid, job, target, prompt, cwd):
    """Run the command to its end, writing to the logs. Returns (code, timed_out).

    The code is None, with the system error in the stderr log, if it cannot start.
    """
    argv = [target["cmd"]] + fill_prompt_args(target["args"], prompt)
    ensure_logs_dir()
    with open_private(acp_log_path(sid), os.O_APPEND) as out, open_private(
        acp_stderr_path(sid), os.O_APPEND
    ) as err:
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
        kill_process_group(proc)
        timed_out = True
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
    try:
        conclusion = extract_cli_conclusion(stdout, target)
    except RecursionError:
        conclusion = None
    if code != 0:
        return {
            "activity": "failed",
            "result": cli_failure(code, stdout, conclusion, stderr),
            "preview": (stdout or stderr)[:80],
        }
    return {
        "activity": "failed" if conclusion is None else "done",
        "result": CLI_NO_EXTRACT if conclusion is None else conclusion,
        "preview": stdout[:80],
    }


def start_cli_session(name, text, run, folder):
    target = find_cli_target(name)
    if target is None:
        return 400, {"error": "unknown cli target"}
    cwd, refusal = agent_folder(folder)
    if refusal:
        return refusal
    sid = "cli-" + str(uuid.uuid4())
    job = {
        "proc": None,
        "activity": "processing",
        "began": None,
        "duration": None,
        "stopped": False,
        "reason": "",
        "done": threading.Event(),
    }
    with CLI_LIVE_LOCK:
        if STOPPING.is_set() or len(CLI_LIVE) >= CLI_MAX_CONCURRENT:
            return no_slot("cli")
        CLI_LIVE[sid] = job
    extra = {
        "kind": "cli",
        "folder": cwd,
        "activity": "processing",
        "result": "",
        "preview": text[:80],
        "expired": False,
        "extract": target["extract"],
    }
    try:
        record_dispatch(sid, "cli:" + name, run, extra=extra)
    except Exception:
        with CLI_LIVE_LOCK:
            CLI_LIVE.pop(sid, None)
        raise
    worker = threading.Thread(
        target=run_cli_job, args=(sid, target, text, cwd), daemon=True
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


def cli_send(sid, text):
    real = resolve_cli_sid(sid)
    entry = registry_session(real) if real else None
    live = None
    if real:
        with CLI_LIVE_LOCK:
            live = CLI_LIVE.get(real)
    if not is_cli_entry(entry) and live is None:
        return None
    return 400, {"error": "cli session cannot send"}


def stop_cli_job(sid, reason=""):
    """End a running job and wait until its outcome is recorded."""
    with CLI_LIVE_LOCK:
        job = CLI_LIVE.get(sid)
        if job is None:
            return False
        job["stopped"] = True
        job["reason"] = reason
        proc = job["proc"]
    if proc is not None:
        kill_process_group(proc)
    job["done"].wait(CLI_STOP_WAIT_SEC)
    return True


def cli_stop(sid):
    real = resolve_cli_sid(sid)
    if real is None:
        return None
    if not stop_cli_job(real):
        settle_entry(real)
    return 200, {"exit_code": 0, "stdout": "", "stderr": ""}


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


def grokbot_target_rows():
    if grokbot_desktop is None:
        return []
    return [
        {
            "id": GROKBOT_TARGET,
            "label": "Grok Bot desktop (experimental)",
            "agent": "grokbot",
            "agentKey": "grokbot",
            "folder": None,
        }
    ]


def gemini_target_rows():
    if gemini_web is None:
        return []
    return [
        {
            "id": GEMINI_TARGET,
            "label": "Gemini Web via Chrome CDP",
            "agent": "gemini",
            "agentKey": "gemini",
            "folder": None,
        }
    ]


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
            with GROKBOT_LIVE_LOCK:
                job["bot_id"] = bid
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
        except Exception as exc:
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
                    "result": "FAIL " + clip(" ".join(str(error).split())),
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
        update_registry_session(sid, dict(fields, expired=True, settled=True))
    except OSError as exc:
        sys.stderr.write("cannot record %s: %s\n" % (sid, exc))
    finally:
        if job["duration"] is None:
            job["duration"] = time_spent(began)
        with GROKBOT_LIVE_LOCK:
            GROKBOT_LIVE.pop(sid, None)
        job["done"].set()


def start_grokbot_session(text, run, bot_query):
    if grokbot_desktop is None:
        return 400, {"error": "unknown grokbot target"}
    sid = "grokbot-" + str(uuid.uuid4())
    job = _new_bridge_job()
    job["bot_id"] = None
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
    if grokbot_desktop is None:
        return 503, {"error": "grokbot bridge unavailable"}
    entry = registry_session(real) or {}
    bot_query = entry.get("bot_id") or entry.get("bot")
    job = _new_bridge_job()
    job["bot_id"] = entry.get("bot_id")
    with GROKBOT_LIVE_LOCK:
        if real in GROKBOT_LIVE:
            return 409, {"error": "grokbot turn in progress"}
        if STOPPING.is_set() or len(GROKBOT_LIVE) >= GROKBOT_MAX_CONCURRENT:
            return no_slot("grokbot")
        GROKBOT_LIVE[real] = job
    try:
        ensure_logs_dir()
        with open_private(acp_log_path(real), os.O_TRUNC):
            pass
        update_registry_session(
            real,
            {
                "activity": "processing",
                "expired": False,
                "result": "",
                "settled": False,
                "duration_sec": None,
            },
        )
    except Exception:
        with GROKBOT_LIVE_LOCK:
            GROKBOT_LIVE.pop(real, None)
        raise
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
        job["stop_event"].set()
        bot_id = job.get("bot_id")
    if bot_id and grokbot_desktop is not None:
        try:
            grokbot_desktop.interrupt(bot_id)
        except Exception:
            pass
    job["done"].wait(BRIDGE_STOP_WAIT_SEC)
    return True


def grokbot_stop(sid):
    real = resolve_grokbot_sid(sid)
    if real is None:
        return None
    if not stop_grokbot_job(real):
        settle_entry(real)
    return 200, {"exit_code": 0, "stdout": "", "stderr": ""}


def run_gemini_job(sid, prompt, target_id=None, tab_url=None, create_new=True):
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
            with GEMINI_LIVE_LOCK:
                job["target_id"] = tid
            try:
                update_registry_session(sid, {"target_id": tid})
            except OSError:
                pass

    try:
        try:
            result = gemini_web.run_turn(
                prompt,
                target_id=target_id,
                tab_url=tab_url,
                create_new=create_new,
                timeout=GEMINI_TURN_HARD_SEC,
                on_started=on_started,
                stop_event=job["stop_event"],
            )
        except Exception as exc:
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
                }
            else:
                fields = {
                    "activity": "failed",
                    "result": "FAIL " + clip(" ".join(str(error).split())),
                }
        else:
            extra_fields = {}
            if isinstance(result, dict):
                if result.get("target_id"):
                    extra_fields["target_id"] = result["target_id"]
                if result.get("url"):
                    extra_fields["tab_url"] = result["url"]
            text, fields = _bridge_outcome(
                stopped, reason, result, GEMINI_TURN_HARD_SEC, extra_fields, prompt
            )
        try:
            write_bridge_log(sid, text)
        except OSError as exc:
            fields = {"activity": "failed", "result": "FAIL log error: %s" % exc}
        fields["duration_sec"] = job["duration"]
        fields["process_exit_code"] = None
        update_registry_session(sid, dict(fields, expired=True, settled=True))
    except OSError as exc:
        sys.stderr.write("cannot record %s: %s\n" % (sid, exc))
    finally:
        if job["duration"] is None:
            job["duration"] = time_spent(began)
        with GEMINI_LIVE_LOCK:
            GEMINI_LIVE.pop(sid, None)
        job["done"].set()


def start_gemini_session(text, run):
    if gemini_web is None:
        return 400, {"error": "unknown gemini target"}
    sid = "gemini-" + str(uuid.uuid4())
    job = _new_bridge_job()
    job["target_id"] = None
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
    try:
        record_dispatch(sid, GEMINI_TARGET, run, extra=extra)
    except Exception:
        with GEMINI_LIVE_LOCK:
            GEMINI_LIVE.pop(sid, None)
        raise
    worker = threading.Thread(
        target=run_gemini_job, args=(sid, text, None, None, True), daemon=True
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


def gemini_send(sid, text):
    real = resolve_gemini_sid(sid)
    if real is None:
        return None
    if gemini_web is None:
        return 503, {"error": "gemini bridge unavailable"}
    entry = registry_session(real) or {}
    target_id = entry.get("target_id")
    tab_url = entry.get("tab_url")
    job = _new_bridge_job()
    job["target_id"] = target_id
    with GEMINI_LIVE_LOCK:
        if real in GEMINI_LIVE:
            return 409, {"error": "gemini turn in progress"}
        if STOPPING.is_set() or len(GEMINI_LIVE) >= GEMINI_MAX_CONCURRENT:
            return no_slot("gemini")
        GEMINI_LIVE[real] = job
    try:
        ensure_logs_dir()
        with open_private(acp_log_path(real), os.O_TRUNC):
            pass
        update_registry_session(
            real,
            {
                "activity": "processing",
                "expired": False,
                "result": "",
                "settled": False,
                "duration_sec": None,
            },
        )
    except Exception:
        with GEMINI_LIVE_LOCK:
            GEMINI_LIVE.pop(real, None)
        raise
    worker = threading.Thread(
        target=run_gemini_job, args=(real, text, target_id, tab_url, False), daemon=True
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
        job["stop_event"].set()
        target_id = job.get("target_id")
    if target_id and gemini_web is not None:
        try:
            gemini_web.interrupt(target_id)
        except Exception:
            pass
    job["done"].wait(BRIDGE_STOP_WAIT_SEC)
    return True


def gemini_stop(sid):
    real = resolve_gemini_sid(sid)
    if real is None:
        return None
    if not stop_gemini_job(real):
        settle_entry(real)
    return 200, {"exit_code": 0, "stdout": "", "stderr": ""}


MCP_SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MCP_DEFAULT_VERSION = "2025-03-26"
MCP_SERVER_INFO = {"name": "paihuo", "version": VERSION}

MCP_TOOLS = [
    {
        "name": "targets",
        "description": (
            "List available paihuo execution targets (Vibe Island agents, ACP targets, "
            "CLI targets, grokbot:desktop, gemini:web) with supported models and reasoning efforts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "start",
        "description": (
            "Start a new agent session on a target with a task prompt. "
            "Returns the created session id (sid) and initial output."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Target name from targets (e.g. claude, codex, acp:..., cli:..., grokbot:desktop, gemini:web).",
                },
                "text": {
                    "type": "string",
                    "description": "Task prompt or instruction to send to the target.",
                },
                "folder": {
                    "type": "string",
                    "description": "Optional working directory path on the host.",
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
                    "description": "Optional run/batch label to group multiple sessions.",
                },
                "report": {
                    "type": "boolean",
                    "description": "If true, appends a RESULT: line requirement for show(extract='result').",
                },
            },
            "required": ["target", "text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "wait",
        "description": (
            "Wait until a session (sid) or all sessions in a run finish "
            "(waiting_for_input, done, or failed) or until timeout."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sid": {
                    "type": "string",
                    "description": "Session id to wait for (provide sid or run).",
                },
                "run": {
                    "type": "string",
                    "description": "Run label to wait for all sessions in that run (provide sid or run).",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Max seconds to wait (1-600, default 120).",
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
            "Read output/transcript of a session, or extract its final RESULT: conclusion line."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sid": {
                    "type": "string",
                    "description": "Session id.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Optional max number of output items to return (0 returns none).",
                    "minimum": 0,
                },
                "offset": {
                    "type": "integer",
                    "description": "Optional offset from the latest item (default 0).",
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
]


def _clean_json_strings(value):
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, list):
        return [_clean_json_strings(item) for item in value]
    if isinstance(value, dict):
        return {
            clean_text(k) if isinstance(k, str) else k: _clean_json_strings(v)
            for k, v in value.items()
        }
    return value


def _parse_int_arg(value, name, min_val=None, max_val=None):
    if isinstance(value, bool):
        return None, "%s must be an integer" % name
    if isinstance(value, int):
        num = value
    elif isinstance(value, str) and is_uint(value.strip()):
        num = int(value.strip())
    else:
        return None, "%s must be an integer" % name
    if min_val is not None and num < min_val:
        return None, "%s must be >= %d" % (name, min_val)
    if max_val is not None and num > max_val:
        num = max_val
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
    if timed_out:
        return 504, {
            "exit_code": code,
            "stdout": clip(stdout),
            "stderr": stderr,
            "error": "timeout",
        }
    payload = {"exit_code": code, "stderr": stderr}
    try:
        payload["stdout"] = merge(stdout)
    except (ValueError, TypeError):
        payload["stdout"] = merge(nothing)
        if stdout.strip():
            note = "unexpected island output: " + stdout
            payload["stderr"] = clip("\n".join(filter(None, [stderr, note])))
        payload["island"] = "error"
    if code != 0:
        payload["island"] = "error"
    return 200, payload


def exec_targets():
    return exec_merged(
        ["start", "--list"],
        {"targets": []},
        lambda out: merge_local_targets_stdout(simplify_targets_stdout(out)),
    )


def exec_start(body):
    if not isinstance(body, dict):
        return 400, {"error": "JSON object required"}
    target = body.get("target")
    text = body.get("text")
    if not isinstance(target, str) or not target.strip():
        return 400, {"error": "target required"}
    if not isinstance(text, str) or text == "":
        return 400, {"error": "text required"}
    report = body.get("report")
    if report is not None and not isinstance(report, (bool, str, int)):
        return 400, {"error": "report must be a boolean"}
    run = body.get("run")
    if run is not None:
        if not isinstance(run, str) or not run.strip():
            return 400, {"error": "run must be a string"}
        run = run.strip()
    if truthy(report):
        text = text.rstrip() + "\n\n" + REPORT_SUFFIX
    target = target.strip()
    folder = body.get("folder")
    model = body.get("model")
    effort = body.get("effort")
    if folder is not None:
        if not isinstance(folder, str) or not folder:
            return 400, {"error": "folder must be a string"}
    if model is not None:
        if not isinstance(model, str) or not model:
            return 400, {"error": "model must be a string"}
    if effort is not None:
        if not isinstance(effort, str) or not effort:
            return 400, {"error": "effort must be a string"}
    if target.startswith("acp:"):
        status, payload = start_acp_session(target[4:], text, run, folder)
        return status, name_ignored(payload, body)
    if target.startswith("cli:"):
        status, payload = start_cli_session(target[4:], text, run, folder)
        return status, name_ignored(payload, body)
    if target == GROKBOT_TARGET or target.startswith("grokbot:"):
        if target != GROKBOT_TARGET:
            return 400, {"error": "unknown grokbot target"}
        status, payload = start_grokbot_session(text, run, model)
        return status, name_ignored(payload, body, ("folder", "effort"))
    if target == GEMINI_TARGET or target.startswith("gemini:"):
        if target != GEMINI_TARGET:
            return 400, {"error": "unknown gemini target"}
        status, payload = start_gemini_session(text, run)
        return status, name_ignored(payload, body, ("folder", "model", "effort"))
    args = ["start", target, text]
    if folder is not None:
        args.extend(["--folder", folder])
    if model is not None:
        args.extend(["--model", model])
    if effort is not None:
        args.extend(["--effort", effort])
    code, stdout, stderr, timed_out = run_island(args, clip_output=False)
    payload = clipped_payload(code, stdout, stderr)
    if timed_out:
        payload["error"] = "timeout"
        return 504, payload
    sid = parse_start_sid(stdout) if code == 0 else None
    if sid:
        try:
            record_dispatch(sid, target, run)
            payload["sid"] = sid
            if run:
                payload["run"] = run
        except OSError as exc:
            payload["registry_error"] = clip(str(exc))
    return 200, payload


def exec_wait_sid(sid, timeout_s):
    problem = local_sid_error(sid)
    if problem is not None:
        return problem
    deadline = time.monotonic() + timeout_s
    last_sid = sid
    last_activity = None
    while True:
        row, err, detail = lookup_session(sid)
        if err == "missing":
            return 404, {"error": "sid not found"}
        if err == "timeout":
            return 504, {"error": "timeout", "stderr": detail}
        if err:
            return 502, {"error": "sessions failed", "stderr": clip(detail)}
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


def exec_wait_run(run, timeout_s):
    sids = run_sids(run)
    if not sids:
        return 404, {"error": "run not found"}
    deadline = time.monotonic() + timeout_s
    last_rows = [{"sid": sid, "activity": None} for sid in sids]
    local_only = all(resolve_local_sid(sid) for sid in sids)
    last_seen = dict.fromkeys(sids, time.monotonic())
    while True:
        rows = []
        if not local_only:
            code, stdout, stderr, timed_out = run_island(
                ["sessions"], clip_output=False
            )
            if timed_out:
                return 504, {"error": "timeout", "stderr": stderr}
            if code != 0:
                return 502, {
                    "error": "sessions failed",
                    "stderr": clip(stderr or stdout),
                }
            try:
                _data, rows = parse_sessions_rows(stdout)
            except (ValueError, json.JSONDecodeError, TypeError):
                return 502, {
                    "error": "sessions failed",
                    "stderr": "failed to parse sessions",
                }
        rows = rows + local_session_rows(include_archived=True)
        last_rows = []
        all_done = True
        for sid in sids:
            row = match_session_row(rows, sid)
            activity = row.get("activity") if row is not None else None
            now = time.monotonic()
            if row is not None:
                last_seen[sid] = now
            elif now - last_seen[sid] >= WAIT_MISSING_SEC:
                # Archived or closed in Island: it will never report done.
                activity = "missing"
            last_rows.append(
                {"sid": sid, "activity": activity, **details(row or {})}
            )
            if activity not in WAIT_DONE and activity != "missing":
                all_done = False
        if all_done:
            return 200, {"run": run, "sessions": last_rows, "timed_out": False}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return 200, {"run": run, "sessions": last_rows, "timed_out": True}
        time.sleep(min(WAIT_POLL_SEC, remaining))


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
        return 200, {
            "exit_code": 0,
            "found": found is not None,
            "result": found if found is not None else "",
            "stderr": "",
            **details(state),
        }
    problem = local_sid_error(sid)
    if problem is not None:
        return problem
    code, stdout, stderr, timed_out = run_island(
        ["show", sid, "--limit", str(SHOW_EXTRACT_LIMIT)],
        clip_output=False,
    )
    if timed_out:
        return 504, {
            "exit_code": code,
            "stdout": "",
            "stderr": stderr,
            "error": "timeout",
            "found": False,
            "result": "",
            **details({}),
        }
    found = None
    if code == 0:
        try:
            found = extract_result_from_show(stdout)
        except (ValueError, json.JSONDecodeError, TypeError, KeyError):
            found = None
    return 200, {
        "exit_code": code,
        "found": found is not None,
        "result": found if found is not None else "",
        "stderr": clip(stderr),
        **details({}),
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


def exec_show(sid, limit=None, offset=0, extract=""):
    if not isinstance(sid, str) or not sid.strip():
        return 400, {"error": "sid required"}
    sid = sid.strip()
    if extract:
        if extract != "result":
            return 400, {"error": "extract must be result"}
        return exec_show_extract_result(sid)
    return exec_show_response(sid, limit, offset)


def _mcp_error(req_id, code, message, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _mcp_result(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _mcp_tool_result(status, payload, unwrap_stdout=False):
    is_error = status >= 400
    if isinstance(payload, dict):
        if payload.get("error"):
            is_error = True
        elif (
            isinstance(payload.get("exit_code"), int)
            and payload.get("exit_code") != 0
        ):
            is_error = True
    out = payload
    if (
        not is_error
        and unwrap_stdout
        and isinstance(payload, dict)
        and isinstance(payload.get("stdout"), str)
    ):
        try:
            parsed = json.loads(payload["stdout"])
            if isinstance(parsed, (dict, list)):
                out = parsed
        except (ValueError, json.JSONDecodeError, TypeError):
            pass
    text = json.dumps(out, ensure_ascii=False)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def _mcp_call_tool(name, arguments):
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return None, (-32602, "arguments must be an object")

    if name == "targets":
        status, payload = exec_targets()
        return _mcp_tool_result(status, payload, unwrap_stdout=True), None

    if name == "start":
        status, payload = exec_start(arguments)
        return _mcp_tool_result(status, payload, unwrap_stdout=False), None

    if name == "wait":
        sid = arguments.get("sid")
        run = arguments.get("run")
        sid = sid.strip() if isinstance(sid, str) else ""
        run = run.strip() if isinstance(run, str) else ""
        if not sid and not run:
            return _mcp_tool_result(400, {"error": "sid or run required"}), None
        timeout_raw = arguments.get("timeout")
        if timeout_raw is None or timeout_raw == "":
            timeout_s = WAIT_DEFAULT_SEC
        else:
            timeout_s, err = _parse_int_arg(
                timeout_raw, "timeout", min_val=1, max_val=WAIT_MAX_SEC
            )
            if err:
                return _mcp_tool_result(400, {"error": err}), None
        if run:
            status, payload = exec_wait_run(run, timeout_s)
        else:
            status, payload = exec_wait_sid(sid, timeout_s)
        return _mcp_tool_result(status, payload, unwrap_stdout=False), None

    if name == "show":
        sid = arguments.get("sid")
        if not isinstance(sid, str) or not sid.strip():
            return _mcp_tool_result(400, {"error": "sid required"}), None
        limit_raw = arguments.get("limit")
        offset_raw = arguments.get("offset")
        extract_raw = arguments.get("extract")
        limit = None
        offset = 0
        extract = ""
        if limit_raw is not None and limit_raw != "":
            limit, err = _parse_int_arg(limit_raw, "limit", min_val=0)
            if err:
                return _mcp_tool_result(400, {"error": err}), None
        if offset_raw is not None and offset_raw != "":
            offset, err = _parse_int_arg(offset_raw, "offset", min_val=0)
            if err:
                return _mcp_tool_result(400, {"error": err}), None
        if extract_raw is not None:
            if not isinstance(extract_raw, str):
                return _mcp_tool_result(400, {"error": "extract must be result"}), None
            extract = extract_raw.strip()
        status, payload = exec_show(sid, limit=limit, offset=offset, extract=extract)
        return _mcp_tool_result(status, payload, unwrap_stdout=(not extract)), None

    return None, (-32602, "Unknown tool: %s" % name)


def handle_mcp_message(msg):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _mcp_error(None, -32600, "Invalid Request")
    has_id = "id" in msg
    req_id = msg.get("id")
    method = msg.get("method")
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
        result, err = _mcp_call_tool(tool_name, params.get("arguments"))
        if err is not None:
            return _mcp_error(req_id, err[0], err[1])
        return _mcp_result(req_id, result)

    return _mcp_error(req_id, -32601, "Method not found: %s" % method)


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
    return "error", None


def island_health():
    """The last answer of ask_island_health(), renewed when it gets old.

    /health needs no key, so its callers must not start a process each. One of
    them asks Island. The others get the last answer, or wait for the new one
    if there is none or it is too old to be of use.
    """
    global ISLAND_HEALTH
    if not island_installed():
        return "missing", None
    when, answer = ISLAND_HEALTH
    too_old = time.monotonic() - when >= HEALTH_OLD_SEC
    if not HEALTH_LOCK.acquire(blocking=too_old):
        return answer
    try:
        when, answer = ISLAND_HEALTH
        if time.monotonic() - when >= HEALTH_CACHE_SEC:
            answer = ask_island_health()
            ISLAND_HEALTH = (time.monotonic(), answer)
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
    return {
        "status": "ok",
        "version": VERSION,
        "targets": {
            "island": count,
            "acp": count_targets(ACP_TARGETS_PATH, load_acp_targets),
            "cli": count_targets(CLI_TARGETS_PATH, load_cli_targets),
            "grokbot": len(grokbot_target_rows()),
            "gemini": len(gemini_target_rows()),
        },
        "island": state,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "paihuo/" + VERSION
    sys_version = ""
    timeout = SOCKET_TIMEOUT_SEC  # socket reads and writes only, not /wait
    responded = False

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, body, content_type, extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.responded = True
        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        if status != 204:
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, status, payload, extra_headers=None):
        self._send(
            status,
            json_bytes(payload),
            "application/json; charset=utf-8",
            extra_headers=extra_headers,
        )

    def _unauthorized(self):
        self._send_json(
            401,
            {"error": "unauthorized"},
            extra_headers={"WWW-Authenticate": "Bearer"},
        )

    def _authorized(self):
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            return False
        token = header[7:].strip()
        if not token:
            return False
        # http.server decodes header bytes as latin-1; compare the raw bytes.
        return hmac.compare_digest(
            token.encode("latin-1", "replace"), API_KEY.encode("utf-8")
        )

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        if length > 1_000_000:
            raise ValueError("body too large")
        raw = self.rfile.read(length)
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON object required")
        return {
            key: clean_text(value) if isinstance(value, str) else value
            for key, value in data.items()
        }

    def _island_response(self, args, timeout=TIMEOUT_SEC):
        code, stdout, stderr, timed_out = run_island(
            args, timeout=timeout, clip_output=False
        )
        payload = clipped_payload(code, stdout, stderr)
        if timed_out:
            payload["error"] = "timeout"
            self._send_json(504, payload)
            return
        self._send_json(200, payload)

    def _start_response(self, args, target, run):
        code, stdout, stderr, timed_out = run_island(args, clip_output=False)
        payload = clipped_payload(code, stdout, stderr)
        if timed_out:
            payload["error"] = "timeout"
            self._send_json(504, payload)
            return
        sid = parse_start_sid(stdout) if code == 0 else None
        if sid:
            try:
                record_dispatch(sid, target, run)
                payload["sid"] = sid
                if run:
                    payload["run"] = run
            except OSError as exc:
                payload["registry_error"] = clip(str(exc))
        self._send_json(200, payload)

    def _merged_response(self, args, empty, merge):
        status, payload = exec_merged(args, empty, merge)
        self._send_json(status, payload)

    def _sessions_response(self):
        self._merged_response(
            ["sessions"],
            {"sessions": []},
            lambda out: merge_local_sessions_stdout(simplify_sessions_stdout(out)),
        )

    def _pending_response(self):
        self._merged_response(
            ["sessions"],
            {"sessions": []},
            lambda out: filter_pending_sessions_stdout(
                merge_local_sessions_stdout(simplify_sessions_stdout(out))
            ),
        )

    def _targets_response(self):
        status, payload = exec_targets()
        self._send_json(status, payload)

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

    def _wait_response(self, sid, timeout_s):
        status, payload = exec_wait_sid(sid, timeout_s)
        self._send_json(status, payload)

    def _wait_run_response(self, run, timeout_s):
        status, payload = exec_wait_run(run, timeout_s)
        self._send_json(status, payload)

    def _handle_mcp_post(self):
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, _mcp_error(None, -32700, "Invalid Content-Length"))
            return
        if length <= 0:
            self._send_json(400, _mcp_error(None, -32700, "Empty body"))
            return
        if length > 1_000_000:
            self._send_json(413, _mcp_error(None, -32600, "Body too large"))
            return
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_json(400, _mcp_error(None, -32700, "Parse error"))
            return
        data = _clean_json_strings(data)

        if isinstance(data, list):
            if not data:
                self._send_json(400, _mcp_error(None, -32600, "Invalid Request"))
                return
            responses = []
            for item in data:
                resp = handle_mcp_message(item)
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

        resp = handle_mcp_message(data)
        if resp is None:
            self._send(202, b"", None)
            return
        self._send_json(200, resp)

    def _guard(self, route):
        """Turn an unexpected error into a 500 instead of a dropped connection."""
        try:
            route()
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

    def _route_get(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/health":
            self._send_json(200, health_payload())
            return

        if not self._authorized():
            self._unauthorized()
            return

        if path in ("/mcp", "/mcp/"):
            self._send_json(
                405,
                {"error": "SSE stream not supported on GET; use POST /mcp"},
                extra_headers={"Allow": "POST, DELETE"},
            )
            return

        if path == "/sessions":
            self._sessions_response()
            return
        if path == "/pending":
            self._pending_response()
            return
        if path == "/usage":
            self._island_response(["usage"])
            return
        if path == "/earlier":
            limit_raw = (qs.get("limit") or [""])[0].strip()
            if not limit_raw:
                limit = 20
            elif not is_uint(limit_raw):
                self._send_json(400, {"error": "limit must be an integer"})
                return
            else:
                limit = int(limit_raw)
                if limit < 1:
                    self._send_json(400, {"error": "limit must be >= 1"})
                    return
                if limit > 50:
                    limit = 50
            self._island_response(["earlier", "--limit", str(limit)])
            return
        if path == "/find":
            query = (qs.get("q") or [""])[0]
            if not query.strip():
                self._send_json(400, {"error": "q required"})
                return
            timeout_raw = (qs.get("timeout") or [""])[0].strip()
            if not timeout_raw:
                timeout_s = 30
            elif not is_uint(timeout_raw):
                self._send_json(400, {"error": "timeout must be an integer"})
                return
            else:
                timeout_s = int(timeout_raw)
                if timeout_s < 1:
                    self._send_json(400, {"error": "timeout must be >= 1"})
                    return
                timeout_s = min(timeout_s, WAIT_MAX_SEC)
            self._island_response(
                ["find", query, "--timeout", str(timeout_s)],
                timeout=max(TIMEOUT_SEC, timeout_s + 5),
            )
            return
        if path == "/wait":
            sid = (qs.get("sid") or [""])[0].strip()
            run = (qs.get("run") or [""])[0].strip()
            if not sid and not run:
                self._send_json(400, {"error": "sid or run required"})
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
            if run:
                self._wait_run_response(run, timeout_s)
                return
            if self._bad_local_sid(sid):
                return
            self._wait_response(sid, timeout_s)
            return
        if path == "/targets":
            self._targets_response()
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
            if self._bad_local_sid(sid):
                return
            extract = (qs.get("extract") or [""])[0].strip()
            if extract:
                if extract != "result":
                    self._send_json(400, {"error": "extract must be result"})
                    return
                self._show_extract_result(sid)
                return
            self._show_response(sid, limit, offset)
            return
        if path == "/tasks":
            args = ["tasks"]
            pending = (qs.get("pending") or [""])[0].strip()
            if truthy(pending):
                args.append("--pending")
            self._island_response(args)
            return
        if path == "/inbox":
            args = ["inbox"]
            limit = (qs.get("limit") or [""])[0].strip()
            if limit:
                if not is_uint(limit):
                    self._send_json(400, {"error": "limit must be an integer"})
                    return
                args.extend(["--limit", limit])
            self._island_response(args)
            return

        self._send_json(404, {"error": "not found"})

    def _route_post(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if not self._authorized():
            self._unauthorized()
            return

        if path in ("/mcp", "/mcp/"):
            self._handle_mcp_post()
            return

        try:
            body = self._read_json()
        except (ValueError, json.JSONDecodeError):
            self._send_json(400, {"error": "invalid json"})
            return

        if path == "/start":
            status, payload = exec_start(body)
            self._send_json(status, payload)
            return

        if path == "/send":
            sid = body.get("sid")
            text = body.get("text")
            if not isinstance(sid, str) or not sid.strip():
                self._send_json(400, {"error": "sid required"})
                return
            if not isinstance(text, str) or text == "":
                self._send_json(400, {"error": "text required"})
                return
            sid = sid.strip()
            if self._bad_local_sid(sid):
                return
            acp_result = acp_send(sid, text)
            if acp_result is not None:
                status, payload = acp_result
                self._send_json(status, payload)
                return
            cli_result = cli_send(sid, text)
            if cli_result is not None:
                status, payload = cli_result
                self._send_json(status, payload)
                return
            grok_result = grokbot_send(sid, text)
            if grok_result is not None:
                status, payload = grok_result
                self._send_json(status, payload)
                return
            gemini_result = gemini_send(sid, text)
            if gemini_result is not None:
                status, payload = gemini_result
                self._send_json(status, payload)
                return
            args = ["send", sid, text]
            if truthy(body.get("steer")):
                args.append("--steer")
            self._island_response(args)
            return

        if path == "/archive":
            sid = body.get("sid")
            if not isinstance(sid, str) or not sid.strip():
                self._send_json(400, {"error": "sid required"})
                return
            if self._bad_local_sid(sid.strip()):
                return
            local_result = archive_local(sid.strip())
            if local_result is not None:
                status, payload = local_result
                self._send_json(status, payload)
                return
            self._island_response(["archive", sid.strip()])
            return

        if path in ("/stop", "/resume", "/restart"):
            sid = body.get("sid")
            if not isinstance(sid, str) or not sid.strip():
                self._send_json(400, {"error": "sid required"})
                return
            sid = sid.strip()
            if self._bad_local_sid(sid):
                return
            if path == "/stop":
                acp_result = acp_stop(sid)
                if acp_result is not None:
                    status, payload = acp_result
                    self._send_json(status, payload)
                    return
                cli_result = cli_stop(sid)
                if cli_result is not None:
                    status, payload = cli_result
                    self._send_json(status, payload)
                    return
                grok_result = grokbot_stop(sid)
                if grok_result is not None:
                    status, payload = grok_result
                    self._send_json(status, payload)
                    return
                gemini_result = gemini_stop(sid)
                if gemini_result is not None:
                    status, payload = gemini_result
                    self._send_json(status, payload)
                    return
            elif resolve_acp_sid(sid):
                self._send_json(400, {"error": "acp session cannot resume or restart"})
                return
            elif resolve_cli_sid(sid):
                self._send_json(400, {"error": "cli session cannot resume or restart"})
                return
            elif resolve_grokbot_sid(sid):
                self._send_json(400, {"error": "grokbot session cannot resume or restart"})
                return
            elif resolve_gemini_sid(sid):
                self._send_json(400, {"error": "gemini session cannot resume or restart"})
                return
            self._island_response([path[1:], sid])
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


def _exit_on_signal(_signum, _frame):
    raise SystemExit(0)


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
        return ThreadingHTTPServer((HOST, port), Handler)
    except OSError as exc:
        raise SystemExit("cannot listen on %s:%s: %s" % (HOST, port, exc.strerror))


def main():
    global FOLDER_ROOTS
    keep_days = read_keep_days()
    port = listen_port()
    FOLDER_ROOTS = read_folder_roots()
    _lock = lock_folder()
    ensure_logs_dir()
    ensure_acp_targets_file()
    ensure_cli_targets_file()
    httpd = listen(port)
    recover_sessions()
    if keep_days:
        remove_old_sessions(keep_days)
    start_acp_reaper(keep_days)
    # nohup ignores SIGHUP, and that has to stay so.
    signals = [signal.SIGTERM, signal.SIGHUP]
    signals = [s for s in signals if signal.getsignal(s) != signal.SIG_IGN]
    for signum in signals:
        signal.signal(signum, _exit_on_signal)
    sys.stderr.write("paihuo listening on http://%s:%s\n" % (HOST, port))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for signum in signals:
            signal.signal(signum, signal.SIG_IGN)
        httpd.server_close()
        stop_all("paihuo stopped")


if __name__ == "__main__":
    main()
