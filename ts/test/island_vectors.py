"""Prints what paihuo.py makes of what the command of Vibe Island says, as JSON.

The modules core/island*.ts have to do the same: ts/test/island.test.ts compares. No command is
started and nobody looks which programs run: both are stand-ins here. After a change to one of
these functions in paihuo.py, write the file again:

    python3 ts/test/island_vectors.py > ts/test/island_vectors.json
"""

import concurrent.futures
import http.client
import json
import os
import re
import sys
import tempfile
import threading
from unittest import mock

from core_vectors import AT, fixed_time, installation, load_here, read, write
from vectors import FAMILY, short

HOME = "/nonexistent/home"
SIDE_BY_SIDE = 16  # Most of the time they wait.
LONG_BODY = 700  # Characters. Of a longer answer only the length and a hash are kept.
APP = "/Applications/Vibe Island.app/Contents/MacOS/"
OPEN = "/sbin/launchd\n%sVibe Island\n/usr/bin/ssh-agent\n" % APP
CLOSED = "/sbin/launchd\n/Applications/Notes.app/Contents/MacOS/Notes\n"
KNOWN = {"open": OPEN, "closed": CLOSED, "unknown": ""}  # What is running, in one word.
PROGRAMS = [
    "", " \n", OPEN, CLOSED, APP + "Vibe Island", APP + "VibeIsland", APP + "island", APP + "island  \n", APP, APP + "a/b",
    "/Users/a b/Apps/Vibe Island.app/Contents/MacOS/Vibe Island\n", "/Users/a/.vibe-island/bin/island\n",
    "/Applications/Vibe Island.app/Contents/Helpers/helper\n", "/Applications/My Vibe Island.app/Contents/MacOS/My Vibe Island\n",
    "vim /Applications/Vibe Island.app\n", APP + "island\n" + APP + "Vibe Island\n", APP + "islander\n",
]

SID = "0f1e2d3c-4b5a-4978-8a6b-9c0d1e2f3a4b"
OTHER = "0f1e2d99-0000-4978-8a6b-9c0d1e2f3a4b"
OVER = {"activity": "done", "result": "fine", "expired": True, "settled": True}
REGISTRY = {
    "runs": {"r": [{"sid": SID, "at": AT}, {"sid": "cli-1", "at": AT}], "short": ["0f1e2d3c"], "gone": [{"sid": "isl-gone", "at": AT}]},
    "sessions": {
        SID: {"target": "claude", "run": "r", "at": AT},
        "cli-1": dict(OVER, target="cli:x", kind="cli", run="r", at=AT, duration_sec=2.5, process_exit_code=0),
        "acp-1": dict(OVER, target="acp:x", kind="acp", run=None, at="2026-12-24T03:00:00Z", attention="permission"),
        "": {"target": "claude", "run": None, "at": AT},
        "isl-text": "just text",
        "acp-far": {"target": "claude", "run": None, "at": AT},
    },
}
ROW = {
    "sid": SID, "agent": {"name": "claude", "more": 1}, "activity": "processing", "attention": "permission", "project": "site",
    "preview": {"user": "\u6d3b" * 90, "agent": "x"}, "createdAt": "2026-12-24T02:00:00.5Z", "folder": "/secret",
}
ODD_ROWS = [
    {}, {"sid": None, "agent": 5, "preview": 5}, {"sid": 5, "agent": {"name": 5}, "preview": {"user": 5}}, {"sid": "isl-text", "agent": "codex", "preview": "said"},
    {"sid": "cli-1", "activity": ["x"], "attention": [], "preview": {"user": None}, "createdAt": 1798000000}, {"sid": "", "preview": {"user": {"a": [1.0, "x", True, None]}}},
    {"sid": "x", "attention": " ", "createdAt": 1798113845678, "preview": ["x"], "duration_sec": 5, "process_exit_code": 1}, {"sid": "x", "attention": {"kind": "question"}, "createdAt": "soon"},
    {"sid": "y", "attention": 0, "createdAt": True, "project": FAMILY}, {"sid": "z", "attention": ["a"], "createdAt": "2026-12-24T03:00:00Z", "preview": {"user": "\U0001f600" * 81}},
]
TARGETS = {
    "v": 2, "more": 1, "folders": [{"id": "f", "name": None, "hint": "h", "path": "/secret"}, 5, {"path": "/secret"}, {}],
    "targets": [
        {"id": "auto-claude", "label": "Claude", "agent": "claude", "agentKey": "k", "folder": "f", "secret": 1},
        {"models": {"models": [{"id": "m", "label": "M", "x": 1}, 5, {}, {"id": None}], "efforts": "x"}, "controls": {"model": {"choices": [{"id": "no"}]}}},
        {"id": 5, "controls": {"model": {"choices": [{"label": "L"}]}, "effort": {"choices": None}}, "models": {"other": 1}},
        {"controls": {"model": 5, "effort": {"choices": [{"id": "high"}]}}, "models": []}, {"controls": [], "models": {"efforts": []}},
    ],
}


def text(value):
    return json.dumps(value, ensure_ascii=False)


def good(value, code=0, stderr=""):
    return [code, value if isinstance(value, str) else text(value), stderr, False]


LATE = [124, '{"sessions": [], "targets": [', "island timed out after 60s", True]
FAILS = [1, "", "no app\n", False]
LISTS = ("GET /targets", "GET /sessions", "GET /pending", "GET /health")
LISTED = [
    good({"v": 1, "sessions": [ROW, {"sid": OTHER}], "targets": [{"id": "claude"}]}), good([ROW]), good({"sessions": ODD_ROWS}), good(TARGETS),
    good({"sessions": [], "targets": [], "folders": 5, "v": None}, stderr="a warning"), good({"sessions": [ROW], "targets": [{"id": "claude"}]}, code=3, stderr="half"),
    FAILS, good(""), good(" \n"), good("no app\n"), good("no app\n", stderr="helper v3"), good("x" * 7000), good("5"), good("null"), good("{}"), good('"x"'),
    good({"sessions": {}, "targets": {}}), good({"sessions": [5], "targets": [5]}), good({"sessions": [{"sid": ["x"]}], "targets": ["x"]}), good({"sessions": [{"sid": {}}]}),
    good('{"sessions": [{"sid": "nan", "createdAt": 1, "createdAt": "2026-12-24T09:00:00+08:00"}], "targets": [{"id": 1, "id": 12345678901234567890}]}'),
    good("\ufeff{}"), good("{} {}"), LATE, [127, "", "[Errno 13] Permission denied: '/x'", False], [-9, "", "", False],
]
STARTED = [
    good({"sid": SID}), good({"sid": "isl-new", "x": "y" * 9000}, stderr="z" * 6001), good({"sid": " ", "sessionId": 5, "id": " isl-id "}), good({"session": {"id": "a"}, "result": {"sid": "b"}, "sid": 5}),
    good({"started": {"sessionId": "isl-started"}}), good({"session": ["x"], "result": "x"}), good([{"sid": "isl-list"}]), good('Started.\n{"sid" : "isl-text-1"} "sid": "no"'), good('"sid":""'),
    good({"sid": "isl-text"}), good({"sid": ""}), good(""), good("fine"), good({"sid": "isl-fails"}, code=2, stderr="no"), good({"sid": "isl-\u6d3b"}), good('{"sid": "isl-\\ud83d-1"}'), FAILS, LATE,
]
START_ASKS = [
    {"target": " claude ", "text": "do it", "run": " new "}, {"target": "claude", "text": " x \n", "report": True, "folder": "relative", "model": "m", "effort": "high"},
    {"target": "echo:none", "text": "x", "report": "no"}, {"target": "tokyo/claude", "text": "x"},
]
ITEMS = [{"text": "one\nRESULT: first", "role": "user"}, {"summary": "RESULT:second ", "text": 5}, "RESULT: no", {"text": "  RESULT: third\u2028x RESULT: no"}, {"other": "RESULT: no"}, {"text": " "}]
SHOWN = [
    good({"sid": SID, "items": ITEMS, "v": 1}), good({"sid": SID, "items": ITEMS, "markdown": "# x\n\tRESULT:  last  \nmore"}), good({"items": ITEMS[:1], "markdown": " "}), good({"items": "x", "markdown": 5}),
    good({"items": [{"summary": "RESULT: in the summary"}, {"text": "later"}]}), good({"items": []}, stderr="old data"), good([1, 2, 3]), good("[" + "1, " * 3000 + "1]"), good("not json"), good("not json", stderr="why"), good("", code=3), good({"items": ITEMS}, code=3, stderr="half"),
    good({"sid": SID, "items": [{"text": "row %03d " % n + "y" * 90, "n": n} for n in range(200)]}), good({"sid": SID, "items": [{"text": "w" * 9000, "role": "x" * 7000, "n": 1.0}, "a" * 20]}),
    good({"sid": SID, "items": [{"text": "\U0001f600" * 9000, "images": ["x" * 100]}]}), good({"sid": SID, "items": ["q" * 9000]}), good({"sid": SID, "items": [["x" * 9000]]}), good({"sid": SID, "items": [{"images": ["x" * 9000]}]}),
    good({"sid": SID, "markdown": "m" * 7000 + "end", "items": ITEMS, "v": 1}), good({"markdown": "\u6d3b" * 7000 + "end", "v": 1}), good({"sid": SID, "other": "o" * 9000, "items": ITEMS}), good({"other": "o" * 9000}),
    good({"items": 5, "other": "o" * 9000, "markdown": "m"}), good({"sid": "s" * 7000}), good({"sid": SID, "truncated": False, "items": [{"text": "t" * 2000}] * 9, "markdown": "m" * 5000}), LATE, FAILS,
]
PAGES = ("", "&limit=2", "&limit=1&offset=1", "&limit=5&offset=3", "&offset=2", "&limit=0", "&limit=400&offset=300", "&extract=result", "&extract=all")


def session(activity, **more):
    return dict(ROW, activity=activity, **more)


WAITED = [
    good({"sessions": [session("done"), {"sid": OTHER, "activity": "failed"}]}), good([session("waiting_for_input", attention="", duration_sec=3, process_exit_code=1.5), 5, {"sid": 5}]),
    good({"sessions": [{"sid": SID, "activity": "failed"}, {"sid": SID, "activity": "done", "attention": ["x"]}]}), good({"sessions": [session("processing")]}), good({"sessions": [session(None, attention=None)]}),
    good([]), good("{}"), good("nonsense"), good("why", code=2), good({"sessions": [session("done")]}, code=3), FAILS, LATE,
]
WAITS = (
    "sid=" + SID, "sid=0f1e2d3c", "sid=0f1e2d", "sid=0f1e", "sid=isl-gone", "sids=%s,cli-1,0f1e2d99,acp-none" % SID, "summary=0&sids=0f1e2d3c,%s" % SID,
    "run=r", "run=r&summary=1", "run=short", "run=short&summary=yes", "run=gone",
)
OTHERS = [
    "GET /usage", "GET /tasks", "GET /tasks?pending=yes", "GET /earlier", "GET /earlier?limit=7", "GET /earlier?limit=99", "GET /inbox", "GET /inbox?limit=007", "GET /inbox?limit=" + "9" * 40,
    "GET /find?q=+a%20b+", "GET /find?q=x&timeout=1", "GET /find?q=x&timeout=90", "GET /find?q=x&timeout=9999",
]
OTHERS += ["POST /%s %s" % (name, text({"sid": " %s " % SID})) for name in ("stop", "archive", "resume", "restart")]
OTHERS += ["POST /send " + text(dict({"sid": SID, "text": "more"}, **more)) for more in ({}, {"steer": True, "model": "m", "effort": "e"}, {"steer": " YES "}, {"steer": 1.0}, {"steer": "on"}, {"steer": [1]})]
OTHER_SAID = [good({"fine": 1}), good("x" * 6000), good("\U0001f600" * 6001, stderr="y" * 6000), good("half", code=1, stderr="no app"), LATE]


class Asked(object):
    """A paihuo.py of its own, with a command of Vibe Island that says what it is told to say."""

    def __init__(self, folder):
        self.mod = mod = load_here(folder)
        self.asked, self.said, self.app = [], None, "unknown"
        mod.ISLAND = os.path.join(folder, "island")
        write(mod.ISLAND, "")
        mod.running_programs = lambda: KNOWN[self.app]
        mod.run_island = self.run
        mod.datetime = fixed_time()
        mod.FANOUT_FETCH_SEC = 0

    def run(self, args, timeout=60, **_options):
        self.asked.append([args, timeout])
        code, stdout, stderr, late = self.said
        return code, stdout, self.mod.clip(stderr), late

    def request(self, port, question):
        method, _, rest = question.partition(" ")
        path, _, body = rest.partition(" ")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            conn.request(method, path, body=body.encode("utf-8") or None, headers={"Authorization": "Bearer " + self.mod.API_KEY})
            answer = conn.getresponse()
            return answer.status, answer.read().decode("utf-8")
        finally:
            conn.close()

    def answer(self, port, question, said, app):
        """The status and the body, what the command was asked for, and registry.json if that has changed."""
        write(self.mod.REGISTRY_PATH, json.dumps(REGISTRY))
        self.mod.ISLAND_HEALTH = (float("-inf"), None)
        self.said, self.app = said, app
        del self.asked[:]
        status, body = self.request(port, question)
        found = {"said": SAID.index(said), "app": app, "status": status, "body": body if len(body) <= LONG_BODY else short(body)}
        after = json.loads(read(self.mod.REGISTRY_PATH))
        if after != REGISTRY:
            found["after"] = json.dumps(after, ensure_ascii=False)
        return found, [list(call) for call in self.asked]

    def answers(self, question, cases):
        """All answers to one question. How often the command is asked depends on them, but not for what."""
        server = self.mod.Server(("127.0.0.1", 0), self.mod.Handler)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        try:
            both = [self.answer(server.server_address[1], question, *case) for case in cases]
        finally:
            server.shutdown()
            server.server_close()
        asked = []
        for _found, calls in both:
            asked += [call for call in calls if call not in asked]
        return {"ask": question, "asked": asked, "answers": [found for found, _calls in both]}


def in_parts(cases):
    """Some waits take a second. So they do that at the same time, each part with another server."""
    return [cases[at : at + 5] for at in range(0, len(cases), 5)]


TROUBLE = [(FAILS, "closed"), (LATE, "closed")]
WHOLE = [124, text({"sessions": [ROW], "targets": [{"id": "claude"}]}), "late", True]  # Nobody can know that nothing is missing.
CASES = [
    (question, [(said, "unknown") for said in LISTED] + TROUBLE + [(WHOLE, "closed"), (good("no app\n"), "closed"), (good(""), "closed"), (FAILS, "open")])
    for question in LISTS
]
CASES += [("POST /start " + text(START_ASKS[0]), [(said, "closed") for said in STARTED])]
CASES += [("POST /start " + text(body), [(STARTED[0], "unknown")]) for body in START_ASKS[1:]]
CASES += [("GET /show?sid=%s%s" % (SID, page), [(said, "unknown") for said in SHOWN] + TROUBLE) for page in PAGES]
for wait in WAITS:
    CASES += [("GET /wait?timeout=1&" + wait, some) for some in in_parts([(said, "unknown") for said in WAITED] + TROUBLE)]
CASES += [("GET /wait?sid=" + SID, [(good("nonsense", stderr="helper"), "unknown")])]
CASES += [(question, [(OTHER_SAID[0], "unknown")]) for question in OTHERS]
CASES += [
    (question, [(said, app) for said in OTHER_SAID for app in ("unknown", "closed")])
    for question in ("GET /usage", "GET /find?q=x&timeout=90", "POST /send " + text({"sid": SID, "text": "x"}))
]
SAID = []
for _question, cases in CASES:
    SAID += [said for said, _app in cases if said not in SAID]


def packed(said):
    """The same with [text, how often] for what comes many times in a row."""
    code, stdout, stderr, late = said
    pieces = re.split(r"((.)\2{49,})", stdout, flags=re.S)  # Text, a run and its character, text, ...
    parts = [part for at in range(0, len(pieces), 3) for part in (pieces[at], pieces[at + 1 : at + 2] and [pieces[at + 2], len(pieces[at + 1])]) if part]
    return [code, parts, stderr[:6000], late]  # No more of it is kept.


def answer_vectors(folder):
    mine = threading.local()  # To load paihuo.py takes longer than to answer.

    def begin():
        mine.paihuo = Asked(tempfile.mkdtemp(dir=folder))

    with mock.patch.dict(os.environ, HOME=HOME, PAIHUO_EXPERIMENTAL="0"), concurrent.futures.ThreadPoolExecutor(SIDE_BY_SIDE, initializer=begin) as pool:
        return list(pool.map(lambda case: mine.paihuo.answers(*case), CASES))


def closed_vectors(mod, folder):
    mod.ISLAND = os.path.join(folder, "island")
    write(mod.ISLAND, "")

    def fields(programs):
        mod.running_programs = lambda: programs
        return mod.island_closed()

    return [{"programs": programs, "fields": fields(programs)} for programs in PROGRAMS]


def main():
    with installation() as (mod, folder, _said):
        found = {"registry": json.dumps(REGISTRY), "said": [packed(said) for said in SAID], "programs": closed_vectors(mod, folder), "cases": answer_vectors(folder)}
    sys.stdout.write(json.dumps(found, indent=1) + "\n")


if __name__ == "__main__":
    main()
