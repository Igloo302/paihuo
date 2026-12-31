#!/usr/bin/env python3
"""Tries the real agents of this computer through the paihuo that runs on it: each one alone, and
some that give a task to another.

    python3 tests/live_matrix.py --dry-run                              what it would do; sends nothing
    python3 tests/live_matrix.py --targets cli:claude,cli:codex         only these
    python3 tests/live_matrix.py --from acp:claude-acp --by mcp --json  who gives a task to another, and how

By hand only, never in CI: every task goes to a real model and costs a little. It tries what
`paihuo scan` calls ready, and says of everything else why not. Each task is one line that asks for a
word in return, with a time limit, and at most two run at once. At the end its sessions are archived;
one that may be the work of somebody else stays, and the report names it. The reasons in there are what
the agents say: read them before you pass it on.

An agent that gives a task to another has to be able to run a command (--by http, which is
`paihuo run`), or needs the MCP server of paihuo (--by mcp). Without --from, those `acp:` targets do
it that have the permission "work". The example configuration of the `cli:` targets lets none do it.

Exit code: 0 if nothing failed, 1 if something did or nothing could be tried, 2 for wrong usage, 3 if
paihuo is out of reach, 130 after Ctrl-C.
"""

import argparse
import concurrent.futures
import contextlib
import http.client
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time
from urllib.parse import urlencode

CLI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "paihuo_cli.py")
AT_ONCE = 2  # Tasks. In a pair both agents have one.
ANSWER_SEC = 100  # paihuo waits up to OPEN_SEC for an agent to open a session, or for another machine.
OPEN_SEC = 90
ASK_SEC = 30  # In one /wait.
LOOK_SEC = 1  # The shortest /wait there is.
REASON_MAX = 200
PIECE_MIN = 4
# Keys of others, which an agent may name when it is refused somewhere.
FOREIGN_KEY = r"(?<![\w-])(?:sk-|gh[a-z]_|github_pat_|xox[a-z]-|AIza)[\w-]{8,}|(?<=[Bb]earer )\S+"
MOCK = "acp:mock"
# The nonce comes first: a list of sessions has only the beginning of a task.
PROBE = "Connection test %s. Use no tools and change nothing. Answer with exactly this line: RESULT: OK %s"
GIVE = (
    "This tests whether you can give a task to another agent. Change nothing. %s"
    " Then repeat what the other agent has said as your last line, in this form:\nRESULT: <its words>\n"
    "If that is not possible, do not answer in its place. End with this line:\nRESULT: FAIL <the reason>"
)
WAYS = {
    "http": "Run this command and wait for its end, which may take %(limit)d seconds:\n\n%(command)s\n\n",
    "mcp": "Use the tools of the MCP server paihuo. Call `start` with\n\n%(task)s\n\n"
    "then `wait` with the `sid` that it returns, again and again until `timed_out` is false,"
    " and then `show` with this `sid` and `extract` set to `result`.",
}


class Stop(Exception):
    """Nothing can be tried at all."""

    def __init__(self, code, reason):
        Exception.__init__(self, reason)
        self.code = code


class Trouble(Exception):
    """Why one row is not `passed`."""

    def __init__(self, code, reason, status="failed", exit_code=None):
        Exception.__init__(self, reason)
        self.code, self.status, self.exit_code = code, status, exit_code


def one_line(value):
    text = " ".join(str(value).split())
    return text if len(text) <= REASON_MAX else text[:REASON_MAX] + "..."


def bare(value):
    """The words of a conclusion, without the quotes that an agent may put around those of another one."""
    return " ".join(str(value or "").split()).strip("\"'`*.")


class Paihuo(object):
    """The one that runs in a folder. The key stays in here."""

    def __init__(self, folder, port):
        try:
            with open(os.path.join(folder, "api-key.txt"), encoding="utf-8") as fh:
                self.key = fh.read().strip()
        except (OSError, ValueError):
            self.key = ""
        if not self.key:
            raise Stop(3, "cannot read the key file in " + folder)
        # Also a beginning or an end of it: paihuo cuts a long text anywhere.
        sizes = range(len(self.key), min(PIECE_MIN, len(self.key)) - 1, -1)
        pieces = [re.escape(piece) for size in sizes for piece in (self.key[:size], self.key[-size:])]
        self.secret = re.compile("|".join(pieces + [FOREIGN_KEY]))
        self.folder, self.port = folder, port
        self.lock = threading.Lock()
        self.open = set()  # The sids of our sessions that are not archived yet.
        self.sent = 0
        self.is_ending = threading.Event()

    def shown(self, value):
        """A text from outside as one line. The keys first: half of one would be too much as well."""
        return one_line(self.secret.sub("[key]", str(value)))

    def ask(self, method, path, body=None, **query):
        """(status, the JSON object of the answer)"""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=ANSWER_SEC)
        try:
            raw = None if body is None else json.dumps(body)
            headers = {"Authorization": b"Bearer " + self.key.encode("utf-8")}
            conn.request(method, path + ("?" + urlencode(query) if query else ""), raw, headers)
            answer = conn.getresponse()
            said = json.loads(answer.read().decode("utf-8"))
            if isinstance(said, dict):
                return answer.status, said
            problem = "no JSON object"
        except (OSError, http.client.HTTPException, ValueError) as exc:
            problem = type(exc).__name__  # Its text may have the key in it.
        finally:
            conn.close()
        raise Trouble("no_answer", "paihuo gives no good answer to %s: %s" % (path, problem))

    def rows(self, kind):
        """The rows of /targets or /sessions."""
        status, said = self.ask("GET", "/" + kind)
        try:
            return json.loads(said["stdout"])[kind]
        except (KeyError, TypeError, ValueError):
            reason = said.get("error") or said.get("stderr") or status
            raise Trouble("no_answer", "/%s: %s" % (kind, reason)) from None

    def start(self, target, text):
        try:
            status, said = self.ask("POST", "/start", {"target": target, "text": text})
        except Trouble as exc:
            raise Trouble(exc.code, "%s; the task may run all the same: see `paihuo sessions`" % exc) from None
        sid = said.get("sid")
        if sid:
            self.count(sid)
            return sid
        reason = ": ".join(filter(None, [said.get("error"), said.get("stderr")])) or "HTTP %d" % status
        if status == 429:  # Other work on this computer. That says nothing about the agent.
            raise Trouble("busy", reason, "skipped")
        raise Trouble("refused", reason)

    def count(self, sid):
        """This session is one of ours, and archived at the end."""
        with self.lock:
            self.sent += 1
            self.open.add(sid)

    def end_of(self, sid, seconds):
        """(the answer to /wait, the conclusion or None), or None if the turn goes on for longer."""
        status, said = self.ask("GET", "/wait", sid=sid, timeout=max(1, int(seconds)))
        if status != 200:
            raise Trouble("no_answer", said.get("error") or "HTTP %d" % status)
        if said.get("timed_out") is not False:
            return None
        shown = self.ask("GET", "/show", sid=sid, extract="result")[1]
        return said, shown.get("result") if shown.get("found") else None

    def finish(self, sid, limit, look=None):
        """What end_of() says at last. A turn that takes too long is stopped. `look` is called all the time until then."""
        deadline = time.monotonic() + limit
        end = None
        while end is None:
            if look:
                with contextlib.suppress(Trouble):  # Whoever has asked for it looks once more at the end.
                    look()
            left = deadline - time.monotonic()
            if left <= 0 or self.is_ending.is_set():
                self.ask("POST", "/stop", {"sid": sid})
                raise Trouble("timed_out", "no end after %d seconds" % limit)
            end = self.end_of(sid, min(LOOK_SEC if look else ASK_SEC, left))
        return end

    def archive(self, sid):
        """Ends a session, which gives its place to the next one, and takes it off the list."""
        try:
            is_done = self.ask("POST", "/archive", {"sid": sid})[0] == 200
        except Trouble:
            is_done = False
        if is_done:
            with self.lock:
                self.open.discard(sid)

    def archive_all(self):
        with self.lock:
            sids = sorted(self.open)
        for sid in sids:
            self.archive(sid)

    def new_rows(self, target, known):
        """The sessions of a target but those that are known, and the newest at the end."""
        rows = [row for row in reversed(self.rows("sessions")) if row["sid"] not in known]
        return [row for row in rows if "/".join(filter(None, [row.get("node"), row.get("target")])) == target]


def scan(folder, port):
    """What `paihuo scan` knows of this computer: (the port, its rows). It looks only at files and programs."""
    command = [sys.executable, CLI, "scan", "--json", "--dir", folder] + (["--port", str(port)] if port else [])
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=ANSWER_SEC)
        found = json.loads(done.stdout.decode("utf-8"))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise Stop(3, "`paihuo scan` does not work: %s" % type(exc).__name__) from None
    if not found.get("ok"):
        raise Stop(3, "`paihuo scan` says: %s" % found.get("message"))
    if not found["service_running"]:
        raise Stop(3, "paihuo does not run in %s: `paihuo start` starts it, and --dir names another folder" % folder)
    return found["port"], found["targets"]


def look(listed, scanned, named):
    """(the targets to try, the rows of all others). `named` is empty if nobody has named any."""
    states = {row["id"]: row for row in scanned}
    ready, left_out = [], []

    def leave(name, code, reason):
        left_out.append({"source": "paihuo", "target": name, "status": "skipped", "code": code, "reason": reason})

    for row in listed:
        name, state = row["id"], states.pop(row["id"], {})
        if named and name not in named:
            continue
        if state.get("status", "ready") != "ready":
            leave(name, state["status"], state.get("detail"))
        elif named:
            ready.append(name)
        elif row.get("tier") == "experimental":
            leave(name, "experimental", "it works in an app or a web page with your account; name it with --targets")
        elif "/" in name:
            leave(name, "other_machine", "name it with --targets")
        elif name == MOCK:
            leave(name, "stand_in", "it is no real agent and says the same to everything")
        else:
            ready.append(name)
    for name, state in states.items():  # What paihuo does not even offer.
        if named and name not in named:
            continue
        if state["status"] != "ready":
            leave(name, state["status"], state.get("detail"))
        elif state.get("kind") in ("acp", "cli", "a2a"):
            leave(name, "not_offered", "paihuo does not offer it: is its entry in the configuration right?")
    unknown = named - set(ready) - {row["target"] for row in left_out}
    if unknown:
        raise Stop(2, "paihuo knows no target " + ", ".join(sorted(unknown)))
    return ready, left_out


def may_work(folder):
    """The `acp:` targets that may do everything without a question, so also run a command."""
    try:
        with open(os.path.join(folder, "acp-targets.json"), encoding="utf-8") as fh:
            rows = [row for row in json.load(fh) if isinstance(row, dict)]
    except (OSError, ValueError, TypeError):
        return []
    return ["acp:%s" % row.get("name") for row in rows if row.get("permission") == "work"]


def pairs_of(ready, givers, most):
    """(who gives, who gets it): it gets it who comes next in the list."""
    pairs = []
    for giver in givers:
        if giver in ready and len(ready) > 1:
            pairs.append((giver, ready[(ready.index(giver) + 1) % len(ready)]))
    return pairs[:most]


def check(said, result, nonce):
    """Trouble if this is not the end of a turn that has done what it should."""
    exit_code, activity = said.get("process_exit_code"), said.get("activity")
    if said.get("attention"):
        raise Trouble("asks", "it asks something instead", exit_code=exit_code)
    if activity in ("failed", "missing") or (result or "").startswith("FAIL"):
        raise Trouble("task_failed", result or activity, exit_code=exit_code)
    if result is None:
        raise Trouble("no_result", "it has written no line with RESULT:", exit_code=exit_code)
    # Not anywhere in it: whoever only quotes the question has these words as well.
    if not bare(result).startswith("OK " + nonce):
        raise Trouble("wrong_answer", result, exit_code=exit_code)
    return exit_code


def try_alone(paihuo, target, limit):
    """The exit code of the agent."""
    nonce = secrets.token_hex(4)
    sid = paihuo.start(target, PROBE % (nonce, nonce))
    try:
        return check(*paihuo.finish(sid, limit), nonce)
    finally:
        paihuo.archive(sid)


def words_for(paihuo, by, taker, probe, limit):
    """What the giver is asked to do. It gets the folder of the key, never the key."""
    command = [sys.executable, CLI, "run", taker, probe, "--timeout", str(limit)]
    # Not from where the agent is: `paihuo run` would name that folder, and the workspace of a
    # paihuo in ~/.paihuo is refused, for it is below a hidden one.
    where = "cd / && PAIHUO_HOME=%s PAIHUO_PORT=%d " % (shlex.quote(paihuo.folder), paihuo.port)
    how = {"command": where + " ".join(map(shlex.quote, command)), "limit": limit}
    return GIVE % (WAYS[by] % dict(how, task=json.dumps({"target": taker, "text": probe})))


class Given(object):
    """The sessions of a taker that a giver has started for us. paihuo does not see that they belong together."""

    def __init__(self, paihuo, taker, nonce):
        self.paihuo, self.taker, self.nonce = paihuo, taker, nonce
        self.before = {row["sid"] for row in paihuo.rows("sessions")}
        self.sids = []
        self.others = []  # What else has begun meanwhile. It may be the work of somebody else.

    def add(self, sid):
        self.paihuo.count(sid)
        self.sids.append(sid)

    def look(self):
        """Not only at the end: a session no longer shows its task once it has an answer."""
        self.others = []
        for row in self.paihuo.new_rows(self.taker, self.before.union(self.sids)):
            if self.nonce in "%s %s" % ((row.get("preview") or {}).get("user"), row.get("result")):
                self.add(row["sid"])
            else:
                self.others.append(row)

    def look_for(self, said):
        """The one that was over before anybody looked: nothing else has begun, and the giver repeats its words."""
        if not self.sids and len(self.others) == 1 and bare(said) and bare(said) == bare(self.others[0].get("result")):
            self.add(self.others.pop()["sid"])


def try_pair(paihuo, giver, taker, by, limit):
    """The exit code of the giver. The taker has to do its task, and its words have to come back through the giver."""
    nonce = secrets.token_hex(4)
    given = Given(paihuo, taker, nonce)
    sid = paihuo.start(giver, words_for(paihuo, by, taker, PROBE % (nonce, nonce), limit))
    try:
        try:
            said, result = paihuo.finish(sid, 2 * limit, given.look)
        finally:
            given.look()
        given.look_for(result)
        exit_code, words = said.get("process_exit_code"), "%s says: %s" % (giver, result or "nothing")
        if not given.sids:
            others = ", ".join(row["sid"] for row in given.others)  # They stay, for they may not be ours.
            perhaps = ", only %s, which may be another one" % others if others else ""
            reason = "no task with this word was seen at %s%s, but %s" % (taker, perhaps, words)
            raise Trouble("not_given", reason, exit_code=exit_code)
        # The giver knows the right answer from its own task. The last one counts, if it has tried again.
        end = paihuo.end_of(given.sids[-1], LOOK_SEC)
        if end is None:
            raise Trouble("not_over", "%s is still at work, but %s" % (taker, words), exit_code=exit_code)
        try:
            check(*end, nonce)
        except Trouble as exc:
            raise Trouble(exc.code, "%s: %s" % (taker, exc), exit_code=exit_code) from None
        return check(said, result, nonce)
    finally:
        for each in [sid] + given.sids:
            paihuo.archive(each)


def row_of(paihuo, source, target, attempt):
    """Makes one attempt, and says what came of it."""
    row = {"source": source, "target": target, "status": "passed", "code": "", "reason": "", "exit_code": None}
    began = time.monotonic()
    try:
        row["exit_code"] = attempt()
    except Trouble as exc:
        row.update(status=exc.status, code=exc.code, reason=paihuo.shown(exc), exit_code=exc.exit_code)
    row["seconds"] = round(time.monotonic() - began, 1)
    line = "%s -> %s: %s %s" % (source, target, row["status"], row["reason"])
    sys.stderr.write(line.rstrip() + "\n")
    return row


def try_all(paihuo, ready, pairs, by, limit):
    """The rows of all attempts. Ctrl-C ends what runs."""
    rows, pool = [], concurrent.futures.ThreadPoolExecutor(AT_ONCE)

    def alone(target):
        return row_of(paihuo, "paihuo", target, lambda: try_alone(paihuo, target, limit))

    def pair(giver, taker):
        """In the same pool, so that Ctrl-C reaches it as well."""
        return row_of(paihuo, giver, taker, lambda: try_pair(paihuo, giver, taker, by, limit))

    try:
        rows += pool.map(alone, ready)
        works = {row["target"] for row in rows if row["status"] == "passed"}
        for giver, taker in pairs:
            idle = [name for name in (giver, taker) if name not in works]
            if idle:
                reason = "%s has not done its own task" % " and ".join(idle)
                rows.append({"source": giver, "target": taker, "status": "skipped", "code": "not_alone", "reason": reason})
            else:
                rows.append(pool.submit(pair, giver, taker).result())
    except KeyboardInterrupt:
        sys.stderr.write("ending what runs. It takes up to %d seconds if an agent is just opening a session.\n" % OPEN_SEC)
        raise
    finally:
        paihuo.is_ending.set()
        paihuo.archive_all()  # Whoever waits for one of them hears at once that it is over.
        pool.shutdown(cancel_futures=True)
        paihuo.archive_all()  # What was just being started.
        if paihuo.open:
            sys.stderr.write("could not archive: %s\n" % ", ".join(sorted(paihuo.open)))
    return rows


def table(rows):
    lines = [("SOURCE", "TARGET", "STATUS", "SECONDS", "EXIT", "CODE", "REASON")]
    for row in rows:
        values = [row.get(key) for key in ("source", "target", "status", "seconds", "exit_code", "code", "reason")]
        lines.append(["" if value is None else str(value) for value in values])
    widths = [max(len(line[n]) for line in lines) for n in range(6)]
    return "\n".join("  ".join([v.ljust(w) for v, w in zip(line, widths)] + [line[6]]).rstrip() for line in lines)


def run(options, say):
    """The report. `say` is for what a reader wants to know before the end."""
    away = [name for name in options.givers if "/" in name]
    if away:  # The paihuo that it can reach is another one.
        raise Stop(2, "--from names agents of this computer only, not " + ", ".join(away))
    folder = os.path.abspath(os.path.expanduser(options.dir))
    port, scanned = scan(folder, options.port)
    paihuo = Paihuo(folder, port)
    givers = options.givers or may_work(folder)
    try:
        listed = paihuo.rows("targets")
    except Trouble as exc:
        raise Stop(3, paihuo.shown(exc)) from None
    named = options.targets and options.targets | set(options.givers)
    ready, left_out = look(listed, scanned, named)
    unknown = set(options.givers) - set(ready) - {row["target"] for row in left_out}
    if unknown:
        raise Stop(2, "paihuo knows no target " + ", ".join(sorted(unknown)))
    pairs = pairs_of(ready, givers, options.pairs)
    tasks = len(ready) + 2 * len(pairs)
    counts = many(tasks, "task"), many(len(ready), "target"), many(len(pairs), "pair")
    seconds = many(options.timeout, "second")
    say(("This would send" if options.dry_run else "This sends") + " up to %s: %s alone, and %s with two tasks each." % counts)
    say("At most %d run at once. A target alone has %s, a pair has twice that." % (AT_ONCE, seconds))
    say("To open a session may take up to %d seconds more, and an agent may start more than it was asked to." % OPEN_SEC)
    if not pairs and options.pairs:
        say("No agent is asked to give a task to another: name one with --from that may run a command.")
    if options.dry_run:
        plan = [("paihuo", target) for target in ready] + pairs
        rows = [{"source": giver, "target": taker, "status": "planned"} for giver, taker in plan]
    else:
        rows = try_all(paihuo, ready, pairs, options.by, options.timeout)
    rows += [dict(row, reason=paihuo.shown(row["reason"])) for row in left_out]
    count = {name: sum(row["status"] == name for row in rows) for name in ("passed", "failed", "skipped")}
    is_good = not count["failed"] and bool(ready if options.dry_run else count["passed"])
    return dict({"ok": is_good, "dry_run": options.dry_run, "tasks": tasks, "sent": paihuo.sent}, **count, rows=rows)


def many(number, word):
    return "%d %s" % (number, word if number == 1 else word + "s")


def names(text):
    found = [name.strip() for name in text.split(",") if name.strip()]
    if not found:  # Such as an empty variable. Without the option it would be all of them.
        raise argparse.ArgumentTypeError("it names no target")
    return found


def number(least):
    def read(text):
        value = int(text)
        if value < least:
            raise ValueError
        return value

    read.__name__ = "whole number from %d" % least  # argparse says it after "invalid".
    return read


def options_of(argv):
    parser = argparse.ArgumentParser(description="Try the real agents of this computer through paihuo. It costs tokens.")
    home = os.environ.get("PAIHUO_HOME") or "~/.paihuo"
    parser.add_argument("--dir", default=home, help="the folder of the paihuo that runs (%(default)s)")
    parser.add_argument("--port", type=number(1), help="its port, if it is not the one that `paihuo status` shows")
    parser.add_argument("--dry-run", action="store_true", help="say what would be tried, and send nothing")
    parser.add_argument("--targets", type=names, default=[], help="only these, with commas between them")
    parser.add_argument("--from", dest="givers", type=names, default=[], help="who gives a task to another")
    parser.add_argument("--pairs", type=number(0), default=2, help="how many of them at most (%(default)s)")
    parser.add_argument("--by", choices=sorted(WAYS), default="http", help="how they give it: `paihuo run`, or the tools")
    late = "seconds for one task; a pair has twice that (%(default)s)"
    parser.add_argument("--timeout", type=number(1), default=120, help=late)
    parser.add_argument("--json", action="store_true", help="print one line of JSON")
    options = parser.parse_args(argv)
    options.targets = set(options.targets)
    return options


def main(argv=None):
    options = options_of(argv)

    def say(text):
        print(text, file=sys.stderr if options.json else sys.stdout, flush=True)

    try:
        report = run(options, say)
    except Stop as exc:
        if options.json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            sys.stderr.write("error: %s\n" % exc)
        return exc.code
    except KeyboardInterrupt:
        sys.stderr.write("stopped\n")
        return 130
    if options.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print("\n" + table(report["rows"]) + "\n")
        count = "%(passed)d passed, %(failed)d failed, %(skipped)d skipped; " % report
        print(count + "%s sent" % many(report["sent"], "task"))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
