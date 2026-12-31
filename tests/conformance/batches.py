"""The checks of several sessions at once: a batch, and `wait` with `sids` or `summary`.

The tasks of the first ones name targets that do not exist, so they start nothing. The
very last check is about all answers that have come.
"""

import re
import time

from .basics import ISLAND, NO_PEER
from .client import (
    FACE,
    FAILS,
    STOP_SEC,
    TEXT,
    Skip,
    brief,
    busy,
    check,
    every,
    is_text,
    must,
)

STATES = ("ok", "failed", "timed_out", "running", "queued")
ENDS = ("waiting_for_input", "done", "failed", "missing")
FAILED = re.compile(r"FAIL($|[ :])")
RESULT_MAX = 300
LINE_MAX = 200
SUMMARY_MAX = 4000
MOST = 32
ID_MAX = 64
SHORT_SEC = 2  # The timeout of a task that may have to be stopped.
SLACK_SEC = 0.5
AT_ONCE = 5  # One more than the usual number of slots.
LATE_SEC = 3  # So much longer than its timeout a wait may take on a busy computer.


def due(row):
    """The status that follows from the other fields. timed_out does not."""
    activity = row.get("activity")
    if activity == "queued":
        return "queued"
    if row.get("error") or activity in ("failed", "missing"):
        return "failed"
    if activity in ("done", "waiting_for_input"):
        return "failed" if FAILED.match(row["result"]) else "ok"
    return "running"


def is_row(row):
    result, status = row.get("result"), row.get("status")
    right = isinstance(result, str) and len(result) <= RESULT_MAX and "\n" not in result
    right = right and row.get("attention", "set") not in (None, "")
    if status == "timed_out":
        return right and "id" in row and row.get("activity") == "failed" and result[:5] == "FAIL "
    return right and status == due(row)


def counted(rows):
    states = [row.get("status") for row in rows]
    return dict({name: states.count(name) for name in STATES}, total=len(rows))


def is_line(line, row):
    """Whether this is the line of a row in `summary`."""
    name, target = row.get("sid"), row.get("target")
    if "id" in row:
        name = "%s (%s)" % (row["id"], target)
    elif target:
        name = "%s (%s)" % (target, name)
    due = "- [%s] %s: %s" % (row["status"], name, row["result"][:LINE_MAX])
    return line == due if row["result"] else line.startswith(due) and line != due


def is_summary(text, rows):
    count, (first, *lines) = counted(rows), str(text).split("\n")
    parts = ["%(ok)d/%(total)d ok" % count]
    parts += ["%d %s" % (count[name], name) for name in STATES[1:] if count[name]]
    right = len(str(text)) <= SUMMARY_MAX and first == ", ".join(parts)
    if len(lines) != len(rows) or not lines[-1].startswith("- ["):
        last = lines.pop() if lines else ""  # Not the line of a row, whose name may have any number.
        right = right and len(lines) < len(rows) and not is_line(last, rows[len(lines)])
        right = right and str(len(rows) - len(lines)) in re.findall(r"\d+", last)
    return right and all(map(is_line, lines, rows))


def summed(data, count):
    """The rows of an answer with `summary`, if everything in it fits together."""
    rows = data.get("sessions") if isinstance(data, dict) else None
    right = isinstance(rows, list) and len(rows) == count and all(map(is_row, rows))
    right = right and data.get("counts") == counted(rows)
    right = right and is_summary(data.get("summary"), rows)
    over = right and all(row.get("activity") in ENDS for row in rows)
    must(right and data.get("timed_out") is not over, brief(data))
    return rows


def answered(answer, count):
    must(answer.status == 200, answer)
    return summed(answer.json, count)


def kept(v, answer, count):
    """The same for sessions of this visit, which are archived at the end."""
    rows = answer.field("sessions")
    for row in rows if isinstance(rows, list) else []:
        v.keep(row.get("sid"))
    return answered(answer, count)


def by_tool(v, name, arguments):
    failed, data = v.tool(name, arguments)
    must(not failed, "the tool %s: %s" % (name, brief(data)))
    return data


# Without a target: nothing is started


def nowhere(v, kind="cli", **more):
    return dict({"target": "%s:%s" % (kind, v.nobody), "text": TEXT}, **more)


@check("2.2", "batch-refusals", "400 for 33 tasks, for one bad field, and for `target` too")
def batch_refusals(v):
    task = nowhere(v)
    cases = {
        "no task": [],
        "33 tasks": [task] * (MOST + 1),
        "a task without target": [task, {"text": TEXT}],
        "a task without text": [task, {"target": task["target"]}],
        "two ids alike": [nowhere(v, id="a"), nowhere(v, id="a")],
        "a task with timeout 0": [task, nowhere(v, timeout=0)],
        "a task with folder 5": [task, nowhere(v, folder=5)],
        "a task with report on": [task, nowhere(v, report="on")],
        "an id of 65 characters": [nowhere(v, id="x" * (ID_MAX + 1))],
        "the id 5": [nowhere(v, id=5)],
    }
    answers = [(name, v.post("/start", tasks=tasks)) for name, tasks in cases.items()]
    more = [("target", task["target"]), ("max_concurrent", 0), ("max_concurrent", 17)]
    more += [("task_timeout", 0), ("task_timeout", 86401), ("wait", "x")]
    more += [("report", "on"), ("folder", 5), ("run", 5)]
    for name, value in more:
        answers.append(("%s %s" % (name, value), v.post("/start", tasks=[task], **{name: value})))
    return every((what, answer, answer.refuses(400)) for what, answer in answers)


def lost_batch(v):
    """Three tasks of which none can start."""
    folder = "relative/" + v.nobody  # It shows at the start of a task, not before.
    tasks = [nowhere(v), nowhere(v, "acp", id="second", folder=folder)]
    tasks.append({"target": "a2a:" + v.nobody})
    return {"tasks": tasks, "text": TEXT, "wait": True, "timeout": 30}


@check("2.2", "batch", "200 if no task can start: a failed row for each, in the order given")
def batch(v):
    answer = v.post("/start", run=v.run + "-lost", **lost_batch(v))
    if answer.status == 429:
        busy(answer)
    rows = answered(answer, 3)
    right = answer.field("run") == v.run + "-lost" and answer.field("max_concurrent") == 4
    right = right and [row.get("id") for row in rows] == ["t1", "second", "t2"]
    right = right and [row.get("target", "")[:4] for row in rows] == ["cli:", "acp:", "a2a:"]
    for row in rows:
        right = right and row.get("sid", "") is None and row["status"] == "failed"
        right = right and is_text(row.get("error")) and row["result"][:5] == "FAIL "
    must(right, answer)
    v.found["batch"] = answer.json
    return str(answer)


@check("2.2", "batch-tool", "the tool start gives the same for the same tasks")
def batch_tool(v):
    before, data = v.earlier("batch"), by_tool(v, "start", lost_batch(v))
    summed(data, 3)
    return must(data["sessions"] == before["sessions"], brief(data))


@check("2.2", "batch-run", "409 for a run that was used before; without one, always a new one")
def batch_run(v):
    used = v.post("/start", run=v.earlier("batch")["run"], tasks=[nowhere(v)])
    new = [v.post("/start", tasks=[nowhere(v)]) for _ in range(2)]
    names = [answer.field("run") for answer in new]
    rows = [("the same run", used, used.refuses(409))]
    right = all(map(is_text, names)) and len(set(names)) == 2
    return every(rows + [("no run", brief(names), right)])


@check("2.3", "batch-again", "wait and its tool repeat the batch; summary=false: only the rows")
def batch_again(v):
    before = v.earlier("batch")
    answer = v.get("/wait", run=before["run"], timeout=5)
    data = by_tool(v, "wait", {"run": before["run"], "timeout": 5})
    short = {name: before[name] for name in before if name not in ("counts", "summary")}
    rows = [("wait", answer, answer.status == 200 and answer.json == before)]
    rows.append(("the tool", brief(data), data == before))
    for word in ("false", "No"):
        less = v.get("/wait", run=before["run"], timeout=5, summary=word)
        rows.append(("summary=" + word, less, less.status == 200 and less.json == short))
    return every(rows)


@check("2.3", "batch-long", "32 tasks: at most 4000 characters in summary, which counts the rest")
def batch_long(v):
    """An id may have 64 characters, whatever their size, and a number may be text."""
    task = nowhere(v)
    task["target"] += "-" + "n" * RESULT_MAX
    tasks = [dict(task, id=FACE * ID_MAX)] + [task] * (MOST - 1)
    answer = v.post("/start", tasks=tasks, max_concurrent="2", wait="yes", timeout=30)
    if answer.status == 429:
        busy(answer)
    rows = answered(answer, MOST)
    right = answer.field("max_concurrent") == 2 and rows[0].get("id") == FACE * ID_MAX
    must(right and {row["status"] for row in rows} == {"failed"}, answer)
    last = answer.field("summary").split("\n")[-1]
    return "%d characters, and at the end %s" % (len(answer.field("summary")), last)


@check("2.3", "wait-sids", "200 with a row that says missing for an unknown sid, and one for two")
def wait_sids(v):
    sids = ["cli-" + v.nobody, "acp-" + v.nobody]
    twice = v.get("/wait", sids=",".join(sids + sids[:1]), timeout=5)
    each = v.ask("GET", "/wait?sid=%s&sid=%s&timeout=5" % tuple(sids))
    data = by_tool(v, "wait", {"sids": sids, "timeout": 5})
    for rows in (answered(twice, 2), answered(each, 2), summed(data, 2)):
        right = [(row.get("sid"), row.get("activity")) for row in rows]
        must(right == [(sid, "missing") for sid in sids], brief(rows))
    return str(twice)


@check("2.3", "wait-peers", "missing if a peer says so; null, and not over, if it has no answer")
def wait_peers(v):
    states = v.peers()
    good = [name for name, state in states.items() if state == "ok"][:1]
    bad = [name for name, state in states.items() if str(state).startswith(NO_PEER)][:1]
    if not good + bad:
        raise Skip("no peer answers, and none is unreachable or refuses its key")
    sids = ["%s/cli-%s" % (name, v.nobody) for name in good + bad]
    answer = v.get("/wait", sids=",".join(sids), timeout=1)
    rows = answered(answer, len(sids))
    due = [(sid, "missing", "") for sid in sids[: len(good)]]
    due += [(sid, None, "") for sid in sids[len(good) :]]
    must([(row.get("sid"), row.get("activity"), row["result"]) for row in rows] == due, answer)
    return must(all(is_text(row.get("error")) for row in rows[len(good) :]), answer)


@check("2.3", "wait-island", "null, and not over, for a sid that only Vibe Island may know")
def wait_island(v):
    """Whether Vibe Island answers just now or not. Only without it that is over at once."""
    state = v.get("/health").field("island")
    if state not in ISLAND:
        raise Skip("/health does not say whether Vibe Island is installed")
    answer = v.get("/wait", sids=v.nobody, timeout=1)
    [row] = answered(answer, 1)
    if state == "missing":
        right = row.get("activity") == "failed" and is_text(row.get("error"))
    else:
        right = row.get("activity", "") is None and row["result"] == ""
    return must(right, "Vibe Island is %s: %s" % (state, answer))


# With a target: one message, and five more with --queue


@check("2.3", "wait-summary", "the conclusion of the session, for sids and for its run", True)
def wait_summary(v):
    sid = v.earlier("start").field("sid")
    v.earlier("wait")
    said = " ".join(v.get("/show", sid=sid, extract="result").field("result").split())
    pair = [sid, "cli-" + v.nobody]
    found = [
        answered(v.get("/wait", sids=",".join(pair), timeout=5), 2),
        answered(v.get("/wait", run=v.run, summary="true", timeout=5), 1),
        summed(by_tool(v, "wait", {"sids": pair, "timeout": 5}), 2),
        summed(by_tool(v, "wait", {"run": v.run, "summary": True, "timeout": 5}), 1),
    ]
    for rows in found:
        right = rows[0].get("sid") == sid and rows[0].get("target") == v.target
        must(right and rows[0]["result"] == said[:RESULT_MAX], brief(rows))
    return brief(found[0])


@check("2.2", "batch-taken", "409 for the run of a task that was started alone", True)
def batch_taken(v):
    v.earlier("start")
    answer = v.post("/start", run=v.run, tasks=[nowhere(v)])
    return must(answer.refuses(409), answer)


@check("2.2", "batch-folder", "200 and a failed task for a relative folder next to `tasks`", True)
def batch_folder(v):
    if v.kind not in ("acp", "cli"):
        raise Skip("whether the target uses folder is not known")
    v.earlier("start")
    more = {"folder": "relative/" + v.nobody, "wait": True, "timeout": 5}
    answer = v.post("/start", tasks=[{"target": v.target, "text": TEXT, "report": True}], **more)
    busy(answer)
    [row] = kept(v, answer, 1)
    return must(row.get("sid", "") is None and row["status"] == "failed", answer)


@check("2.2", "batch-start", "200 at once: run, max_concurrent, counts, a row for each task", True)
def batch_start(v):
    v.earlier("wait")
    run, tasks = v.run + "-batch", [{"target": v.target}, nowhere(v)]
    more = dict(v.unused, max_concurrent=1, task_timeout=SHORT_SEC)
    asked = time.monotonic()
    answer = v.post("/start", run=run, tasks=tasks, text=FAILS, report=True, **more)
    took = time.monotonic() - asked
    busy(answer)
    must(answer.status == 200, answer)
    v.found["batch-start"] = run  # Whatever else is wrong with the answer.
    rows, right = answer.field("tasks"), answer.field("run") == run
    right = right and answer.field("max_concurrent") == 1 and isinstance(rows, list)
    must(right and all(isinstance(row, dict) and "sid" in row for row in rows), answer)
    names = [(row.get("id"), row.get("target")) for row in rows]
    right = names == [("t1", v.target), ("t2", tasks[1]["target"])]
    # A quick task may be over already, but nobody has waited for a slow one.
    right = right and (took < 1 or rows[0].get("status") in ("queued", "running"))
    return must(right and answer.field("counts") == counted(rows), answer)


@check("2.2", "batch-queue", "with max_concurrent=1, the second task waits for the first", True)
def batch_queue(v):
    answer = v.get("/wait", run=v.earlier("batch-start"), timeout=1)
    first, second = kept(v, answer, 2)
    if first["status"] not in ("running", "queued"):
        raise Skip("the first task was over too soon")
    return must(second["status"] == second["activity"] == "queued", answer)


def until_over(v, run, count):
    """The last answer about a batch, when all of it is over, and its rows."""
    end = time.monotonic() + v.limit
    while True:
        answer = v.get("/wait", run=run, timeout=30)
        rows = kept(v, answer, count)
        if answer.field("timed_out") is False:
            return answer, rows
        if time.monotonic() >= end:
            raise Skip("the batch was not over after %d seconds" % v.limit)


@check("2.3", "batch-wait", "a row for each task, also from the tool; the second has failed", True)
def batch_wait(v):
    answer, (first, second) = until_over(v, v.earlier("batch-start"), 2)
    must(second["status"] == "failed" and second.get("sid", "") is None, answer)
    if first.get("sid") is None and first["status"] == "timed_out":
        raise Skip("no slot is free now: %s" % answer)
    must(is_text(first.get("sid")), "the target did a task before, but not now: %s" % answer)
    known = v.found.get("ignored", first.get("ignored"))
    must(first.get("ignored") == known, "other than `ignored` for one task: %s" % answer)
    data = by_tool(v, "wait", {"run": v.earlier("batch-start"), "timeout": 5})
    must(data == answer.json, "the tool: " + brief(data))
    v.found["batch-wait"] = first
    return str(answer)


@check("2.2", "batch-timeout", "a task is stopped after its timeout and is timed_out", True)
def batch_timeout(v):
    row, usual = v.earlier("batch-wait"), v.earlier("wait").field("duration_sec") or 0
    took, came = row.get("duration_sec") or 0, brief(row)
    stopped = "FAIL task timeout after %ds" % SHORT_SEC
    if row["status"] != "timed_out":
        right = took < SHORT_SEC + 1 and row["result"] != stopped
        must(right, "a timeout of %d seconds, and %s" % (SHORT_SEC, came))
        raise Skip("the turn was over before its timeout")
    must(row["result"] == stopped and SHORT_SEC <= took < SHORT_SEC + STOP_SEC, came)
    if v.kind:  # Vibe Island itself stops its sessions.
        end = v.wait(row["sid"], 5)
        spent = end.field("duration_sec") or 0
        right = spent < took + SLACK_SEC or spent < usual - SLACK_SEC
        must(right and end.field("activity") in ("done", "failed"), "the session went on: %s" % end)
    return came


@check("2.2", "batch-slots", "five tasks at once all get a slot, if need be one by one", True)
def batch_slots(v):
    if not v.queue:
        raise Skip("this sends five more messages, and only with --queue")
    if v.node and v.kind not in ("cli", "a2a"):
        raise Skip("on a peer, a finished session may keep its slot")
    v.earlier("wait")
    task = {"target": v.target, "text": TEXT, "report": True, "timeout": v.limit}
    more = {"max_concurrent": AT_ONCE, "task_timeout": 1, "wait": True, "timeout": 1}
    asked = time.monotonic()
    begun = v.post("/start", tasks=[task] * AT_ONCE, **more)
    took = time.monotonic() - asked
    busy(begun)
    kept(v, begun, AT_ONCE)
    must(took < 1 + LATE_SEC, "`wait` with a timeout of 1 took %.1f seconds: %s" % (took, begun))
    answer, rows = until_over(v, begun.field("run"), AT_ONCE)
    late = [row for row in rows if row.get("sid") is None]
    if len(late) == len(rows):
        raise Skip("the target takes no such tasks now: %s" % answer)
    must(not late, "%d of %d got none: %s" % (len(late), len(rows), brief(late)))
    early = [row for row in rows if row["result"] == "FAIL task timeout after 1s"]
    must(v.limit == 1 or not early, "not the timeout of the task itself: %s" % brief(early))
    return "all %d were started" % len(rows)


# 1. All answers


@check("1", "content-type", "every answer so far has been application/json")
def content_type(v):
    odd = "; ".join(dict.fromkeys(v.client.odd)) or "none"
    return must(odd == "none", "%d answers, others: %s" % (v.client.answers, odd))
