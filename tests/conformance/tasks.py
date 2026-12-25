"""The checks that send short messages to the target named with --target."""

import json
import re
import time
from urllib.parse import quote

from .client import (
    AGAIN,
    BODY_MAX,
    HELLO,
    NO_SLOT,
    STOP_SEC,
    TEXT,
    Skip,
    brief,
    busy,
    check,
    every,
    is_text,
    must,
    rows_of,
)

OVER = ("waiting_for_input", "done", "failed")
RESULT = re.compile(r"\s*RESULT:\s*(.*)")
STDOUT_MAX = 6000
PAGE = 20
SHORT = 16  # So many characters of a sid belong to no other session.
TOO_SHORT = 5
PREVIEW_MAX = 80
COMPARED = 300  # A long conclusion or line may be cut.
HELD_SEC = 2  # So much later than its turn began, /start may answer on a busy computer.
MESSAGE = {"messageId": "conformance", "role": "ROLE_USER", "parts": [{"text": TEXT}]}


# One session through HTTP


def start_refused(v, *cases):
    """Ends with the first one that is wrong: it may have started a task."""
    for body, status in cases:
        answer = v.start(**body)
        right = answer.refuses(status) and "sid" not in answer.json
        must(right, "%s: %s" % (body, answer))
    return "that, %d of %d times" % (len(cases), len(cases))


@check("2.2", "start-fields", "400 and no sid for an empty text or a list in its place", True)
def start_fields(v):
    lists = [({name: []}, 400) for name in ("text", "report", "run", "model")]
    return start_refused(v, ({"text": ""}, 400), *lists)


@check("2.2", "start-folder", "400 for a relative folder, 403 for /", True)
def start_folder(v):
    if v.kind not in ("acp", "cli"):
        raise Skip("whether the target uses folder is not known")
    return start_refused(v, ({"folder": "relative/" + v.nobody}, 400), ({"folder": "/"}, 403))


@check("2.2", "start", "200 with a sid and the run; <node>/<sid> and `node` for a peer", True)
def start(v):
    answer = v.start(run=v.run, report=True, **v.unused)
    v.found["start-over"] = time.monotonic()
    busy(answer)
    sid = answer.field("sid")
    right = answer.status == 200 and is_text(sid) and answer.field("run") == v.run
    if v.node:
        right = right and sid.startswith(v.node + "/") and answer.field("node") == v.node
    must(right, answer)
    v.found["start"] = answer
    return "sid " + sid


@check("2.2", "start-ignored", "`ignored` names model or, if the target uses that, nothing", True)
def start_ignored(v):
    if not v.unused:
        raise Skip("no model was given: the target may use it")
    ignored = v.earlier("start").field("ignored")
    must(ignored in (None, ["model"]), "ignored %s" % ignored)
    v.found["ignored"] = ignored
    return "ignored %s" % ignored


def sid_of(v):
    return v.earlier("start").field("sid")


@check("2.3", "wait-running", "timed_out true after a second; /start has not waited, either", True)
def wait_running(v):
    answer = v.wait(sid_of(v), 1)
    if answer.field("activity") in OVER and answer.field("timed_out") is False:
        since = time.monotonic() - v.found["start-over"]
        took = answer.field("duration_sec") or 0
        came = "a turn of %s seconds, over %.1f seconds after the answer to /start" % (took, since)
        must(took < since + HELD_SEC, came)
        raise Skip(came)
    right = answer.status == 200 and answer.field("timed_out") is True
    right = right and answer.field("activity") not in OVER
    must(right and answer.field("process_exit_code") is None, answer)
    v.found["wait-running"] = time.monotonic()
    return str(answer)


@check("7", "send-running", "409 for a message during a turn; 400 or 410 if it takes no more", True)
def send_running(v):
    since = v.earlier("wait-running")
    if not v.kind:
        raise Skip("Vibe Island may take a message during a turn")
    answer = v.post("/send", sid=sid_of(v), text=TEXT)
    if answer.status == 200:
        now = v.wait(sid_of(v), 1)
        newer = (now.field("duration_sec") or 0) <= time.monotonic() - since
        if newer or now.field("activity") in OVER:
            raise Skip("the turn was over before the message came")
    return must(answer.refuses(400, 409, 410), answer)


def is_wait(answer, sid):
    """Whether this is an answer to /wait, or a row of a run, for a turn that is over."""
    data = answer if isinstance(answer, dict) else {}
    spent, code = data.get("duration_sec", ""), data.get("process_exit_code", "")
    right = data.get("sid") == sid and data.get("activity") in OVER
    right = right and (spent is None or type(spent) in (int, float) and round(spent, 1) == spent)
    right = right and (code is None or type(code) is int)
    return right and data.get("attention", "set") not in (None, "")


@check("2.3", "wait", "sid, activity, timed_out, duration_sec, process_exit_code", True)
def wait(v):
    answer = v.turn(sid_of(v))
    right = answer.status == 200 and answer.field("timed_out") is False
    must(right and is_wait(answer.json, sid_of(v)), answer)
    v.found["wait"] = answer
    return str(answer)


@check("2.3", "wait-run", "for a run, `run`, `timed_out` and `sessions` without `status`", True)
def wait_run(v):
    v.earlier("wait")
    answer = v.get("/wait", run=v.run, timeout=5)
    rows = answer.field("sessions")
    right = answer.field("run") == v.run and answer.field("timed_out") is False
    right = right and isinstance(rows, list) and [is_wait(row, sid_of(v)) for row in rows] == [True]
    return must(right and "counts" not in answer.json and "status" not in rows[0], answer)


@check("2.3", "wait-timeout", "400 for a timeout of 0 or x; more than 600 is taken", True)
def wait_timeout(v):
    v.earlier("wait")
    rows = []
    for value, status in ((0, 400), ("x", 400), (100000, 200)):
        answer = v.get("/wait", sid=sid_of(v), timeout=value)
        rows.append((value, answer, answer.status == status))
    return every(rows)


@check("2", "wait-tool", "the tool gives the same as GET /wait", True)
def wait_tool(v):
    before = v.earlier("wait").json
    failed, data = v.tool("wait", {"sid": sid_of(v)})
    # The agent may have ended meanwhile: then /wait says something else now, too.
    right = data == before or data == v.wait(sid_of(v), 5).json
    return must(not failed and right, "isError %s, %s" % (failed, data))


@check("2.4", "show", "JSON text in stdout: sid, markdown, items; next to it the two numbers", True)
def show(v):
    v.earlier("wait")
    answer = v.get("/show", sid=sid_of(v))
    page, numbers = answer.inner(), ("duration_sec", "process_exit_code")
    right = answer.status == 200 and page.get("sid") == sid_of(v)
    right = right and isinstance(page.get("items"), list) and all(n in answer.json for n in numbers)
    if v.kind:  # What the items of Vibe Island hold is up to it.
        right = right and all(isinstance(item.get("text"), str) for item in page["items"])
        right = right and isinstance(page.get("markdown"), str)
    must(right, answer)
    v.found["show"] = page
    return str(answer)


@check("2", "short-sid", "the first 16 characters of the sid do as well; 5 are 404", True)
def short_sid(v):
    v.earlier("show")
    sid, begin = sid_of(v), v.node + "/" if v.node else ""
    name = sid[len(begin) :]
    if not v.kind or len(name) <= SHORT:
        raise Skip("whether this sid can be cut is not known")
    short = begin + name[:SHORT]
    waited, shown = v.get("/wait", sid=short, timeout=5), v.get("/show", sid=short)
    several = v.get("/wait", sids=short, timeout=5)
    [row] = several.field("sessions") or [{}]
    rows = [("/wait", waited, waited.status == 200 and waited.field("sid") == sid)]
    rows.append(("/show", shown, shown.status == 200 and shown.inner().get("sid") == sid))
    rows.append(("sids", several, row.get("activity") in OVER))
    if "-" in name[:TOO_SHORT]:  # Another one may be of Vibe Island.
        few = v.get("/wait", sid=begin + name[:TOO_SHORT], timeout=5)
        rows.append(("%d characters" % TOO_SHORT, few, few.refuses(404)))
    return every(rows)


@check("2.4", "show-pages", "limit=0 is empty; offset counts from the newest item", True)
def show_pages(v):
    page = v.earlier("show")
    items = page["items"]
    cases = [({"limit": 0}, []), ({"limit": 1}, items[-1:]), ({"offset": 100000}, [])]
    if len(items) > 1:
        cases.append(({"offset": 1, "limit": 1}, items[-2:-1]))
    rows = []
    for query, due in cases:
        answer = v.get("/show", sid=sid_of(v), **query)
        rows.append((query, answer, answer.inner().get("items") == due))
    return every(rows)


@check(
    "3", "show-size", "at most 6000 characters in stdout, and JSON; 20 items without limit", True
)
def show_size(v):
    page, answer = v.earlier("show"), v.get("/show", sid=sid_of(v), limit=1000)
    size = len(answer.field("stdout") or "")
    came = "%d characters, %d items without limit" % (size, len(page["items"]))
    right = answer.inner().get("sid") == sid_of(v) and size <= STDOUT_MAX
    return must(right and (not v.kind or len(page["items"]) <= PAGE), came)


@check("2.4", "show-parameters", "400 for limit=-1, limit=x, offset=-1 and extract=all", True)
def show_parameters(v):
    v.earlier("wait")
    rows = []
    for name, value in (("limit", -1), ("limit", "x"), ("offset", -1), ("extract", "all")):
        answer = v.get("/show", sid=sid_of(v), **{name: value})
        rows.append(("%s=%s" % (name, value), answer, answer.refuses(400)))
    return every(rows)


@check("2", "show-tool", "the tool gives sid, items and the two numbers in one object", True)
def show_tool(v):
    v.earlier("show")
    failed, data = v.tool("show", {"sid": sid_of(v)})
    names = ("sid", "items", "duration_sec", "process_exit_code")
    right = all(name in data for name in names) and "stdout" not in data
    return must(right and not failed, "isError %s, %s" % (failed, brief(data)))


def is_result(data):
    found, result = data.get("found"), data.get("result")
    right = isinstance(found, bool) and isinstance(result, str) and (found or result == "")
    return right and "duration_sec" in data and "process_exit_code" in data


@check("2.4", "show-result", "extract=result gives found, result and the two numbers", True)
def show_result(v):
    v.earlier("wait")
    answer = v.get("/show", extract="result", sid=sid_of(v))
    must(answer.status == 200 and is_result(answer.json), answer)
    failed, data = v.tool("show", {"sid": sid_of(v), "extract": "result"})
    must(not failed and is_result(data), "the tool: isError %s, %s" % (failed, brief(data)))
    v.found["show-result"] = answer
    return str(answer)


def output(page):
    """All that /show gives of the output: its lines, and then `markdown`."""
    texts = [item.get("text") for item in page["items"] if isinstance(item, dict)]
    return "\n".join(text for text in texts + [page.get("markdown")] if isinstance(text, str))


def conclusions(page):
    lines = output(page).splitlines()
    return [found.group(1).strip() for found in map(RESULT.match, lines) if found]


def conclusion_fits(v, result):
    """Whether a conclusion follows from the output that was shown."""
    page = v.earlier("show")
    said = conclusions(page)
    if v.earlier("wait").field("activity") == "failed":
        return result.startswith("FAIL")
    if said:
        return result[:COMPARED] == said[-1][:COMPARED]
    if v.kind == "cli":  # Its config says what counts: the last line, for example.
        return result != ""
    if page.get("markdown_truncated"):
        raise Skip("the output is too long to know whether it has a RESULT: line")
    return result == "" or result.startswith("FAIL ")


@check("3", "result-line", "the text after the last RESULT: line; FAIL if the turn failed", True)
def result_line(v):
    answer = v.earlier("show-result")
    result = answer.field("result")
    found = answer.field("found") is True or result == ""
    must(found and conclusion_fits(v, result), answer)
    failed = v.earlier("wait").field("activity") == "failed"
    if len(set(conclusions(v.earlier("show")))) == 1 and not failed:
        raise Skip("it fits, but the output has no other RESULT: line: %s" % answer)
    return str(answer)


def shows_output(row, page):
    """Whether a row holds more of the output than its conclusion and a preview."""
    rest = json.dumps({name: value for name, value in row.items() if name != "result"})
    start = output(page)[: PREVIEW_MAX + 1]
    return len(start) > PREVIEW_MAX and json.dumps(start)[1:-1] in rest


@check(
    "3", "session-row", "a row in /sessions: the conclusion and a short preview, no output", True
)
def session_row(v):
    v.earlier("wait")
    rows = [r for r in rows_of(v.get("/sessions"), "sessions", "sid") if r["sid"] == sid_of(v)]
    must(len(rows) == 1, "%d rows with this sid" % len(rows))
    [row], came = rows, brief(rows[0])
    preview = row.get("preview")
    right = isinstance(preview, dict) and list(preview) == ["user"]
    right = right and isinstance(preview["user"], str) and len(preview["user"]) <= PREVIEW_MAX
    must(right and row.get("activity") in OVER, came)
    must(not shows_output(row, v.earlier("show")), "too much of the output in " + came)
    result = row.get("result")
    right = isinstance(result, str) and conclusion_fits(v, result) if v.kind else result is None
    return must(right, came)


@check("6", "send", "200 and another turn in the session; 400 or 410 if it cannot go on", True)
def send(v):
    before, page = v.earlier("wait").json, v.earlier("show")
    answer = v.post("/send", sid=sid_of(v), text=AGAIN)
    busy(answer)
    if answer.refuses(400, 410):
        return str(answer)
    must(answer.status == 200 and not answer.field("error"), answer)
    end = v.turn(sid_of(v))
    must(end.status == 200 and is_wait(end.json, sid_of(v)), end)
    if end.json == before and v.get("/show", sid=sid_of(v)).inner() == page:
        must(HELLO not in output(page), "200, but the output is still that of the first message")
        raise Skip("the same output and duration as before: this may be no other turn")
    return str(end)


@check("6", "stop", "200, a note if the conversation stays, and the turn is over", True)
def stop(v):
    if not v.kind:
        raise Skip("Vibe Island itself stops its sessions")
    v.earlier("wait")
    answer = v.post("/stop", sid=sid_of(v))
    must(answer.status == 200 and is_text(answer.field("note") or "none"), answer)
    end = v.wait(sid_of(v), 5)
    return must(end.field("activity") in ("done", "failed"), end)


@check("6", "archive", "gone from /sessions, and /send is 410 or 400; /show still has it", True)
def archive(v):
    if not v.kind:
        raise Skip("Vibe Island itself archives its sessions")
    v.earlier("wait")
    sid = sid_of(v)
    answer = v.post("/archive", sid=sid)
    listed = [r["sid"] for r in rows_of(v.get("/sessions"), "sessions", "sid")]
    page, more = v.get("/show", sid=sid), v.post("/send", sid=sid, text=TEXT)
    rows = [("/archive", answer, answer.status == 200), ("/show", page, page.inner() != {})]
    rows.append(("/sessions", "still lists it", sid not in listed))
    came = every(rows + [("/send", more, more.refuses(400, 410))])
    v.found["archive"] = answer
    return came


@check("6", "open", "400 if it is no cli: session, 400 or 410 for an archived one", True)
def open_refused(v):
    """Not before /archive: if the target has `open`, an app would come up."""
    sid, right = sid_of(v), (400,)
    if v.kind == "cli":
        v.earlier("archive")
        right += (410,)
    if v.node:  # It may be too old to know the route.
        right += (404,)
    answer = v.post("/open", sid=sid)
    return must(answer.refuses(*right), answer)


@check("2", "start-tool", "start works as a tool too", True)
def start_tool(v):
    v.earlier("start")
    given = {"target": v.target, "text": TEXT, "report": True}
    failed, data = v.tool("start", given)
    if failed and NO_SLOT in str(data.get("error")):
        raise Skip("no task can be started now: %s" % data["error"])
    must(not failed and is_text(data.get("sid")), "isError %s, %s" % (failed, brief(data)))
    v.keep(data["sid"])
    v.found["start-tool"] = data["sid"]
    return "sid " + data["sid"]


@check("6", "stop-running", "a turn that still runs is over long before its time", True)
def stop_running(v):
    sid, usual = v.earlier("start-tool"), v.earlier("wait").field("duration_sec")
    if not v.kind:
        raise Skip("Vibe Island itself stops its sessions")
    if "wait-running" not in v.found or usual is None:
        raise Skip("a turn is over too soon to be stopped")
    answer = v.post("/stop", sid=sid)
    must(answer.status == 200, answer)
    end = v.wait(sid, 1)
    if end.field("timed_out") is True:
        end = v.wait(sid, STOP_SEC)
        took = end.field("duration_sec") or 0
        must(took < usual - 1, "%s, after %s seconds without /stop" % (end, usual))
    return must(end.field("activity") in ("done", "failed"), end)


@check("2", "end-tools", "wait and archive work as tools too", True)
def end_tools(v):
    sid = v.earlier("start-tool")
    must(v.turn(sid).status == 200, "no end of the turn")
    waited, end = v.tool("wait", {"sid": sid, "timeout": 5})
    must(not waited and is_wait(end, sid), "wait: isError %s, %s" % (waited, brief(end)))
    left, said = v.tool("archive", {"sid": sid})
    return must(not left, "archive: isError %s, %s" % (left, brief(said)))


# 6. The A2A server


def a2a_path(v):
    if v.node or v.kind not in ("acp", "cli"):
        raise Skip("only acp: and cli: targets of this machine are there for A2A")
    return "/a2a/%s/" % quote(v.target, safe=":")


def a2a(v, method, version="1.0", limit=None, **params):
    headers = {"A2A-Version": version}  # A2A demands it of a client.
    return v.rpc(method, params, path=a2a_path(v), limit=limit, headers=headers)


@check("6", "a2a-card", "an Agent Card for A2A 1.0 and 0.3, without a key", True)
def a2a_card(v):
    rows = []
    for name in ("agent-card.json", "agent.json"):
        answer = v.ask("GET", a2a_path(v) + ".well-known/" + name, key="")
        ways = answer.field("supportedInterfaces")
        ways = {way.get("protocolVersion") for way in ways} if isinstance(ways, list) else set()
        rows.append((name, answer, answer.status == 200 and ways >= {"1.0", "0.3"}))
    return every(rows)


def a2a_sent(v, message):
    """The answer to a message. Its session is archived at the end."""
    try:
        answer = a2a(v, "SendMessage", limit=v.limit + 10, message=message)
    except TimeoutError as exc:
        raise Skip(str(exc)) from None
    if answer.field("error", "code") == -32603:
        raise Skip("the target takes no task now: %s" % answer)
    v.keep(answer.field("result", "task", "metadata", "paihuo", "sid"))
    return answer


@check(
    "6", "a2a-task", "SendMessage gives a task that is over, GetTask and ListTasks know it", True
)
def a2a_task(v):
    a2a_path(v)
    v.earlier("wait")  # Else this may take for ever: it is over when the task is.
    answer = a2a_sent(v, MESSAGE)
    task = answer.field("result", "task") or {}
    state = str(answer.field("result", "task", "status", "state"))
    must(is_text(task.get("id")) and state.startswith("TASK_STATE_"), answer)
    known, listed = a2a(v, "GetTask", id=task["id"]), a2a(v, "ListTasks")
    ids = [row.get("id") for row in listed.field("result", "tasks") or []]
    rows = [("SendMessage", answer, state.split("_")[-1] in ("COMPLETED", "FAILED", "CANCELED"))]
    rows.append(("GetTask", known, known.field("result", "id") == task["id"]))
    came = every(rows + [("ListTasks", listed, task["id"] in ids)])
    v.found["a2a-task"] = task
    return came


@check("6", "a2a-old", "tasks/get gives the same task in the form of 0.3", True)
def a2a_old(v):
    a2a_path(v)
    task = v.earlier("a2a-task")
    answer = a2a(v, "tasks/get", "0.3", id=task["id"])
    state = answer.field("result", "status", "state")
    right = answer.field("result", "id") == task["id"]
    return must(right and state in ("completed", "failed", "canceled"), answer)


@check("6", "a2a-context", "a new session and a note for the contextId of an archived one", True)
def a2a_context(v):
    a2a_path(v)
    task = v.earlier("a2a-task")
    context, sid = task["contextId"], task["metadata"]["paihuo"]["sid"]
    ended = v.post("/archive", sid=sid)
    must(ended.status == 200, ended)
    answer = a2a_sent(v, dict(MESSAGE, messageId="conformance-2", contextId=context))
    said = answer.field("result", "task", "metadata", "paihuo") or {}
    right = answer.field("result", "task", "contextId") == context
    right = right and is_text(said.get("sid")) and said["sid"] != sid
    return must(right and is_text(said.get("note")), answer)


@check("6", "a2a-errors", "JSON-RPC errors with HTTP 200; 413 for a body that is too large", True)
def a2a_errors(v):
    rows = []
    for method, code in (("GetTask", -32001), ("CancelTask", -32001), ("no/such", -32601)):
        answer = a2a(v, method, id=v.nobody)
        right = answer.status == 200 and answer.field("error", "code") == code
        rows.append((method, answer, right))
    answer = v.ask("POST", a2a_path(v), raw=b"{}".ljust(BODY_MAX + 1))
    return every(rows + [("1,000,001 bytes", answer, answer.refuses_rpc(413))])
