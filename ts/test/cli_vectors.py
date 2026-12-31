"""Prints what paihuo.py makes of the commands of cli: targets and of what they print, as JSON.

The modules in ts/src/core have to do the same: ts/test/cli-words.test.ts and others compare.
After a change to one of these functions in paihuo.py, write the file again:

    python3 ts/test/cli_vectors.py > ts/test/cli_vectors.json
"""

import json
import os
import sys
from unittest import mock

from core_vectors import AT, ENDED, NOW, fixed_time, installation, write
from vectors import ENDS, FAMILY, ROOT, SPACES, joined

ID = "0f1e2d3c-0000-4000-8000-000000000001"
PLAIN = {"name": "x", "cmd": "agent", "extract": "last-line"}
OURS = dict(PLAIN, args=["-p", "{session}", "{prompt}"], new=["--new", "{id}"], resume=["--resume", "{id}"])
THEIRS = dict(PLAIN, args=["{session}", "{prompt}"], resume=["resume", "{id}"], session_id="json-field:id")
WORDS = dict(THEIRS, extract="json-field:item.text", error="json-field:error.message")
FIELD = dict(PLAIN, args=["{prompt}"], extract="json-field:out.0.text")

COMMANDS = [
    dict(PLAIN), dict(PLAIN, args=["{prompt}"]), dict(PLAIN, args=["--fixed"]), dict(PLAIN, args=["{prompt} please"]),
    dict(PLAIN, args=["--prompt={prompt}", "-x{prompt}"]), dict(PLAIN, args=["{prompt}", "{prompt}{prompt}", "a {prompt} b"]),
    dict(PLAIN, args=["{session}", "{prompt}"]), OURS, THEIRS,
    dict(OURS, args=["{session}"]), dict(OURS, args=["{prompt}", "{session}"]),
    dict(OURS, new=["--id={id}", "{id}{id}", "x"], resume=["{id}", "{prompt}", "--"]), dict(THEIRS, new=["exec"]),
]
with open(os.path.join(ROOT, "cli-targets.example.json"), encoding="utf-8") as fh:
    COMMANDS += json.load(fh)  # Those that people copy.
PROMPTS = [
    "plain", "-a", "--help", "- one\n- two", " -a", "\n-a", "", "{prompt}", "{session} {id}", "$& $1 $$ $` $'", "\\", "a\0b",
    "\u6d3e\u6d3b \U0001f600", "\u2212a", FAMILY,
]


def json_lines(*values):
    return "".join(json.dumps(value) + "\n" for value in values)


def text(*words):
    return [{"item": {"text": word}} for word in words]


# (target, what is on stdout, what is on stderr). A text may be a list of parts, see vectors.py.
SAID = [
    (PLAIN, "", ""), (PLAIN, "one\ntwo\n", ""), (PLAIN, "\n \n", "loading\nno credit left\n \n"), (PLAIN, "half a li", ""),
    (PLAIN, "RESULT: good\nbye\n", "why"), (PLAIN, "RESULT: FAIL no tests\nbye\n", ""), (PLAIN, "bye\nRESULT:\n", "why"),
    (PLAIN, "x\nFAIL no tests\n", ""), (PLAIN, "RESULT: good\nFAIL: 0, PASS: 12\n", ""), (PLAIN, "FAIL extract", ""),
    (PLAIN, "FAIL stopped\n", ""), (PLAIN, "FAILED\n", ""), (PLAIN, "\ufeffRESULT: x\n", ""), (PLAIN, "RESULT: \u3000\n", "why"),
    (PLAIN, "  a \t b  \r\nc\r\n", ""), (PLAIN, SPACES, SPACES + "why" + SPACES), (PLAIN, [["x", 5000]], ""),
    (PLAIN, ["FAIL ", ["x", 5000]], ""), (PLAIN, [[FAMILY, 100]], ""), (PLAIN, "", [["y", 5000]]), (PLAIN, "\0a\0", "b\0"),
    (PLAIN, [["line\n", 3000], "RESULT: last\n", ["\n", 3000]], ""), (PLAIN, "a\x85b\u2028c", ""), (PLAIN, "RESULT: a\x1cb", ""),
    (OURS, "one\nRESULT: 1 turns\n", ""), (OURS, "", "No conversation"),
    (FIELD, json_lines({"out": [{"text": "from json"}]}), ""), (FIELD, json_lines({"out": []}), "why"), (FIELD, "no json", "why"),
    (FIELD, json_lines({"out": [{"text": "a\n\n b"}]}), ""), (FIELD, json_lines({"out": [{"text": None}]}), ""),
    (FIELD, json_lines({"out": [{"text": ["a", 1.0]}]}), ""), (FIELD, json_lines({"out": [{"text": 7}]}), ""),
    (FIELD, json_lines({"out": [{"text": "RESULT: ok\nbye"}]}), ""), (FIELD, "RESULT: ok\n", ""),
    (FIELD, '{\n "out": [\n  {"text": "on many lines"}\n ]\n}\n', ""), (FIELD, '{"out": [{"text": "a\u2028b"}]}\nmore', ""),
    (FIELD, '{"out": [{"text": "ok \\ud83d"}]}', ""), (FIELD, [["[", 200000]], ""), (FIELD, '{"out": [{"text": "cut o', "why"),
    (WORDS, json_lines({"id": "t-1"}, *text("I look\nat it", "RESULT: 1 turns"), {"usage": 1}), ""),
    (WORDS, json_lines({"id": "t-1"}, *text("I look"), {"error": {"message": " no credit\nleft "}}), "Reading"),
    (WORDS, json_lines({"error": {"message": "first"}}, {"error": {"message": "FAIL last"}}), ""),
    (WORDS, json_lines({"error": {"message": ""}}, *text("words")), ""), (WORDS, json_lines({"id": "t-1"}), "why"),
    (WORDS, json_lines(*text("cut o", "cut off")), ""), (WORDS, json_lines(*text("one", "cut o", "cut off")), ""),
    (WORDS, json_lines(*text("a", "a", "b")), ""), (WORDS, json_lines(*text("", " ", "x ")), ""),
    (WORDS, json_lines(*text("x" * 70, "y" * 70, "y" * 71)), ""), (WORDS, json_lines(*text("x" * 90, "x" * 91)), ""),
    (WORDS, json_lines(*text(*["word"] * 60)), ""), (WORDS, "not json\n" + json_lines(*text("then json")), ""),
]
# How a turn may end: whether somebody has stopped it and why, whether its time was over, its exit code.
ENDS_OF_TURNS = [(None, False, 0), (None, False, 3), (None, False, -15), (None, False, None), (None, True, 0)]
STOPS = [("", False, -15), ("", True, 0), ("paihuo stopped", False, None), ("paihuo stopped", True, 1)]

IDS = [
    ("", "id"), ("no json", "id"), ('{"id": "one"}', "id"), ('{"id": "one"}\n{"id": "two"}', "id"), ('{"id": ""}\n{"id": "two"}', "id"),
    ('{"meta": {"id": 7}}', "meta.id"), ('{\n "meta": {"id": 7.5}\n}', "meta.id"), ('{"id": true}', "id"), ('{"id": ["x"]}', "id"),
    ('noise\r\n{"id": "a b"}\r\n{"id": "2026_a.b:c-d"}', "id"), ('{"id": "%s"}' % ("x" * 200), "id"), ('{"id": "%s"}' % ("x" * 201), "id"),
] + [(json.dumps({"id": value}), "id") for value in ("--yolo", "-c", " x", "../x", "/etc/x", "a\nb", "a\n", "{prompt}", "\u4f60", "\u0665")]

CONTEXT = "c-1"


def turn(state, **more):
    return dict({"state": state, "result": "", "changed": AT}, **more)


OVER = turn("completed", size=4, extract="last-line")
RUNS = turn("working")
BEGINS = {"activity": "processing", "expired": False, "result": "", "settled": False}


def ends(activity, result):
    return {"activity": activity, "result": result, "expired": True, "settled": True}


# The turns of a session that an A2A client has begun, what changes, and the logs that are there.
INBOUND = [
    ([OVER], BEGINS, {"": "one\n"}), ([OVER], BEGINS, {"": "new\n", ".1": "one\n"}), ([OVER], BEGINS, {}),
    ([OVER, OVER], BEGINS, {"": "two\n", ".1": "one\n"}), ([], BEGINS, {"": "one\n"}),
    ([RUNS], ends("done", "fine"), {"": "a\nfine\n"}), ([OVER, RUNS], ends("done", "fine"), {"": "a\nfine\n"}),
    ([RUNS], ends("failed", "FAIL exit 1"), {"": "x"}), ([RUNS], ends("done", "FAIL stopped"), {"": "x"}),
    ([RUNS], ends("failed", "FAIL paihuo stopped"), {}), ([RUNS], ends("done", "FAIL: 0"), {"": "x\nFAIL: 0\n"}),
    ([RUNS], ends("done", "FAIL two"), {"": "RESULT: FAIL two\n"}), ([RUNS], ends("done", "FAIL no"), {}),
    ([RUNS], ends("done", "FAIL no"), {"": "x", ".1": "RESULT: FAIL no"}), ([RUNS], ends("done", None), {"": "x"}),
    ([OVER], ends("done", "fine"), {"": "x"}), ([OVER], {"expired": True, "activity": "done"}, {"": "x"}),
    ([RUNS], {"archived": True}, {"": "x"}),
] + [
    # Of an ACP agent: a turn that has come to its own end is "waiting_for_input".
    ([RUNS], ends(activity, result), {"": "x"}, "acp")
    for activity, result in (("done", "fine"), ("waiting_for_input", "fine"), ("waiting_for_input", "FAIL no"), ("failed", "FAIL no"))
]


# Fields of a body for /start and /send, next to those that are right.
ODD = {
    "target": ["null", "5", '""', '" "', '" cli:x "', '["cli:x"]'],
    "text": ["null", "5", '""', '" "', '["t"]', '"\\ud83d"', '"a \\n"'],
    "report": ["null", "true", "false", "1", "0", "2", "1.0", '"yes"', '" TRUE "', '"no"', '"on"', '""', "[]", "{}", "12345678901234567890"],
    "run": ["null", '""', '" "', '" r "', "5", "true", '["r"]', '"\\u3000"'],
    "folder": ["null", '""', '" "', '" /x "', "5", "[]"],
    "model": ["null", '""', '" "', '"m"', "5", "[]"],
    "effort": ["null", '""', '"high"', "0", "{}"],
}
STARTS = ["{}", '{"text": "t"}', '{"target": "cli:x"}', '{"target": "cli:x", "text": "t", "model": "m", "effort": "e", "more": 1}'] + [
    '{"target": "cli:x", "text": "t", "%s": %s}' % (name, value) for name, values in ODD.items() for value in values
] + [
    '{"target": "cli:x", "text": "t", "report": [], "run": 5}', '{"target": "cli:x", "text": "t", "run": 5, "folder": 5}',
    '{"target": "cli:x", "text": "t", "folder": "", "model": 5}', '{"target": "cli:x", "text": "t", "model": "", "effort": 5}',
    '{"target": "cli:x", "report": []}', '{"target": "", "text": ""}', '{"target": "cli:a/b:c ", "text": "-t", "report": true}',
]
SENDS = [
    '{"sid": "s", "%s": %s}' % (name, value) if name == "text" else '{"sid": "s", "text": "t", "%s": %s}' % (name, value)
    for name in ("text", "model", "effort", "steer") for value in ODD.get(name, ["5"])
] + ["{}", '{"sid": 5, "text": ""}', '{"sid": " s ", "text": "t"}', '{"sid": "s", "text": "", "model": 5}']


COMMON = {name: values for name, values in ODD.items() if name not in ("target", "text")}
COMMON.update(
    text=["null", '""', "5", '" "'], target=["null", '"cli:x"', '""'], wait=["null", "true", "false", '"yes"', '"on"', "2", '""'],
    timeout=["null", '""', "0", "1", "601", '" 7 "', "true", "1.0", '"x"'],
    max_concurrent=["null", '""', "0", "1", "16", "17", '" 7 "', '" "', "true", "4.0", "-1"],
    task_timeout=["null", "0", "1", "86400", "86401", '"60"', "[]"],
)
OWN = {name: values for name, values in ODD.items() if name != "run"}
OWN.update(id=["null", '""', '" a "', "5", '"%s"' % ("x" * 64), '"%s"' % ("x" * 65)], timeout=["null", "0", "1", '""', "86401"])
BATCHES = [
    '{"tasks": %s}' % tasks for tasks in ("null", "[]", "{}", "5", "[5]", "[null]", "[{}]", '[{"target": "cli:x"}]', "[%s]" % ", ".join(["{}"] * 33))
] + [
    '{"tasks": [{"target": "cli:x", "text": "t"}], "%s": %s}' % (name, value) for name, values in COMMON.items() for value in values
] + [
    '{"wait": 1, "tasks": [{"target": "cli:x", "text": "t"}], "timeout": %s}' % value for value in COMMON["timeout"]
] + [
    '{"text": "c", "folder": "/c", "model": "c", "effort": "c", "report": true, "tasks": [{"target": "cli:x", "%s": %s}]}' % (name, value)
    for name, values in OWN.items() for value in values
] + ['{"text": "", "folder": 5, "tasks": [5]}', '{"report": 5, "run": 5, "tasks": [{"target": 5}]}', '{"tasks": [{"target": 5, "id": 5}], "timeout": 0}']
X = {"target": "cli:x", "text": "t"}
# Lists of names, with null for a task that has none, and calls in which more than one thing is wrong.
NAMES = [
    [None] * 32, [None] * 33, ["t2", None, None], [None, "t1", None, "t3", None], ["a", "a"], ["a", None, " a "], ["t1", "T1", None],
    ["\u0661", None, "x" * 64, "x" * 65], ["a", "a", 5], ["a", 5, "a"], ["", "a", "a"],
]
BATCHES += [json.dumps({"tasks": [dict(X, id=name) if name is not None else X for name in names]}) for names in NAMES] + [
    json.dumps(dict(common, tasks=tasks))
    for common, tasks in (
        ({"text": "c", "task_timeout": 9, "report": 1}, [{"target": "a:b"}, dict(X, timeout=5, report=0), dict(X, text=None, timeout=None)]),
        ({"folder": "/c", "model": "c"}, [X, dict(X, folder="/x", effort="e"), dict(X, folder=None, model=None)]),
        ({}, [X, {"target": "cli:x"}]), ({}, [X, {"text": "t"}]), ({}, [X, 5]), ({}, [{"target": 5}, dict(X, id="a"), dict(X, id="a")]),
        ({}, [dict(X, timeout=0), dict(X, id="")]), ({"max_concurrent": 0}, [5]), ({"timeout": 0}, [dict(X, id="a"), dict(X, id="a")]),
        ({"wait": True, "max_concurrent": "16", "run": "r"}, [dict(X, model="m"), dict(X, target=" cli:y ", report="yes")]),
    )
]


def batch_vector(mod, text):
    """What a batch asks for, or with what words it is refused."""
    # As for a tool. In a body, paihuo.py leaves half a character in a task as it is.
    found, refusal = mod._validate_batch_spec(mod.map_strings(json.loads(text), mod.clean_text), 120)
    if refusal:
        return {"json": text, "asked": None, "error": refusal[1]["error"]}
    names = ("target", "text", "folder", "model", "effort", "report")
    tasks = [
        dict({name: spec["body"].get(name) for name in names}, id=spec["id"], limit=spec["timeout"]) for spec in found["specs"]
    ]
    asked = {"run": found["run"], "most": found["max_concurrent"], "timeout": found["timeout"] if found["wait"] else None}
    return {"json": text, "asked": dict(asked, tasks=tasks), "error": None}


def start_vector(mod, text):
    """What becomes of a task, or with what words it is refused."""
    asked = []

    def start(name, words, run, folder):
        asked.append({"name": name, "text": words, "run": run, "folder": folder})
        return 200, {"sid": "s"}

    with mock.patch.object(mod, "start_cli_session", start):
        payload = mod.exec_start(mod.clean_strings(json.loads(text)))[1]
    return {"json": text, "asked": dict(asked[0], ignored=payload.get("ignored")) if asked else None, "error": payload.get("error")}


def send_vector(mod, text):
    asked = []

    def send(sid, words, _options=None):
        asked.append([sid, words])
        return 200, {}

    with mock.patch.object(mod, "acp_send", send):
        payload = mod.exec_send(mod.clean_strings(json.loads(text)))[1]
    return {"json": text, "asked": asked[0] if asked else None, "error": payload.get("error")}


def parsed(mod, config):
    write(mod.CLI_TARGETS_PATH, json.dumps([config]))
    [target] = mod.load_cli_targets()
    return target


def command_vectors(mod):
    rows = []
    for config in COMMANDS:
        target = parsed(mod, config)
        for part in ("new", "resume") if "resume" in target else ("new",):
            for session in (ID, "") if part == "new" else (ID,):
                args = mod.cli_turn_args(target, session, part)
                found = [mod.fill_prompt_args(args, prompt) for prompt in PROMPTS]
                rows.append({"config": config, "later": part == "resume", "session": session, "args": found})
    return rows


def outcome(mod, target, out, err, stopped, late, code):
    job = dict(mod.new_cli_job(target), stopped=stopped is not None, reason=stopped or "")
    write(mod.acp_log_path("cli-x"), out)
    out = mod.read_acp_log("cli-x")
    fields = mod.cli_outcome(job, target, code, out, err, late)
    fields["result"] = mod.conclusion("cli-x", dict(fields, kind="cli"))
    return {"stopped": stopped, "late": late, "code": code, "fields": json.dumps(fields)}


def outcome_vectors(mod):
    rows = []
    for number, (config, out, err) in enumerate(SAID):
        target = parsed(mod, dict(config, timeout=7))
        texts = [joined([said] if isinstance(said, str) else said) for said in (out, err)]
        found = [outcome(mod, target, *texts, *end) for end in ENDS_OF_TURNS + (STOPS if number < 2 else [])]
        rows.append({"config": config, "out": out, "err": err, "ends": found})
    return rows


def inbound_vector(mod, turns, fields, logs, kind="cli"):
    sid = "cli-x"
    for name in ("", ".1", ".2"):
        path = mod.acp_log_path(sid + name)
        if os.path.exists(path):
            os.unlink(path)
        if name in logs:
            write(path, logs[name])
    inbound = {"context": CONTEXT, "turns": json.loads(json.dumps(turns))}
    entry = dict(ENDED, target=kind + ":x", kind=kind, extract="last-line", at=AT, inbound=inbound)
    row = {"entry": json.dumps(entry), "fields": json.dumps(fields), "logs": logs}
    data = {"runs": {}, "sessions": {sid: entry}}
    mod.save_registry(data)
    if fields.get("activity") == "processing":
        mod.keep_a2a_log(sid)
    mod.change_entry(data, sid, fields)
    names = [name for name in ("", ".1", ".2") if os.path.exists(mod.acp_log_path(sid + name))]
    return dict(row, after=json.dumps(entry), left=names)


def main():
    with installation() as (mod, _folder, _said), mock.patch.object(mod, "datetime", fixed_time()):
        found = {
            "now": NOW,
            "limits": {
                name: getattr(mod, name)
                for name in ("CLI_MAX_CONCURRENT", "CLI_STOP_WAIT_SEC", "CLI_TURN_HARD_SEC", "FOLDER_MAX_CHARS")
            },
            "words": {name: getattr(mod, name) for name in ("REPORT_SUFFIX", "SESSION_STAYS", "RUNS_ON", "NO_FOLDER")},
            "suffixes": [["a" + end, mod.add_report_suffix("a" + end)] for end in ENDS + ["", " \t", "\u200b"]],
            "prompts": PROMPTS,
            "commands": command_vectors(mod),
            "outcomes": outcome_vectors(mod),
            "ids": [{"text": said, "path": path, "id": mod.cli_session_id(said, path)} for said, path in IDS],
            "inbound": [inbound_vector(mod, *row) for row in INBOUND],
            "starts": [start_vector(mod, text) for text in STARTS],
            "batches": [batch_vector(mod, text) for text in BATCHES],
            "sends": [send_vector(mod, text) for text in SENDS],
        }
    sys.stdout.write(json.dumps(found, indent=1) + "\n")


if __name__ == "__main__":
    main()
