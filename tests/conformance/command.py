"""Check a running paihuo against SPEC.md.

    python3 tests/conformance http://127.0.0.1:8977 --key-file api-key.txt

Without --target it starts no task. A target named with --target gets up to seven
short messages, more only if the server breaks a rule, in sessions that are archived
at the end; with --queue it gets five more at the same time. Name one that can do no
harm, such as acp:mock with examples/mock_acp.py.

Exit code: 0 if no check failed, 1 if one did, 2 for wrong usage or if no paihuo
answers, or it stops answering, 3 if none failed but the target did not do its first task.
"""

import argparse
import http.client
import json
import sys

from . import basics, control_plane, tasks, batches  # noqa: F401 - They fill CHECKS, in this order.
from .client import CHECKS, HELLO_SEC, Client, Skip, Stop, Visit, Wrong, brief, is_health

LINE_MAX = 400


def outcome(item, visit):
    """(status, what came or why it was skipped)"""
    if item.needs_target and not visit.target:
        return "skip", "no --target was named"
    try:
        return "ok", item.run(visit)
    except Skip as exc:
        return "skip", str(exc)
    except Wrong as exc:
        return "FAIL", str(exc)
    except (OSError, http.client.HTTPException) as exc:
        return "FAIL", "no answer: %s %s" % (type(exc).__name__, exc)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError) as exc:
        return "FAIL", "an answer of another form: %s %s" % (type(exc).__name__, exc)


def row_is(row, target):
    return isinstance(row, dict) and row.get("id") == target


def meet(client, target):
    """Stop before the first check if nothing could be checked.

    The key goes only to a program that answers as paihuo does without it.
    """
    try:
        hello = client.ask("GET", "/health", key="", limit=HELLO_SEC)
        if not is_health(hello):
            raise Stop("no paihuo answers there: GET /health gives %s" % hello)
        if client.ask("GET", "/wait").status == 401:
            raise Stop("the server does not accept the key in the key file")
        rows = client.ask("GET", "/targets").inner().get("targets") if target else None
    except (OSError, http.client.HTTPException) as exc:
        raise Stop("no connection to the server: %s" % exc) from None
    if isinstance(rows, list) and not any(row_is(row, target) for row in rows):
        raise Stop("the server has no target %s: GET /targets lists them" % target)


def read_key(path):
    """The key. An error does not repeat the path: it may be the key itself."""
    try:
        with open(path, encoding="utf-8") as fh:
            key = fh.read().strip()
    except (OSError, ValueError):
        raise Stop("cannot read the key file") from None
    if not key or len(key.split()) != 1:
        raise Stop("the key file must hold the key and nothing else")
    return key


def idle_target(rows, target):
    """Why the target has done nothing that could be checked, or None."""
    for row in rows if target else ():
        if row["check"] in ("start", "wait") and row["status"] == "skip":
            return "%s did not do its first task: %s" % (target, row["got"])
    return None


def report(rows, as_json, error):
    """Print the sum. `error` is the reason if not all of it could be checked."""
    states = [row["status"] for row in rows]
    count = {name: states.count(name) for name in ("ok", "FAIL", "skip")}
    if as_json:
        numbers = {"passed": count["ok"], "failed": count["FAIL"], "skipped": count["skip"]}
        why = {"error": error} if error else {}
        print(json.dumps(dict({"ok": not (count["FAIL"] or error)}, **why, **numbers, checks=rows)))
    else:
        line = "%(ok)d ok, %(FAIL)d failed, %(skip)d skipped" % count
        print(line + ("; " + error if error else ""))
    return 1 if count["FAIL"] else 3 if error else 0


def run(visit, as_json):
    rows, stopped = [], None
    try:
        for item in CHECKS:
            status, came = outcome(item, visit)
            came = brief(came.replace(visit.client.key, "[key]"), LINE_MAX)
            row = {"section": item.section, "check": item.name, "status": status}
            rows.append(dict(row, expected=item.expected, got=came))
            if not as_json:
                word = "skipped:" if status == "skip" else "got"
                line = (status, item.section, item.name, item.expected, word, came)
                print("%-4s  %-3s  %s: expected %s; %s %s" % line, flush=True)
    except Stop as exc:
        stopped = str(exc)
    finally:
        left = visit.tidy()
        if left:
            sys.stderr.write("could not archive: %s\n" % ", ".join(left))
    code = report(rows, as_json, stopped or idle_target(rows, visit.target))
    return 2 if stopped else code


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check a running paihuo against SPEC.md.")
    parser.add_argument("url", help="such as http://127.0.0.1:8977")
    parser.add_argument("--key-file", required=True, help="the file that holds the API key")
    parser.add_argument("--target", help="a target that may get seven short messages")
    parser.add_argument("--queue", action="store_true", help="send it five more at the same time")
    parser.add_argument("--wait", type=int, default=300, help="seconds for one turn (300)")
    parser.add_argument("--json", action="store_true", help="print one line of JSON")
    options, more = parser.parse_known_args(argv)
    if more:  # Not repeated: it may be the key.
        parser.error("too many arguments, or an unknown option")
    if options.queue and not options.target:
        parser.error("--queue needs --target")
    try:
        client = Client(options.url, read_key(options.key_file))
        meet(client, options.target)
    except Stop as exc:
        if options.json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            sys.stderr.write("error: %s\n" % exc)
        return 2
    return run(Visit(client, options.target, options.wait, options.queue), options.json)
