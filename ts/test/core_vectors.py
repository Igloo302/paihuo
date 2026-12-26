"""Prints what paihuo.py makes of sessions, logs and config files, as JSON.

The modules in ts/src/core have to do the same: ts/test/core.test.ts and others compare.
After a change to one of these functions in paihuo.py, write the file again:

    python3 ts/test/core_vectors.py > ts/test/core_vectors.json
"""

import contextlib
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import time
import types
from datetime import datetime, timezone
from unittest import mock
from urllib.parse import urlencode

from vectors import FAMILY, SPACES, joined, load, short

HOME = "/nonexistent/home"
BASE = "/nonexistent/apps/paihuo"  # For paths that begin there and may lead out of it.
NOW = 1798113845.678  # 2026-12-24T12:04:05Z
AT = "2026-12-24T01:02:03Z"
DAY = 86400
LONG_ANSWER = 1500  # Characters. Of a longer answer only the length and a hash are kept.

CONFIGS = {
    "acp": [
        "", " ", "nul", "{}", "[]", "5", '"x"', "[null, 1, [], \"x\"]", "\ufeff[]",
        '[{"name": "a", "cmd": "codex", "permission": "work"}]',
        '[{"name": " a ", "cmd": " codex ", "args": null, "permission": "readonly", "timeout": 60}]',
        '[{"name": "a", "cmd": "codex", "permission": "work", "timeout": null, "more": 1}]',
        '[{"name": "a", "cmd": "b", "permission": "Work"}, {"name": "a", "cmd": "b"}]',
        '[{"name": "", "cmd": "b", "permission": "work"}, {"name": "\\u3000", "cmd": "b", "permission": "work"}]',
        '[{"name": 5, "cmd": "b", "permission": "work"}, {"cmd": "b", "permission": "work"}]',
        '[{"name": "a", "cmd": "", "permission": "work"}, {"name": "a", "cmd": ["b"], "permission": "work"}]',
        '[{"name": "a", "cmd": "b", "args": "x", "permission": "work"}]',
        '[{"name": "a", "cmd": "b", "args": ["x", 5], "permission": "work"}]',
        '[{"name": "a", "cmd": "b", "args": {}, "permission": "work"}]',
        '[{"name": "same", "cmd": "b", "permission": "work"}, {"name": "same", "cmd": "c", "permission": "work"}]',
    ] + [
        '[{"name": "a", "cmd": "b", "permission": "work", "timeout": %s}]' % limit
        for limit in ("0", "1", "86400", "86401", "-1", "60.0", "true", '"60"', "1e2", "12345678901234567890")
    ],
    "cli": [
        "[", '[{"name": "a", "cmd": "b"}]',
        '[{"name": "a", "cmd": "b", "extract": "last-line"}]',
        '[{"name": "a", "cmd": "b", "extract": "json-field: out.0.text "}]',
        '[{"name": "a", "cmd": "b", "extract": "json-field:"}, {"name": "a", "cmd": "b", "extract": "json-field: "}]',
        '[{"name": "a", "cmd": "b", "extract": "first-line"}, {"name": "a", "cmd": "b", "extract": 5}]',
        '[{"name": "a", "cmd": "b", "extract": "last-line", "timeout": 86401}]',
        '[{"name": "a", "cmd": "b", "args": [null], "extract": "last-line"}]',
    ],
    "a2a": [
        "{", "{}", '[5, null, "x"]',
        '[{"name": "a", "url": "https://x.example/a2a"}]',
        '[{"name": " a ", "url": "http://127.0.0.1:8080", "timeout": 5, "allow_http": true, "more": 1}]',
        '[{"name": "a", "url": "https://x", "token_env": "X_TOKEN"}, {"name": "b", "url": "https://x", "token_file": "~/x"}]',
        '[{"name": "a", "url": "https://x", "token_env": "X", "token_file": "y"}]',
        '[{"name": "a", "url": "https://x", "token_env": null, "token_file": "y"}]',
        '[{"name": "a", "url": "https://x", "token_env": " "}, {"name": "a", "url": "https://x", "token_file": 5}]',
        '[{"name": "a", "url": "https://x", "allow_http": 1}, {"name": "a", "url": "https://x", "allow_http": null}]',
        '[{"name": "a", "url": "https://x", "timeout": 0}, {"name": " ", "url": "https://x"}, {"url": "https://x"}]',
        '[{"name": "a", "url": "ftp://x"}, {"name": "b", "url": "https://x"}, {"name": "c", "url": "https://x:0"}]',
        # A token in the file: said once for each name, and the target is not there.
        '[{"name": " a ", "url": "https://x", "token": "secret"}, {"name": "a", "url": "y", "token": null}]',
        '[{"name": "it\'s \\u200b", "token": 5}, {"name": "b", "url": "https://x"}]',
        '[{"name": "a", "url": "https://x", "token": null}]',
    ],
}
# How `args`, `new` and the others of a conversation may look.
SESSIONS = [
    {"resume": ["--resume", "{id}"], "new": ["--id", "{id}"]},
    {"resume": ["--resume", "{id}"], "session_id": "json-field:session"},
    {"resume": ["{id}"], "session_id": "json-field: a.b ", "error": "json-field:err", "new": []},
    {"resume": ["{id}"], "session_id": "json-field:s", "new": None},
    {"resume": ["{id}"], "new": ["{id}"], "session_id": "json-field:s"},
    {"resume": ["{id}"]},
    {"resume": ["x"], "new": ["{id}"]},
    {"resume": "x{id}", "new": ["{id}"]},
    {"resume": None},
    {"resume": ["{id}", 5], "new": ["{id}"]},
    {"resume": ["{id}"], "new": ["{id}"], "error": "last-line"},
    {"resume": ["{id}"], "new": ["{id}"], "error": None},
    {"resume": ["{id}"], "session_id": "last-line"},
    {"resume": ["{id}"], "new": ["{id}"], "args": ["{prompt}"]},
    {"resume": ["{id}"], "new": ["{id}"], "args": None},
    {"resume": ["{id}"], "new": ["{id}"], "args": ["{session}", "{session}"]},
    {"resume": ["{id}"], "new": ["{id}"], "args": ["{session}", "x{session}"]},
    {"resume": ["{id}"], "new": ["{id}"], "args": ["x{session}"]},
    {"resume": ["./r.sh", "{id}"], "new": ["~/n", "x{id}y"], "args": ["./a.py", "{session}", "{prompt}"]},
    {"new": ["{id}"], "session_id": "last-line"},
]
CONFIGS["cli"] += [
    json.dumps([dict({"name": "a", "cmd": "b", "extract": "last-line", "args": ["{session}"]}, **more)])
    for more in SESSIONS
]
# As the command or an argument of a target.
WORDS = [
    "codex", "/usr/bin/env", "~", "~/bin/x", "~//x/../y/", "~nobody-has-this-name/x", "./x", "../x/./y//z/", ".",
    "a/b", "a/../..", "x.py", "x.js", "x.mjs", "x.cjs", "x.sh", "x.SH", "x.pyc", ".hidden", "@file.sh", "@a/b",
    "-", "--flag", "--x=a/b", "", "\u3000", " x/y ", "{prompt}", "./{prompt}", "{prompt}.sh", "\u6d3e/\u6d3b",
    "Bash(./test.sh)", "mcp__*,Edit(src/**)", "--allow=Bash(git/x)", "Read, Edit(a/b)", "(a/b)", "a/b(c)",
    "\u6d3e(a/b)", "a.b(c/d)", "x:y-z*,w(/", "--a-b=c(d/e)", "http://x/y", "/a/../b/", "a//b", "\x00/x",
]
URLS = [
    "http://x", "https://x", "HTTP://X/Y", "https://x:443/a?b", "http://x:0", "http://x:65535", "http://x:65536",
    "http://x:", "http://x:/a", "http://x:a", "http://x:8a", "http://:80", "http://", "http:///a", "http:x", "//x",
    "x", "", "ftp://x", "file:///x", "http://a@b", "http://a:b@c", "http://x/@", "http://x?@", "http://x#f", "#",
    "http://x y", "http://x\n", " http://x", "http://\u6d3e", "http://[::1]", "http://[::1]:80/", "http://[::1",
    "http://::1]", "http://[]", "http://a:b:80", "http://1.2.3.4.5", "http://x/\\", "http://%zz",
    "http://.", "http://-", "javascript://x", "https:/x", "http://x:00080",
]  # Without http://[x]: that depends on the version of Python.

# What an agent has printed, and the path of a field in it.
FIELDS = [
    ["", "a"], [" \n", "a"], ['{"a": "x"}', "a"], ['{"a": " x \\n"}', "a"], ['{"a": ""}', "a"], ['{"a": null}', "a"],
    ['{"a": 1}', "a"], ['{"a": 1.0}', "a"], ['{"a": 1e2}', "a"], ['{"a": true}', "a"], ['{"a": false}', "a"],
    ['{"a": 12345678901234567890}', "a"], ['{"a": {"b": [1, "x", {"c": 1.0}]}}', "a"], ['{"a": []}', "a"],
    ['{"a": {"b": ["x", "y"]}}', "a.b.1"], ['{"a": {"b": ["x"]}}', "a.b.1"], ['{"a": {"b": ["x"]}}', "a.b.-1"],
    ['{"a": "x"}', "a.b"], ['{"a.b": "x"}', "a.b"], ['{"": "x"}', ""], ['["x", "y"]', "1"], ['["x"]', "a"],
    ['{"1": "x"}', "1"], ['"x"', "a"], ["5", "a"], ['{"a": "x"}\n{"a": "y"}', "a"], ['{"a": "x"}\r\n\r{"a": "xy"}', "a"],
    ['{"a": "x"}\n{"a": "x"}', "a"], ['{"a": "x"}\n{"a": "y"}\n{"a": "yes"}', "a"], ['{"a": "xy"}\n{"a": "x"}', "a"],
    ['noise\n{"a": "x"}\n{"a": \n{"b": 1}\n[]\n \t{"a": "z"} ', "a"], ['{"a": "one\u2028two"}\n{"a": "three"}', "a"],
    ['{"a": "\\ud83d"}', "a"], ['{"a": "x", "a": "y"}', "a"], ['{\n "a": "x"\n}', "a"], ['{"a": "x"} {"a": "y"}', "a"],
    ['{"a": {"__proto__": "x"}}', "a.__proto__"], ['{"a": {}}', "a.toString"], ['{"a": [[" "]]}', "a.0.0"],
    ['{"a": "x\u3000"}\n{"a": "\u3000"}', "a"], ['{"cost": NaN, "a": "x"}', "a"], ['{"cost": -Infinity, "a": "x"}', "a"],
    ['{"cost": 1e999, "a": "x"}', "a"],
]

STRS = [
    "null", "true", "false", "0", "-5", "12345678901234567890", "1.0", "1.5", "1e22", "1e-7", '""', '"it\'s"',
    '"\\u6d3e\\n"', "[]", "{}", '[1, "a", null, true, 2.0]', '{"a": 1, "b": {"c": ["it\'s"]}}', '[[], {}, "\\u200b"]',
]

BEGUN = [
    AT, "2026-02-29T00:00:00Z", "2026-12-24T24:00:00Z", "2026-12-24T23:59:60Z", "2026-12-24", "", "yesterday",
    "2026-12-24 01:02:03", "2026-12-24T01:02:03", "2026-12-24T01:02:03.5Z", "2026-12-24T01:02:03+00:00",
    "0001-01-01T00:00:00Z", "2026-12-24T01:02:03Z\n", None, 5, 1.5, True, [], {},
]

RUNS = [
    '{}', '{"r": []}', '{"r": "cli-1"}', '{"r": {"sid": "cli-1"}}', '{"r": null}',
    '{"r": [{"sid": "cli-1", "at": "x"}, {"sid": "cli-2"}, {"sid": "cli-1"}, "cli-3", "", {"sid": ""}, {"sid": 5}, 7, null, ["cli-4"], {}]}',
    '{"2026": ["b"], "r": ["a"], "__proto__": ["c"]}',
]

# (entry, its log)
CONCLUSIONS = [
    ({"kind": "acp", "result": ""}, "RESULT: from the log\n"),
    ({"kind": "acp"}, "nothing\n"),
    ({"kind": "acp", "result": ""}, None),
    ({"kind": "acp", "result": None}, None),
    ({"kind": "acp", "result": "words"}, "RESULT: from the log"),
    ({"kind": "acp", "result": "words"}, "nothing"),
    ({"kind": "acp", "result": "RESULT: in the entry"}, "nothing"),
    ({"kind": "acp", "result": "FAIL refused"}, "RESULT: from the log"),
    ({"kind": "acp", "result": "FAIL stopped"}, "RESULT: from the log"),
    ({"kind": "acp", "result": "FAIL stopped"}, ""),
    ({"kind": "acp", "result": "words", "settled": True}, "RESULT: from the log"),
    ({"kind": "acp", "result": "", "settled": True}, "RESULT: from the log"),
    ({"kind": "acp", "result": "words", "settled": 0}, "RESULT: from the log"),
    ({"kind": "cli", "activity": "done", "result": "FAIL: 0"}, "RESULT: from the log"),
    ({"kind": "cli", "activity": "done", "result": "FAIL: 0"}, "FAIL: 0"),
    ({"kind": "cli", "activity": "failed", "result": "FAIL exit 1"}, "RESULT: from the log"),
    ({"kind": "cli", "activity": "failed", "result": "FAIL extract"}, "RESULT: from the log"),
    ({"kind": "cli", "activity": "failed", "result": "FAIL extract"}, "nothing"),
    ({"kind": "cli", "activity": "done", "result": "FAIL stopped"}, "RESULT: from the log"),
    ({"target": "cli:x", "activity": "failed", "result": "FAIL exit 1"}, "RESULT: from the log"),
    ({"target": "grokbot:desktop", "activity": "done", "result": "FAIL"}, "RESULT: from the log"),
    ({"kind": "acp", "result": 5}, "nothing"),
    ({"kind": "acp", "result": ["FAIL"]}, "nothing"),
    ({"kind": "acp", "result": 0}, "nothing"),
    ({"kind": "acp", "result": {}}, "RESULT:"),
]


def entry(target, **fields):
    kind = target.partition(":")[0]
    begun = {"target": target, "run": None, "at": AT, "kind": kind, "folder": "/work/" + kind}
    return dict(begun, **dict({"activity": "done", "result": "fine", "preview": "task"}, **fields))


ENDED = {"expired": True, "settled": True}
TURNS = [
    {"state": "completed", "result": "one", "changed": "2026-12-24T01:02:09.000Z", "size": 5, "extract": None},
    {"state": "working", "result": "", "changed": "2026-12-24T01:03:00.000Z"},
]

# What an installation may have after months, a crash, and somebody with an editor.
KINDS = {
    "acp-done": entry("acp:mock", run="one", duration_sec=3.0, process_exit_code=None, **ENDED),
    "acp-idle": entry("acp:mock", run="one", activity="waiting_for_input", session="s-1", expired=False, result=""),
    "acp-runs": entry("acp:mock", activity="processing", result="", expired=False, permission="work"),
    "acp-odd-run": entry("acp:mock", activity="processing", result="", **ENDED),
    "acp-stopped": entry("acp:mock", activity="done", result="FAIL stopped", expired=True),
    "acp-failed": entry("acp:mock", activity="failed", result="FAIL refused", expired=False),
    "acp-plugin": entry("echo:one", kind="acp", plugin="echo 1.0", files=["/x/a.png", 5, "", "/x/b.png"], **ENDED),
    "acp-inbound": entry(
        "acp:mock", activity="processing", result="", inbound={"context": "c", "turns": TURNS, "more": [1]}
    ),
    "cli-inbound": entry(
        "cli:codex", activity="processing", result="", extract="last-line", inbound={"turns": TURNS, "context": "c"}
    ),
    "cli-inbound-over": entry("cli:codex", inbound={"context": "c", "turns": TURNS[:1]}, **ENDED),
    "cli-done": entry("cli:codex", run="one", duration_sec=12.5, process_exit_code=0, expired=True),
    "cli-exit": entry("cli:codex", activity="failed", result="FAIL exit 3: no", process_exit_code=3, **ENDED),
    "cli-odd-fail": entry("cli:codex", result="FAIL: 0", expired=True),
    "cli-json": entry("cli:claude", session="s-2", extract="json-field:text", **ENDED),
    "cli-json-plain": entry("cli:claude", session="s-3", extract="json-field:text", **ENDED),
    "cli-json-once": entry("cli:claude", extract="json-field:text", **ENDED),
    "a2a-asks": entry(
        "a2a:far", activity="waiting_for_input", attention="input-required", expired=False, settled=True,
        remote={"task": "t-1", "open": True, "version": "1.0"},
    ),
    "a2a-runs": entry("a2a:far", activity="processing", result="", expired=False),
    "a2a-failed": entry("a2a:far", activity="failed", result="FAIL no", expired=False, settled=True),
    "grokbot-1": entry("grokbot:desktop", run="one", **ENDED),
    "gemini-1": entry("gemini:web", files=["/x/c.png"], target_id="t", expired=False, settled=False, result=None),
    "doubao-1": entry("doubao:desktop", activity="failed", result="FAIL extract", expired=False),
    "acp-abcdef-1": entry("acp:mock", **ENDED),
    "acp-abcdef-2": entry("acp:mock", archived=True, **ENDED),
    "box/cli-1": {"target": "box/cli:x", "run": "one", "at": AT, "node": "box"},
    "0f1e2d3c-island": {"target": "claude", "run": None, "at": AT},
    "acp-from-island": {"target": "claude", "run": None, "at": AT},
}
ODD = {
    "acp-old": {"target": "acp:mock", "run": None, "at": AT},
    "cli-old": {"target": "cli:codex", "at": AT},
    "acp-only-kind": {"kind": "acp"},
    "cli-two-kinds": {"kind": "acp", "target": "cli:codex", "at": AT},
    "grokbot-old": {"target": "grokbot:desktop", "at": "2026-12-24T01:02:04Z"},
    "acp-text": "just text",
    "acp-list": [1, 2],
    "acp-null": None,
    "acp-empty": {},
    "": entry("acp:mock", **ENDED),
    "acp-\u6d3e": entry("acp:mock", **ENDED),
    "__proto__": entry("cli:codex", **ENDED),
    "2026": entry("cli:codex", **ENDED),
    "acp-numbers": dict(
        ENDED, kind="acp", target=5, at=1798113840, activity=7, result=5, preview=1.5, folder=60.0, attention=3,
    ),
    "acp-zeros": dict(ENDED, kind="acp", target="", at=0, activity=0, result=0, preview=0, folder=0, attention=0),
    "acp-lists": dict(
        ENDED, kind="acp", target=["x"], at=[], activity=["x"], result=["FAIL"], preview=["it's", None, 2.0],
        folder={"a": "/b/c"}, attention=[],
    ),
    "acp-objects": dict(ENDED, kind="acp", target={}, at={}, activity={}, result={}, preview={"a": True}, attention={"why": "x"}),
    "acp-booleans": dict(ENDED, kind="acp", at=True, activity=True, result=False, preview=True, folder=True, attention=False),
    "acp-spaces": entry("acp:mock", attention=" \u3000", folder="/work/ x //", preview=" ", **ENDED),
    "acp-attention": entry("acp:mock", attention=" now ", folder="work", archived=False, **ENDED),
    "acp-archived": entry("acp:mock", attention="now", archived=True, **ENDED),
    "acp-calm": entry("acp:mock", attention={}, **ENDED),
    "x/cli-odd": entry("cli:codex", **ENDED),  # It looks like one on a node, but no node is named.
    "acp-root": entry("acp:mock", folder="/", preview=FAMILY * 20, at="2026-12-24T01:02:03+05:30", **ENDED),
    "acp-half": entry("acp:mock", preview="a\ud83d", result="b\ude00", folder="/work/\ud83d", **ENDED),
    "acp-later": entry("acp:mock", later={"x": [1.0, None]}, turns=[{"n": 1}], waiting={"reason": "x"}, **ENDED),
    "acp-unsettled-5": {"kind": "acp", "at": AT, "activity": "done", "result": 5, "expired": 1, "settled": 0},
    "cli-newest": entry("cli:codex", at="2026-12-24T01:02:04Z", **ENDED),
    "cli-on-box": entry("cli:codex", node="box", **ENDED),
    "no-target": {"target": "", "run": None, "at": AT},
}
LOGS = {
    "acp-done": ["one\r\ntwo\u2028three\n\nRESULT: not this one\n"],
    "acp-idle": ["words\nRESULT: from the log\n"],
    "acp-runs": ["half a word"],
    "acp-odd-run": ["RESULT: so far\nmore"],
    "acp-stopped": ["RESULT: before the stop\n"],
    "acp-inbound": ["some \u6d3e words\n"],
    "cli-inbound": ["RESULT: half"],
    "cli-done": ["RESULT: from the log\n"],
    "cli-odd-fail": ["RESULT: fine all the same\n"],
    "cli-json": ['{"id": "s-2"}\n{"text": "first\\nsecond"}\n{"text": "third"}\n'],
    "cli-json-plain": ["no json\n"],
    "cli-json-once": ['{"text": "as it is"}\n'],
    "gemini-1": ["RESULT: a picture\n"],
    "doubao-1": ["RESULT: not used\n"],
    "acp-old": ["RESULT: old\n"],
    "cli-old": ["no result\n"],
    "acp-half": ["\ufeffRESULT: after a mark\n"],
}
BIG = {
    "acp-lines": [["line %s\n" % FAMILY, 20000], "RESULT: last\n"],
    "acp-one-line": [["\U0001f600", 20000]],
    "acp-just-fits": [["x", 5920]],
    "acp-half-fits": [["y", 3100], "\n", ["z", 100], "\nend"],
    "acp-quotes": [['"\\\t', 3000], "\nshort"],
    "acp-spaces": [SPACES, ["\n", 7000]],
}
MANY_FILES = ["/work/a-folder-with-a-long-name/picture-%04d.png" % number for number in range(130)]
SHORT = {"acp-short": ["one\ntwo\nthree\n"], "acp-nothing": [], "acp-files": [], "acp-files-and-more": [["words\n", 3000]]}
BIG_SHOWS = [
    {}, {"limit": 0}, {"limit": 1}, {"limit": 1, "offset": 1}, {"limit": 3000}, {"limit": 10 ** 30},
    {"offset": 10 ** 30}, {"limit": 10, "offset": 6990}, {"extract": "result"},
]


# Rows of a wait for several sessions, for the text that tells of all of them. A number: so many more of the last one.
ROW = {"sid": "cli-1", "target": "cli:x", "activity": "done", "result": "fine", "status": "ok"}
ROWS = [
    [ROW], [dict(ROW, result="")], [dict(ROW, result=" two \u3000 words\n", attention="input-required")],
    [dict(ROW, result="", attention=" input  required "), dict(ROW, result="", attention={"why": ["it's"]})],
    [dict(ROW, status="failed", result="FAIL no", error="why"), dict(ROW, status="failed", result="", error=" node is\tgone ")],
    [dict(ROW, status="running", result="", activity="processing"), dict(ROW, status="queued", result="")],
    [{"sid": "cli-1", "status": "failed", "activity": "missing", "result": ""}, dict(ROW, target=5), dict(ROW, target=["x"])],
    [dict(ROW, id="t1"), dict(ROW, id="two", sid=None, status="failed", result="", error="why")],  # Of a batch.
    [dict(ROW, result=FAMILY * 100)], [dict(ROW, result="x" * 200), dict(ROW, result="x" * 201)],
    [dict(ROW, target=FAMILY * 150, result=FAMILY * 100), 3],
    [dict(ROW, target="t" * 3700, result="")], [dict(ROW, target="t" * 5000, result="")],
    [dict(ROW, target="t" * 5000), ROW], [ROW, dict(ROW, target="t" * 5000)], [ROW, dict(ROW, target="t" * 5000), ROW],
] + [
    # Around the length at which the last lines have no place any more.
    [dict(ROW, result="r" * size), count] for count, size in ((17, 199), (18, 198), (19, 190), (31, 100), (31, 200))
] + [
    [dict(ROW, result="r" * 200), 15, dict(ROW, result="r" * size), more] for size in range(68, 128, 4) for more in (0, 1)
]
# activity, result and error of a row
STATUSES = [
    [activity, result, error]
    for activity in ("done", "waiting_for_input", "failed", "missing", "processing", "queued", None, "", 7, True, ["done"])
    for result, error in (("", ""), ("fine", ""), ("FAIL", ""), ("FAIL no", ""), ("FAIL: 0", ""), ("FAILED", ""), ("fine", "why"))
]
RESULTS = [None, "", 0, 5, 1.0, True, False, [], ["a", None], {"a": " b "}, " a\u2028b ", "x" * 301, FAMILY * 100]


def load_here(folder):
    """paihuo.py in a folder of its own, for a user who has nothing."""
    unset = ("PAIHUO_PORT", "PAIHUO_FOLDERS", "PAIHUO_KEEP_DAYS", "PAIHUO_EXPERIMENTAL")
    for name in unset:
        os.environ.pop(name, None)
    os.environ["HOME"] = HOME
    mod = load(folder)
    mod.running_programs = lambda: ""
    mod.Handler.log_message = lambda *_args: None
    mod.ensure_logs_dir()
    return mod


@contextlib.contextmanager
def installation():
    """(module, folder, what it says on stderr)"""
    with tempfile.TemporaryDirectory(prefix="paihuo-vectors-") as folder:
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            yield load_here(folder), folder, said


def write(path, text):
    with open(path, "w", encoding="utf-8", errors="surrogatepass", newline="") as fh:
        fh.write(text)


def read(path):
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def config_vector(kind, text):
    with installation() as (mod, folder, said):
        write(getattr(mod, kind.upper() + "_TARGETS_PATH"), text)
        load_targets = getattr(mod, "load_%s_targets" % kind)
        load_targets()
        found = json.dumps(load_targets(), ensure_ascii=False)
        return {"kind": kind, "text": text, "found": found.replace(folder, "{folder}"), "said": said.getvalue()}


def word_vectors():
    with installation() as (mod, _folder, _said):
        mod.BASE_DIR = BASE
        return [
            {"word": w, "acp": mod.resolve_acp_exec_path(w), "cli": mod.resolve_cli_exec_path(w)}
            for w in WORDS
        ]


def fast_time():
    """`time` for a wait that nothing ends: ten seconds of it take one."""
    began = time.monotonic()
    return types.SimpleNamespace(
        time=time.time,
        monotonic=lambda: began + 10 * (time.monotonic() - began),
        sleep=lambda seconds: time.sleep(seconds / 10),
    )


def request(mod, port, call):
    """(status, body as text) of a request to the real server."""
    what, fields = call[0], dict(call[1] if len(call) > 1 else {})
    path, body, method = "/" + what, None, "GET"
    if what in ("archive", "resume", "restart"):
        method, body = "POST", json.dumps(fields).encode("utf-8")
    elif fields:
        path += "?" + urlencode(fields, errors="surrogatepass")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        conn.request(method, path, body=body, headers={"Authorization": "Bearer " + mod.API_KEY})
        answer = conn.getresponse()
        return answer.status, answer.read().decode("utf-8")
    finally:
        conn.close()


def fixed_time():
    """`datetime` with a clock that has stopped at NOW."""
    class Then(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(NOW, tz or timezone.utc)

    return Then


def kept(text):
    """An answer, or of a long one what is enough to compare it."""
    return text if len(text) <= LONG_ANSWER else short(text)


def folder_vector(name, registry, logs, calls):
    """A folder with a past, what a start makes of it, and what the server answers."""
    with installation() as (mod, folder, said):
        text = registry if isinstance(registry, str) else json.dumps(registry)
        write(mod.REGISTRY_PATH, text)
        write(mod.CLI_TARGETS_PATH, '[{"name": "codex", "cmd": "codex", "extract": "last-line"}]')
        for sid, parts in logs.items():
            write(mod.acp_log_path(sid), joined(parts))
        with mock.patch.object(mod, "datetime", fixed_time()):
            mod.recover_sessions()
        settled = read(mod.REGISTRY_PATH)
        server = mod.Server(("127.0.0.1", 0), mod.Handler)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        answers = []
        try:
            with mock.patch.multiple(mod, time=fast_time(), WAIT_POLL_SEC=0.05):
                for call in calls:
                    status, body = request(mod, server.server_address[1], call)
                    answers.append({"call": call, "status": status, "body": kept(body)})
        finally:
            server.shutdown()
            server.server_close()
        return {
            "name": name,
            "registry": text,
            "logs": logs,
            "said": said.getvalue().replace(folder, "{folder}"),
            "settled": settled,
            "answers": answers,
            "after": read(mod.REGISTRY_PATH),
        }


def waits_for(asked, runs):
    """Alone, together, and by their run. All are over, but for a few odd ones."""
    waits = [["wait", {"sid": sid, "timeout": 1}] for sid in asked]
    asked = [sid for sid in asked if "," not in sid] + asked[:3]
    for at in range(0, len(asked), 20):
        several = ",".join(asked[at : at + 20])
        waits.append(["wait", {"sids": several, "timeout": 1}])
        waits.append(["wait", {"sids": several, "timeout": 1, "summary": "no"}])
    waits += [["wait", {"sids": sid, "timeout": 1}] for sid in asked[:4] + ["acp-abcdef", "acp-nothing", "0f1e2d", "box/x"]]
    waits += [["wait", {"sids": ",".join("cli-%d" % n for n in range(count)), "timeout": 1}] for count in (32, 33)]
    for run in list(runs) + ["none"]:
        waits += [["wait", dict(more, run=run, timeout=1)] for more in ({}, {"summary": 1}, {"summary": 0})]
    return waits


def calls_for(sids, runs):
    """Everything that this step can be asked, for every session."""
    calls = [["sessions"], ["pending"], ["targets"]]
    asked = [sid for sid in sids if sid.strip()]
    asked += ["acp-abcdef", "acp-ab", "acp-", "acp-nothing", "cli-don", "box/cli-1", "box/cli", "box/x", "x/y"]
    asked += [" acp-done ", "0f1e2d", "nothing-of-ours", "doubao-", "x/cli", "x/"]
    for sid in asked:
        for more in ({}, {"limit": 1, "offset": 1}, {"extract": "result"}):
            calls.append(["show", dict(more, sid=sid)])
    calls += [["show", {"sid": sid, "extract": "all"}] for sid in ("acp-done", "acp-nothing", "nothing-of-ours")]
    calls += [["resume", {"sid": sid}] for sid in asked] + [["restart", {"sid": "acp-done"}]]
    calls += waits_for([sid for sid in asked if sid.strip()], runs)
    calls += [["archive", {"sid": sid}] for sid in asked]
    calls += [["archive", {"sid": "acp-done"}], ["sessions"], ["pending"], ["show", {"sid": "acp-done"}]]
    return calls


def folder_vectors():
    big = {sid: entry("acp:mock", **ENDED) for sid in BIG}
    shows = [["show", dict(more, sid=sid)] for sid in BIG for more in BIG_SHOWS]
    short_ones = {sid: entry("acp:mock", files=MANY_FILES if "files" in sid else [], **ENDED) for sid in SHORT}
    pages = [{"offset": offset, "limit": limit} for offset in range(6) for limit in (1, 2, 20)] + [{}, {"limit": 0}]
    turns = [["show", dict(page, sid=sid)] for sid in SHORT for page in pages]
    ours = [sid for sid in KINDS if sid.startswith(("acp-d", "acp-i", "cli-", "a2a-"))]
    runs = {
        "one": [{"sid": "acp-done", "at": AT}, "cli-done", 5], "2026": [], "__proto__": "x",
        "cut": ["acp-don", "cli-done", "acp-done"], "far": ["cli-done", "box/cli-1"], "only far": [{"sid": "box/cli-1"}],
        "asks": [{"sid": "a2a-asks"}], "ours": ours, "never": ["acp-odd-run", "cli-exit"], "island": ["cli-done", "0f1e2d3c-island"],
        "gone": ["cli-done", "cli-gone"], "short": ["acp-abcdef"], "many": ["cli-done"] + ["cli-%d" % n for n in range(32)],
    }
    odd = {"odd": [sid for sid in ODD if sid not in ("", "acp-text", "acp-list", "acp-null", "acp-empty")], "none": ["acp-text"], "on box": ["cli-on-box"]}
    return [
        folder_vector("sessions of every kind", {"runs": runs, "sessions": KINDS}, LOGS, calls_for(KINDS, runs)),
        folder_vector("odd and old entries", {"runs": odd, "sessions": ODD}, LOGS, calls_for(ODD, odd)),
        folder_vector("logs that do not fit", {"runs": {}, "sessions": big}, BIG, shows),
        folder_vector("pages past the end, and many files", {"runs": {}, "sessions": short_ones}, SHORT, turns),
        folder_vector("nothing yet", "", {}, [["sessions"], ["pending"], ["targets"]]),
        folder_vector("other fields", '{"later": 1, "sessions": {}, "runs": {"r": [1.0]}}', {}, [["sessions"]]),
    ]


def aged(days, target="cli:codex", **fields):
    at = datetime.fromtimestamp(int(NOW - days * DAY), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return entry(target, **dict(dict(ENDED, at=at), **fields))


# sid: (entry, ages of its files in days by the name in logs/)
AGES = {
    "cli-old": (aged(10, run="r"), {"cli-old.md": 10, "cli-old.stderr.log": 10}),
    "cli-new": (aged(1, run="r"), {"cli-new.md": 10}),
    "cli-new-log": (aged(10), {"cli-new-log.md": 1}),
    "cli-new-errors": (aged(10), {"cli-new-errors.md": 10, "cli-new-errors.stderr.log": 1}),
    "cli-just-inside": (aged(3), {}),
    "cli-just-outside": (aged(3.00002), {}),
    "cli-no-time": (aged(10, at=None), {}),
    "cli-odd-time": (aged(10, at="yesterday"), {"cli-odd-time.md": 10}),
    "cli-not-over": (aged(10, expired=False), {"cli-not-over.md": 10}),
    "cli-archived": (aged(10, archived=True, run="alone"), {"cli-archived.md": 10}),
    "acp-goes-on": (aged(10, target="acp:mock", kind="acp", session="s"), {"acp-goes-on.md": 10}),
    "acp-ended": (aged(10, target="acp:mock", kind="acp"), {"acp-ended.md": 10, "files/acp-ended/a/b": 10}),
    "acp-turns": (
        aged(10, target="acp:mock", kind="acp", inbound={"context": "c", "turns": [TURNS[0]] * 2}),
        {"acp-turns.1.md": 10, "acp-turns.2.md": 1, "acp-turns.3.md": 10, "acp-turns.md": 10},
    ),
    "a2a-open": (aged(10, target="a2a:far", kind="a2a", expired=False), {"a2a-open.md": 10}),
    "gemini-old": (aged(10, target="gemini:web", kind="gemini"), {"images/gemini-old/x.png": 10}),
    "0f1e2d3c-island": (aged(10, target="claude", kind=None), {}),
    "box/cli-1": (aged(10, target="box/cli:x", kind=None, node="box", run="r"), {}),
    "box/cli-2": (aged(1, target="box/cli:x", kind=None, node="box"), {}),
    "cli-on-box": (aged(10, node="box", expired=False), {"cli-on-box.md": 10}),
    "cli-on-box-over": (aged(10, node="box"), {"cli-on-box-over.md": 10}),
    "../victim": (aged(10), {"../victim.md": 10}),
    "cli-UPPER": (aged(10), {"cli-UPPER.md": 10}),
    "cli-text": ("just text", {"cli-text.md": 10}),
}
AGE_RUNS = {
    "r": [{"sid": sid, "at": AT} for sid in ("cli-old", "cli-new", "box/cli-1")],
    "alone": [{"sid": "cli-archived", "at": AT}],
    "plain": ["cli-old", "cli-new", ["cli-old"], None],
    "was-empty": [],
    "broken": "cli-old",
}


def age_vector():
    """One pass of the clean-up over sessions of 3 days."""
    with installation() as (mod, folder, said):
        registry = json.dumps({"runs": AGE_RUNS, "sessions": {sid: e for sid, (e, _files) in AGES.items()}})
        write(mod.REGISTRY_PATH, registry)
        files = {name: days for _entry, ages in AGES.values() for name, days in ages.items()}
        files["cli-orphan.md"] = 10
        for name, days in files.items():
            path = os.path.normpath(os.path.join(mod.LOGS_DIR, name))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            write(path, "old\n")
            os.utime(path, (NOW - days * DAY,) * 2)
        with mock.patch.object(mod, "time", types.SimpleNamespace(time=lambda: NOW)):
            mod.remove_old_sessions(3)
        left = [name for name in files if os.path.exists(os.path.join(mod.LOGS_DIR, name))]
        folders = [name for name in ("files", "images") if os.listdir(os.path.join(mod.LOGS_DIR, name))]
        return {
            "registry": registry, "files": files, "keep_days": 3, "now": NOW, "said": said.getvalue(),
            "left": left, "folders": folders, "after": read(mod.REGISTRY_PATH),
        }


def run_vector(mod, text):
    write(mod.REGISTRY_PATH, '{"runs": %s, "sessions": {}}' % text)
    return {"runs": text, "sids": mod.run_sids("r")}


def conclusion_vector(mod, given, log):
    path = mod.acp_log_path("cli-x")
    if log is not None:
        write(path, log)
    elif os.path.exists(path):
        os.unlink(path)
    return {"entry": json.dumps(given), "log": log, "conclusion": mod.conclusion("cli-x", given)}


def summary_vector(mod, rows):
    several = []
    for row in rows:
        several += [row] if isinstance(row, dict) else several[-1:] * row
    counts = mod.build_fanin_counts(several)
    return {"rows": rows, "counts": counts, "text": kept(mod.format_fanin_summary(several, counts))}


def begun(mod, value):
    found = mod.begun({"at": value})
    return {"at": value, "seconds": None if found == float("inf") else found}


def main():
    configs = [config_vector(kind, text) for kind, texts in CONFIGS.items() for text in texts]
    found = {"home": HOME, "base": BASE, "now": NOW, "configs": configs, "words": word_vectors()}
    with installation() as (mod, _folder, _said):
        found.update(
            urls=[{"url": url, "good": mod.is_remote_url(url)} for url in URLS],
            fields=[{"text": t, "path": p, "words": mod.json_field_words(t, p)} for t, p in FIELDS],
            strs=[{"json": text, "str": str(json.loads(text)), "true": bool(json.loads(text))} for text in STRS],
            begun=[begun(mod, value) for value in BEGUN],
            runs=[run_vector(mod, text) for text in RUNS],
            conclusions=[conclusion_vector(mod, given, log) for given, log in CONCLUSIONS],
            summaries=[summary_vector(mod, rows) for rows in ROWS],
            statuses=[row + [mod.classify_branch_status(*row)] for row in STATUSES],
            results=[{"json": json.dumps(value), "line": mod.normalize_result_line(value)} for value in RESULTS],
        )
    found.update(ages=age_vector(), folders=folder_vectors())
    sys.stdout.write(json.dumps(found, indent=1) + "\n")


if __name__ == "__main__":
    main()
