"""The checks that need no target. They start no task."""

import json

from .client import (
    BODY_MAX,
    GETS,
    POSTS,
    TEXT,
    Skip,
    Wrong,
    brief,
    check,
    every,
    is_count,
    is_health,
    is_text,
    must,
    rows_of,
)

NEEDED = {"send": {"sid", "text"}, "find": {"q"}}
NEEDED.update({name: {"sid"} for name in ("show", "stop", "archive", "open", "resume", "restart")})
TAKEN = {"start": {"target", "text", "folder", "model", "effort", "run", "report"}}
TAKEN["start"] |= {"tasks", "max_concurrent", "task_timeout", "wait", "timeout"}
TAKEN["wait"] = {"sid", "sids", "run", "summary", "timeout"}
TAKEN["show"] = {"sid", "extract", "limit", "offset"}
TAKEN.update(send={"sid", "text", "steer"}, find={"q", "timeout"}, tasks={"pending"})
TAKEN.update(earlier={"limit"}, inbox={"limit"})
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
TIERS = ("standard", "experimental")
STANDARD = {"", "acp", "cli", "a2a"}  # Always. A plugin says itself which it is.
KINDS = {"island", "acp", "cli", "a2a", "plugins", "nodes"}
ISLAND = ("ok", "missing", "not_running", "error")
NO_PEER = ("node unreachable", "node refused the key")
HOP = {"X-Paihuo-Hop": "1"}
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


# 1. Transport, addressing and auth


def locked(v):
    """A request to every route that needs the key."""
    asked = [("GET", "/" + name, None) for name in GETS if name != "health"]
    asked += [("POST", "/" + name, {}) for name in POSTS]
    asked += [("GET", "/mcp", None), ("DELETE", "/mcp", None), ("POST", "/mcp", PING)]
    return asked + [("POST", "/a2a/cli:%s/" % v.nobody, {})]


def turned_away(v, asked, key):
    """For every(): each request with this Authorization header has to be 401."""
    for method, path, body in asked:
        answer = v.ask(method, path, body, key=key)
        way = (answer.headers.get("WWW-Authenticate") or "no challenge").lower()
        right = answer.refuses(401) and way.startswith("bearer")
        yield "%s %s %s" % (method, path, key), "%s, %s" % (answer, way), right


@check("1", "key-required", "401 with `error` and WWW-Authenticate: Bearer, on every route")
def key_required(v):
    return every(turned_away(v, locked(v), ""))


@check("1", "key-wrong", "the same for a wrong key and for another scheme")
def key_wrong(v):
    rows = list(turned_away(v, locked(v), "Bearer wrong-" + v.nobody))
    for key in ("Basic d3Jvbmc6d3Jvbmc=", "Bearer"):
        rows += turned_away(v, [("GET", "/targets", None)], key)
    return every(rows)


@check("1", "key-free", "GET /health needs no key, and neither does a card: 404 if it is unknown")
def key_free(v):
    health = v.ask("GET", "/health", key="")
    card = v.ask("GET", "/a2a/cli:%s/.well-known/agent-card.json" % v.nobody, key="")
    rows = [("/health", health, health.status == 200), ("the card", card, card.status == 404)]
    return every(rows)


@check("1", "error-object", '404 with {"error": "<text>"} for an unknown route')
def error_object(v):
    answer = v.get("/" + v.nobody)
    return must(answer.refuses(404), answer)


@check("1", "body-object", "400 for a body that is not a JSON object")
def body_object(v):
    bodies = (b"{", b"[]", b"\xff{}")
    answers = [(body, v.ask("POST", "/start", raw=body)) for body in bodies]
    return every((ascii(body), answer, answer.refuses(400)) for body, answer in answers)


@check(
    "1", "body-limit", "1,000,000 bytes are taken, one more is 413 on /mcp and refused on /start"
)
def body_limit(v):
    ping = json.dumps(PING).encode("ascii")
    most = v.ask("POST", "/mcp", raw=ping.ljust(BODY_MAX))
    more = v.ask("POST", "/mcp", raw=ping.ljust(BODY_MAX + 1))
    start = v.ask("POST", "/start", raw=b"{}".ljust(BODY_MAX + 1))
    return every(
        (
            ("1,000,000 bytes to /mcp", most, most.status == 200),
            ("1,000,001 bytes to /mcp", more, more.refuses_rpc(413)),
            ("1,000,001 bytes to /start", start, start.refuses(400, 413)),
        )
    )


@check("1", "body-chunked", "a chunked body is taken")
def body_chunked(v):
    ping = json.dumps(PING).encode("ascii")
    answer = v.ask("POST", "/mcp", chunks=(ping[:9], ping[9:]))
    return must(answer.status == 200 and answer.field("result") == {}, answer)


@check("1", "mcp-post", "/mcp and /mcp/ answer without initialize, in one JSON body and no SSE")
def mcp_post(v):
    rows = []
    for path, number in (("/mcp", 7), ("/mcp/", "seven")):
        answer = v.rpc("ping", path=path, number=number)
        right = answer.json == {"jsonrpc": "2.0", "id": number, "result": {}}
        right = right and "json" in answer.kind and answer.status == 200
        rows.append((path, "%s, %s" % (answer.kind, answer), right))
    return every(rows)


@check("1", "mcp-notification", "202 without a body for a notification")
def mcp_notification(v):
    answer = v.ask("POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"})
    return must(answer.status == 202 and not answer.raw, answer)


@check("1", "mcp-array", "/mcp takes a list of messages and answers with one; 400 if it is empty")
def mcp_array(v):
    two = v.ask("POST", "/mcp", [PING, {"jsonrpc": "2.0", "method": "notifications/initialized"}])
    right = two.status == 200 and two.json == [{"jsonrpc": "2.0", "id": 1, "result": {}}]
    none = v.ask("POST", "/mcp", [])
    return every([("two", two, right), ("an empty list", none, none.refuses_rpc(400))])


@check("1", "mcp-version", "MCP-Protocol-Version: one of the four or none is taken, another is 400")
def mcp_version(v):
    rows = []
    for version in VERSIONS + (None, "1999-01-01"):
        headers = {"MCP-Protocol-Version": version} if version else {}
        answer = v.rpc("ping", headers=headers)
        right = answer.refuses_rpc(400) if version == "1999-01-01" else answer.status == 200
        rows.append((version or "no version", answer, right))
    return every(rows)


@check("1", "mcp-initialize", "the version asked for, or 2025-11-25 for an unknown one")
def mcp_initialize(v):
    rows = []
    for version in VERSIONS + ("1999-01-01",):
        info = {"name": "conformance", "version": "1"}
        params = {"protocolVersion": version, "capabilities": {}, "clientInfo": info}
        answer = v.rpc("initialize", params)
        due = version if version in VERSIONS else VERSIONS[0]
        rows.append((version, answer, answer.field("result", "protocolVersion") == due))
    return every(rows)


@check("1", "mcp-methods", "GET /mcp is 405 with Allow: POST, DELETE; DELETE /mcp is 204")
def mcp_methods(v):
    get, delete = v.ask("GET", "/mcp"), v.ask("DELETE", "/mcp")
    allow = get.headers.get("Allow") or "nothing"
    names = {name.strip().upper() for name in allow.split(",")}
    right = get.status == 405 and names == {"POST", "DELETE"}
    rows = [("GET", "%s, allows %s" % (get, allow), right)]
    return every(rows + [("DELETE", delete, delete.status == 204 and not delete.raw)])


def origins(v, cases, host=None):
    rows = []
    for origin, status in cases:
        headers = dict({"Origin": origin}, **({"Host": host} if host else {}))
        answer = v.rpc("ping", headers=headers)
        right = answer.status == 200 if status == 200 else answer.refuses_rpc(status)
        rows.append(("Origin " + origin, answer, right))
    return every(rows)


@check("1", "mcp-origin", "/mcp takes an Origin of this computer on any port; another site is 403")
def mcp_origin(v):
    good = ("http://localhost", "http://localhost:3000", "https://127.0.0.1:1", "http://[::1]:5")
    bad = ("http://evil.example", "https://evil.example", "http://localhost.evil.example")
    return origins(v, [(name, 200) for name in good] + [(name, 403) for name in bad])


@check("1", "mcp-host", "/mcp takes the Origin https://<Host>, but 403 for http://<Host>")
def mcp_host(v):
    if not (v.client.plain and v.client.local):
        raise Skip("a proxy may be in front of the server and change Host")
    cases = [("https://conformance.test", 200), ("http://conformance.test", 403)]
    return origins(v, cases, "conformance.test")


# 2. Core primitives


@check(
    "2",
    "mcp-errors",
    "-32601 for an unknown method, -32602 for an unknown tool or a list as arguments",
)
def mcp_errors(v):
    cases = (
        (-32601, "no/such", {}),
        (-32602, "tools/call", {"name": v.nobody, "arguments": {}}),
        (-32602, "tools/call", {"name": "health", "arguments": []}),
    )
    rows = []
    for code, method, params in cases:
        answer = v.rpc(method, params)
        right = answer.status == 200 and answer.field("error", "code") == code
        rows.append(("%s %s" % (method, params), answer, right))
    return every(rows)


@check("2", "tool-list", "a tool for each of the 18 routes, all in one tools/list")
def tool_list(v):
    answer = v.rpc("tools/list")
    tools = answer.field("result", "tools")
    must(isinstance(tools, list) and all(isinstance(tool, dict) for tool in tools), answer)
    tools = {tool.get("name"): tool for tool in tools}
    v.found["tool-list"] = tools
    missing = [name for name in GETS + POSTS if name not in tools]
    return must(
        not missing, "without " + ", ".join(missing) if missing else "%d tools" % len(tools)
    )


def known_tools(v):
    tools = v.earlier("tool-list")
    return [(name, tools[name]) for name in GETS + POSTS if name in tools]


@check("2", "tool-hints", "readOnlyHint for GET; false, and destructiveHint, for POST")
def tool_hints(v):
    rows = []
    for name, tool in known_tools(v):
        hints = tool.get("annotations") or {}
        right = hints.get("readOnlyHint") is (name in GETS)
        rows.append((name, hints, right and (name in GETS or hints.get("destructiveHint") is True)))
    return every(rows)


@check("2", "tool-arguments", "the inputSchema of a tool names the fields that it needs and takes")
def tool_arguments(v):
    rows = []
    for name, tool in known_tools(v):
        schema = tool.get("inputSchema") or {}
        needed = schema.get("required") or []
        right = schema.get("type") == "object" and set(needed) == NEEDED.get(name, set())
        missing = sorted(TAKEN.get(name, set()) - set(schema.get("properties") or {}))
        rows.append((name, "needs %s, lacks %s" % (needed, missing), right and not missing))
    return every(rows)


@check("2", "tool-result", "one content item of type text, that holds a JSON object")
def tool_result(v):
    failed, data = v.tool("health", {})
    return must(not failed and data.get("status") == "ok", "isError %s, %s" % (failed, brief(data)))


@check("2", "tool-refusal", "isError true and `error` if the route would refuse the call")
def tool_refusal(v):
    sid = "cli-" + v.nobody
    calls = [(name, {}) for name in ("start", "wait", "show") + POSTS[1:]]
    calls += [(name, {"sid": sid}) for name in ("wait", "show", "stop", "archive", "open")]
    calls += [("wait", {"run": v.nobody}), ("start", {"target": "cli:" + v.nobody, "text": TEXT})]
    calls += [("wait", {"sids": []}), ("start", {"tasks": []})]
    rows = []
    for name, arguments in calls:
        failed, data = v.tool(name, arguments)
        came = "isError %s, %s" % (failed, brief(data))
        rows.append(("%s %s" % (name, arguments), came, failed and is_text(data.get("error"))))
    return every(rows)


@check("2", "tool-parity", "a route and its tool give the same `error`, the route with 400")
def tool_parity(v):
    cases = [("find", {}), ("earlier", {"limit": 0}), ("inbox", {"limit": "x"})]
    cases.append(("wait", {"sid": "cli-" + v.nobody, "run": v.nobody}))
    rows = []
    for name, arguments in cases:
        answer, (failed, data) = v.get("/" + name, **arguments), v.tool(name, arguments)
        same = failed and data.get("error") == answer.field("error")
        came = "%s; the tool %s" % (answer, brief(data))
        rows.append((name, came, answer.refuses(400) and same))
    return every(rows)


@check("2", "session-lists", "`sessions` in stdout, only rows with `attention` in /pending")
def session_lists(v):
    rows = []
    for name in ("sessions", "pending"):
        found = rows_of(v.get("/" + name), "sessions", "sid")
        must(name == "sessions" or all(row.get("attention") for row in found), brief(found))
        failed, data = v.tool(name, {})
        right = not failed and isinstance(data.get("sessions"), list) and "stdout" not in data
        rows.append((name, "%d rows; the tool %s" % (len(found), brief(data)), right))
    return every(rows)


@check("2.1", "targets-list", "/targets: rows, each with an id, as JSON text in stdout")
def targets_list(v):
    answer = v.get("/targets")
    rows = rows_of(answer, "targets", "id")
    v.found["targets-list"] = answer
    return "%d targets" % len(rows)


@check("2.1", "targets-tier", "the right `tier` in every row; of this machine, the experimental ones last")
def targets_tier(v):
    rows = v.earlier("targets-list").inner()["targets"]
    for row in rows:
        kind = row["id"].partition(":")[0] if ":" in row["id"] else ""
        # In the row of a peer, the word of the peer counts.
        sure = not row.get("node") and kind in STANDARD
        must(row.get("tier") in (TIERS[:1] if sure else TIERS), "the row " + brief(row))
    own = [row["tier"] for row in rows if not row.get("node")]
    must(own == sorted(own, key=TIERS.index), "a standard target after an experimental one")
    return "%d rows, %d experimental" % (len(rows), own.count(TIERS[1]))


@check("2.1", "targets-peers", "<node>/<target> with `node`, after all targets of this machine")
def targets_peers(v):
    names, rows = v.peers(), v.earlier("targets-list").inner()["targets"]
    first, peers = {row["id"]: row["id"].partition("/")[0] for row in rows}, 0
    for row in rows:
        node = row.get("node")
        far = first[row["id"]] in names
        must((node == first[row["id"]]) if far or node else not peers, "the row " + brief(row))
        peers += bool(node)
    if not peers:
        raise Skip("no peer lists a target")
    return "%d targets, then %d of peers" % (len(rows) - peers, peers)


@check("2.1", "targets-inline", "200, and `island` says it, while Vibe Island cannot be used")
def targets_inline(v):
    answer, state = v.earlier("targets-list"), v.get("/health").field("island")
    if state == "ok":
        raise Skip("Vibe Island works here")
    said = answer.field("island")
    return must(said in ISLAND[1:], "HTTP %d, island %r" % (answer.status, said))


@check("2.1", "targets-tool", "the tool gives the targets themselves, not in stdout")
def targets_tool(v):
    v.earlier("targets-list")
    for _try in range(3):  # The list may change between two questions.
        failed, data = v.tool("targets", {})
        rows, right = data.get("targets"), not failed and "stdout" not in data
        must(right and isinstance(rows, list), "isError %s, %s" % (failed, brief(data)))
        known = {(r["id"], r.get("tier")) for r in rows_of(v.get("/targets"), "targets", "id")}
        if {(row.get("id"), row.get("tier")) for row in rows} == known:
            return "the same %d targets" % len(known)
    raise Wrong("other targets than /targets")


@check("2.2", "start-refusals", "400 without a target")
def start_refusals(v):
    answers = [(body, v.post("/start", **body)) for body in ({}, {"text": TEXT})]
    return every((body, answer, answer.refuses(400)) for body, answer in answers)


@check("2.2", "start-unknown", "400 and no sid for an unknown acp:, cli: or a2a: target")
def start_unknown(v):
    rows = []
    for kind in ("acp:", "cli:", "a2a:"):
        answer = v.post("/start", target=kind + v.nobody, text=TEXT)
        rows.append((kind, answer, answer.refuses(400) and "sid" not in answer.json))
    return every(rows)


@check("2.3", "wait-refusals", "400 for no or two of sid, sids, run, or 33 sids; 404 if unknown")
def wait_refusals(v):
    sid, run, many = "cli-" + v.nobody, v.nobody, ",".join(["cli-" + v.nobody] * 33)
    cases = [({}, 400), ({"sid": sid}, 404), ({"run": run}, 404), ({"sids": many}, 400)]
    cases += [({"sid": sid, "run": run}, 400), ({"sids": sid, "run": run}, 400)]
    cases += [({"sids": ""}, 400), ({"sids": sid, "summary": "x"}, 400)]
    rows = []
    for query, status in cases:
        answer = v.get("/wait", timeout=1, **query)
        rows.append((brief(query, 80), answer, answer.refuses(status)))
    return every(rows)


@check("2.4", "show-refusals", "400 without sid, 404 for an unknown one")
def show_refusals(v):
    none, sid = v.get("/show"), v.get("/show", sid="cli-" + v.nobody)
    result = v.get("/show", extract="result", sid="cli-" + v.nobody)
    rows = [("no sid", none, none.refuses(400)), ("sid", sid, sid.refuses(404))]
    return every(rows + [("extract=result", result, result.refuses(404))])


@check("7", "sid-refusals", "all POST routes but start: 400 without sid, 404 if it is unknown")
def sid_refusals(v):
    rows = []
    for name in POSTS[1:]:
        none = v.post("/" + name, text=TEXT)
        sid = v.post("/" + name, sid="cli-" + v.nobody, text=TEXT)
        rows.append((name + " without sid", none, none.refuses(400)))
        rows.append((name + " of an unknown sid", sid, sid.refuses(404)))
    other = v.post("/open", sid=v.nobody)  # The others look for it in Vibe Island.
    return every(rows + [("open of a sid of no kind", other, other.refuses(400))])


# 4. Health, 5. Peers


@check("4", "health-fields", "status, version, the state of Vibe Island, a hint if it is closed")
def health_fields(v):
    answer = v.get("/health")
    state = answer.field("island")
    right = is_health(answer) and state in ISLAND
    return must(right and (state != "not_running" or is_text(answer.field("hint"))), answer)


@check("4", "health-counts", "only counts of these kinds, null for island unless that is ok")
def health_counts(v):
    answer = v.get("/health")
    counts = dict(answer.field("targets") or {})
    fields = {"status", "version", "targets", "island", "hint", "paused"}
    right = counts != {} and set(counts) <= KINDS and set(answer.json) <= fields
    island = counts.pop("island", None)
    right = right and all(is_count(count) for count in counts.values())
    return must(right and is_count(island) == (answer.field("island") == "ok"), answer)


@check("5", "hop-lists", "with X-Paihuo-Hop, only the rows of this machine and no `nodes`")
def hop_lists(v):
    v.peers()
    rows = []
    for path, kind, key in (("/targets", "targets", "id"), ("/sessions", "sessions", "sid")):
        answer = v.ask("GET", path, headers=HOP)
        far = [row[key] for row in rows_of(answer, kind, key) if row.get("node")]
        came = "nodes %s, %d rows of peers" % (answer.field("nodes"), len(far))
        rows.append((path, came, not far and "nodes" not in answer.json))
    return every(rows)


@check("5", "hop-second", "400 `no second hop` for a target of a peer, with X-Paihuo-Hop")
def hop_second(v):
    target = "%s/cli:%s" % (list(v.peers())[0], v.nobody)
    answer = v.post("/start", headers=HOP, target=target, text=TEXT)
    right = answer.status == 400 and answer.field("error") == "no second hop"
    several = v.post("/start", headers=HOP, tasks=[{"target": target, "text": TEXT}], wait=True)
    [row] = several.field("sessions") or [{}]
    rows = [("one task", answer, right)]
    return every(rows + [("a batch", several, row.get("error") == "no second hop")])


@check("5", "peer-errors", "the status of a peer is passed on, with `node`")
def peer_errors(v):
    names = [name for name, state in v.peers().items() if state == "ok"]
    if not names:
        raise Skip("no peer answers")
    answer = v.post("/start", target="%s/cli:%s" % (names[0], v.nobody), text=TEXT)
    return must(answer.refuses(400) and answer.field("node") == names[0], answer)


@check("5", "peer-gone", "502 and the reason, with `node`, for a peer that cannot be used")
def peer_gone(v):
    names = [name for name, state in v.peers().items() if str(state).startswith(NO_PEER)]
    if not names:
        raise Skip("no peer is unreachable or refuses its key")
    answer = v.post("/start", target="%s/cli:%s" % (names[0], v.nobody), text=TEXT)
    right = answer.status == 502 and answer.field("error") in NO_PEER
    return must(right and answer.field("node") == names[0], answer)
