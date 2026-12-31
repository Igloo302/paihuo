"""The checks. Each gets a server and a folder of its own, see router.py."""

import os
import signal
import stat
import time
from concurrent.futures import ThreadPoolExecutor

from ..client import Check, every, must
from ..tasks import OVER
from .router import LIMIT_SEC, PLAIN, TOKENS, free_port

LATE_SEC = 10  # A turn with LIMIT_SEC has ended by then, even on a busy computer.
EVERY = ("cli:plain", "acp:plain", "plain:agent")  # One target of each kind.
HASTY = ("cli:hasty", "acp:hasty", "hasty:agent")
READONLY = IDLE = ("acp:plain", "plain:agent")
WORK = ("acp:work", "work:agent")
TALKS = ("cli:plain", "cli:own-id", "acp:plain", "acp:loads", "plain:agent")
TURNS = (("acp:plain", "hello"), ("cli:plain", "fail"), ("cli:plain", "hello"))
HELD = ("cli:plain", "acp:plain")  # They run when the router ends.
CHECKS = []  # In the order in which they are told.


def check(section, name, expected):
    def add(func):
        CHECKS.append(Check(section, name, expected, False, func))
        return func

    return add


def at_once(func, items):
    with ThreadPoolExecutor(len(items)) as pool:
        return list(pool.map(func, items))


# The folder of the router


def rights(path):
    return "%o" % stat.S_IMODE(os.lstat(path).st_mode)


@check("6.2", "key-file", "mode 600 when it is new and after a start with 640 or 604, the same key")
def key_file(v):
    path, key = os.path.join(v.folder, "api-key.txt"), v.key
    rows = [("a new one", rights(path), rights(path) == "600")]
    for mode in (0o640, 0o604):
        v.end()
        os.chmod(path, mode)
        v.up()
        came = "%s with %s key" % (rights(path), "the same" if v.key == key else "another")
        rows.append(("after a start with %o" % mode, came, came == "600 with the same key"))
    return every(rows)


def looks(v, when):
    """(file, its rights, whether they are right), always in the same order."""
    logs = os.path.join(v.folder, "logs")
    paths = [os.path.join(at, name) for at, _dirs, names in os.walk(logs) for name in names]
    must(paths, "nothing in logs/")
    paths += [logs, os.path.join(v.folder, "registry.json")]
    rows = [(os.path.relpath(path, v.folder) + when, rights(path)) for path in sorted(paths)]
    return [(name, mode, mode.endswith("00")) for name, mode in rows]


@check("6.2", "log-files", "only the owner has rights in registry.json, logs/ and the files in it")
def log_files(v):
    for target, text in TURNS:
        v.over(v.begin(target, text))
    rows = looks(v, "")
    v.restart()
    return every(rows + looks(v, " after a restart"))


def contents(v):
    came = {}
    for name in ("api-key.txt", "registry.json"):
        with open(os.path.join(v.folder, name), "rb") as fh:
            came[name] = fh.read()
    return came


@check("6.2", "one-router", "another one ends with an error and changes nothing, the first goes on")
def one_router(v):
    v.restart(signal.SIGKILL)  # What is left of the lock of a dead one must not count.
    sid = v.begin("cli:plain", "hold it")
    must(v.until(lambda: v.runs("it")), "the agent did not start")
    time.sleep(0.5)  # The first one may still write that it runs.
    before, port = contents(v), free_port()
    second = v.launch(port)
    v.until(lambda: second.poll() is not None or v.answers(port))
    code = second.poll()
    must(code is not None, "the second one runs, too")
    for name, content in contents(v).items():
        must(content == before[name], "the second one has changed " + name)
    now = v.get("/wait?timeout=1&sid=" + sid)
    right = code != 0 and now.field("timed_out") is True and now.field("activity") not in OVER
    return must(right, "exit code %d, and for a turn of the first %s" % (code, now))


@check("2.2", "own-folder", "403 for the folder with the key, however written, in it and above it")
def own_folder(v):
    link, capitals = os.path.join(v.project, "link"), v.path("ROUTER")
    os.symlink(v.folder, link)
    paths = [v.folder, os.path.join(v.folder, "logs"), v.root, link, v.project]
    paths += [capitals] if os.path.isdir(capitals) else []  # The same one, as usually on macOS.
    rows = []
    for path in paths:
        answer = v.post("/start", target="cli:plain", text="hello", folder=path)
        right = answer.status == 200 if path == v.project else answer.refuses(403)
        rows.append((os.path.relpath(path, v.root), answer, right))
    return every(rows)


# What an agent gets, and what it may do


@check("6.2", "agent-env", "the variables of the router, but none that a token_env names")
def agent_env(v):
    asked = "variables " + " ".join((PLAIN,) + TOKENS)
    came = [(target, v.told(target, asked)) for target in EVERY]
    return every((target, names, names == PLAIN) for target, names in came)


@check("6.2", "readonly", "a request for a permission is rejected for readonly, allowed for work")
def readonly(v):
    came = [(target, v.told(target, "ask"), "reject_") for target in READONLY]
    came += [(target, v.told(target, "ask"), "allow_") for target in WORK]
    return every((target, kind, str(kind).startswith(right)) for target, kind, right in came)


@check("6.2", "turn-limit", "soon after the `timeout` of its target a turn is failed, with FAIL")
def turn_limit(v):
    rows = []
    for target, sid in [(target, v.begin(target, "hold " + target)) for target in HASTY]:
        answer, result = v.over(sid), str(v.result(sid))
        spent, activity = answer.field("duration_sec") or 0, answer.field("activity")
        right = activity == "failed" and result.startswith("FAIL")
        right = right and LIMIT_SEC <= spent <= LATE_SEC
        came = "%s after %s seconds with a limit of %d, result %s"
        rows.append((target, came % (activity, spent, LIMIT_SEC, result), right))
    return every(rows)


# The end of an agent


CHILD = "its child that ignores SIGTERM"


def hang(v, targets, idle=()):
    """A turn that never ends for each of `targets`, and for each of `idle` one that is
    over. Returns {the file that a process locks: sid}."""
    locks = {}
    for word, target in [("hang", name) for name in targets] + [("stay", name) for name in idle]:
        name = target if word == "hang" else "idle " + target
        sid = v.begin(target, word + " " + name)
        locks.update({name: sid, name + "-child": sid})
        if word == "stay":
            v.over(sid)
    # Not whether they run now: with a time limit the first may have ended already.
    must(v.until(lambda: all(map(v.began, locks))), "the agents did not start")
    return locks


def gone(v, locks):
    began = time.monotonic()
    v.until(lambda: not any(map(v.runs, locks)))
    spent, left = time.monotonic() - began, ", ".join(name for name in locks if v.runs(name))
    must(not left, "after %d seconds there is still %s" % (spent, left))
    return "%s are gone after %.1f seconds" % (", ".join(locks), spent)


@check("6.2", "group-stop", "after /stop the agent is gone, also an idle one, and " + CHILD)
def group_stop(v):
    locks = hang(v, EVERY, IDLE)
    answers = at_once(lambda sid: v.post("/stop", sid=sid), sorted(set(locks.values())))
    must(all(answer.status == 200 for answer in answers), "; ".join(map(str, answers)))
    return gone(v, locks)


@check("6.2", "group-limit", "after the time limit the agent is gone, and " + CHILD)
def group_limit(v):
    locks = hang(v, HASTY)
    for sid in set(locks.values()):
        v.over(sid)
    return gone(v, locks)


@check("6.2", "group-end", "a SIGTERM ends the router and the agents, also idle ones, and " + CHILD)
def group_end(v):
    locks = hang(v, EVERY, IDLE)
    v.end()
    return gone(v, locks)


# A restart


def rows_of(v, sessions):
    """{sid: its row and its output}, in the order in which they were asked for."""
    answer = v.get("/wait?summary=true&timeout=1&" + sessions)
    rows = answer.field("sessions")
    must(answer.status == 200 and isinstance(rows, list), answer)
    names = ("target", "result", "duration_sec", "process_exit_code", "activity")
    found = {row["sid"]: {name: row.get(name) for name in names} for row in rows}
    for sid, row in found.items():
        row["output"] = v.output(sid)
    return found


def changes(before, after):
    """The fields that are not as they should be, as text."""
    if before["activity"] == "waiting_for_input":  # Its agent has ended with the router.
        code = after["process_exit_code"]
        before = dict(before, activity="done", process_exit_code=code)
    pairs = [(name, after[name], before[name]) for name in before]
    return ", ".join("%s is %r, not %r" % pair for pair in pairs if pair[1] != pair[2])


def sessions_stay(v, signum):
    """Turns that run when the signal comes, then others that are over when it comes
    again. Each time it follows the last answer at once: what the router keeps only in
    memory at that moment is lost, and no later change brings it to the disk."""
    cut = [v.begin(name, "hold " + name, run="all") for name in HELD]
    v.restart(signum)
    over = [v.begin(target, text, run="all") for target, text in TURNS]
    for sid in over:
        v.over(sid)
    before = rows_of(v, "sids=" + ",".join(over))
    v.restart(signum)
    after = rows_of(v, "run=all")
    must(list(after) == cut + over, "of %d sessions there are %s" % (len(cut + over), list(after)))
    rows = []
    for sid, row in before.items():
        came = changes(row, after[sid])
        rows.append((row["target"], came, not came))
    for sid in cut:
        activity, result = after[sid]["activity"], after[sid]["result"]
        right = activity == "failed" and str(result).startswith("FAIL")
        rows.append(("a turn that ran", "%s, result %r" % (activity, result), right))
    return every(rows)


KEPT = "every session is there as it was; a turn that ran is failed, with FAIL"


@check("6.2", "restart-sessions", "after a SIGTERM and a start " + KEPT)
def restart_sessions(v):
    return sessions_stay(v, signal.SIGTERM)


@check("6.2", "kill-sessions", "after a SIGKILL and a start " + KEPT)
def kill_sessions(v):
    return sessions_stay(v, signal.SIGKILL)


@check("6", "restart-send", "after a restart /send goes on with the conversation, in its folder")
def restart_send(v):
    sids = [(target, v.begin(target, "one", folder=v.project)) for target in TALKS]
    for _target, sid in sids:
        v.over(sid)
    v.restart()
    rows = []
    for target, sid in sids:
        answer = v.post("/send", sid=sid, text="two")
        result, output = v.over(sid) and v.result(sid), str(v.output(sid))
        # An agent that loads a conversation repeats it. That is not of this turn.
        right = answer.status == 200 and result == "heard one, two" and "old answer" not in output
        rows.append((target, "%s, then %s in %r" % (answer, result, output), right))
    return every(rows)


@check("7", "kill-send", "after a SIGKILL 409 as long as the old agent runs, then /send goes on")
def kill_send(v):
    def goes_on(target):
        sid, came = sids[target], []

        def send():
            came.append(v.post("/send", sid=sid, text="two"))
            return came[-1].status != 409

        if v.runs(target):  # It may also have ended with the router.
            must(not send(), "%s: while the old agent runs %s" % (target, came[-1]))
        v.let_go(target)
        v.until(send)
        must(came[-1].status == 200, "%s: after its end %s" % (target, came[-1]))
        v.over(sid)
        return target, v.result(sid)

    sids = {target: v.begin(target, "hold " + target) for target in HELD}
    must(v.until(lambda: all(map(v.runs, HELD))), "the agents did not start")
    v.restart(signal.SIGKILL)
    came = at_once(goes_on, HELD)
    return every((name, result, result == "heard hold %s, two" % name) for name, result in came)
