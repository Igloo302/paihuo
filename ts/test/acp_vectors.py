"""Prints what paihuo.py makes of the messages of ACP agents, as JSON.

The modules in ts/src/core have to do the same: ts/test/acp-words.test.ts and others compare.
After a change to one of these functions in paihuo.py, write the file again:

    python3 ts/test/acp_vectors.py > ts/test/acp_vectors.json
"""

import json
import os
import sys
from unittest import mock

from core_vectors import installation
from vectors import ENDS, FAMILY, SPACES

TARGET = {"name": "x", "cmd": "agent", "args": [], "permission": "work", "timeout": 7}
LIMITS = (
    "ACP_LINE_MAX", "ACP_TURN_HARD_SEC", "ACP_TURN_SILENCE_SEC", "ACP_IDLE_TTL_SEC", "ACP_MAX_CONCURRENT", "ACP_INIT_TIMEOUT_SEC",
    "ACP_REOPEN_SEC", "ACP_REPLAY_QUIET_SEC", "ACP_LEAVE_SEC", "ACP_CANCEL_WAIT_SEC", "ACP_WRITE_SEC", "ACP_STDERR_MAX", "ACP_STDERR_TAIL",
)


def option(kind, name="x"):
    return {"optionId": name, "name": "n", "kind": kind}


ALL = [option("reject_always", "ra"), option("allow_always", "aa"), option("reject_once", "ro"), option("allow_once", "ao")]
OPTIONS = [
    None, 5, {}, [], ALL, ALL[::-1], ALL[:2], ALL[1:3], [5, None, "x"] + ALL, [option("allow_once", ""), option("allow_once", "b")],
    [option("allow_once", 5), option("allow_always", "aa")], [{"kind": "allow_once"}], [{"optionId": "x"}], [option("ALLOW_ONCE")],
    [option("other")], [option(["allow_once"])],
]
CONTENTS = [
    None, "plain", "", 5, [], {}, {"text": "a"}, {"type": "text", "text": ""}, {"type": "text", "text": 5}, {"type": "text"},
    {"type": "image", "data": "x"}, {"type": "resource_link", "uri": "file:///x", "name": "x"}, {"type": "resource_link", "text": "with a text"},
    [{"type": "text", "text": "in a list"}],
]
CAN = [
    None, 5, {}, {"loadSession": True}, {"loadSession": False}, {"loadSession": 1}, {"loadSession": "true"}, {"loadSession": {}},
    {"sessionCapabilities": None}, {"sessionCapabilities": []}, {"sessionCapabilities": {}}, {"loadSession": True, "sessionCapabilities": {"resume": {}}},
] + [{"sessionCapabilities": {"resume": value}} for value in (None, False, True, {}, [], 0, 0.0, 1, "", "no", {"x": 1})]
VERSIONS = [1, 1.0, True, 2, 0, None, "1", [1], {"a": None}, 1.5, False, "a\nb"]
ERRORS = [
    None, "broken", "", 5, [], ["a", 1.0], {}, {"code": -32603}, {"message": "no code"}, {"code": -32603, "message": "Internal error"},
    {"code": -32603, "message": "Internal error", "data": {"details": "\u4f59\u989d\u4e0d\u8db3", "2": 1.0, "1": [None, True]}},
    {"code": -32603, "message": "x", "data": ""}, {"code": -32603, "message": "x", "data": "why"}, {"code": -32603, "message": "x", "data": 0},
    {"code": "E1", "message": None}, {"code": 1.5, "message": ["a", "'"]}, {"code": 12345678901234567890, "message": "a\nb  c"},
    {"code": -32000, "message": "Authentication required"}, {"code": -32000.0, "message": "x"},
    {"code": -32002, "message": "Resource not found"}, {"code": -32601, "message": "Method not found"}, {"code": -32602.0, "message": "x"},
    {"code": -32603, "message": "cut off \ud83d"}, {"code": True, "message": False},
]
METHODS = [
    None, 5, [], [{"id": "login", "name": "Log in", "description": "Run login"}], [5, {"id": "key", "name": "Key"}, {"name": "x", "description": ""}, {}],
    [{"id": 5, "name": None, "description": ["a"]}],
]


def chunk(text, **more):
    return dict({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}, **more)


def tool(status=None, call="t", kind="tool_call"):
    fields = {"sessionUpdate": kind, "toolCallId": call, "title": "a tool"}
    return dict(fields, status=status) if status is not None else fields


def news(status=None, call="t"):
    return tool(status, call, "tool_call_update")


A, B = {"messageId": "a"}, {"messageId": "b"}
ODD_IDS = [(1.5, 2.5), (["a"], ["b"]), ({"a": 1}, {"a": 2}), ({"a": [1.5]}, "x"), (True, False), (10**20, 10**20 + 1), (1.5, "1.5")]
# What an agent says in one turn, one update after the other, and what is left of it.
TURNS = [
    [], [chunk("one"), chunk(" and "), chunk("two\n")], [chunk("RESULT: a"), chunk("ll good\nbye")], [chunk("")], [chunk("RESULT: FAIL no tests")],
    [chunk("I look."), tool("pending"), news("completed"), chunk("RES"), chunk("ULT: ok")],
    [tool("in_progress"), chunk("RESULT: 3 "), news("completed"), chunk("of 5")], [chunk("a\n"), tool(), chunk("b")], [tool(), chunk("b")],
    [chunk("a", **A), chunk("b", **B), chunk("c", **B)], [chunk("a", **A), chunk("b")], [chunk("a"), chunk("b", **A)], [chunk("a", messageId=None), chunk("b")],
    [chunk("12", **A), news("completed"), chunk(" ok", **A)], [chunk("12", **A), tool("completed"), chunk(" ok", **A)],
    [chunk("a", messageId=5), chunk("b", messageId=5), chunk("c", messageId="5")],
    [chunk("hi \ud83d"), chunk("\ude00 done")], [chunk("bad \ud83d"), chunk("tail")], [chunk("end \ud83d")], [chunk("\ud83d")],
    [chunk("\ud83d", **A), chunk("\ude00", **B)], [chunk("a\n\ud83d"), tool(), chunk("b")], [chunk("a\ud83d"), tool(), chunk("b")], [chunk("\ude00"), chunk("x")],
    [chunk("\ud83d\ude00")], [chunk(FAMILY)], [chunk(SPACES + "RESULT: x" + SPACES)],
    [chunk("x"), None, 5, [], {}, {"sessionUpdate": None}, {"sessionUpdate": "agent_message_chunk"}, chunk("y")],
    [dict(chunk("a thought"), sessionUpdate="agent_thought_chunk"), dict(chunk("asked"), sessionUpdate="user_message_chunk"), {"sessionUpdate": "plan", "entries": []}],
    [tool("completed")], [tool("failed")], [tool("pending"), tool("completed", "u")], [news("in_progress")], [news()], [news("")], [tool("pending", 5)],
    [tool("pending"), news(), news("odd")], [tool("pending"), news("failed"), news("in_progress")], [tool(["completed"])],
    [news(0)], [news(False)], [news([])], [news({})], [news(0.0)], [news(1)], [news(True)], [news(["x"])], [tool(0)],
] + [[{"sessionUpdate": "agent_message_chunk", "content": content}] for content in CONTENTS]
TURNS += [[chunk("a" + end + "RESULT: b" + end + "c")] for end in ENDS]
TURNS += [[chunk("RES", messageId=one), chunk("ULT: whole", messageId=one), chunk("next", messageId=other)] for one, other in ODD_IDS]
STOPS = [{"stopReason": reason} for reason in ("end_turn", "refusal", "max_tokens", "max_turn_requests", "cancelled", None, 5)]
STOPS += [None, "end_turn", {}, []]
LINES = [
    b"", b" ", b"{}", b"\r", b'{"a": 1}\r', b' \t{"a": 1} ', b"[1]", b"7", b'"x"', b"null", b"debug", b'{"half": ', b'{"a": 1} x', b'{"a": 1}{"b": 2}',
    b"\xff\xfe", b'{"a": "\xff"}', b'\xef\xbb\xbf{"a": 1}', b'{"a": NaN}', b'{"a": "\\ud83d"}', b'{"a": 1, "a": 2}', '\u3000{"a": 1}\u2028'.encode(),
    b'{"a": 1,}', b"{'a': 1}", b'{"a": 1.0, "b": 12345678901234567890}',
]
# What an agent may ask for, and with what id.
ASKED = [
    ("session/request_permission", 1, {"options": ALL}), ("session/request_permission", "q", {}), ("session/request_permission", 1.0, None),
    ("session/request_permission", 0, [ALL]), ("session/request_permission", [1], {"options": ALL}), ("fs/read_text_file", 12345678901234567890, {"path": "/x"}),
    ("", 1, {}), ("x", None, {}), (5, "a", {}), (["x"], "a", {}), ("session/update", 3, {"update": chunk("x")}),
]


def client(mod, target=TARGET):
    """One that writes to nobody. What it wants to send is in `sent`."""
    found = mod.AcpClient("acp-x", target, "/")
    found.sent = []
    found._send = lambda obj, timeout=None: found.sent.append(obj)
    return found


def turn_vector(mod, updates, stop):
    one = client(mod)
    path = mod.acp_log_path(one.sid)
    if os.path.exists(path):
        os.unlink(path)
    for update in updates:
        one._handle_notification({"method": "session/update", "params": {"update": update}})
    tools = sorted(one.open_tools)
    fields = one._outcome(one._turn_fields(stop))
    return {"updates": json.dumps(updates), "stop": json.dumps(stop), "log": mod.read_acp_log(one.sid), "tools": tools, "fields": json.dumps(fields)}


def line_vector(mod, line):
    one, heard = client(mod), []
    one._dispatch = heard.append
    one._read_line(line)
    return {"line": line.decode("latin-1"), "message": json.dumps(heard[0]) if heard else None}


def ask_vector(mod, method, number, params):
    one = client(mod)
    message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
    if not method:
        return {"message": json.dumps(message), "answer": None}  # It would be the answer to a question of ours.
    one._dispatch(message)
    return {"message": json.dumps(message), "answer": json.dumps(one.sent[0]) if one.sent else None}


def version_vector(mod, info):
    one = client(mod)
    with mock.patch.object(one, "request", lambda *_args: info):
        try:
            one.initialize()
            return {"info": json.dumps(info), "said": None}
        except RuntimeError as exc:
            return {"info": json.dumps(info), "said": str(exc)}


def error_vector(mod, error):
    exc = mod.AcpError(error)
    return {"error": json.dumps(error), "said": mod.clean_text(str(exc)), "lost": exc.code in mod.ACP_LOST, "unknown": exc.code == mod.ACP_NO_METHOD}


def login_vector(mod, methods):
    one = client(mod)
    with mock.patch.object(one, "request", lambda *_args: {"authMethods": methods}):
        one.initialize()
    return {"methods": json.dumps(methods), "said": one.describe(mod.AcpError({"code": mod.ACP_AUTH_REQUIRED, "message": "m"}))}


def main():
    infos = [{"protocolVersion": version} for version in VERSIONS] + [{}, None, [], 5]
    with installation() as (mod, _folder, _said):
        mod.ensure_logs_dir()
        rows = [(updates, STOPS[0]) for updates in TURNS]
        rows += [(updates, stop) for stop in STOPS[1:] for updates in ([], [chunk("words")], [chunk("RESULT: said")])]
        found = {
            "limits": {name: getattr(mod, name) for name in LIMITS},
            "options": [
                {"options": json.dumps(options), "work": mod.pick_permission_option(options, "work"), "readonly": mod.pick_permission_option(options, "readonly")}
                for options in OPTIONS
            ],
            "ways": [{"info": json.dumps({"agentCapabilities": can}), "ways": mod.acp_ways({"agentCapabilities": can})} for can in CAN],
            "versions": [version_vector(mod, info) for info in infos],
            "errors": [error_vector(mod, error) for error in ERRORS],
            "logins": [login_vector(mod, methods) for methods in METHODS],
            "turns": [turn_vector(mod, *row) for row in rows],
            "lines": [line_vector(mod, line) for line in LINES],
            "asked": [ask_vector(mod, *row) for row in ASKED],
        }
    sys.stdout.write(json.dumps(found, indent=1) + "\n")


if __name__ == "__main__":
    main()
