"""Prints what paihuo.py makes of nodes.json, and of the answers of the paihuo on other machines, as JSON.

The modules in ts/src/core have to do the same: ts/test/nodes.test.ts and others compare.
After a change to one of these functions in paihuo.py, write the file again:

    python3 ts/test/node_vectors.py > ts/test/node_vectors.json
"""

import json
import sys
import types
from unittest import mock
from urllib.parse import parse_qsl, urlsplit

from core_vectors import installation, write
from vectors import FAMILY, joined, short

LIMITS = (
    "NODE_LIST_SEC", "NODE_CALL_SEC", "NODE_WAIT_SEC", "NODE_GRACE_SEC", "NODE_RETRY_SEC", "NODE_REASON_MAX", "NODE_VALUES_MAX", "NODE_MAY_RUN", "REMOTE_ANSWER_MAX",
    "REMOTE_CONNECT_SEC", "REMOTE_ID_MAX", "WAIT_MISSING_SEC", "FANOUT_NODE_ERROR_SEC", "FANOUT_FETCH_SEC", "JSON_DEPTH_MAX", "MAX_CHARS",
)
KEY = 'k"ey-\\3f9a51c0'
GOOD = {"name": "box", "url": "http://127.0.0.1:9/", "token_file": "box.key"}
NAMES = ["", " ", " box", "box ", "box\n", "a/b", "-a", "_a", ".a", "a.b", "a b", "a:b", "\u00fc", "\u4e1c\u4eac", "x" * 32, "x" * 33, "0", "A-1_b", "a\u0661", 7, None, ["box"]]
URLS = [
    "https://box.example", "http://box/sub/", "http://box/?a=b", "http://box/?", "http://box/#x", "http://me:pw@box/", "ftp://box/", "box", "", None, 5, "http://box:0/", "http://box:65535",
    "http://box/a b", "http://[::1]:9/", "HTTP://BOX",
]
MORE = [
    {"token_file": None}, {"token_file": ""}, {"token_file": ["x"]}, {"token_env": "A"}, {"token_file": None, "token_env": "A"}, {"token_file": None, "token_env": " "},
    {"token_file": None, "token_env": 5}, {"allow_http": True}, {"allow_http": "yes"}, {"allow_http": None}, {"more": 1}, {"token": "secret"}, {"key": "secret"}, {"key": None}, {"timeout": 0},
]
CONFIGS = ["", "{", "{}", "[]", "null", "5", '["x", null, 5, []]', "[" * 2000] + [json.dumps(rows) for rows in (
    [dict(GOOD, name=name) for name in NAMES],
    [dict(GOOD, name="n%d" % n, url=url) for n, url in enumerate(URLS)],
    [dict(GOOD, name="n%d" % n, **more) for n, more in enumerate(MORE)],
    [{"url": GOOD["url"], "token_env": "A"}, {"name": "box", "token_env": "A"}, {"name": "box", "url": GOOD["url"]}],
    # The first one that can be used counts, and a key in the file is told once for each name.
    [dict(GOOD, url="x"), GOOD, dict(GOOD, token_file="other"), dict(GOOD, name="two")],
    [dict(GOOD, key="secret"), dict(GOOD, token="secret"), dict(GOOD, name="it"), dict(GOOD, name="two", token=None)],
)]
SESSIONS = {"box/cli-1": {"node": "box", "target": "box/cli:x", "run": "r"}, "old/cli-22": {"node": "old", "target": "old/cli:x"}, "odd/cli-1": {"target": "x"}, "bad/cli-1": 5, "num/cli-1": {"node": 5}}
ROUTES = [
    "box/cli-1", "box/cli-none", "box/", "box", "/box", "Box/cli-1", " box/cli-1", "box/a/b", "two/x", "cli:box/x", "old/cli-22", "old/cli-2", "old/", "old", "old/cli-222", "odd/cli-1",
    "bad/cli-1", "num/cli-1", "none/x", "/", "",
]


def many(count, comma=","):
    """So many commas in one list."""
    return [200, ['{"a": [', ["0" + comma, count], "0]}"]]


def deep(depth):
    return '{"a": ' * depth + "1" + "}" * depth


ESCAPED = "".join("\\u%04X" % ord(char) for char in KEY)
IN_JSON = json.dumps(KEY)[1:-1]
# [status, the parts of the body]. A part is a text, or [text, how often]. Half a character is a byte that is no UTF-8.
ANSWERS = [[200, [text]] for text in (
    "", " ", "<html>", "null", "5", '"x"', "[]", '[{"a": 1}]', "{}", '{"a": 1', "{} x", "\ufeff{}", "\udcff", '{"a": "\udcff"}', '{"a": NaN}', '{"a": Infinity}', '{"a": 1e999}', '{"a": -1e999}',
    '{"a": 1.0, "b": 12345678901234567890, "2": null, "1": [true, false], "a": 2}', '{"a": "\\ud83d", "\\ud83d": "\\ud83d\\ude00"}', '{"exit_code": 0, "stdout": "{\\"b\\":1,  \\"a\\": \\"\\u00e9\\"}"}',
    deep(99), deep(100), deep(101),
)] + [
    [200, ['{"a": ', ["[", 5000], ["]", 5000], "}"]], [200, ['{"n": ', ["9", 4000], "}"]], [200, ['{"n": ', ["9", 4001], "}"]],
    # The key, however it is written, and in texts that nobody can read.
    [200, [json.dumps({"stderr": "Bearer " + KEY + KEY, KEY: [KEY, {"a": KEY}], "sid": KEY[:-1]})]],
    [200, [json.dumps({"stdout": json.dumps({"sid": "cli-1", KEY: [KEY]})})]],
    [200, [json.dumps({"stdout": '{"a": "%s", "n": %s}' % (ESCAPED, "[" * 200), "more": "%s" % ESCAPED.lower()})]],
    [200, [json.dumps({"a": "\\" + IN_JSON, "b": '\\"' + KEY[1:], "c": "k\\u0022ey-\\\\3f9a51c0", "d": "\\u12", "e": "\\n\\/"})]],
    many(499999), many(500000), many(500001),
    [200, ['{"a": "', ["\\u002c", 500001], '"}']], [200, ['{"a": "', ["\\u002C", 500000], '"}']],
] + [
    [status, [text]]
    for status in (100, 199, 201, 202, 204, 206, 299, 300, 301, 304, 399, 400, 401, 403, 404, 429, 499, 500, 502, 503, 599, 600, 999)
    for text in ('{"error": "x", "detail": ["y", 1]}', "no page")
]
LONG = {"sid": "cli-1", "markdown": "", "items": [{"text": "x"}] * 400}
# What a node gives with a status, before it is passed on. "S" stands for `stdout` as JSON.
PASSED = [
    [200, {"exit_code": 0, "stdout": "", "stderr": ""}], [200, {"sid": "cli-1", "activity": "done"}], [200, {"sid": "", "x": 1}], [200, {"sid": 5}], [200, {"sid": None}], [200, {"sid": ["a"]}],
    [200, {"node": "other", "sid": "a/b"}], [404, {"error": "sid not found"}], [400, {"error": "x", "node": "other", "sid": "cli-1"}], [299, {}], [500, {}],
    [200, {"stdout": 5}], [200, {"stdout": None}], [200, {"stdout": "x"}], [200, {"stdout": "[]"}], [200, {"stdout": '{"a":1}'}], [200, {"stdout": '{"sid":"cli-1",  "a":1.0}'}], [200, {"stdout": '{"sid":5}'}],
    [200, {"stdout": '{"sid": "x", "n": NaN}'}], [200, {"stdout": '{"sid": "x", "n": %s}' % deep(99)}], [200, {"stdout": '{"sid": "x", "n": %s}' % deep(100)}],
] + [[200, {"exit_code": 0, "S": said}] for said in (
    LONG, dict(LONG, items=[{"text": "x" * 25}] * 170), dict(LONG, markdown="a" * 5900, items=[]), dict(LONG, markdown=FAMILY * 900, items=[]), dict(LONG, markdown="a" * 5000, items=[{"text": "b" * 1500}] * 3),
    {"sid": "cli-1", "items": [{"text": "c" * 9000, "n": 1, "more": "d" * 100}]}, {"sid": "cli-1", "items": ["e" * 9000]}, {"sid": "cli-1", "items": [{"deep": ["f" * 9000]}]},
    {"sid": "cli-1", "items": 5, "markdown": ["g" * 9000]}, {"more": ["h" * 9000], "sid": "cli-1", "files": ["/x"]}, {"sid": "cli-1", "markdown": "i\n" * 4000, "items": [{"text": "j"}] * 30, "files": ["/x"]},
    {"sid": "k" * 7000}, {"sid": "cli-1", "markdown": 5, "items": [None, 1, "x"] * 1500}, {"sid": "cli-1", "markdown": "l" * 7000, "items": None, "truncated": False},
)]
ROW = {"id": "cli:a", "sid": "cli-1", "agent": "x"}
# The JSON in `stdout` of a list, or the whole answer.
LISTS = [[200, {"stdout": text}] for text in ("", "x", "[]", "5", "{}", '{"targets": 5, "sessions": 5}', '{"targets": null, "sessions": {}}', '{"targets": [], "sessions": []}')] + [
    [200, {}], [200, {"stdout": 5}], [404, {"error": "not found"}], [401, {"error": "a\n b"}], [500, {}], [504, {"error": ["x"]}], [429, {"error": "z" * 1000, "stderr": "s"}],
    [200, {"stdout": '{"targets": [{"id": "a", "n": NaN}], "sessions": [{"sid": "a", "n": 1e999}]}'}], [200, {"stdout": '{"targets": [{"id": "a", "n": %s}]}' % deep(100)}],
] + [[200, {"stdout": json.dumps({"targets": rows, "sessions": rows, "more": 1})}] for rows in (
    [5, None, [], {}, {"id": 5, "sid": 5}, {"id": "", "sid": ""}, {"id": "x" * 1000, "sid": "x" * 1000}, {"id": "x" * 1001, "sid": "x" * 1001}, {"id": FAMILY * 142, "sid": FAMILY * 142}],
    [ROW, dict(ROW, sid="cli-2", mine=True, run="theirs"), dict(ROW, node="other", tier="experimental"), {"tier": "standard", "z": 1.0, "2": 2, "id": "b", "sid": "b", "1": None}],
    [dict(ROW, id=name, tier=tier) for name in ("gemini:web", "grokbot:x", "doubao:", "gemini", "cli:gemini:web", "box/gemini:web") for tier in ("standard", "x", None, ["standard"])],
)]
FAULTS = [
    ["cannot connect: Connection refused", True, "refused", False], ["token_file is empty", False, "", False], ["no answer: timed out", True, "late", True],
    ["no answer: the answer is cut off", True, "lost", True], ["the answer is larger than 5 bytes", False, "", True], ["no answer: no answer: " + KEY, True, "lost", True],
]
WORDS = [["node unreachable", "a\nb " * 500], ["no answer from node", ""], ["x", "y\u3000 z"], [FAMILY * 100, "x"]]
RUNNING = [200, {"sid": "cli-1", "activity": "processing", "timed_out": True}]
OVER = [200, {"sid": "cli-1", "activity": "done", "timed_out": False}]
DOWN, LATE, REFUSED = ["fault", 502, "node unreachable", True], ["fault", 504, "no answer from node", True], ["fault", 502, "node refused the key", False]
# [seconds of the wait, what the node does each time: how long it takes, or null for as long as it was asked for, and what it says]. The last one repeats.
WAITS = [
    [60, [[None, RUNNING]]], [600, [[None, RUNNING]]], [5, [[0, RUNNING]]], [3, [[0, DOWN]]], [3, [[2.75, DOWN]]], [30, [[None, RUNNING], [8, LATE]]], [5, [[8, LATE]]], [5, [[1, OVER]]], [1, [[0.25, RUNNING]]],
    [1, [[0.75, RUNNING]]], [2, [[1.5, RUNNING]]], [40, [[35, LATE], [0.5, RUNNING], [None, RUNNING]]], [10, [[0, REFUSED]]], [10, [[0, [404, {"error": "sid not found"}]]]], [10, [[0, [500, {"error": "x"}]]]],
    [10, [[0, [200, {"timed_out": True}]]]], [10, [[0, [200, {"activity": None, "timed_out": 1}]]]], [26, [[None, RUNNING], [4, LATE]]], [28, [[None, RUNNING], [0, DOWN], [None, RUNNING], [3, LATE]]],
    # What the node has said before counts only at the end, and only if it gives no answer at all.
    [40, [[5, RUNNING], [2, LATE], [None, RUNNING]]], [5, [[3, RUNNING], [3, [504, {"error": "timeout"}]]]], [10, [[2, RUNNING], [0, DOWN], [10, LATE]]],
]


def node_of(mod, **more):
    write(mod.NODES_PATH, json.dumps([dict(GOOD, **more)]))
    [node] = mod.load_nodes()
    return node


def config_vector(text):
    with installation() as (mod, _folder, said):
        write(mod.NODES_PATH, text)
        mod.load_nodes()
        return {"text": text, "found": json.dumps(mod.load_nodes()), "said": said.getvalue()}


def fault_of(exc):
    return {"status": exc.status, "body": json.dumps(exc.payload), "again": exc.again, "words": exc.in_words()}


def route_vector(mod, name):
    row = {"name": name}
    for key, hop in (("near", False), ("hop", True)):
        for kind, find in (("target", mod.find_route), ("session", mod.session_route)):
            try:
                found = find(name, hop)
                row["%s_%s" % (key, kind)] = found and [found[0]["name"], found[1]]
            except mod.NodeError as exc:
                row["%s_%s" % (key, kind)] = fault_of(exc)
    return row


def answer_vector(mod, status, parts):
    row = {"status": status, "parts": parts}
    raw = "".join(part if isinstance(part, str) else part[0] * part[1] for part in parts).encode("utf-8", "surrogateescape")
    try:
        answer = mod.read_answer(status, raw, KEY)
        return dict(row, answer=short(json.dumps(answer, ensure_ascii=False)), fault=None)
    except mod.RemoteError as exc:
        return dict(row, answer=None, fault={"error": str(exc), "again": exc.again, "how": exc.how})


def passed_vector(mod, status, given):
    if "S" in given:
        given = dict(exit_code=0, stdout=json.dumps(given["S"], ensure_ascii=False))
    status_now, payload = mod.pass_on({"name": "box"}, status, given)
    return {"status": status, "given": json.dumps(given), "status_now": status_now, "body": short(mod.json_bytes(payload).decode("utf-8"))}


def list_vector(mod, path, status, payload):
    node = node_of(mod)
    row = {"path": path, "status": status, "payload": json.dumps(payload)}
    with mock.patch.object(mod, "ask_node", return_value=(status, payload)):
        try:
            return dict(row, rows=short(json.dumps(mod.node_rows(node, path), ensure_ascii=False)), state="ok")
        except mod.NodeError as exc:
            return dict(row, rows=None, state=exc.in_words())


def fault_vector(mod, reason, again, how, has_connected):
    """What a question comes to if this goes wrong. `not_sure` is for the reader of an error after it went out."""
    node, exc = node_of(mod), mod.RemoteError(reason, again=again, how=how)
    connect = mock.Mock(side_effect=None if has_connected else exc)
    with mock.patch.object(mod, "remote_token", lambda _node: KEY), mock.patch.object(mod, "remote_connect", connect):
        with mock.patch.object(mod, "remote_exchange", mock.Mock(side_effect=exc)):
            row = {"reason": reason, "again": again, "how": how, "has_connected": has_connected}
            for name, words in (("plain", ""), ("not_sure", mod.NODE_MAY_RUN)):
                try:
                    mod.ask_node(node, "POST", "/start", 5, {}, words)
                except mod.NodeError as error:
                    row[name] = fault_of(error)
            return row


def request_vectors(mod):
    """What a node hears of each question. The answer is always the same."""
    heard, node = [], node_of(mod, url="http://box:9/sub//", allow_http=True)

    def exchange(_conn, _deadline, most, method, path, body, headers):
        heard.append({"method": method, "path": path, "body": body and body.decode("utf-8"), "headers": headers, "most": most})
        return 200, b'{"activity": "done", "found": false, "stdout": "{\\"sessions\\": [], \\"targets\\": []}"}'

    task = {"text": " do it \n\u6d3e", "report": [1], "folder": "~/x", "model": None, "effort": 5.0, "run": " r ", "more": 1, "target": "box/cli:a"}
    calls = [
        ("start", lambda: mod.exec_start(task)), ("start, nothing but a target", lambda: mod.exec_start({"target": " box/x "})),
        ("send", lambda: mod.exec_send({"sid": " box/cli-1 ", "text": "more", "steer": "yes", "model": "m", "effort": "e", "more": 1})), ("send, only the text", lambda: mod.exec_send({"sid": "box/a b", "text": "x"})),
        ("stop", lambda: mod.exec_stop({"sid": "box/cli-1"})), ("archive", lambda: mod.exec_archive({"sid": "box/cli-1"})), ("resume", lambda: mod.exec_resume("resume", {"sid": "box/cli-1"})),
        ("show", lambda: mod.exec_show("box/cli-1")), ("show, all", lambda: mod.exec_show("box/x&limit=9 y#z?\u00fc%41+", 0, 7, "re sult")), ("show, page", lambda: mod.exec_show("box/cli-1", 3, 0, "")),
        ("result", lambda: mod.ask_for_result("box/cli-1", 5)), ("wait", lambda: mod.exec_wait_sid("box/a~b_c.d-e*(f)", 5)),
        ("targets", mod.exec_targets), ("sessions", mod.exec_sessions), ("pending", mod.exec_pending),
    ]
    with mock.patch.object(mod, "remote_token", lambda _node: "k-1"), mock.patch.object(mod, "remote_connect", lambda _url, _limit: None):
        with mock.patch.object(mod, "remote_exchange", exchange):
            found = []
            for name, call in calls:
                del heard[:]
                call()
                found += [dict(request, name=name) for request in heard]
    assert node["name"] == "box" and len(found) == len(calls)
    return found


def wait_vector(mod, timeout, steps):
    clock, asked, left = types.SimpleNamespace(now=1000.0), [], list(steps)

    def ask_node(node, _method, path, limit, connect):
        query = dict(parse_qsl(urlsplit(path).query))
        asked.append([clock.now - 1000, int(query["timeout"]), limit, connect])
        took, said = left.pop(0) if len(left) > 1 else left[0]
        clock.now += int(query["timeout"]) if took is None else took
        if said[0] == "fault":
            raise mod.NodeError(said[1], said[2], node, again=said[3])
        return tuple(said)

    time = types.SimpleNamespace(monotonic=lambda: clock.now, sleep=lambda seconds: setattr(clock, "now", clock.now + seconds))
    with mock.patch.object(mod, "time", time), mock.patch.object(mod, "ask_node", ask_node):
        told = [[status, json.dumps(payload), again] for status, payload, again in mod.node_waits({"name": "box"}, "cli-1", 1000 + timeout)]
    return {"timeout": timeout, "steps": steps, "asked": asked, "told": told, "took": clock.now - 1000}


def main():
    found = {"key": KEY, "configs": [config_vector(text) for text in CONFIGS]}
    with installation() as (mod, _folder, _said):
        write(mod.REGISTRY_PATH, json.dumps({"runs": {}, "sessions": SESSIONS}))
        found["limits"] = {name: getattr(mod, name) for name in LIMITS}
        write(mod.NODES_PATH, json.dumps([GOOD, dict(GOOD, name="two")]))
        found.update(sessions=SESSIONS, routes=[route_vector(mod, name) for name in ROUTES])
        found["answers"] = [answer_vector(mod, *row) for row in ANSWERS]
        found["passed"] = [passed_vector(mod, *row) for row in PASSED]
        found["lists"] = [list_vector(mod, path, *row) for path in ("/targets", "/sessions") for row in LISTS]
        found["faults"] = [fault_vector(mod, *row) for row in FAULTS]
        found["words"] = [{"error": error, "reason": reason, "words": mod.NodeError(502, error, None, reason).in_words()} for error, reason in WORDS]
        found["requests"] = request_vectors(mod)
        found["waits"] = [wait_vector(mod, *row) for row in WAITS]
    sys.stdout.write(json.dumps(found, indent=1) + "\n")


if __name__ == "__main__":
    main()
