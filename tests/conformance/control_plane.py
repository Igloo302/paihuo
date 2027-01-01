"""Checks for the control-plane gate and SSE stream (SPEC.md section 2.6)."""

import json

from .client import check, every, is_count, is_text, must


def _parse_sse(raw):
    """Parse SSE frames as a list of (event_name, parsed_data_or_none)."""
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
    frames = []
    event_name = None
    data_lines = []
    for line in text.split("\n"):
        if not line:
            if data_lines:
                try:
                    data = json.loads("\n".join(data_lines))
                except (ValueError, TypeError):
                    data = None
                frames.append((event_name or "message", data))
            event_name = None
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())
    if data_lines:
        try:
            data = json.loads("\n".join(data_lines))
        except (ValueError, TypeError):
            data = None
        frames.append((event_name or "message", data))
    return frames


def _auth_401(answer):
    way = (answer.headers.get("WWW-Authenticate") or "").lower()
    return answer.refuses(401) and way.startswith("bearer")


@check(
    "2.6",
    "control-gate",
    "POST /pause and /unpause enforce auth, validate paused, update /health, and block /start with 503",
)
def control_gate(v):
    rows = []
    for path in ("/pause", "/unpause"):
        for label, key in (("no key", ""), ("wrong key", "Bearer wrong-" + v.nobody)):
            answer = v.ask("POST", path, {}, key=key)
            rows.append(("%s %s" % (path, label), answer, _auth_401(answer)))

    try:
        paused = v.post("/pause")
        rows.append(("POST /pause {}", paused, paused.status == 200 and paused.field("paused") is True))
        health_paused = v.get("/health")
        rows.append(
            (
                "GET /health while paused",
                health_paused,
                health_paused.status == 200 and health_paused.field("paused") is True,
            )
        )
        bad = v.post("/pause", paused="yes")
        rows.append(("POST /pause non-boolean", bad, bad.refuses(400)))
        blocked = v.post("/start", target="cli:" + v.nobody, text="control-gate-probe")
        rows.append(
            (
                "POST /start while paused",
                blocked,
                blocked.refuses(503) and blocked.field("code") == "dispatch_paused",
            )
        )
        unpaused = v.post("/unpause")
        rows.append(
            ("POST /unpause {}", unpaused, unpaused.status == 200 and unpaused.field("paused") is False)
        )
        health_open = v.get("/health")
        rows.append(
            (
                "GET /health after unpause",
                health_open,
                health_open.status == 200 and health_open.field("paused") is False,
            )
        )
    finally:
        v.post("/unpause")

    # Surface 501 /pause errors directly when a server does not implement control-plane routes yet.
    first_auth = rows[4]
    if first_auth[1].status == 501:
        return must(False, first_auth[1])
    return every(rows)


@check(
    "2.6",
    "control-events",
    "GET /events?once=1 enforces auth and Origin, and emits one status snapshot SSE frame",
)
def control_events(v):
    unauth = v.ask("GET", "/events?once=1", key="")
    snap = v.ask("GET", "/events?once=1")
    if snap.status == 501:
        return must(False, snap)

    frames = _parse_sse(snap.raw)
    is_sse = snap.kind.lower().startswith("text/event-stream")
    valid_frame = False
    if frames:
        event_name, payload = frames[0]
        if event_name == "status" and isinstance(payload, dict):
            valid_frame = (
                type(payload.get("seq")) is int
                and payload.get("reason") == "snapshot"
                and type(payload.get("paused")) is bool
                and is_count(payload.get("running"))
                and is_count(payload.get("attention"))
                and is_count(payload.get("failed"))
                and is_text(payload.get("ts"))
            )

    evil = v.ask("GET", "/events?once=1", headers={"Origin": "https://evil.example"})
    local = v.ask("GET", "/events?once=1", headers={"Origin": "http://127.0.0.1:8977"})
    rows = [
        ("GET /events no key", unauth, _auth_401(unauth)),
        ("GET /events?once=1", snap, snap.status == 200 and is_sse and valid_frame),
        ("GET /events evil Origin", evil, evil.refuses(403)),
        (
            "GET /events loopback Origin",
            local,
            local.status == 200 and local.kind.lower().startswith("text/event-stream"),
        ),
    ]
    return every(rows)
