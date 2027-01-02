"""Read-only dispatch history and compression stats from registry rows and log sizes.

Stdlib only; used by paihuo.py and tests with fixtures.
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

HISTORY_DEFAULT = 20
HISTORY_MAX = 100

FAIL_RESULT = re.compile(r"^FAIL(?:$|[ :])")
LOCAL_PREFIXES = ("acp:", "cli:", "a2a:", "grokbot:", "gemini:", "doubao:")
LOCAL_KINDS = frozenset(("cli", "acp", "a2a", "grokbot", "gemini", "doubao"))


def is_dispatch_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    node = entry.get("node")
    if isinstance(node, str) and node.strip():
        return False
    target = entry.get("target")
    if not isinstance(target, str) or not target.strip():
        return False
    kind = entry.get("kind")
    if isinstance(kind, str) and kind in LOCAL_KINDS:
        return True
    return any(target.startswith(prefix) for prefix in LOCAL_PREFIXES)


def status_of(activity: Any, result: Any) -> str:
    if activity == "failed":
        return "failed"
    if activity in (None, ""):
        activity = "done"
    if activity in ("processing", "queued"):
        return "running"
    if activity not in ("done", "waiting_for_input"):
        return "running"
    return "failed" if FAIL_RESULT.match(str(result or "")) else "ok"


def _percentile(values: Sequence[float], part: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * part / 100.0
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[int(rank)]
    weight = rank - low
    return ordered[low] + (ordered[high] - ordered[low]) * weight


def parse_target_filter(value: Any, *, given: bool) -> Tuple[Optional[str], Optional[str]]:
    if not given:
        return None, None
    if not isinstance(value, str) or not value.strip():
        return None, "target must be a non-empty string"
    return value.strip(), None


def parse_range_stamp(value: Any, parse_created: Callable[[Any], Optional[float]]) -> Tuple[Optional[float], Optional[str]]:
    if value is None or value == "":
        return None, None
    if not isinstance(value, str):
        return None, "must be an ISO 8601 UTC timestamp"
    stamp = value.strip()
    if not stamp:
        return None, None
    found = parse_created(stamp)
    if found is None:
        return None, "must be an ISO 8601 UTC timestamp"
    return found, None


def history_row(
    sid: str,
    entry: Mapping[str, Any],
    *,
    raw_output_chars: int,
    conclusion_chars: int,
    activity: Any = None,
    result: Any = None,
) -> Dict[str, Any]:
    activity = entry.get("activity") if activity is None else activity
    result = entry.get("result") if result is None else result
    status = status_of(activity, result)
    row: Dict[str, Any] = {
        "target": entry.get("target"),
        "status": status,
        "activity": activity or "done",
        "duration_sec": entry.get("duration_sec"),
        "exit_code": entry.get("process_exit_code"),
        "raw_output_chars": raw_output_chars,
        "conclusion_chars": conclusion_chars,
        "sid": sid,
    }
    run = entry.get("run")
    if isinstance(run, str) and run.strip():
        row["run"] = run.strip()
    at = entry.get("at")
    if at is not None:
        row["at"] = at
    return row


def collect_rows(
    sessions: Mapping[str, Any],
    *,
    parse_created: Callable[[Any], Optional[float]],
    raw_chars_for: Callable[[str], int],
    conclusion_chars_for: Callable[[str, Mapping[str, Any]], int],
    since: Optional[float] = None,
    until: Optional[float] = None,
    target_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    rows: List[Tuple[float, str, Dict[str, Any]]] = []
    for sid, entry in sessions.items():
        if not isinstance(entry, dict) or not is_dispatch_entry(entry):
            continue
        target = str(entry.get("target") or "")
        if target_filter is not None and target != target_filter:
            continue
        at_sec = parse_created(entry.get("at"))
        if since is not None and (at_sec is None or at_sec < since):
            continue
        if until is not None and (at_sec is None or at_sec > until):
            continue
        row = history_row(
            sid,
            entry,
            raw_output_chars=raw_chars_for(sid),
            conclusion_chars=conclusion_chars_for(sid, entry),
        )
        sort_key = at_sec if at_sec is not None else float("-inf")
        rows.append((sort_key, sid, row))
    rows.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [row for _key, _sid, row in rows]


def aggregate_stats(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    total = len(rows)
    ok = sum(1 for row in rows if row.get("status") == "ok")
    failed = sum(1 for row in rows if row.get("status") == "failed")
    finished = ok + failed
    durations: List[float] = []
    raw_sum = 0
    conclusion_sum = 0
    for row in rows:
        duration = row.get("duration_sec")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool):
            durations.append(float(duration))
        raw = row.get("raw_output_chars")
        conc = row.get("conclusion_chars")
        if isinstance(raw, int) and raw >= 0:
            raw_sum += raw
        if isinstance(conc, int) and conc >= 0:
            conclusion_sum += conc
    compression = None
    if conclusion_sum > 0:
        compression = round(raw_sum / conclusion_sum, 3)
    return {
        "count": total,
        "finished": finished,
        "ok": ok,
        "failed": failed,
        "success_rate": round(ok / finished, 4) if finished else None,
        "raw_output_chars": raw_sum,
        "conclusion_chars": conclusion_sum,
        "compression_ratio": compression,
        "duration_sec": {
            "min": min(durations) if durations else None,
            "max": max(durations) if durations else None,
            "mean": round(sum(durations) / len(durations), 3) if durations else None,
            "p50": _percentile(durations, 50),
            "p90": _percentile(durations, 90),
        },
    }


def stats_by_target(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    buckets: Dict[str, List[Mapping[str, Any]]] = {}
    for row in rows:
        target = str(row.get("target") or "")
        buckets.setdefault(target, []).append(row)
    by_target = {target: aggregate_stats(bucket) for target, bucket in sorted(buckets.items())}
    return {"targets": by_target, **aggregate_stats(rows)}


def history_payload(
    sessions: Mapping[str, Any],
    *,
    limit: int,
    parse_created: Callable[[Any], Optional[float]],
    raw_chars_for: Callable[[str], int],
    conclusion_chars_for: Callable[[str, Mapping[str, Any]], int],
    since: Optional[float] = None,
    until: Optional[float] = None,
    target_filter: Optional[str] = None,
) -> Dict[str, Any]:
    rows = collect_rows(
        sessions,
        parse_created=parse_created,
        raw_chars_for=raw_chars_for,
        conclusion_chars_for=conclusion_chars_for,
        since=since,
        until=until,
        target_filter=target_filter,
    )
    total = len(rows)
    shown = rows[:limit]
    return {"total": total, "history": shown}


def stats_payload(
    sessions: Mapping[str, Any],
    *,
    parse_created: Callable[[Any], Optional[float]],
    raw_chars_for: Callable[[str], int],
    conclusion_chars_for: Callable[[str, Mapping[str, Any]], int],
    since: Optional[float] = None,
    until: Optional[float] = None,
    target_filter: Optional[str] = None,
    since_stamp: Optional[str] = None,
    until_stamp: Optional[str] = None,
) -> Dict[str, Any]:
    rows = collect_rows(
        sessions,
        parse_created=parse_created,
        raw_chars_for=raw_chars_for,
        conclusion_chars_for=conclusion_chars_for,
        since=since,
        until=until,
        target_filter=target_filter,
    )
    body = stats_by_target(rows)
    if since_stamp:
        body["since"] = since_stamp
    if until_stamp:
        body["until"] = until_stamp
    if target_filter is not None:
        body["target"] = target_filter
    return body