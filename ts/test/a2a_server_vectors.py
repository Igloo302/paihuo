"""Prints what paihuo.py answers to A2A clients, as JSON.

The modules in ts/src/ingress and ts/src/core/client-tasks.ts have to do the same:
ts/test/a2a-server.test.ts compares. Nothing is started here; what becomes of tasks is
in ts/test/side-a2a-server.test.ts. After a change to one of these functions in paihuo.py,
write the file again:

    python3 ts/test/a2a_server_vectors.py > ts/test/a2a_server_vectors.json
"""

import hashlib
import json
import os
import sys
import types

from core_vectors import AT, LONG_ANSWER, installation, write
from vectors import FAMILY, SPACES, joined, short

ACP = [{"name": name, "cmd": "x", "permission": "work"} for name in ("mock", "a/b", "\u6a21\u578b", "~!*'() +")]
CLI = [{"name": "plain", "cmd": "x", "extract": "last-line"}]
CLI += [{"name": "talks", "cmd": "x", "args": ["{session}"], "extract": "last-line", "resume": ["--resume", "{id}"], "new": ["--id", "{id}"]}]
CARDS = ["acp:mock", "cli:plain", "cli:talks", "acp:a%2Fb", "acp%3a%E6%A8%A1%E5%9E%8B", "acp:~!*'()%20+"]
HOSTS = [
    None, "", "localhost:80", "box.example.ts.net", "BOX", "[::1]:8977", "[::1]", "[fe80::1%25en0]", "[x]", "a_b-c.d", "h:1", "h:12345", "h:123456", "h:", "h:80:80", "evil/x",
    "a b", "x@y", 'h"', "h?", "h#", "\xe9", "127.0.0.1", ":80", "a,b",
]
PROTOS = [None, "", "https", "http", "HTTPS", "ftp", "https, http", " https"]


def turn(state, result="", second=0, **more):
    return dict({"state": state, "result": result, "changed": "2026-12-24T01:02:%06.3fZ" % second}, **more)


def session(target, context, *turns, **more):
    inbound = {"context": context, "turns": list(turns)}
    if "note" in more:
        inbound = {"context": context, "note": more.pop("note"), "turns": list(turns)}
    entry = {"target": target, "run": None, "at": AT, "kind": target[:3], "folder": "/x", "activity": "done", "result": "", "expired": True, "settled": True}
    return dict(entry, inbound=inbound, **more)


TEXT = "I tried.\r\nRESULT: ok\n\n"
FIELD = "json-field:out.0.text"
TREE = json.dumps({"out": [{"text": " from json\n"}]}) + "\n"
LONG = ["\u6d3b\n", ["x", 100_050], FAMILY]
SESSIONS = {
    # Every state, and what was said in each turn.
    "acp-1": session(
        "acp:mock", "a", turn("completed", "ok", 1, size=len(TEXT)), turn("failed", "FAIL no\n credit", 2, size=5), turn("failed", "FAIL cut off", 3), turn("canceled", "FAIL stopped", 4, size=4),
        turn("canceled", "FAIL stopped", 5, size=0), turn("completed", "", 6, size=0), turn("completed", "", 7, size=3), turn("completed", "", 8), turn("completed", "ok", 9, size=len(TEXT)),
    ),
    "acp-2": session("acp:mock", "b", turn("working", "", 10), note="new session: the agent does not remember the earlier tasks"),
    "acp-3": session("acp:mock", "b", turn("completed", "", 11, size=100), turn("working", "", 12), note="a note", activity="waiting_for_input"),
    "acp-4": session("acp:mock", "archived", turn("completed", "x", 13, size=1), archived=True),
    # So many that ".10" comes before ".2", and all at the same time.
    "acp-5": session("acp:mock", "many", *[turn("completed", str(n), 14) for n in range(1, 13)]),
    "acp-6": {"target": "acp:mock", "kind": "acp", "at": AT, "activity": "done", "result": "not over A2A", "expired": True, "settled": True},
    "acp-7": dict(session("acp:mock", "none"), activity="done"),
    "acp-8": session("acp:mock", "\xff" * 3, turn("completed", "ok", 15, size=9)),
    # What is said in JSON, and how it was read then.
    "cli-1": session(
        "cli:plain", "json", turn("completed", "from json", 1, size=len(TREE), extract=FIELD), turn("completed", "x", 2, extract=FIELD), turn("completed", "y", 3, extract="last-line"),
        turn("completed", "z", 4, extract=None), turn("completed", "from json", 5), turn("failed", "FAIL extract", 6, extract=FIELD, size=200_000), extract=FIELD,
    ),
    "cli-2": session("cli:plain", "long", turn("completed", "", 7, extract="last-line"), turn("failed", "FAIL exit 1", 8, extract="last-line"), turn("completed", "", 9, extract="last-line")),
    "cli-3": session("cli:plain", "bytes", turn("completed", "", 10, size=7), turn("completed", "", 11, size=6), turn("completed", SPACES, 12, size=200)),
    "cli-4": session("cli:gone", "a", turn("completed", "", 13)),
}
# Those of earlier turns were set aside. A list has pieces, or [one, how often].
LOGS = {
    "acp-1.1": TEXT, "acp-1.2": "half an answer", "acp-1.4": "one two", "acp-1.5": "late words", "acp-1.6": "late words", "acp-1.7": " \n\nlate words", "acp-1": TEXT + "late words",
    "acp-2": "so far", "acp-3.1": "short", "acp-3": "so far", "acp-4": "xy", "acp-5": "the last one", "acp-5.10": "ten", "acp-6": "x", "acp-8": "\u6d3e\u6d3b\u6d3e!",
    "cli-1.1": TREE + '{"out": [{"text": "listening"}]}\n', "cli-1.2": '{"n": 1}\n{"out": [{"text": "a"}]}\n{"out": [{"text": {"b": [1.0, null]}}]}\n{"usage": 5}\n', "cli-1.3": TREE, "cli-1.4": TREE,
    "cli-1.5": TREE, "cli-1": "no JSON {",
    "cli-2.1": LONG, "cli-2.2": LONG, "cli-2": [["y", 100_000], SPACES],
    "cli-3.1": "\u6d3e\u6d3b\u6d3e", "cli-3.2": "\u6d3e\u6d3b\u6d3e", "cli-3": SPACES + "\ufeffx\x1f" + SPACES,
}


def call(method="ListTasks", params=None, **more):
    return json.dumps(dict({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, **more))


def message(**more):
    fields = dict({"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "hello"}]}, **more)
    return {name: value for name, value in fields.items() if value is not Ellipsis}


def send(old=False, configuration=None, metadata=None, **more):
    params = {"message": message(**more)}
    for name, value in (("configuration", configuration), ("metadata", metadata)):
        if value is not None:
            params[name] = value
    return call("message/send" if old else "SendMessage", params)


ODD = [None, True, False, 0, 1, -1, 1.0, "", "x", " ", [], ["x"], {}, {"x": 1}]
NUMBERS = ["1", "0", "-1", "-0", "1.0", "1e3", "true", "null", '"5"', "[]", "101", "100", "9" * 400, "-" + "9" * 400]
TIMES = ["2026-12-24T01:02:07.000Z", "2026-12-24T01:02:07Z", "2026-12-24 02:02:07.0005+01:00", "2026-12-24T01:02:07.000999Z", "yesterday", "2026-12-24", "1798074127", " 2026-12-24T01:02:07Z", ""]
T14 = "2026-12-24T01:02:14.000Z"
TOKENS = ["", "x", "/", "x/acp-1", T14 + "/", T14, T14 + "/acp-5.2", T14 + "/acp-5.10", T14 + "/acp-5", T14 + "/a", T14 + "/z", T14 + "/a/b", "2026-12-24T01:02:15Z/x", "2026-12-24T01:02:00.000Z/x", "9999-01-01T00:00:00Z/x"]
# The bytes of a body that is no call, as characters; the last ones have an odd id.
BODIES = [
    "", " ", "{", "x", '{"jsonrpc": "2.0"} x', '"\xff"', "\xef\xbb\xbf{}", [["[", 100_000]], [['{"a":', 100_000]], "[]", "[%s]" % call(), '"x"', "5", "null", "true", "{}", "NaN",
    '{"id": NaN}', '{"id": Infinity}', '{"id": -Infinity}', '{"id": 1, "x": NaN}', '{"id": 1e999}', ['{"id": ', ["9", 4001], "}"], '{"id": 1, "x": 1e999}',
] + ['{"jsonrpc": "2.0", "id": %s, "method": "ListTasks", "params": {"contextId": "none"}}' % value for value in (
    '"a"', '""', '"\\u6d3e\\ud83d\\ude00"', '"a\\ud83d"', "0", "-0", "-3", "1.5", "1.0", "-0.0", "1e3", "null", "12345678901234567890", "true", "false", "[1]", '{"a": 1}', "1e999", "-1e999", '"a", "id": 2',
)] + [
    '{"jsonrpc": "2.0", "id": "a\\ud83d", "method": "no\\ud83d"}', '{"jsonrpc": "2.0", "method": "ListTasks", "params": {"contextId": "none", "pageSize": 1e999}}',
]
METHODS = [
    "SendStreamingMessage", "message/stream", "SubscribeToTask", "tasks/resubscribe", "GetExtendedAgentCard", "agent/getAuthenticatedExtendedCard",
    "CreateTaskPushNotificationConfig", "GetTaskPushNotificationConfig", "ListTaskPushNotificationConfigs", "DeleteTaskPushNotificationConfig",
    "tasks/pushNotificationConfig/set", "tasks/pushNotificationConfig/get", "tasks/pushNotificationConfig/list", "tasks/pushNotificationConfig/delete",
    "tasks/list", "sendMessage", "", "GetTask ", "__proto__", "toString", "x" * 101, FAMILY * 20, "\n",
]
VERSIONS = ["0.3", "0.3.0", "1.0", "1.0.1", "1.1", "1.10.5", "99.0", "abc", "0.2", "0.30", "10.0", "2", "1", "1.", "1.0.", "1.0, 0.3", " 1.0", "1.0 ", "\xb9.0", "1.0.0.0"]
TYPES = [
    "application/json; charset=utf-8", "Application/JSON", "application/a2a+json", " application/json ;x", ";", " ", "+json", "x+JSON;y", "text/plain", "application/x-www-form-urlencoded", "json",
    "application/json5", "text/plain, application/json", "\xa0application/json",
]
TWO = [{"text": "x"}, {"text": "y"}]
PARTS = [
    ..., None, [], {}, "x", ["x"], [None], [[]], [{}], [{"kind": "text"}], [{"text": None}], [{"text": 5}], [{"text": ""}], [{"text": SPACES}], [{"text": " "}, {"text": "\n"}], [{"text": "\ud83d"}, {"text": 5}],
    [{"raw": "aGk=", "filename": "a.txt"}], [{"url": "https://example.com/a.png"}], [{"data": {"a": 1}}], [{"data": 0}], [{"kind": "file", "file": {"uri": "x"}}], [{"kind": "data", "data": {}}],
    [{"text": "x", "url": "x"}], [{"text": "", "raw": ""}], TWO + [{"raw": "x"}], [{"raw": "x"}] + TWO, TWO + ["x"], TWO + [{"text": 5}], [{"text": 5}, "x"], [{"raw": "x"}, "x"],
]
PAIHUO = [
    "x", 5, [], ["x"], {"run": 5}, {"run": ""}, {"run": SPACES}, {"run": ["x"]}, {"folder": 5}, {"folder": ""}, {"folder": True}, {"report": []}, {"report": {}}, {"report": 1.0}, {"report": 1.5, "run": 5},
    {"run": 5, "folder": 5}, {"folder": "relative"}, {"folder": "/nonexistent/folder"}, {"folder": "/nonexistent/f\ud83d", "report": "no"}, {"folder": "/" + "x" * 5000}, {"folder": " "},
    {"folder": "relative", "run": " x ", "report": None, "more": [1]}, {"folder": "relative", "report": "maybe"}, {"folder": "relative", "report": 10 ** 30},
]
CONFIGURATIONS = [
    [], "x", 0, {"returnImmediately": "yes"}, {"returnImmediately": 1}, {"returnImmediately": 0}, {"blocking": "no"}, {"historyLength": -1}, {"historyLength": "1"}, {"historyLength": True}, {"historyLength": 1.0},
    {"historyLength": -(10 ** 30)}, {"taskPushNotificationConfig": {"url": "x"}}, {"pushNotificationConfig": {"url": "x"}}, {"pushNotificationConfig": {"url": "x"}, "blocking": 5},
    {"historyLength": -1, "pushNotificationConfig": {"url": "x"}},
]


def message_calls():
    """Messages that begin nothing: the last thing that is wrong with them is a task or a folder."""
    end = {"taskId": "none"}
    calls = [call(method, params) for method in ("SendMessage", "message/send") for params in ({"message": None}, {"message": []}, {"message": {}}, {"message": "x"}, {"message": {"messageId": "m"}})]
    calls += [send(**{name: value}) for name in ("messageId", "role") for value in [...] + ODD]
    calls += [send(role=role, **end) for role in ("ROLE_USER", "user", "ROLE_AGENT", "agent", "User", "ROLE_UNSPECIFIED")]
    calls += [send(parts=parts) for parts in PARTS] + [send(parts=TWO, **end)]
    calls += [send(contextId=value, **end) for value in ODD + ["a b", "a", "x" * 256, "x" * 257, "\u6d3e", "a\n", "\x7f", "!~", "\ud83d"]]
    calls += [send(taskId=value) for value in ODD if value not in (None, "")] + [send(taskId="acp-1"), send(taskId="acp-1.9"), send(taskId="acp-1", contextId="a"), send(taskId="acp-1", contextId="")]
    calls += [send(taskId="acp-1", contextId="b"), send(taskId="acp-3.2"), send(taskId="acp-3.2", contextId="x"), send(taskId="acp-4"), send(taskId="cli-1"), send(taskId="acp-1.10"), send(taskId="acp-6")]
    calls += [send(old=old, configuration=value, **end) for value in CONFIGURATIONS + [{}, {"returnImmediately": True, "blocking": False}] for old in (False, True)]
    calls += [send(metadata=value, **end) for value in ODD[1:]] + [send(metadata={"paihuo": value}) for value in PAIHUO] + [send(metadata={"paihuo": value}, **end) for value in (None, {}, {"new": 1})]
    return calls + [send(old=True, metadata={"paihuo": {"folder": "relative"}}, contextId="a")]


def task_calls():
    ids = ["acp-1"] + ["acp-1.%d" % n for n in range(2, 10)] + ["acp-2", "acp-3", "acp-3.2", "acp-4", "acp-5.10", "acp-5", "acp-5.12", "acp-8"]
    wrong = ["acp-1.0", "acp-1.1", "acp-1.02", "acp-1.", "acp-1.10", "acp-1.2.3", ".2", "ACP-1", " acp-1", "acp", "acp-6", "acp-7", "acp-9", "cli-1", "../acp-1", "__proto__", "\ud83d", "acp-1\n", "acp-1.\u0662"]
    calls = [call(method, {"id": name}) for name in ids for method in ("GetTask", "tasks/get")] + [call(method, {"id": name}) for name in wrong for method in ("GetTask", "CancelTask", "tasks/get")]
    calls += [call(method, {"id": value}) for value in ODD for method in ("GetTask", "tasks/cancel")] + [call(method, params=[1]) for method in ("GetTask", "tasks/cancel")] + [call("GetTask")]
    calls += [call("GetTask", {"id": "acp-1", "historyLength": value}) for value in (0, 5, -1, "1", None, True)] + [call("CancelTask", {"id": "acp-1", "historyLength": -1})]
    return calls + [call("CancelTask", {"id": name}) for name in ("acp-1", "acp-1.2", "acp-1.4", "acp-3")] + [call("tasks/cancel", {"id": "acp-1.4"})]


def list_calls():
    calls = [call(params=None), call(params={"includeArtifacts": True}), call(params={"includeArtifacts": True, "pageSize": 100, "historyLength": 3})]
    calls += [call(params={name: value}) for name in ("contextId", "status", "statusTimestampAfter", "pageToken", "includeArtifacts") for value in ODD]
    calls += [call(params={"pageSize": 9, name: value}) for name, value in [("contextId", c) for c in ("a", "b", "archived", "none", "\xff" * 3)] + [("statusTimestampAfter", t) for t in TIMES] + [("pageToken", t) for t in TOKENS]]
    calls += [call(params={"status": state}) for state in ("TASK_STATE_WORKING", "TASK_STATE_COMPLETED", "TASK_STATE_FAILED", "TASK_STATE_CANCELED", "TASK_STATE_REJECTED", "TASK_STATE_INPUT_REQUIRED", "completed", "TASK_STATE_UNSPECIFIED")]
    calls += ['{"jsonrpc": "2.0", "id": 1, "method": "ListTasks", "params": {"%s": %s}}' % (name, value) for name in ("pageSize", "historyLength") for value in NUMBERS]
    return calls + [call(params={"pageSize": 3, "status": "TASK_STATE_FAILED", "contextId": "a", "statusTimestampAfter": TIMES[0]}), call(params={"tenant": 5, "new": None})]


def calls():
    """(target, the bytes of a body as characters, Content-Type, A2A-Version)"""
    found = [("acp:mock", body, "", "") for body in BODIES + [call(method) for method in METHODS] + [call(method, params) for method in ("ListTasks", "x") for params in ([1], "x", 5, 1.5)]]
    found += [("acp:mock", call(**{name: value}), "", "") for name in ("jsonrpc", "method") for value in (None, "1.0", 2.0, 5, "", ["2.0"])]
    found += [("acp:mock", call(params={"contextId": "none"}), "", version) for version in VERSIONS] + [("acp:mock", call("x"), "", "7"), ("acp:mock", call("message/stream"), "", "7")]
    found += [("acp:mock", call(params={"contextId": "none"}), kind, "") for kind in TYPES] + [("acp:mock", "{", "text/plain", "7")]
    found += [("acp:mock", body, "", "") for body in message_calls() + task_calls() + list_calls()]
    found += [("cli:plain", call("GetTask", {"id": sid}), "", "") for sid in ["cli-%d%s" % (n, end) for n in (1, 2, 3) for end in ("", ".2", ".3", ".4", ".5", ".6")] + ["cli-4", "acp-1"]]
    found += [("cli:plain", call(params={"includeArtifacts": full, "pageSize": 7}), "", "") for full in (True, False)] + [("cli:talks", call(), "", ""), ("cli:plain", send(metadata={"paihuo": {"folder": "relative"}}), "", "")]
    return found


def card_vector(mod, name):
    card = mod.json_bytes(mod.a2a_card(mod.unquote(name), "http://x:1"))
    return {"path": "/a2a/%s/" % name, "card": card.decode("utf-8"), "etag": '"%s"' % hashlib.sha256(card).hexdigest()[:32]}


def address_vector(mod, host, proto):
    """The address in a card, by what the client has asked for."""
    given = {"Host": host, "X-Forwarded-Proto": proto}
    handler = object.__new__(mod.Handler)
    handler.headers = {key: value for key, value in given.items() if value is not None}
    handler.server = types.SimpleNamespace(server_address=("127.0.0.1", 8977))
    return {"host": host, "proto": proto, "url": mod.a2a_card("acp:mock", handler._own_origin())["url"]}


def call_vector(mod, target, body, kind, version):
    raw = (body if isinstance(body, str) else joined(body)).encode("latin-1")
    answer = mod.json_bytes(mod.a2a_answer(target, raw, kind, version)).decode("utf-8")
    return {"target": target, "body": body, "type": kind, "version": version, "answer": answer if len(answer) <= LONG_ANSWER else short(answer)}


def main():
    with installation() as (mod, folder, said):
        for name, rows in (("acp-targets.json", ACP), ("cli-targets.json", CLI)):
            write(os.path.join(folder, name), json.dumps(rows))
        registry = json.dumps({"runs": {}, "sessions": SESSIONS})
        write(mod.REGISTRY_PATH, registry)
        for name, text in LOGS.items():
            write(mod.acp_log_path(name), text if isinstance(text, str) else joined(text))
        found = {
            "limits": {name: getattr(mod, name) for name in ("A2A_TEXT_MAX", "A2A_KEEP_ALIVE_SEC", "A2A_REASON_MAX")},
            "acp": json.dumps(ACP), "cli": json.dumps(CLI), "registry": registry, "logs": LOGS,
            "cards": [card_vector(mod, name) for name in CARDS],
            "addresses": [address_vector(mod, host, None) for host in HOSTS] + [address_vector(mod, "x:1", proto) for proto in PROTOS],
            "calls": [call_vector(mod, *row) for row in calls()],
        }
        with open(mod.REGISTRY_PATH, encoding="utf-8") as fh:
            assert json.load(fh) == json.loads(registry), "something has begun or ended"
        assert not said.getvalue(), said.getvalue()
    sys.stdout.write(json.dumps(found, indent=1) + "\n")


if __name__ == "__main__":
    main()
