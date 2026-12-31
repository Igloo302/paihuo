"""Prints what paihuo.py makes of the cards and answers of A2A agents, as JSON.

The modules in ts/src/core have to do the same: ts/test/a2a-words.test.ts and others compare.
After a change to one of these functions in paihuo.py, write the file again:

    python3 ts/test/a2a_vectors.py > ts/test/a2a_vectors.json
"""

import json
import os
import sys
from unittest import mock
from urllib.parse import urlsplit

from core_vectors import installation
from vectors import ENDS, FAMILY, SPACES, short

LIMITS = (
    "REMOTE_TURN_SEC", "REMOTE_MAX_CONCURRENT", "REMOTE_DISCOVER_SEC", "REMOTE_CONNECT_SEC", "REMOTE_CALL_SEC", "REMOTE_SETTLE_SEC",
    "REMOTE_CANCEL_SEC", "REMOTE_POLL_SEC", "REMOTE_POLL_MAX_SEC", "REMOTE_RETRIES", "REMOTE_CARD_MAX", "REMOTE_ANSWER_MAX", "REMOTE_ID_MAX",
    "REMOTE_FIELD_MAX", "REMOTE_HISTORY", "ACP_TURN_MAX", "A2A_REASON_MAX",
)
CARD_URL = "http://box:1/agents/x/.well-known/agent-card.json?v=1"
# As the config names an agent.
PLACES = [
    "http://x", "http://x/", "HTTP://X/Y", "https://x:443//", "http://x/a/b/", "http://x/a?b=c&d", "http://x/a?", "http://x/cards/a.json",
    "http://x/a.json?k", "http://x/a.json/", "http://x/a.JSON", "http://x?q", "http://[::1]:80/", "http://x:00080/a;b", "http://x:/", "http://x/a/../b",
    "http://x/%7e/a%20b",
]
HOSTS = [
    "localhost", "LOCALHOST", "127.0.0.1", "127.8.9.1", "127.0.0.1.example.com", "127.1", "127.0.0.01", "0.0.0.0", "10.0.0.1", "128.0.0.1", "box", "x.localhost",
    "[::1]", "[0:0:0:0:0:0:0:1]", "[::2]", "[::]", "[fe80::1]", "[::1%25lo0]", "[::2%25lo0]", "localhost%lo0", "localhost%25.example.com", "127.0.0.1%lo0", "127.0.0.1%.example.com",
]
# What an interface in a card may have for an address. Left out is what depends on the version of Python.
ADDRESSES = [
    "", "/", "/rpc", "rpc", "rpc/", "./rpc", "../rpc", "../../../rpc", "..", ".", "a/./b/../c", "/a/../b", "/a/./b/", "/a/..", "/..", "a//b", "/a//b", "//box2",
    "../../../../rpc", "../../../../../../a/b?c", "../../../..", "../../../..//a", "/../rpc", "/../../a/../b/", "/../..", "/..//a",
    "//box2/", "//box2/rpc?x=1", "///rpc", "?a=b", "?a=b?c", "/rpc?a/b", "#f", "/rpc#f", "/rpc#?a", "/rpc?a#f", "http://box2", "http://box2/rpc/../a", "http://box2?x",
    "http://box2:99999/x", "http://a:b@box2/x", "https://box2/rpc", "https:/rpc/../a", "https:rpc", "HTTP:/rpc", "http:rpc", "http:", "https:", "grpc://box2/a", "mailto:x",
    "x:/a", "a/b:c", "/rpc;v=1", "rpc;v=1", ";v=1", "/a;b/c", "/a b", "/a\u6d3e", "/a\tb", "/a\r\nb", "\nhttp://box2/a", "http://[::1]/a", "http://[::1", "http://::1]/a", "//[",
    "/\\a", "/%zz", "/" + "a" * 3999, "/" + "a" * 4000, "/a?" + "b" * 4000,
]


def offer(url="/rpc", version="1.0", binding="JSONRPC", **more):
    return dict({"url": url, "protocolBinding": binding, "protocolVersion": version}, **more)


def card(*offers, **more):
    return dict({"supportedInterfaces": list(offers)}, **more)


CARDS = [card(offer(url)) for url in ADDRESSES] + [
    {}, {"url": "/a"}, {"url": "/a", "preferredTransport": "JSONRPC"}, {"url": "/a", "preferredTransport": "GRPC"}, {"url": "/a", "preferredTransport": ""},
    {"url": "/a", "preferredTransport": None}, {"url": "/a", "preferredTransport": 5}, {"url": 5}, {"url": None}, {"url": "/a", "protocolVersion": "1.0"},
    {"url": "/a", "preferredTransport": "GRPC", "additionalInterfaces": [{"url": "/r", "transport": "HTTP+JSON"}, {"url": "/b", "transport": "JSONRPC"}]},
    {"url": "/a", "additionalInterfaces": [{"url": "/b", "transport": "JSONRPC"}]}, {"additionalInterfaces": "x"}, {"additionalInterfaces": [None, 5, {}]},
    card(), card(url="/a"), card(offer("/b", "1.0"), url="/a"), card(offer("/b", "2.0"), url="/a"), {"supportedInterfaces": "x"}, {"supportedInterfaces": {}},
    card("x", None, [], offer("/a", "0.3"), offer("/b", "1.0")), card(offer("/a", "1.1"), offer("/b", "1.0")), card(offer("/a", "0.3"), offer("/b", "1.2.5")),
    card(offer("/a", "2.0"), offer("/b", "0.3.0")), card(offer("/a"), offer("/b")), card(offer("/a", "1.1"), offer("/b", "1.2")), card(offer("/a", "0.3.1"), offer("/b", "0.3")),
    card(offer("/g", "1.0", "GRPC"), offer("/h", "1.0", "HTTP+JSON"), offer("/h", "1.0", "HTTP+JSON")), card(offer("/a", None)), card(offer("/a", "")), card(offer("/a", 1)),
    card(offer("/a", True)), card(offer("/a", 0.3)), card(offer("/a", 1.0)), card(offer("/a", ["1.0"])), card(offer("/a", "1")), card(offer("/a", "1.")), card(offer("/a", "1.x")),
    card(offer("/a", "v1.0")), card(offer("/a", "1.0\n")), card(offer("/a", "\u0661.0")), card(offer("/a", "0.30")), card(offer("/a", "0.3.x")), card(offer("/a", "1.0.x")),
    card(offer("/a", "1.0", "jsonrpc")), card(offer("/a", "1.0", None)), card(offer("/a", "1.0", ["a", "\n"])), card(offer("/a", "1.0", "a\n b\u3000c")), card(offer("/a", "9.9.9", "x")),
    card(offer("/a", "1." + "0" * 3998)), card(offer("/a", "1." + "0" * 3999)), card(offer(tenant="t")), card(offer(tenant="")), card(offer(tenant=None)), card(offer(tenant=5)),
    card(offer(tenant="\u6d3e" * 4000)), card(offer(tenant="\u6d3e" * 4001)), card(offer(tenant="\U0001f600" * 4000)), card(offer(None)), card({"protocolBinding": "JSONRPC"}),
    card(offer("/a", "1.0", "\ud83d")),
]

USER = {"role": "ROLE_USER", "parts": [{"text": "hello"}]}
PARTS = [
    [], [5, None, "x", []], [{}], [{"text": "a"}], [{"text": ""}], [{"text": SPACES}], [{"text": 5}], [{"text": None, "data": 5}], [{"text": "a", "data": 5}],
    [{"text": "a"}, {"text": "b"}], [{"text": "a\n"}, {"text": "b"}], [{"text": "a "}, {"text": "b"}, {"text": "c"}], [{"text": "a"}, {"text": "\u3000b"}, {"text": "c"}],
    [{"text": "a"}, {"text": ""}, {"text": " b"}], [{"text": "RES"}, {"text": "ULT: "}, {"text": "x"}], [{"text": "a "}, {"text": "RESULT: x"}], [{"text": "a\r"}, {"text": "RESULT: x"}],
    [{"text": "a\ufeff"}, {"text": "b"}], [{"text": "a\x1c"}, {"text": "b"}, {"text": "c"}], [{"text": "a\x1b"}, {"text": "b"}],
    [{"text": "\ud83d"}, {"text": "\ude00"}], [{"text": "a \ud83d"}, {"text": "\ude00"}], [{"text": FAMILY}, {"text": "x"}], [{"text": "x"}, {"data": 5}, {"text": "y"}, {"text": "z"}],
    [{"text": "x\n"}, {"data": {"b": 1.0, "a": [None, True, "\u6d3e\ud83d", 12345678901234567890], "2": {}, "1": []}}], [{"data": None}], [{"data": False}], [{"data": ""}], [{"data": []}],
    [{"data": "a\"b\\c"}], [{"raw": "eA=="}], [{"raw": ""}], [{"raw": "x", "filename": "a.png", "mediaType": "image/png"}], [{"url": "http://x/a", "filename": "b\nRESULT: x"}],
    [{"file": {"uri": "http://x/a", "name": "c.txt", "mimeType": "text/plain"}}], [{"file": {"bytes": "eA=="}}], [{"file": {}}], [{"file": {}, "raw": "x"}], [{"file": 5, "raw": "x"}],
    [{"file": {"uri": 5, "name": ["a", 1.0], "mimeType": {"b": None}}}], [{"raw": 0, "url": None, "uri": "x", "filename": 0, "name": "n"}], [{"raw": True, "mediaType": "", "mimeType": " m "}],
    [{"kind": "text", "text": "old"}], [{"new": 1}],
]
IDS = ["t", "", " ", 5, None, ["t"], "x" * 1000, "x" * 1001, "\U0001f600" * 1000, "\U0001f600" * 1001]
STATES = [
    "submitted", "working", "input-required", "auth-required", "completed", "failed", "canceled", "rejected", "input_required", "COMPLETED", "TASK_STATE_COMPLETED",
    "TASK_STATE_INPUT_REQUIRED", "task-state-failed", "Task_State_Canceled", "TASK_STATE_TASK_STATE_FAILED", "unknown", "unspecified", "TASK_STATE_UNSPECIFIED", "cancelled", "",
    " completed", "completed\n", "wor\u212aing", None, 5, True, ["completed"], {"completed": 1},
]
NOTES = [
    "", "disk\n full", "FAIL disk full", "fail disk", "FAIL", "FAILURE", "FAIL: : x", "FAIL:x", "FAIL\u6d3e", "FAIL_x", "FAIL-x", "FAIL\u3000x", "so\nRESULT: FAIL disk full",
    "RESULT: all well\nbut", "RESULT: FAIL", "RESULT: FAILED", "RESULT:", "one\n\ntwo", "\n\n one \n \ntwo", "one\r\n\r\ntwo", "x" * 1000, FAMILY * 100, "FAIL " + "x " * 400,
    "\u2028a\u2028\u2028b",
] + ["a" + end + end + "RESULT: FAIL b" + end + "c" for end in ENDS]


def message(parts, **more):
    return dict({"messageId": "m", "role": "ROLE_AGENT", "parts": parts}, **more)


def task(state="completed", note=None, outputs=(), **more):
    status = {"state": state}
    if note is not None:
        status["message"] = message([{"text": note}])
    found = {"id": "t", "status": status}
    if outputs:
        found["artifacts"] = [{"artifactId": "a", "parts": [{"text": text}]} for text in outputs]
    return dict(found, **more)


HISTORY = [message([{"text": "old"}]), USER, message([{"text": "one"}]), message([{"text": "two"}], role="agent"), message([{"text": " "}]), message(5)]
ANSWERS = [
    None, 5, "x", [], {}, {"task": None}, {"task": {}}, {"task": 5}, {"message": 5}, {"task": [task()]}, {"task": task()}, {"message": message([{"text": "hi"}])}, message([{"text": "hi"}]),
    {"task": {}, "message": message([{"text": "hi"}])}, {"task": task("failed"), "message": message([{"text": "hi"}])}, {"parts": "x"}, {"parts": []}, {"messageId": "x"},
    message([{"text": "hi"}], id="x"), message([{"text": "hi"}], id="x", status=5), {"id": "x"}, {"id": "x", "status": None}, {"id": "x", "status": 0}, {"id": "x", "status": []}, {"id": "x", "status": [1]},
    {"id": "x", "status": "completed"}, {"id": "x", "status": {}}, dict(task(), message=message([{"text": "in the task"}])),
    task(outputs=["a", "b"]), task(outputs=["a", " ", "b"], note="n"), task(note="n", history=HISTORY), task(history=HISTORY), task(history=HISTORY[:2]), task(history=HISTORY[:4] + ["x", 5]),
    task(history="x"), task(history=[message([{"text": "a"}], role=["agent"])]), task(artifacts=[5, {"parts": 5}, {"parts": [5]}, {}]), task(artifacts={"parts": [{"text": "x"}]}),
    task("failed", "why", ["half"]), task("failed", history=HISTORY), task("failed", None, ["line 1\nout of memory \n\n"]), task("failed", None, ["a", "b\u2028 last\x85\n"]),
    task("failed", None, [" "]), task("rejected", None, ["x"]), task("canceled", "bye", ["x"]), task("auth-required", "log in\n\nat x"), task("input-required", "Which?", ["draft"]),
    task("working", "a note", ["half "]), task("working", "a note"), task("submitted", history=HISTORY), task("unknown", None, ["x"]), {"id": "x", "status": {"state": "completed", "message": 5}},
    {"id": "x", "status": {"state": "completed", "message": {"parts": {"text": "x"}}}},
] + [message(parts) for parts in PARTS] + [{"id": found, "status": {"state": "completed"}} for found in IDS] + [task(state) for state in STATES]
ANSWERS += [task(state, note) for note in NOTES for state in ("failed", "rejected")]
# The closing message, next to an output that may hold it already.
ANSWERS += [
    task("completed", note, [output])
    for output, note in (
        ("|a|", "RESULT: FAIL no"), ("RESULT: ok, all of it", "RESULT: ok"), ("Hi.\nRESULT: x\n", "RESULT: x"), ("Hi.\nBye.", " Hi.\nBye.\n"), ("a\nb\nc", "b"), ("a\nb\nc", "a\nc"), ("ab", "b"),
        ("a\r\nb", "b"), ("x\ny\nx\nz", "x\nz"), ("a\na\na\nb", "a\na\nb"),
    )
]

REPLIES = [
    (200, '{"jsonrpc": "2.0", "id": "$ID", "result": {"a": 1}}'), (200, '{"jsonrpc": "2.0", "id": "$ID", "result": null}'), (202, '{"jsonrpc": "2.0", "id": "$ID", "result": 5}'),
    (200, '{"jsonrpc": "2.0", "id": "other", "result": {}}'), (200, '{"jsonrpc": "2.0", "id": "$ID"}'), (200, '{"id": "$ID", "result": {}}'), (200, '{"jsonrpc": 2.0, "id": "$ID", "result": {}}'),
    (200, ""), (200, " "), (200, "null"), (200, "5"), (200, "[]"), (200, "<html>"), (200, '{"jsonrpc"'), (200, '\ufeff{"jsonrpc": "2.0", "id": "$ID", "result": {}}'), (200, "\udcff"),
    (200, '{"jsonrpc": "2.0", "id": "$ID", "result": {}} x'), (200, '{"jsonrpc": "2.0", "new": ' + "1" * 5000 + "}"), (200, '{"jsonrpc": "2.0", "id": "$ID", "error": null, "result": {}}'),
    (200, '{"jsonrpc": "2.0", "id": "$ID", "error": "x", "result": {}}'), (200, '{"jsonrpc": "2.0", "id": "$ID", "error": "x"}'), (200, '{"jsonrpc": "2.0", "error": {}}'),
    (200, '{"error": {"code": 5, "message": "no version"}}'),
]
ERRORS = [
    {"code": -32603, "message": "boom"}, {"code": -32602, "message": "too\nlong"}, {"code": -32602.0, "message": "x"}, {"code": "-32602", "message": "x"}, {"code": -32001, "message": ""},
    {"code": True, "message": ["a", 1.0]}, {"message": {"a": None}}, {"code": [1], "message": 0}, {"code": None, "message": False}, {"code": 12345678901234567890, "message": "\ud83d"},
]
STATUSES = [100, 199, 204, 299, 300, 302, 399, 400, 401, 403, 404, 429, 499, 500, 502, 503, 504, 599]
ERROR = '{"jsonrpc": "2.0", "id": "$ID", "error": %s}'
REPLIES += [(200, ERROR % json.dumps(error)) for error in ERRORS]
REPLIES += [(status, body) for status in STATUSES for body in ("", '{"jsonrpc": "2.0", "id": "$ID", "result": {}}', ERROR % '{"code": -32000, "message": "busy"}')]

TOKENS = [
    ("tok-1", "it is tok-1, tok-1."), ("tok-1", "tok-tok-11"), ('a"b\\c', 'raw a"b\\c and in JSON a\\"b\\\\c'), ("4", "id 42 and 4"), ("a.c", "abc a.c"), ("$&", "$& and $1"),
    (None, "tok \ud83d"), ("", "x"), ("tok-1", "\ud83dtok-1\ude00"), ("tok-1", "TOK-1 tok\n-1"),
]
WORDS = 'do "it" \U0001f600\n\ud83d'
REMOTES = [
    {"version": "1.0", "tenant": "", "context": "c", "task": ""}, {"version": "1.2", "tenant": "t", "context": "", "task": "k"}, {"version": "0.3", "tenant": "t", "context": "c", "task": "k"},
    {"version": "0.3", "tenant": "", "context": "", "task": ""},
]


class Wire(object):
    """Stands in the place of the network for a turn."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.asked = []

    def __call__(self, method, path, limit, most, body=None):
        self.asked.append((method, path, body))
        status, text = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        call_id = json.loads(body.decode("utf-8"))["id"] if body else ""
        return status, text.replace("$ID", call_id).encode("utf-8", "surrogateescape")


def turn(mod, wire, **remote):
    one = mod.RemoteTurn("a2a-x")
    one.target = {"url": "http://box:1/", "timeout": 5}
    one.began = mod.time.monotonic()
    one.remote = dict({"path": "/rpc", "version": "1.0", "tenant": "", "context": "", "task": "", "open": False}, **remote)
    one.http = wire
    return one


def fault(exc):
    return {"error": str(exc), "code": json.dumps(exc.code), "again": exc.again, "how": exc.how}


def place_vector(mod, url):
    """Where the card is asked for, and what is said if it is nowhere."""
    wire = Wire((404, ""))
    one = turn(mod, wire)
    one.target["url"] = url
    try:
        one.discover()
    except mod.RemoteError as exc:
        return {"url": url, "paths": [path for _method, path, _body in wire.asked], "said": str(exc), "origin": list(mod.remote_origin(url))}


def card_vector(mod, found):
    try:
        chosen = mod.choose_interface(found, CARD_URL)
        return {"card": json.dumps(found), "chosen": dict(chosen, path=short(chosen["path"]), tenant=short(chosen["tenant"]), version=short(chosen["version"])), "error": None}
    except mod.RemoteError as exc:
        return {"card": json.dumps(found), "chosen": None, "error": mod.clean_text(str(exc))}


def answer_vector(mod, result):
    given = json.dumps(result)
    try:
        answer = mod.remote_answer(result)
    except mod.RemoteError as exc:
        return {"result": given, "error": str(exc)}
    state = mod.remote_state(answer)
    note, output, text = [mod.clean_text(said) for said in mod.remote_text(answer, state)]
    said = mod.failed_task(state, note, output) if state in mod.REMOTE_FAILS else None
    return {"result": given, "task": mod.is_remote_task(answer), "state": state, "note": note, "output": output, "text": text, "failure": said}


def reply_vector(mod, status, text):
    one = turn(mod, Wire((status, text)))
    row = {"status": status, "text": text}
    try:
        return dict(row, result=json.dumps(one.call("GetTask", {"id": "t"}, 5)), fault=None)
    except mod.RemoteError as exc:
        return dict(row, result=None, fault=fault(exc))


def request_vector(mod, remote):
    """What goes out: the message, the questions that follow it, and how the task is found if nobody knows its id. Ids that are made up are "ID"."""
    wire = Wire((200, '{"jsonrpc": "2.0", "id": "$ID", "result": {}}'))
    one = turn(mod, wire, **remote)
    with mock.patch.object(mod.uuid, "uuid4", lambda: "ID"):
        one.send(WORDS)
        one.call("GetTask", {"id": "t", "historyLength": mod.REMOTE_HISTORY}, 5)
        one.call("CancelTask", {"id": "t"}, 5)
        one.find_tasks()
    asked = [body.decode("utf-8") for _method, _path, body in wire.asked]
    return {"remote": remote, "words": WORDS, "asked": asked[:3], "found": asked[3] if len(asked) > 3 else None}


def main():
    with installation() as (mod, _folder, _said):
        found = {
            "limits": {name: getattr(mod, name) for name in LIMITS},
            "words": {"states": list(mod.A2A_STATES), "ends": list(mod.REMOTE_ENDS), "codes": mod.A2A_CODES, "not_sure": mod.REMOTE_NOT_SURE},
            "places": [place_vector(mod, url) for url in PLACES],
            "hosts": [{"host": host, "near": mod.is_loopback(urlsplit("http://%s:80/" % host).hostname)} for host in HOSTS],
            "card_url": CARD_URL,
            "cards": [card_vector(mod, found) for found in CARDS],
            "answers": [answer_vector(mod, result) for result in ANSWERS],
            "replies": [reply_vector(mod, *row) for row in REPLIES],
            "tokens": [{"token": token, "text": text, "clean": mod.without_token(text, token)} for token, text in TOKENS],
            "requests": [request_vector(mod, remote) for remote in REMOTES],
        }
    sys.stdout.write(json.dumps(found, indent=1) + "\n")


if __name__ == "__main__":
    main()
