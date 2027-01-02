"""SPEC.md, the code and tests/conformance say the same.

The checker has to pass against paihuo with every kind of stand-in target. It also
has to see mistakes: a proxy in front of paihuo breaks one rule at a time, and the
checker must report that check and no other.
"""

import ast
import contextlib
import glob
import http.client
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import socketserver
import tempfile
import threading
import time
import unittest
from collections import namedtuple
from concurrent.futures import Future, ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from tests import quick
from tests.conformance import client, command  # First: this gives the checks their order.
from tests.conformance.batches import is_summary
from tests.conformance.client import CHECKS, TEXT
from tests.conformance.lifecycle import checks as lifecycle
from tests.conformance.lifecycle import command as lifecycle_command
from tests.conformance.lifecycle import router
from tests.conformance.lifecycle.command import LONG_ONES, each_check, visit
from tests.harness import ROOT, PluginCase, free_port, load_module, write_state_dir
from tests.test_cli_sessions import memory_targets

CHECKER = os.path.join(ROOT, "tests", "conformance")
LIFECYCLE = os.path.join(CHECKER, "lifecycle")
Call = namedtuple("Call", "method path headers body")
Reply = namedtuple("Reply", "status headers body")
SLOW = "import time; time.sleep(3); print('RESULT: almost'); print('RESULT: slow ok')"


def read_body(handler):
    """The body of a request, chunked or not."""
    if handler.headers.get("Transfer-Encoding") != "chunked":
        return handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
    pieces = []
    while True:
        size = int(handler.rfile.readline(), 16)
        pieces.append(handler.rfile.read(size))
        handler.rfile.readline()
        if not size:
            return b"".join(pieces)


class Proxy(object):
    """Passes every request on to paihuo. `rule` may change it or the answer.

    A rule is called with the request and with the function that passes it on.
    """

    def __init__(self, port):
        self.port = port
        self.rule = None
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                headers = {key.lower(): value for key, value in self.headers.items()}
                call = Call(self.command, self.path, headers, read_body(self))
                rule = proxy.rule
                reply = rule(call, proxy.ask) if rule else proxy.ask(call)
                self.send_response(reply.status)
                for name, value in reply.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(reply.body)

            do_GET = do_POST = do_DELETE = answer

            def log_message(self, *_args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        serve = threading.Thread(target=self.httpd.serve_forever, args=(0.01,))
        serve.daemon = True
        serve.start()

    def ask(self, call):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            conn.putrequest(call.method, call.path, skip_host=True, skip_accept_encoding=True)
            for name, value in call.headers.items():
                if name not in ("content-length", "transfer-encoding"):
                    conn.putheader(name, value)
            conn.putheader("Content-Length", str(len(call.body)))
            conn.endheaders(call.body)
            got = conn.getresponse()
            skip = ("content-length", "server", "date")
            headers = {k: v for k, v in got.getheaders() if k.lower() not in skip}
            return Reply(got.status, headers, got.read())
        finally:
            conn.close()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Found(dict):
    """The `found` of a visit, which tells Reach what a check takes from others."""

    def __init__(self, reach):
        super().__init__()
        self.reach = reach

    def __setitem__(self, name, value):
        self.reach.makers[name] = self.reach.now
        super().__setitem__(name, value)

    def __getitem__(self, name):
        self.reach.takes[self.reach.now].add(name)
        return super().__getitem__(name)

    def __contains__(self, name):
        self.reach.takes[self.reach.now].add(name)
        return super().__contains__(name)

    def get(self, name, default=None):
        return self[name] if name in self else default


class Reach(object):
    """Which checks a broken rule can reach at all.

    It notes everything that the checks ask in a visit without a mistake, and every answer. A rule that leaves
    all requests of a check and all answers to them as they are cannot change what this check finds. So only
    the others have to run again for this rule, and there are more than a hundred rules.
    """

    ALL_ANSWERS = "content-type"  # This check is about the answers to all the others.

    def __init__(self):
        self.now, self.calls = None, []  # [(name of the check, request, answer)]
        self.makers, self.takes = {}, {None: set()}  # Of what the checks find for each other.
        self.takes.update((check.name, set()) for check in CHECKS)

    def rule(self, call, ask):
        reply = ask(call)
        self.calls.append((self.now, call, reply))
        return reply

    @contextlib.contextmanager
    def watch(self):
        outcome = command.outcome

        def note(item, visit):
            self.now = item.name
            return outcome(item, visit)

        def start(*args):
            visit = client.Visit(*args)
            visit.found = Found(self)
            return visit

        with mock.patch.multiple(command, outcome=note, Visit=start):
            yield

    def changed(self, rule):
        """The checks of which the rule changes a request or an answer."""
        for name, call, reply in self.calls:
            passed = []
            if rule(call, lambda new: passed.append(new) or reply) != reply or passed != [call]:  # noqa: B023
                yield name

    def checks(self, name, rule):
        """Those that have to run: what the rule changes, all that builds on it, and what these need."""
        builds_on = {check: {self.makers.get(key) for key in keys} - {check} for check, keys in self.takes.items()}
        reached, more = set(), {name, self.ALL_ANSWERS} | set(self.changed(rule))
        while more - reached:
            reached |= more
            more = {check for check, others in builds_on.items() if others & reached}
        needed, more = set(), reached
        while more - needed:
            needed |= more
            more = set().union(*(builds_on[check] for check in needed if check))
        return [check for check in CHECKS if check.name in needed]


# How a rule is broken. Each of these returns a rule for Proxy.


def keyless(call):
    return "authorization" not in call.headers


def body_of(call):
    try:
        data = json.loads(call.body.decode("utf-8"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def tool_of(call):
    """The name of the tool that a request calls, or None."""
    data = body_of(call) if call.path.startswith("/mcp") else {}
    known = data.get("method") == "tools/call"
    return (data.get("params") or {}).get("name") if known else None


def method_of(call):
    return body_of(call).get("method")


def with_key(call):
    """The checker writes "wrong" into its wrong one."""
    said = call.headers.get("authorization", "")
    return said.startswith("Bearer ") and "wrong" not in said


def path(start, method=None):
    """Matches requests with the key whose path begins so."""

    def match(call):
        right = call.path.startswith(start) and call.method == (method or call.method)
        return right and with_key(call)

    return match


def first(match):
    """Matches only the first of these requests that is about a real session."""
    seen = []

    def real(call):
        sid = str(body_of(call).get("sid", "conformance-"))
        if seen or not match(call) or "conformance-" in sid:
            return False
        seen.append(sid)
        return True

    return real


def answers(match, **fields):
    """Requests that match get this status, these headers or this body."""

    def rule(call, ask):
        reply = ask(call)
        return reply._replace(**fields) if match(call) else reply

    return rule


def asks(match, change):
    """Requests that match are changed before they are passed on."""
    return lambda call, ask: ask(change(call) if match(call) else call)


def edits(match, change):
    """The JSON in the answer to requests that match is changed, if it has that form."""

    def rule(call, ask):
        reply = ask(call)
        if not match(call):
            return reply
        try:
            data = change(json.loads(reply.body.decode("utf-8")))
        except (KeyError, ValueError):
            return reply
        return reply._replace(body=json.dumps(data).encode("utf-8"))

    return rule


def both(one, two):
    """Two rules, broken together."""
    return lambda call, ask: one(call, lambda changed: two(changed, ask))


def after(moment, rule):
    """The rule holds once a request with the key has gone to this path."""
    seen = []

    def later(call, ask):
        if path(moment)(call):
            seen.append(call)
        return rule(call, ask) if seen else ask(call)

    return later


def edits_stdout(match, change):
    def inner(data):
        return dict(data, stdout=json.dumps(change(json.loads(data["stdout"]))))

    return edits(match, inner)


def edits_result(match, change):
    """Like edits(), for the `result` in a JSON-RPC answer."""
    return edits(match, lambda data: dict(data, result=change(data["result"])))


def edits_tool(name, change, only=lambda arguments: True, refusals=False):
    """Like edits(), for the JSON object that a tool gives."""

    def match(call):
        return tool_of(call) == name and only(body_of(call)["params"]["arguments"])

    def inner(result):
        if result["isError"] is not refusals:
            return result
        text = json.dumps(change(json.loads(result["content"][0]["text"])))
        return dict(result, content=[{"type": "text", "text": text}])

    return edits_result(match, inner)


def without(name):
    return lambda data: {key: value for key, value in data.items() if key != name}


def having(**fields):
    return lambda data: dict(data, **fields)


def wrapped(data):
    """What a tool would say that gives the answer of its route as it is."""
    return {"exit_code": 0, "stdout": json.dumps(data), "stderr": ""}


def no_header(name):
    return lambda call: call._replace(headers=without(name)(call.headers))


def no_field(name):
    def change(call):
        return call._replace(body=json.dumps(without(name)(body_of(call))).encode("utf-8"))

    return change


def every_tool(change):
    return edits_result(
        lambda call: method_of(call) == "tools/list",
        lambda result: dict(result, tools=change(result["tools"])),
    )


def one_tool(name, **fields):
    return every_tool(lambda tools: [dict(t, **fields) if t["name"] == name else t for t in tools])


def rows(name, change):
    """Changes the rows of /targets, /sessions or /pending."""
    kind = "targets" if name == "targets" else "sessions"
    return edits_stdout(path("/" + name), lambda data: dict(data, **{kind: change(data[kind])}))


def from_oldest(call):
    """offset counts from the beginning."""
    return call._replace(path=call.path.replace("offset=1&", "offset=0&"))


def all_targets(change):
    """Changes the rows of /targets and those of the tool."""
    tool = edits_tool("targets", lambda data: dict(data, targets=change(data["targets"])))
    return both(rows("targets", change), tool)


def peers_first(found):
    return sorted(found, key=lambda row: "node" not in row)


def experimental_first(found):
    """A plugin that says it is experimental, before the standard targets."""
    found = [dict(r, tier="experimental") if r["id"] == "echo:plain" else r for r in found]
    return sorted(found, key=lambda row: ("node" in row, row["tier"]))


def with_tier(name, tier):
    """The row with this id says another tier, and stands where it then belongs."""
    order = lambda row: ("node" in row, row["tier"] != "standard")  # noqa: E731

    def change(found):
        assert name in [row["id"] for row in found], name
        return sorted([dict(r, tier=tier) if r["id"] == name else r for r in found], key=order)

    return change


def wrong_node(found):
    return [dict(row, node="x") if "node" in row else row for row in found]


def is_batch(name):
    """Matches the /start of the batch with this name."""
    return lambda call: path("/start")(call) and b'-run-%s"' % name in call.body


def waits(*names):
    """Matches GET /wait with all of these in its query."""
    return lambda call: path("/wait?")(call) and all(name in call.path for name in names)


def counting(kind):
    """/health has a count for one more kind."""
    return lambda data: dict(data, targets=dict(data["targets"], **{kind: 0}))


def with_field(**fields):
    def change(call):
        return call._replace(body=json.dumps(dict(body_of(call), **fields)).encode("utf-8"))

    return change


def takes(key, bad):
    """The server takes a bad value, next to `tasks` or in a task, as if it was left out."""

    def match(call):
        return path("/start")(call) and isinstance(body_of(call).get("tasks"), list)

    def mend(fields):
        return without(key)(fields) if fields.get(key) == bad else fields

    def change(call):
        data = mend(body_of(call))
        data["tasks"] = [mend(task) for task in data["tasks"]]
        return call._replace(body=json.dumps(data).encode("utf-8"))

    return asks(match, change)


def each_row(**fields):
    """Changes the rows in an answer to /wait."""
    return lambda data: dict(data, sessions=[dict(row, **fields) for row in data["sessions"]])


def waits_for_it(data):
    """The only row is not over, although it has the same error."""
    row = dict(data["sessions"][0], activity=None, result="")
    summary = data["summary"].replace("FAIL ", "")
    return dict(data, sessions=[row], timed_out=True, summary=summary)


def ends_with_it(data):
    """The only row is over because of its error."""
    row = dict(data["sessions"][0], activity="failed")
    return dict(data, sessions=[row], timed_out=False)


def no_query(name):
    return lambda call: call._replace(path=re.sub("&%s=[^&]*" % name, "", call.path))


def edits_summary(match, change):
    return edits(match, lambda data: dict(data, summary=change(data)))


def in_utf_16(data):
    """`result` has at most 300 UTF-16 units, where SPEC.md says characters."""
    text = [row["result"].encode("utf-16-le")[:600] for row in data["sessions"]]
    text = [part.decode("utf-16-le", "ignore") for part in text]
    return dict(data, sessions=[dict(r, result=t) for r, t in zip(data["sessions"], text)])


def endless(data):
    """`summary` without its limit of 4000 characters."""
    line = "- [%(status)s] %(id)s (%(target)s): %(result)s"
    lines = [line % row for row in data["sessions"]]
    return "\n".join([data["summary"].partition("\n")[0]] + lines)


JSON = {"Content-Type": "application/json"}
FINE = b'{"exit_code": 0, "stdout": "", "stderr": ""}'
NOBODY = re.compile(r"(?<![/a-z:-])(?:[a-z0-9]+[-:])?conformance-")  # Not of a peer.


def about_nobody(start):
    """Requests about a session, run or target that does not exist."""

    def match(call):
        text = call.path + call.body.decode("latin-1")
        return call.path.startswith(start) and bool(NOBODY.search(text))

    return match


def real_task(call):
    """A request to start something at the target that was named."""
    return path("/start")(call) and body_of(call).get("target") == "acp:mock"


def real(start):
    """Requests with the key about a session that exists."""

    def match(call):
        named = b"sid" in call.path.encode("ascii") + call.body
        return named and path(start)(call) and not about_nobody(start)(call)

    return match


def given(key):
    return lambda call: call._replace(headers=dict(call.headers, authorization="Bearer " + key))


def basic_rules(key):
    """(check, rule that breaks it) for the checks that need no target."""
    says_401 = Reply(401, dict(JSON, **{"WWW-Authenticate": "Bearer"}), b'{"error": "x"}')
    lists_two = lambda result: dict(result, content=result["content"] * 2)  # noqa: E731
    is_ping = lambda call: method_of(call) == "ping"  # noqa: E731
    big = lambda size: lambda call: is_ping(call) and len(call.body) == size  # noqa: E731
    evil = lambda call: "evil" in call.headers.get("origin", "")  # noqa: E731
    wrong = lambda call: "wrong" in call.headers.get("authorization", "")  # noqa: E731
    row = {"sid": "x", "activity": "done", "attention": ""}
    tasks = lambda call: body_of(call).get("tasks") or []  # noqa: E731
    crowd = lambda call: path("/start")(call) and len(tasks(call)) == 33  # noqa: E731
    again = lambda call: is_batch(b"lost")(call) and len(tasks(call)) == 1  # noqa: E731
    unnamed = lambda call: tasks(call) and "run" not in body_of(call)  # noqa: E731
    lost_batch = lambda call: is_batch(b"lost")(call) and len(tasks(call)) == 3  # noqa: E731
    long_batch = lambda call: path("/start")(call) and len(tasks(call)) == 32  # noqa: E731
    listed = lambda call: call.path == "/mcp" and call.body[:1] == b"["  # noqa: E731
    mixed = lambda data: dict(data, sessions=data["sessions"][::-1])  # noqa: E731
    ok = {"status": 200, "body": FINE}
    control = lambda c: c.path in ("/pause", "/unpause") or c.path.startswith("/events")  # noqa: E731
    return (
        ("key-required", asks(lambda c: keyless(c) and c.path == "/sessions", given(key))),
        ("key-required", asks(lambda c: keyless(c) and c.path == "/stop", given(key))),
        ("key-required", answers(lambda c: keyless(c) and not control(c), headers=JSON)),
        ("key-required", answers(lambda c: keyless(c) and c.path == "/mcp", body=b"{}")),
        ("key-wrong", asks(lambda c: wrong(c) and c.path != "/targets" and not control(c), given(key))),
        ("key-wrong", asks(lambda c: "Basic" in c.headers.get("authorization", ""), given(key))),
        ("key-wrong", answers(lambda c: wrong(c) and not control(c), body=b"{}")),
        (
            "key-free",
            after(
                "/wait",
                lambda c, ask: says_401 if c.path == "/health" and keyless(c) else ask(c),
            ),
        ),
        ("key-free", answers(lambda c: "agent-card" in c.path, status=401)),
        ("content-type", answers(path("/health"), headers={"Content-Type": "text/plain"})),
        ("content-type", answers(path("/targets"), headers={"Content-Type": "text/plain"})),
        ("error-object", answers(path("/conformance-"), body=b"not found")),
        ("body-object", answers(lambda c: c.path == "/start" and c.body == b"[]", **ok)),
        ("body-limit", answers(big(1000001), status=200)),
        ("body-limit", answers(big(1000000), status=413)),
        ("body-chunked", answers(lambda c: "transfer-encoding" in c.headers, status=411)),
        ("mcp-post", answers(lambda c: c.path == "/mcp/" and is_ping(c), status=404)),
        ("mcp-post", edits(is_ping, lambda d: dict(d, id=d["id"] and 0))),
        (
            "mcp-notification",
            answers(lambda c: "notifications/" in str(method_of(c)), **ok, headers=JSON),
        ),
        ("mcp-array", answers(lambda c: listed(c) and c.body != b"[]", status=400)),
        ("mcp-array", answers(lambda c: listed(c) and c.body == b"[]", status=202)),
        ("mcp-version", asks(is_ping, no_header("mcp-protocol-version"))),
        (
            "mcp-initialize",  # What SPEC.md once said.
            edits_result(
                lambda c: method_of(c) == "initialize", having(protocolVersion="2025-11-25")
            ),
        ),
        ("mcp-methods", answers(path("/mcp", "GET"), headers=JSON)),
        ("mcp-methods", answers(path("/mcp", "DELETE"), status=200)),
        ("mcp-origin", asks(lambda c: evil(c) and not control(c), no_header("origin"))),
        ("mcp-origin", answers(lambda c: evil(c) and not control(c), body=b"{}")),
        ("mcp-origin", answers(lambda c: "localhost" in c.headers.get("origin", ""), status=403)),
        ("mcp-host", answers(lambda c: c.headers.get("origin", "").endswith(".test"), status=403)),
        ("mcp-errors", edits(lambda c: method_of(c) == "no/such", having(error={"code": 1}))),
        ("tool-list", every_tool(lambda tools: [t for t in tools if t["name"] != "inbox"])),
        ("tool-hints", one_tool("stop", annotations={"readOnlyHint": True})),
        ("tool-hints", one_tool("find", annotations={})),
        ("tool-arguments", one_tool("start", inputSchema={"type": "object", "required": []})),
        ("tool-arguments", one_tool("send", inputSchema={"type": "object", "required": ["sid"]})),
        ("tool-arguments", one_tool("inbox", inputSchema={"type": "object"})),
        ("tool-result", edits_result(lambda c: tool_of(c) == "health", lists_two)),
        ("tool-refusal", edits_result(lambda c: tool_of(c) == "start", having(isError=False))),
        ("tool-refusal", edits_tool("show", without("error"), refusals=True)),
        ("tool-parity", edits_tool("find", having(error="bad request"), refusals=True)),
        (
            "targets-list",
            edits(path("/targets"), lambda d: dict(d, stdout=json.loads(d["stdout"]))),
        ),
        ("targets-list", rows("targets", lambda found: [without("id")(r) for r in found])),
        ("targets-tier", all_targets(lambda found: [without("tier")(found[0])] + found[1:])),
        ("targets-tier", all_targets(lambda found: found[:-1] + [dict(found[-1], tier="beta")])),
        ("targets-tier", all_targets(experimental_first)),
        ("targets-tier", all_targets(with_tier("acp:mock", "experimental"))),
        ("targets-peers", rows("targets", peers_first)),
        ("targets-peers", rows("targets", wrong_node)),
        ("targets-inline", edits(path("/targets"), without("island"))),
        ("targets-tool", edits_tool("targets", wrapped)),
        (
            "targets-tool",
            edits_tool("targets", having(targets=[{"id": "acp:mock"}])),
        ),
        ("session-lists", edits_tool("pending", wrapped)),
        ("session-lists", rows("pending", lambda found: [{"id": "x"}])),
        ("session-lists", rows("pending", lambda found: [row])),
        ("start-refusals", answers(lambda c: path("/start")(c) and c.body == b"{}", **ok)),
        (
            "start-unknown",
            answers(
                lambda c: about_nobody("/start")(c) and not tasks(c) and b"control-gate-probe" not in c.body,
                **ok,
            ),
        ),
        ("wait-refusals", answers(lambda c: "timeout=1&run=" in c.path, **ok)),
        (
            "wait-refusals",  # What SPEC.md once said: run counts if both are given.
            answers(waits("&sid=", "&run="), status=404),
        ),
        ("batch-refusals", answers(crowd, **ok)),
        ("batch-refusals", takes("max_concurrent", 17)),
        ("batch-refusals", takes("id", "x" * 65)),
        ("batch-refusals", takes("id", 5)),
        ("batch-refusals", takes("folder", 5)),
        ("batch-refusals", takes("run", 5)),
        ("batch-refusals", takes("report", "on")),
        ("batch", answers(lost_batch, status=400)),
        ("batch", edits(lost_batch, mixed)),
        ("batch", edits(lost_batch, having(counts={"total": 3, "failed": 3}))),
        ("batch", edits(lost_batch, having(summary="3 tasks failed"))),
        ("batch", edits(lost_batch, each_row(attention=""))),
        ("batch", edits_summary(lost_batch, lambda d: re.sub(r" \(.*?\)", "", d["summary"]))),
        ("batch-tool", edits_tool("start", mixed)),
        ("batch-run", asks(again, no_field("run"))),
        ("batch-run", edits(unnamed, having(run="run-1"))),
        ("batch-again", edits(waits("-lost"), mixed)),
        ("batch-again", asks(waits("-lost", "summary=false"), no_query("summary"))),
        ("batch-again", answers(waits("-lost", "summary=No"), status=400)),
        ("batch-again", edits_tool("wait", without("counts"), lambda given: "run" in given)),
        ("batch-long", answers(long_batch, status=400)),
        ("batch-long", edits_summary(long_batch, endless)),
        ("batch-long", edits_summary(long_batch, lambda d: d["summary"].rpartition("\n")[0])),
        ("wait-peers", edits(waits("dead/"), having(timed_out=False))),
        ("wait-peers", edits(waits("dead/"), each_row(activity="failed"))),
        ("wait-peers", edits(waits("dead/"), each_row(activity=None))),
        ("wait-island", edits(waits("sids=conformance-"), having(timed_out=True))),
        ("wait-island", edits(waits("sids=conformance-"), waits_for_it)),
        ("wait-sids", answers(waits("sids=", "acp-"), status=404, body=b'{"error": "x"}')),
        ("wait-sids", edits(waits("&sid=acp-"), mixed)),
        ("wait-sids", edits_tool("wait", without("summary"), lambda given: "sids" in given)),
        ("show-refusals", answers(about_nobody("/show"), **ok)),
        ("sid-refusals", answers(about_nobody("/archive"), **ok)),
        ("sid-refusals", answers(lambda c: b'"sid": "conformance-' in c.body, status=404)),
        ("health-fields", edits(path("/health"), having(island="closed"))),
        ("health-counts", edits(path("/health"), having(targets={"acp": ["acp:mock"]}))),
        ("health-counts", edits(path("/health"), having(names=["acp:mock"]))),
        ("health-counts", edits(path("/health"), counting("gemini"))),  # A plugin now.
        ("hop-lists", asks(path("/targets"), no_header("x-paihuo-hop"))),
        ("hop-second", asks(path("/start"), no_header("x-paihuo-hop"))),
        ("peer-errors", edits(lambda c: b"box/cli:" in c.body and not hop(c), without("node"))),
        ("peer-gone", answers(lambda c: b"dead/cli:" in c.body and not hop(c), status=500)),
        (
            "control-gate",
            answers(lambda c: c.path == "/pause" and keyless(c), status=200, body=b'{"paused": true}'),
        ),
        ("control-gate", edits(path("/pause"), having(paused=False))),
        (
            "control-gate",
            answers(
                lambda c: path("/start")(c) and b"control-gate-probe" in c.body,
                status=400,
                body=b'{"error": "unknown target"}',
            ),
        ),
        (
            "control-events",
            answers(
                lambda c: c.path.startswith("/events") and keyless(c),
                status=200,
                headers={"Content-Type": "text/event-stream; charset=utf-8"},
                body=b"event: status\ndata: {}\n\n",
            ),
        ),
        (
            "control-events",
            asks(
                lambda c: c.path.startswith("/events") and "evil" in c.headers.get("origin", ""),
                no_header("origin"),
            ),
        ),
        (
            "control-events",
            answers(
                lambda c: path("/events")(c) and "origin" not in c.headers,
                headers={"Content-Type": "text/event-stream; charset=utf-8"},
                body=b"event: wrong\ndata: {}\n\n",
            ),
        ),
    )


def hop(call):
    return "x-paihuo-hop" in call.headers


def task_rules():
    """(check, rule that breaks it) for the checks that send a task."""
    one_task = lambda call: call.path == "/start" and b'"tasks"' not in call.body  # noqa: E731
    begins = lambda call: one_task(call) and b'"report": true' in call.body  # noqa: E731
    result = path("/show?extract=result")
    first_page = lambda call: "sid=" in call.path and "limit" not in call.path  # noqa: E731
    shown = lambda call: path("/show")(call) and first_page(call) and not result(call)  # noqa: E731
    waited = path("/wait?sid=")

    def a2a(method):
        return lambda call: call.path.startswith("/a2a/") and method_of(call) == method

    def no_note(result):
        said = without("note")(result["task"]["metadata"]["paihuo"])
        return {"task": dict(result["task"], metadata={"paihuo": said})}

    def fat(call, ask):
        reply = ask(call)
        if "limit=1000" not in call.path:
            return reply
        data = json.loads(reply.body.decode("utf-8"))
        data["stdout"] = data["stdout"].ljust(6001)
        return reply._replace(body=json.dumps(data).encode("utf-8"))

    def cut(name, length):
        """Requests with only so many characters of a sid."""
        short = re.compile("%s=acp-[^&]{%d}(&|$)" % (name, length - 4))
        return lambda call: bool(short.search(call.path)) and with_key(call)

    def again_alone(call):
        return b'-run"' in call.body and b'"tasks"' in call.body

    def a_folder(call):
        tasks = body_of(call).get("tasks") or [{}]
        return b"relative/" in call.body and tasks[0].get("target") == "acp:mock"

    def one_more(data):
        return dict(data, sessions=[dict(row, result="another") for row in data["sessions"]])

    def each(**fields):
        return rows("sessions", lambda found: [dict(row, **fields) for row in found])

    texts = lambda data: dict(data, items=[row["text"] for row in data["items"]])  # noqa: E731
    said = "mock acp received: " + TEXT  # What acp:mock says first.
    return (
        ("start-fields", asks(lambda c: b'"run": []' in c.body, no_field("run"))),
        ("start-folder", answers(lambda c: body_of(c).get("folder") == "/", status=400)),
        ("start-folder", answers(lambda c: one_task(c) and b'"relative/' in c.body, status=403)),
        ("start", edits(begins, without("run"))),
        ("start", edits(begins, without("sid"))),
        ("start-ignored", edits(begins, having(ignored=["model", "effort"]))),
        ("wait", edits(waited, without("duration_sec"))),
        (
            "wait",
            edits(lambda c: waited(c) and "timeout=1" not in c.path, having(activity="finished")),
        ),
        ("wait-run", edits(waits("-run&timeout"), without("timed_out"))),
        ("wait-run", asks(waits("-run&timeout"), lambda c: c._replace(path=c.path + "&summary=1"))),
        (
            "wait-timeout",
            asks(
                path("/wait"), lambda c: c._replace(path=c.path.replace("timeout=0", "timeout=1"))
            ),
        ),
        ("wait-tool", edits_tool("wait", wrapped, lambda given: "timeout" not in given)),
        ("short-sid", answers(cut("wait.sid", 16), status=404)),
        ("short-sid", answers(cut("show.sid", 16), status=404)),
        ("short-sid", edits(cut("sids", 16), each_row(activity="missing"))),
        ("short-sid", answers(cut("wait.sid", 5), status=200)),
        ("show", edits_stdout(shown, texts)),
        ("show", edits(shown, without("process_exit_code"))),
        ("show-pages", asks(path("/show"), from_oldest)),
        ("show-size", fat),
        ("show-parameters", answers(lambda c: "extract=all" in c.path, status=200, body=FINE)),
        ("show-tool", edits_tool("show", wrapped, lambda given: "extract" not in given)),
        ("show-result", edits(result, having(found="yes"))),
        ("result-line", edits(result, lambda d: dict(d, result="RESULT: " + d["result"]))),
        ("result-line", edits(result, having(result="first"))),  # Not the last one.
        ("session-row", each(preview={"user": "x" * 81})),
        ("session-row", each(preview="x")),
        ("session-row", each(result="")),
        ("session-row", each(last=[{"text": said}])),
        ("send", answers(first(path("/send")), status=500)),
        ("send", lost(first(path("/send")))),
        ("stop", after("/stop", edits(waited, having(activity="waiting_for_input")))),
        ("archive", asks(path("/archive"), lambda c: c._replace(path="/stop"))),
        ("open", answers(real("/open"), status=200, body=FINE)),
        ("start-tool", edits_tool("start", without("sid"), lambda given: "report" in given)),
        ("end-tools", edits_tool("wait", wrapped, lambda given: {"sid", "timeout"} <= set(given))),
        ("wait-summary", edits(waits("summary=true"), one_more)),
        (
            "wait-summary",
            asks(waits("summary=true"), lambda c: c._replace(path=c.path.replace("true", "false"))),
        ),
        ("wait-summary", edits_tool("wait", one_more, lambda given: "summary" in given)),
        ("batch-taken", asks(again_alone, no_field("run"))),
        ("batch-folder", answers(a_folder, status=400)),
        ("batch-folder", asks(a_folder, no_field("folder"))),
        ("batch-start", asks(is_batch(b"batch"), with_field(wait=True))),
        ("batch-start", edits(is_batch(b"batch"), without("counts"))),
        (
            "batch-wait",
            edits(waits("-batch", "=30"), lambda d: dict(d, sessions=d["sessions"][::-1])),
        ),
        ("batch-wait", edits_tool("wait", having(run="x"), lambda given: "batch" in str(given))),
        ("batch-wait", edits(waits("-batch", "=30"), each_row(ignored=None))),
        ("a2a-card", edits(lambda c: "well-known" in c.path, having(supportedInterfaces=[]))),
        ("a2a-task", edits_result(a2a("GetTask"), having(id="another"))),
        ("a2a-old", edits_result(a2a("tasks/get"), having(status={"state": "COMPLETED"}))),
        ("a2a-context", after("/a2a/acp:mock", lost(first(path("/archive"))))),  # It just goes on.
        ("a2a-context", edits_result(a2a("SendMessage"), no_note)),
        ("a2a-errors", answers(a2a("CancelTask"), status=409)),
    )


def echo_rules():
    """(check, rule that breaks it) for a target that repeats what it was told."""

    def all_well(data):
        rows = [dict(row, status="ok") if row["sid"] else row for row in data["sessions"]]
        counts = {"total": 2, "ok": 1, "failed": 1, "timed_out": 0, "running": 0, "queued": 0}
        summary = data["summary"].replace("0/2 ok, 2", "1/2 ok, 1").replace("[failed]", "[ok]", 1)
        return dict(data, sessions=rows, counts=counts, summary=summary)

    return (
        ("wait-summary", edits(waits("summary=true"), in_utf_16)),
        ("batch-wait", edits(waits("-batch", "=30"), all_well)),
    )


def lost(match):
    """Requests that match are answered with 200, but paihuo never gets them."""
    return lambda call, ask: Reply(200, JSON, FINE) if match(call) else ask(call)


def turn_rules():
    """(check, rule that breaks it) for the checks that need a turn of some seconds."""
    short = lambda call: real("/wait?sid=")(call) and call.path.endswith("timeout=1")  # noqa: E731
    running = {"activity": "processing", "timed_out": True, "process_exit_code": None}
    at_once = Reply(200, JSON, json.dumps(running).encode("ascii"))

    def held(call, ask):
        """/start answers when the turn is over."""
        reply = ask(call)
        sid = json.loads(reply.body.decode("utf-8")).get("sid") if path("/start")(call) else None
        if sid:
            ask(call._replace(method="GET", path="/wait?sid=" + sid, body=b""))
        return reply

    def five(call):
        return path("/start")(call) and len(body_of(call).get("tasks") or []) == 5

    def hasty(call):
        """`task_timeout` counts for all tasks, whatever they say."""
        return with_field(tasks=[without("timeout")(task) for task in body_of(call)["tasks"]])(call)

    def other_order(data):
        first, *lines = data["summary"].split("\n")
        ok, *parts = first.split(", ")
        return "\n".join([", ".join([ok] + parts[::-1])] + lines)

    batch, says_one = is_batch(b"batch"), having(max_concurrent=1)
    tool = edits_tool("wait", says_one, lambda given: "batch" in str(given))
    all_at_once = both(edits(batch, says_one), asks(batch, with_field(max_concurrent=2)))
    in_secret = both(tool, edits(waits("-batch"), says_one))
    return (
        ("batch-queue", both(all_at_once, in_secret)),
        ("batch-queue", edits_summary(waits("-batch", "timeout=1"), other_order)),
        ("batch-timeout", asks(batch, no_field("task_timeout"))),
        ("batch-slots", asks(five, hasty)),
        ("batch-slots", asks(five, with_field(timeout=60, max_concurrent=2))),
        ("wait-running", edits(short, over_too_soon)),
        ("wait-running", lambda c, ask: at_once if short(c) else ask(c)),
        ("wait-running", held),
        ("send-running", answers(first(path("/send")), status=200, body=FINE)),
        ("stop-running", lost(real("/stop"))),
    )


class ConformanceCase(PluginCase):
    """paihuo with a node, a plugin and an a2a: target, and the checker."""

    def setUp(self):
        super().setUp()
        self.key_file = os.path.join(self.dir, "api-key.txt")
        self.url = "http://127.0.0.1:%d" % self.port
        self.enable("echo", "gone")
        self.install("echo")
        box = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-box-"))
        self.addCleanup(shutil.rmtree, box, True)
        write_state_dir(box)
        entries = [
            {"name": "box", "url": self.second_paihuo(box), "token_file": box + "/api-key.txt"},
            {"name": "dead", "url": "http://127.0.0.1:1", "token_file": self.key_file},
        ]
        self.write("nodes.json", entries)
        there = {"name": "self", "url": self.url + "/a2a/acp:mock/", "token_file": self.key_file}
        self.write("a2a-targets.json", [there])
        self.add_cli("slow", ["-c", SLOW])
        self.add_cli("fails", [os.path.join(ROOT, "tests", "stub_cli.py"), "fail", "{prompt}"])
        self.patient = self.mod.exec_wait_sids, self.mod.NodeWatch
        self.mod.exec_wait_sids, self.mod.NodeWatch = self.soon_over(*self.patient)

    @staticmethod
    def soon_over(wait, watch):
        """Else every visit has to wait for the peer that is not there for a second."""
        return (
            lambda sids, _seconds, *more, **options: wait(sids, 0.05, *more, **options),
            lambda sids, _deadline: watch(sids, time.monotonic() + 0.05),
        )

    def second_paihuo(self, folder):
        """Another machine, in this process. Returns its address."""
        mod = load_module(folder)
        mod.WAIT_POLL_SEC = 0.05
        mod.ISLAND = os.path.join(folder, "no-island")
        mod.ensure_logs_dir()
        httpd = mod.Server(("127.0.0.1", 0), mod.Handler)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(mod.stop_all, "test over")
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return "http://127.0.0.1:%d" % httpd.server_address[1]

    def write(self, name, data):
        with open(os.path.join(self.dir, name), "w") as fh:
            json.dump(data, fh)

    def add_cli(self, name, args):
        with open(os.path.join(self.dir, "cli-targets.json")) as fh:
            known = json.load(fh)
        entry = {"name": name, "cmd": sys.executable, "args": args, "extract": "last-line"}
        self.write("cli-targets.json", known + [entry])

    def check(self, *options, url=None):
        """Run the checker here; returns (exit code, what it printed)."""
        out = io.StringIO()
        arguments = [url or self.url, "--key-file", self.key_file] + list(options)
        with contextlib.redirect_stdout(out):
            code = command.main(arguments)
        self.assertNotIn(self.mod.API_KEY, out.getvalue())
        return code, out.getvalue()

    def run_it(self, *arguments, cwd=None):
        return subprocess.run(
            [sys.executable, "-IB", CHECKER] + list(arguments),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )

    def report(self, *options, url=None):
        """(exit code, {check: status}, {check: what came})."""
        return self.read(*self.check("--json", *options, url=url))

    def read(self, code, said):
        self.assertEqual(said.count("\n"), 1)
        found = json.loads(said)["checks"]
        states = {row["check"]: row["status"] for row in found}
        self.assertEqual(len(states), len(found))
        return code, states, {row["check"]: row["got"] for row in found}

    def passes(self, *options, url=None):
        """No check fails. Returns the names of those that were skipped but for RUNNING.

        Whether a short turn is still running after a second is up to the computer,
        and so is whether two turns with the same words take as long.
        """
        code, states, came = self.report(*options, url=url)
        failed = {name: came[name] for name in states if states[name] == "FAIL"}
        self.assertEqual((code, failed), (0, {}), options)
        same = came["send"].startswith("the same output")
        skipped = {name for name in states if states[name] == "skip"}
        return skipped - RUNNING - QUEUE - ({"send"} if same else set())

    def through(self, rule):
        """The address of a proxy with this rule."""
        proxy = Proxy(self.port)
        self.addCleanup(proxy.close)
        proxy.rule = rule
        return proxy.url

    def reach(self, *options):
        """What a visit without a mistake asks and gets."""
        reach = Reach()
        with reach.watch():
            code, states, came = self.report(*options, url=self.through(reach.rule))
        self.assertEqual(code, 0, came)
        return reach, states

    def failures(self, reach, name, rules, *options):
        """(exit code, {check: what came} of those that fail) with a rule, of which two are needed: some work only once."""
        rule, to_try = rules
        url = self.through(rule)
        with mock.patch.object(command, "CHECKS", reach.checks(name, to_try)):
            for _ in range(3):
                code, states, came = self.report(*options, url=url)
                if states.get(name) != "skip":
                    break  # Else the server was busy, which says nothing about the check.
        return code, {key: came[key] for key in states if states[key] == "FAIL"}

    def sees(self, make_rules, *options):
        """Every rule, broken by a proxy, is the only one that is reported. Returns their names."""
        reach, _states = self.reach(*options)
        for number, ((name, rule), (_name, same)) in enumerate(zip(make_rules(), make_rules())):
            with self.subTest(check=name, number=number):
                code, failed = self.failures(reach, name, (rule, same), *options)
                self.assertEqual((code, list(failed)), (1, [name]), failed)
        return {name for name, _rule in make_rules()}


QUEUE = {"batch-slots"}  # Skipped without --queue.
NEED_TARGET = {check.name for check in CHECKS if check.needs_target} - QUEUE
A2A = {"a2a-card", "a2a-task", "a2a-old", "a2a-context", "a2a-errors"}
RUNNING = {"wait-running", "send-running", "stop-running", "batch-queue", "batch-timeout"}
ONE_LINE = {"result-line"}  # Skipped if the output has a single RESULT: line.


class PaihuoTest(ConformanceCase):
    """The code does what SPEC.md says, as far as the checker can see."""

    def test_without_a_target_no_task_is_started(self):
        self.mod.exec_wait_sids, self.mod.NodeWatch = self.patient
        self.assertEqual(self.passes(), NEED_TARGET - RUNNING)
        self.assertEqual(self.mod.load_registry(), self.mod.empty_registry())

    def test_an_acp_target(self):
        self.assertEqual(self.passes("--target", "acp:mock"), set())

    def test_long_output(self):
        self.assertEqual(self.passes("--target", "acp:long"), ONE_LINE)
        self.assertEqual(self.passes("--target", "box/acp:long"), A2A | ONE_LINE)

    def test_no_result_line(self):
        self.assertEqual(self.passes("--target", "acp:silent"), set())
        # This output is cut, so nobody knows.
        self.assertEqual(self.passes("--target", "acp:wide"), {"result-line", "session-row"})

    def test_an_agent_that_refuses(self):
        self.assertEqual(self.passes("--target", "acp:refusal"), set())

    def test_cli_targets(self):
        for name in ("cli:echo", "cli:long", "cli:fails"):
            self.assertEqual(self.passes("--target", name), set(), name)

    def test_a_turn_that_takes_a_while(self):
        """One that takes longer, and more of them than there are slots for, is where BrokenTurnsTest begins."""
        self.assertEqual(self.passes("--target", "acp:slow-second"), ONE_LINE)

    def test_a_turn_that_ends_before_the_message(self):
        """Then /send is right to take it."""
        waited = []

        def late(call, ask):
            if real("/send")(call) and not waited:
                sid = body_of(call)["sid"]
                waited.append(ask(call._replace(method="GET", path="/wait?sid=" + sid, body=b"")))
            return ask(call)

        self.passes("--target", "acp:quiet-tool", url=self.through(late))
        self.assertTrue(waited)

    def test_an_agent_that_dies_during_its_turn(self):
        self.assertEqual(self.passes("--target", "acp:crash-with-child"), set())

    def test_an_agent_that_ends_between_two_questions(self):
        """Then the wait tool rightly says something else than /wait did before."""
        ended = []

        def rule(call, ask):
            if real("/mcp")(call) and b'"wait"' in call.body:
                ended.append(call)
            idle = edits(real("/wait?sid="), having(activity="waiting_for_input"))
            return ask(call) if ended else idle(call, ask)

        self.passes("--target", "cli:echo", url=self.through(rule))
        self.assertTrue(ended)

    def test_targets_without_a_card(self):
        skipped = A2A | {"start-folder", "batch-folder"}
        self.assertEqual(self.passes("--target", "a2a:self"), skipped)
        self.assertEqual(self.passes("--target", "echo:plain"), skipped | {"start-ignored"})

    def test_a_target_of_another_machine(self):
        self.assertEqual(self.passes("--target", "box/acp:mock"), A2A)

    def test_a_session_that_goes_on_after_its_end(self):
        memory = os.path.join(self.dir, "memory")
        os.mkdir(memory)
        opened = os.path.join(self.dir, "opened")
        opener = ["/usr/bin/touch", opened, opened + "-{id}"]
        targets = [dict(row, open=opener) for row in memory_targets(memory)]
        self.write("cli-targets.json", targets)
        code, states, came = self.report("--target", "cli:ours")
        self.assertEqual((code, states["send"]), (0, "ok"), came)
        self.assertRegex(came["send"], r'^HTTP 200 .*"activity": "done"')
        # The checker does not bring up the app, although the target has one.
        self.assertRegex(came["open"], "^HTTP 410 ")
        self.assertFalse(os.path.exists(opened))

    def test_what_it_started_is_archived(self):
        self.passes("--target", "acp:mock")
        sessions = self.mod.load_registry()["sessions"]
        self.assertEqual(len(sessions), 5)
        self.assertTrue(all(entry["archived"] for entry in sessions.values()))
        self.assertEqual(self.mod.ACP_LIVE, {})

    def test_with_vibe_island(self):
        self.fake_island(
            "if args[0] == 'sessions':\n"
            "    row = {'sid': 'isl-000001', 'activity': 'done', 'attention': ''}\n"
            "    print(json.dumps({'v': 1, 'sessions': [row]}))\n"
            "elif args[:2] == ['start', '--list']:\n"
            "    print(json.dumps({'v': 1, 'targets': [{'id': 'one'}]}))\n"
            "elif args[0] == 'start':\n"
            "    print(json.dumps({'sid': 'isl-000001'}))\n"
            "elif args[0] == 'show':\n"
            "    items = [{'text': 'hello'}, {'text': 'RESULT: fine'}]\n"
            "    print(json.dumps({'sid': args[1], 'markdown': 'hello', 'items': items}))\n"
            "else:\n"
            "    print('{}')\n"
        )
        self.assertEqual(self.passes(), NEED_TARGET - RUNNING | {"targets-inline"})
        skipped = {"targets-inline", "stop", "archive", "start-ignored", "start-folder"}
        skipped |= {"short-sid", "batch-folder"}
        self.assertEqual(self.passes("--target", "one"), skipped | A2A | ONE_LINE)

    def test_vibe_island_is_open_but_silent(self):
        """Then SPEC.md lets the lists fail as a whole."""
        self.fake_island("import time\ntime.sleep(30)\n")
        ask = self.mod.run_island
        self.mod.run_island = lambda *args, **more: ask(*args, **dict(more, timeout=0.3))
        lists = {"targets-list", "session-lists"}
        self.assertLessEqual(lists, self.passes())

    def test_vibe_island_fails(self):
        """Its sessions may go on all the same."""
        self.fake_island("sys.exit('no app')\n")
        self.assertEqual(self.passes(), NEED_TARGET - RUNNING)

    def test_alone(self):
        """No node, no plugin and no target of any kind."""
        for name in ("nodes", "plugins", "a2a-targets", "acp-targets", "cli-targets"):
            self.write(name + ".json", [])
        peers = {"targets-peers", "hop-lists", "hop-second", "peer-errors", "peer-gone"}
        peers.add("wait-peers")
        self.assertEqual(self.passes(), NEED_TARGET - RUNNING | peers)

    def test_no_free_slot(self):
        """That is not a mistake of the server."""
        self.mod.ACP_MAX_CONCURRENT = 0
        code, states, _came = self.report("--target", "acp:mock")
        self.assertEqual((code, "FAIL" in states.values()), (3, False))
        self.assertEqual(
            {name for name in NEED_TARGET if states[name] == "ok"},
            {"start-fields", "start-folder", "a2a-card", "a2a-errors"},
        )


class SummaryTest(ConformanceCase):
    def test_a_name_with_the_right_number_is_not_the_line_that_counts_the_rest(self):
        """A server may have named its sessions so that the number of the rest is in them."""
        names = ["cli:%s-%s" % ("x".join(map(str, range(1, 33))), "n" * 200) for _ in range(32)]
        rows = [
            {"id": "t%d" % number, "target": name, "status": "failed", "result": "FAIL no " + name}
            for number, name in enumerate(names, 1)
        ]
        text = self.mod.format_fanin_summary(rows, self.mod.build_fanin_counts(rows))
        self.assertIn(" more branches", text.rpartition("\n")[2])
        self.assertTrue(is_summary(text, rows))
        self.assertFalse(is_summary(text.rpartition("\n")[0], rows))


class OtherServerTest(ConformanceCase):
    """What SPEC.md leaves open is no mistake."""

    def test_an_mcp_server_that_wants_the_accept_header(self):
        def strict(call, ask):
            said = call.headers.get("accept", "")
            known = "application/json" in said and "text/event-stream" in said
            if call.method == "POST" and call.path.startswith("/mcp") and not known:
                return Reply(406, JSON, b'{"error": "not acceptable"}')
            return ask(call)

        self.assertEqual(self.passes(url=self.through(strict)), NEED_TARGET - RUNNING)

    def test_a_target_that_uses_the_model(self):
        def none_ignored(data):
            rows = [without("ignored")(row) for row in data["sessions"]]
            return dict(data, sessions=rows)

        waited = both(edits(waits("-batch"), none_ignored), edits_tool("wait", none_ignored))
        rule = both(edits(path("/start"), without("ignored")), waited)
        self.assertEqual(self.passes("--target", "acp:mock", url=self.through(rule)), set())

    def test_a_plugin_may_be_of_either_tier(self):
        rule = all_targets(with_tier("echo:plain", "experimental"))
        self.assertEqual(self.passes(url=self.through(rule)), NEED_TARGET - RUNNING)


class BrokenBasicsTest(ConformanceCase):
    def test_every_mistake_is_seen(self):
        seen = self.sees(lambda: basic_rules(self.mod.API_KEY))
        self.assertEqual(seen, {check.name for check in CHECKS} - NEED_TARGET - QUEUE)

    def test_a_rule_that_breaks_more_than_one_check(self):
        """Although only those checks run that it can reach, it is seen in all of them."""
        reach, _states = self.reach()
        rules = basic_rules(self.mod.API_KEY)
        for one, other in (("show-refusals", "tool-list"), ("health-fields", "batch-long"), ("key-free", "mcp-origin")):
            make = lambda: both(*(dict(basic_rules(self.mod.API_KEY))[name] for name in (one, other)))  # noqa: B023, E731
            code, failed = self.failures(reach, one, (make(), make()))
            self.assertEqual((code, set(failed)), (1, {one, other}), failed)
        self.assertLess(len(reach.checks("mcp-array", dict(rules)["mcp-array"])), 5)

    def test_a_wait_that_ends_when_vibe_island_fails_once(self):
        self.fake_island("sys.exit('no app')\n")
        self.sees(lambda: [("wait-island", edits(waits("sids=conformance-"), ends_with_it))])


class BrokenTasksTest(ConformanceCase):
    def test_every_mistake_is_seen(self):
        self.assertEqual(self.sees(task_rules, "--target", "acp:mock"), NEED_TARGET - RUNNING)

    def test_mistakes_with_a_conclusion_that_is_long_or_a_failure(self):
        self.sees(echo_rules, "--target", "cli:echo")

    def test_a_429_that_does_not_say_concurrency_limit(self):
        """Over MCP nobody could tell it from any other error."""
        self.mod.ACP_MAX_CONCURRENT = 0
        rule = edits(real_task, lambda d: dict(d, error="too many") if "limit" in d["error"] else d)
        code, states, came = self.report("--target", "acp:mock", url=self.through(rule))
        failed = [name for name in states if states[name] == "FAIL"]
        self.assertEqual((code, failed), (1, ["start"]), came)

    def test_a_server_that_starts_a_task_in_spite_of_a_bad_field(self):
        """It gets no more of them than it takes to see that: one for each check."""
        started = []

        def careless(call, ask):
            reply = ask(call)
            if not real_task(call) or reply.status not in (400, 403):
                return reply
            started.append(call)
            return Reply(200, JSON, b'{"exit_code": 0, "sid": "acp-conformance-0"}')

        code, states, _came = self.report("--target", "acp:mock", url=self.through(careless))
        self.assertEqual(code, 1)
        self.assertEqual({states["start-fields"], states["start-folder"]}, {"FAIL"})
        self.assertEqual(len(started), 2)


class BrokenTurnsTest(ConformanceCase):
    LONG = True  # tests/side_by_side.py begins with these.

    def test_every_mistake_is_seen(self):
        """Every turn takes some seconds, so several visits happen at the same time. In the first one, each check has
        something to look at."""
        reach, states = self.reach("--target", "cli:slow", "--queue")
        self.assertEqual(set(states.values()), {"ok"}, states)
        self.mod.CLI_MAX_CONCURRENT = 99

        def visit(name, rule, same):
            """As command.run(), which can only take all checks."""
            guest = client.Client(self.through(rule), self.mod.API_KEY)
            command.meet(guest, "cli:slow")
            visit = client.Visit(guest, "cli:slow", 300, queue=name in QUEUE)
            try:
                rows = {check.name: command.outcome(check, visit) for check in reach.checks(name, same)}
            finally:
                visit.tidy()
            return {check: came for check, (status, came) in rows.items() if status == "FAIL"}

        # The one with the most checks first: at the end it would run alone.
        rules = zip(turn_rules(), turn_rules(), turn_rules())
        rules = sorted(rules, key=lambda three: -len(reach.checks(*three[2])))
        with ThreadPoolExecutor(4) as pool:
            jobs = [(name, pool.submit(visit, name, rule, same)) for (name, rule), (_name, same), _used in rules]
            for name, job in jobs:
                with self.subTest(check=name):
                    failed = job.result()
                    self.assertEqual(list(failed), [name], failed)
        self.assertEqual({name for name, _job in jobs}, RUNNING | QUEUE)

    def test_a_batch_that_does_not_wait_for_a_slot(self):
        start = self.mod.exec_start

        def impatient(*args, **more):
            status, payload = start(*args, **more)
            return 400 if status == 429 else status, payload

        self.mod.exec_start = impatient
        code, states, came = self.report("--target", "cli:slow", "--queue")
        failed = [name for name in states if states[name] == "FAIL"]
        self.assertEqual((code, failed), (1, ["batch-slots"]))
        self.assertIn("cli concurrency limit", came["batch-slots"])

    def test_a_wait_that_never_blocks(self):
        """It is not asked over and over again."""
        asked = []

        def hasty(call, ask):
            if not real("/wait?sid=")(call):
                return ask(call)
            asked.append(call)
            return Reply(200, JSON, b'{"activity": "processing", "timed_out": true}')

        code, states, _came = self.report("--target", "acp:mock", url=self.through(hasty))
        self.assertEqual((code, states["wait-running"], states["wait"]), (1, "FAIL", "FAIL"))
        self.assertLess(len(asked), 10)


def over_too_soon(data):
    running = data.get("activity") == "processing"
    return dict(data, timed_out=False) if running else data


class CommandTest(ConformanceCase):
    """The checker as a command."""

    def test_every_line_says_what_was_expected_and_what_came(self):
        done = self.run_it(self.url, "--key-file", self.key_file)
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        *lines, last = done.stdout.decode("ascii").splitlines()
        self.assertEqual(len(lines), len(CHECKS))
        for line, check in zip(lines, CHECKS):
            said = r"(ok  |skip)  %s +%s: expected .+; (got|skipped:) .+"
            self.assertRegex(line, said % (re.escape(check.section), check.name))
        self.assertRegex(last, r"^\d+ ok, 0 failed, \d+ skipped$")

    def test_a_failure_is_one_line_too(self):
        proxy = Proxy(self.port)
        self.addCleanup(proxy.close)
        proxy.rule = answers(path("/health"), headers={"Content-Type": "text/plain"})
        code, said = self.check(url=proxy.url)
        self.assertEqual(code, 1)
        self.assertRegex(said, r"(?m)^FAIL  1 +content-type: expected .+; got .*text/plain")
        self.assertIn(", 1 failed, ", said)

    def test_wrong_usage_and_no_connection(self):
        # Not one that is bound but does not listen: macOS lets whoever asks there wait for eight seconds.
        nobody = "http://127.0.0.1:%d" % free_port()
        asked = (
            ([], "usage:"),
            ([self.url], "--key-file"),
            ([self.url, "--key-file", self.key_file, "--target", "cli:nope"], "cli:nope"),
            (["ftp://127.0.0.1", "--key-file", self.key_file], "http"),
            ([self.url + "/\u00fc", "--key-file", self.key_file], "ASCII"),
            (["http://paihuo.test:8977", "--key-file", self.key_file], "https"),
            ([nobody, "--key-file", self.key_file], "no connection"),
            ([self.url, "--key-file", self.key_file, "--queue"], "--target"),
        )
        for arguments, reason in asked:
            done = self.run_it(*arguments)
            self.assertEqual((done.returncode, done.stdout), (2, b""), arguments)
            self.assertIn(reason, done.stderr.decode("utf-8"))

    def test_a_key_in_place_of_its_file_is_not_repeated(self):
        key = self.mod.API_KEY
        asked = (["--key-file", key], ["--key-file", self.key_file, key], [key])
        for arguments in asked:
            done = self.run_it(self.url, *arguments)
            self.assertEqual((done.returncode, done.stdout), (2, b""))
            self.assertIn(b"key", done.stderr)
            self.assertNotIn(key.encode("ascii"), done.stderr)

    def test_a_wrong_key(self):
        other = os.path.join(self.dir, "other-key.txt")
        with open(other, "w") as fh:
            fh.write("another\n")
        done = self.run_it(self.url, "--key-file", other, "--json")
        self.assertEqual(done.returncode, 2)
        self.assertEqual(json.loads(done.stdout.decode("ascii"))["ok"], False)
        self.assertIn("key", json.loads(done.stdout.decode("ascii"))["error"])

    def test_another_program_does_not_get_the_key(self):
        seen = []
        bodies = (b"<html>hello</html>", b'{"status": "UP"}', b'{"status": "ok"}')
        replies = [Reply(200, JSON, body) for body in bodies]
        for reply in replies + [Reply(302, {"Location": "/"}, b"")]:

            def other(call, _ask, reply=reply):
                seen.append(call)
                return reply

            code, said = self.check("--target", "acp:mock", "--json", url=self.through(other))
            self.assertEqual(code, 2)
            self.assertIn("no paihuo", json.loads(said)["error"])
        self.assertEqual([keyless(call) for call in seen], [True] * 4)

    def test_a_target_that_does_not_do_its_task(self):
        done = self.run_it(self.url, "--key-file", self.key_file, "--target", "acp:crash")
        last = done.stdout.decode("ascii").splitlines()[-1]
        self.assertEqual(done.returncode, 3)
        self.assertRegex(last, r" 0 failed, .*; acp:crash did not do its first task: .*HTTP 502")
        code, said = self.check("--target", "cli:slow", "--wait", "1", "--json")
        said = json.loads(said)
        self.assertEqual((code, said["ok"], said["failed"]), (3, False, 0))
        self.assertIn("not over after 1 second", said["error"])

    def test_a_server_that_does_not_answer(self):
        """The visit ends after the second request that takes too long."""

        def silent(call, ask):
            if keyless(call) and call.path != "/health":
                time.sleep(1)
            return ask(call)

        with mock.patch.object(client, "REQUEST_SEC", 0.5):
            code, said = self.check("--json", url=self.through(silent))
        said = json.loads(said)
        self.assertEqual((code, said["failed"]), (2, 2))
        self.assertIn("without an answer", said["error"])

    def test_a_server_that_sends_a_little_now_and_then(self):
        class Drip(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 999\r\n\r\n")
                for _ in range(40):
                    self.request.sendall(b" ")
                    time.sleep(0.05)

        with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Drip) as server:
            url = "http://127.0.0.1:%d" % server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            began = time.monotonic()
            with mock.patch.object(command, "HELLO_SEC", 0.3):
                code, said = self.check("--json", url=url)
            self.assertLess(time.monotonic() - began, 1.5)
            server.shutdown()
        self.assertEqual(code, 2)
        self.assertIn("no connection", json.loads(said)["error"])

    def test_no_part_of_the_key_is_shown(self):
        """A server may repeat it where the text is cut off."""
        key = self.mod.API_KEY
        rule = edits_tool("health", having(status="x" * 165 + key))
        code, said = self.check(url=self.through(rule))
        self.assertEqual(code, 1)
        self.assertIn("xxx", said)
        self.assertNotIn(key[:6], said)

    def test_something_else_that_speaks_http(self):
        """Every check says what it got; none breaks the checker."""
        bodies = (b"<html>hello</html>", b"[1]", b"{}", b'{"stdout": 5, "result": 7, "error": []}')
        proxy = Proxy(self.port)
        self.addCleanup(proxy.close)
        for body in bodies:

            def other(call, ask, body=body):
                return ask(call) if call.path == "/health" else Reply(200, JSON, body)

            proxy.rule = other
            code, states, _came = self.report("--target", "acp:mock", url=proxy.url)
            self.assertEqual((code, states["key-required"]), (1, "FAIL"), body)
            self.assertNotIn("ok", {states["start"], states["wait"], states["targets-list"]})

    def test_a_server_that_goes_away(self):
        proxy = Proxy(self.port)
        self.addCleanup(proxy.close)

        def gone(call, ask):
            if path("/show")(call):
                raise ConnectionAbortedError
            return ask(call)

        proxy.rule = gone
        with contextlib.redirect_stderr(io.StringIO()):
            code, states, came = self.report(url=proxy.url)
        self.assertEqual((code, states["show-refusals"]), (1, "FAIL"))
        self.assertIn("no answer", came["show-refusals"])

    def test_it_needs_nothing_but_the_standard_library(self):
        """It runs from a folder of its own, and imports nothing of paihuo."""
        folder = os.path.join(self.dir, "elsewhere")
        os.mkdir(folder)
        shutil.copytree(CHECKER, os.path.join(folder, "conformance"))
        asked = [sys.executable, "-IB", "conformance", self.url, "--key-file", self.key_file]
        done = subprocess.run(
            asked,
            cwd=folder,
            stdout=subprocess.DEVNULL,
            timeout=120,
        )
        self.assertEqual(done.returncode, 0)

    def test_it_imports_nothing_of_paihuo(self):
        lifecycle_files = [os.path.join("lifecycle", name) for name in os.listdir(LIFECYCLE)]
        for name in sorted(os.listdir(CHECKER) + lifecycle_files):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(CHECKER, name), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                modules = [alias.name for alias in getattr(node, "names", ())]
                modules.append(getattr(node, "module", None) or "")
                self.assertFalse([m for m in modules if m.startswith(("paihuo", "tests"))], name)


# Parts that are taken out of paihuo.py, one at a time.
ONLY_THE_LEADER = "os.killpg = lambda pid, signum: os.kill(pid, signum)"
ONLY_ASKED = (
    "pos.kill_process_group = "
    "lambda proc: os.killpg(proc.pid, signal.SIGTERM) if proc else True"
)
NEVER_DENIED = """
pick = pick_permission_option
def pick_permission_option(options, permission): return pick(options, "work")
"""
NO_CONCLUSIONS = """
def recover_sessions():
    with_registry(lambda data: [entry.update(result="") for entry in data["sessions"].values()])
"""
IN_MEMORY = """
import copy
read, write, end, kept = load_registry, save_registry, stop_all, []
def load_registry():
    if not kept:
        kept.append(read())
    return copy.deepcopy(kept[0])
def with_registry(mutator):
    with REGISTRY_THREAD_LOCK:
        data = load_registry()
        while UNRECORDED:
            change_entry(data, *UNRECORDED.pop(0))
        result = mutator(data)
        kept[0] = data
        return result
def stop_all(reason):
    end(reason)
    write(kept[0])
"""
# The end of a turn reaches the disk only with the next change.
ENDS_SAVED_LATER = IN_MEMORY + """
change = with_registry
def with_registry(mutator):
    result = change(mutator)
    with REGISTRY_THREAD_LOCK:
        write(kept[0])
    return result
def record_ends():
    if UNRECORDED:
        change(lambda data: None)
"""
AFTER_A_RESTART = """
recover = recover_sessions
def recover_sessions():
    recover()
    if load_registry()["sessions"]:
        %s
"""
NO_DURATIONS = AFTER_A_RESTART % (
    "with_registry(lambda data: [e.update(duration_sec=None) for e in data['sessions'].values()])"
)
SETTLED_BEFORE_THE_LOCK = """
lock = lock_folder
def lock_folder():
    recover_sessions()
    return lock()
"""
A_NEW_KEY_FIRST = """
lock = lock_folder
def lock_folder():
    try: return lock()
    except SystemExit:
        os.unlink(KEY_PATH)
        load_or_create_key()
        raise
"""
# A start that finds the number of a process that has ended does not write its own.
LOCKED_ONCE = """
def lock_folder():
    if os.path.exists(LOCK_PATH):
        with open(LOCK_PATH) as fh: pid = int(fh.read())
        try: os.kill(pid, 0)
        except OSError: return
        raise SystemExit("another paihuo is already running")
    with open(LOCK_PATH, "w") as fh: fh.write(str(os.getpid()))
"""
COMPARED_AS_TEXT = """
def exposes_paihuo(path):
    return (BASE_DIR + "/").startswith(path + "/") or path.startswith(BASE_DIR + "/")
"""
IDLE_AGENTS_STAY = """
stop = AcpClient.stop
def stop_a_turn(self, reason="", turn=None):
    if self.activity == "processing":
        return stop(self, reason, turn)
    update_registry_session(self.sid, {"activity": "done", "expired": True})
    drop_live_acp(self)
AcpClient.stop = stop_a_turn
"""
OLD_MESSAGES_COUNT = """
note, append = AcpClient._handle_notification, AcpClient._append_turn_text
AcpClient.old = ""
def keep(self, msg):
    if self.deaf:
        self.old += chunk_text(msg["params"]["update"])
    note(self, msg)
def add(self, text, message_id):
    old, self.old = self.old, ""
    append(self, old + text, message_id)
AcpClient._handle_notification, AcpClient._append_turn_text = keep, add
"""
ENDED_LATE = """
limit = parse_target_timeout
def parse_target_timeout(value, default): return limit(value, default) + (7 if value else 0)
"""
# (check, the code that takes the part out, some of what the check has to say). Two
# texts in the place of the code are a part of paihuo.py and what stands there instead.
WITHOUT = (
    ("key-file", "os.chmod(KEY_PATH, 0o644)", "a new one: 644"),
    ("key-file", ("st_mode & 0o077", "st_mode & 0o007"), "with 640: 640"),
    ("key-file", ("st_mode & 0o077", "st_mode & 0o070"), "with 604: 604"),
    ("key-file", "os.unlink(KEY_PATH)\nAPI_KEY = load_or_create_key()", "another key"),
    ("log-files", "def open_private(path, flags): return open(path, 'a')", "logs/acp-"),
    ("log-files", "def ensure_logs_dir(): os.makedirs(LOGS_DIR, exist_ok=True)", "logs: 755"),
    ("log-files", AFTER_A_RESTART % "os.chmod(REGISTRY_PATH, 0o644)", "after a restart: 644"),
    ("one-router", "lock_folder = lambda: None", "the second one runs"),
    ("one-router", LOCKED_ONCE, "the second one runs"),
    ("one-router", SETTLED_BEFORE_THE_LOCK, "the second one has changed registry.json"),
    ("one-router", A_NEW_KEY_FIRST, "the second one has changed api-key.txt"),
    ("own-folder", "exposes_paihuo = lambda path: False", "router: HTTP 200"),
    ("agent-env", "child_env = lambda: dict(os.environ)", "cli:plain: CONFORMANCE_PLAIN CONF"),
    ("agent-env", "child_env = lambda: {}", "cli:plain: (and 2 more)"),
    ("readonly", NEVER_DENIED, "acp:plain: allow_"),
    ("turn-limit", "parse_target_timeout = lambda value, default: 600", "not over after"),
    ("turn-limit", ENDED_LATE, "seconds with a limit of 4, result FAIL"),
    ("group-stop", ONLY_THE_LEADER, "still cli:plain-child, acp:plain-child, plain:agent-child"),
    ("group-stop", ONLY_ASKED, "still cli:plain-child, acp:plain-child, plain:agent-child"),
    ("group-stop", IDLE_AGENTS_STAY, "still idle acp:plain, idle acp:plain-child, idle plain"),
    ("group-limit", ONLY_THE_LEADER, "still cli:hasty-child, acp:hasty-child"),
    ("group-end", "stop_all = lambda reason: None", "still cli:plain"),
    ("restart-sessions", "recover_sessions = lambda: save_registry(empty_registry())", "HTTP 404"),
    ("restart-sessions", NO_CONCLUSIONS, "result is '', not 'heard hello'"),
    ("restart-sessions", NO_DURATIONS, "duration_sec is None, not"),
    ("kill-sessions", "recover_sessions = lambda: None", "is 'waiting_for_input', not 'done'"),
    ("kill-sessions", IN_MEMORY, "HTTP 404"),
    ("kill-sessions", ENDS_SAVED_LATER, "result is 'FAIL paihuo restarted', not"),
    ("restart-send", "cli_conversation = lambda *args: None", "cli:plain: HTTP 410"),
    ("restart-send", "cli_session_id = lambda stdout, path: None", "cli:own-id: HTTP 410"),
    ("restart-send", "acp_ways = lambda info: []", "acp:plain: HTTP 410"),
    ("restart-send", OLD_MESSAGES_COUNT, "RESULT: an old answer to one"),
    ("kill-send", "still_runs = lambda log: False", "while the old agent runs HTTP 200"),
)
if os.path.isdir(os.path.realpath(tempfile.gettempdir()).swapcase()):  # As usually on macOS.
    WITHOUT += (("own-folder", COMPARED_AS_TEXT, "ROUTER: HTTP 200"),)


class LifecycleCase(unittest.TestCase):
    """The second part, which starts paihuo.py itself."""

    LONG = True
    command = [sys.executable, "paihuo.py"]

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def without(self, name, code):
        """paihuo.py with this code before it starts."""
        with open(os.path.join(ROOT, "paihuo.py"), encoding="utf-8") as fh:
            text = fh.read()
        if not isinstance(code, str):
            self.assertEqual(text.count(code[0]), 1, code)
            text, code = text.replace(*code), ""
        text, main, rest = text.rpartition('\nif __name__ == "__main__":\n')
        self.assertTrue(main)
        path = os.path.join(self.dir, str(name), "paihuo.py")
        os.mkdir(os.path.dirname(path))
        folder = os.path.dirname(path)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text + "\n" + code + "\n" + main + rest)
        shutil.copy(os.path.join(ROOT, "paihuo_platform.py"), folder)
        return path

    def run_it(self, *arguments, signals=()):
        """Runs the command from a copy of the folder, with a place of its own for its files.
        The signals come as soon as several servers run."""
        copy, place = os.path.join(self.dir, "conformance"), os.path.join(self.dir, "tmp")
        if not os.path.exists(place):
            shutil.copytree(CHECKER, copy)
            os.mkdir(place)
        checker = subprocess.Popen(
            [sys.executable, "-IB", os.path.join(copy, "lifecycle")] + list(arguments),
            env=dict(os.environ, TMPDIR=place),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            preexec_fn=lambda: [signal.signal(s, signal.SIG_DFL) for s in signals],
        )
        self.addCleanup(checker.kill)
        while signals and len(glob.glob(os.path.join(place, "*", "router", "registry.json"))) < 3:
            self.assertIsNone(checker.poll())
            time.sleep(0.05)
        for signum in signals:
            checker.send_signal(signum)
            time.sleep(0.2)
        said, errors = checker.communicate(timeout=200)
        self.assertEqual(os.listdir(place), [])
        end = time.monotonic() + 10  # An agent sees a moment later that its folder is gone.
        while self.dir.encode("ascii") in subprocess.check_output(["ps", "-axo", "command="]):
            self.assertLess(time.monotonic(), end, "a server or an agent is left")
            time.sleep(0.1)
        return checker.returncode, said.decode("ascii"), errors.decode("utf-8")


@unittest.skipIf(os.name == "nt", "lifecycle conformance uses Unix ps and preexec_fn")
class LifecycleTest(LifecycleCase):
    def paihuo_copies(self):
        return [
            os.path.join(ROOT, "paihuo.py"),
            os.path.join(ROOT, "paihuo_platform.py"),
        ]

    def paihuo_server_cmd(self):
        return [sys.executable, "-X", "test=" + self.dir, "paihuo.py"]

    def paihuo_copy_args(self):
        args = []
        for path in self.paihuo_copies():
            args.extend(["--copy", path])
        return args

    def paihuo(self):
        """The arguments for this paihuo.py. All its processes have self.dir in their command."""
        return self.paihuo_copy_args() + self.paihuo_server_cmd()

    def test_paihuo_passes_and_nothing_is_left(self):
        code, said, _errors = self.run_it("--json", *self.paihuo())
        found = json.loads(said)
        rows = {row["check"]: row["got"] for row in found["checks"] if row["status"] != "ok"}
        self.assertEqual((code, found["ok"], rows), (0, True, {}))
        self.assertEqual(found["passed"], len(lifecycle.CHECKS))

    def test_a_command_that_starts_no_server(self):
        python, copy, server = [sys.executable, "-c"], self.paihuo_copy_args(), self.paihuo_server_cmd()
        in_use = self.without("in-use", "")
        with open(os.path.join(os.path.dirname(in_use), "registry.json"), "w"):
            pass
        asked = (
            ([], "is missing"),
            (["/nonexistent/server"], "cannot start the command"),
            (["--copy", "/nonexistent/file", "true"], "cannot prepare a folder"),
            (python + ["import sys; sys.exit('no luck')"], "ended with 1 and said: no luck"),
            (copy + ["/bin/sh", "-c", shlex.join(server) + "; true"], "still answers: the command"),
            ([sys.executable, in_use], "in use: see --copy"),
            ([sys.executable, self.without("new", "")], "that needs --copy, and no path"),
        )
        for arguments, reason in asked:
            code, said, errors = self.run_it(*arguments)
            self.assertEqual((code, said), (2, ""), arguments)
            self.assertIn(reason, errors)
        code, said, _errors = self.run_it("--json", "/nonexistent/server")
        self.assertEqual((code, json.loads(said)["ok"]), (2, False))
        self.assertEqual(len(os.listdir(os.path.dirname(in_use))), 3)  # paihuo.py, platform, registry; not started.

    def test_the_agents_keep_nothing_in_the_home_folder(self):
        """One that has just started can outlive the folder. If it kept what it has compiled, it would make it again."""
        with router.Router(self.command, self.paihuo_copies()) as server:
            server.up()
            for target in ("cli:plain", "acp:plain", "acp:loads", "plain:agent"):
                name = target.replace(":", "-")
                self.assertEqual(server.told(target, "stay " + name), "heard stay " + name)
                self.assertTrue(server.until(lambda: server.began(name + "-child")))
            self.assertEqual(os.listdir(server.path("home")), [])

    def test_a_signal_ends_the_servers(self):
        for signals in ((signal.SIGHUP,), (signal.SIGINT,) * 3):
            code, _said, errors = self.run_it(*self.paihuo(), signals=signals)
            self.assertEqual(code, 128 + signals[0])
            self.assertIn("ending the servers", errors)


def quick_popen(command, cwd, env, stdin, stdout, stderr, start_new_session, umask):
    """subprocess.Popen() for the servers of a Router. Half of the processor time was for their starts."""
    return quick.start(command[1:], cwd, env, None, stdout.name, stderr.name, start_new_session, umask)


@unittest.skipIf(os.name == "nt", "lifecycle conformance uses Unix process groups")
@mock.patch.object(router, "subprocess", mock.Mock(Popen=quick_popen, DEVNULL=subprocess.DEVNULL))
class BrokenLifecycleTest(LifecycleCase):
    def test_what_may_take_longer_is_not_wrong(self):
        checks = {check.name: check for check in lifecycle.CHECKS}
        agent = os.path.join(self.dir, "agent.py")
        with open(router.AGENT, encoding="utf-8") as fh, open(agent, "w", encoding="utf-8") as out:
            out.write(fh.read().replace("\nSTATE, WAY", "\ntime.sleep(0.8)\nSTATE, WAY", 1))
        # An old agent that may still end by itself, and programs that start slowly.
        cases = [("kill-send", "ACP_LEAVE_SEC = 12"), ("group-limit", "")]

        def look(case):
            copies = [self.without(*case), os.path.join(ROOT, "paihuo_platform.py")]
            return visit(checks[case[0]], self.command, copies)

        with mock.patch.multiple(router, PATIENCE_SEC=10, AGENT=agent):
            with ThreadPoolExecutor(len(cases)) as pool:
                rows = list(pool.map(look, cases))
        self.assertEqual([row["status"] for row in rows], ["ok", "ok"], rows)

    def test_a_missing_part_is_seen(self):
        checks = {check.name: check for check in lifecycle.CHECKS}

        def look(case):
            number, (name, code, _words) = case
            if isinstance(code, str):  # Else it looks only every three seconds whether a turn is over.
                code += "\nWAIT_POLL_SEC = 0.05"
            copies = [self.without(number, code), os.path.join(ROOT, "paihuo_platform.py")]
            return visit(checks[name], self.command, copies)

        # Most of the long ones wait in vain for something. At the end they would run alone.
        cases = sorted(enumerate(WITHOUT), key=lambda case: case[1][0] not in LONG_ONES)
        with mock.patch.multiple(router, PATIENCE_SEC=15, SEND_SEC=15):
            with ThreadPoolExecutor(6) as pool:
                rows = list(pool.map(look, cases))
        for (_number, (name, code, words)), row in zip(cases, rows):
            with self.subTest(check=name, code=code):
                self.assertEqual(row["status"], "FAIL", row)
                self.assertIn(words, row["got"])
        self.assertEqual({name for name, _code, _words in WITHOUT}, set(checks))


class EachCheckTest(unittest.TestCase):
    def test_no_more_checks_begin_if_nobody_reads_on(self):
        """As with `| head -1`: the rest would take a while."""
        works = {}

        def submit(_func, item):
            work = works[item.name] = Future()
            if item is lifecycle.CHECKS[0]:
                work.set_result("a row")
            return work

        with mock.patch.object(lifecycle_command, "ThreadPoolExecutor") as pool:
            pool.return_value.__enter__.return_value.submit = submit
            rows = each_check(None, 1)
            self.assertEqual(next(rows), "a row")
            rows.close()
        self.assertEqual(set(works), {check.name for check in lifecycle.CHECKS})
        self.assertEqual([name for name, work in works.items() if not work.cancelled()], [lifecycle.CHECKS[0].name])


class SpecTest(unittest.TestCase):
    def test_every_check_stands_for_a_section(self):
        with open(os.path.join(ROOT, "SPEC.md"), encoding="utf-8") as fh:
            text = fh.read()
        sections = set(re.findall(r"^###? (\d(?:\.\d)?)\.? ", text, re.M))
        named = {check.section for check in CHECKS}
        self.assertLessEqual(named, sections)
        # The last one is about the checker itself.
        whole = {section[0] for section in named}
        self.assertEqual(whole, {str(number) for number in range(1, 8)})
        both = CHECKS + lifecycle.CHECKS
        self.assertLessEqual({check.section for check in lifecycle.CHECKS}, sections)
        self.assertEqual(len({check.name for check in both}), len(both))


if __name__ == "__main__":
    unittest.main()
