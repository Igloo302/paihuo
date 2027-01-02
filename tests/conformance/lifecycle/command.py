"""Start and stop a server in throwaway folders, to check what does not show from outside.

    python3 tests/conformance/lifecycle --copy paihuo.py --copy paihuo_platform.py python3 paihuo.py

The command has to be the server itself, not a shell or a program that starts it. It
runs in a new folder, has to keep its files there, and gets PAIHUO_PORT. A server that
looks for them next to its program needs a --copy of that program, and no path in the
command, as above.

Exit code: 0 if no check failed, 1 if one did, 2 for wrong usage or if the command does
not start a server like that.
"""

import argparse
import json
import signal
import sys
from concurrent.futures import ThreadPoolExecutor

from ..client import Stop, brief
from ..command import LINE_MAX, outcome, report
from .checks import CHECKS
from .router import Router, installed

JOBS = 4  # Most of the time the checks wait. With more, a small computer gets too slow.
# These take longest, so they begin first. At the end one of them would run alone.
LONG_ONES = ("kill-send", "group-limit", "group-end", "group-stop", "turn-limit")


def each_check(func, jobs):
    """Calls func for each check, and yields what it gives in the order of CHECKS."""
    with ThreadPoolExecutor(jobs) as pool:
        first = sorted(CHECKS, key=lambda item: item.name not in LONG_ONES)
        works = {item.name: pool.submit(func, item) for item in first}
        try:
            for item in CHECKS:
                yield works[item.name].result()
        finally:  # If nobody reads on, those that have not begun would take a while.
            for work in works.values():
                work.cancel()


def visit(item, command, copies=()):
    """The row of one check, which gets a server of its own."""
    try:
        with Router(command, copies) as router:
            router.up()
            status, came = outcome(item, router)
    except Stop as exc:
        status, came = "FAIL", str(exc)
    row = {"section": item.section, "check": item.name, "status": status}
    return dict(row, expected=item.expected, got=brief(came, LINE_MAX))


def run(command, copies, as_json):
    rows = []
    for row in each_check(lambda item: visit(item, command, copies), JOBS):
        rows.append(row)
        if not as_json:
            line = "%(status)-4s  %(section)-3s  %(check)s: expected %(expected)s; got %(got)s"
            print(line % row, flush=True)
    return report(rows, as_json, None)


def trial(command, copies):
    """Stop if this command starts no server, or one that the checks could not end."""
    if installed(command):
        raise Stop("%s belongs to a paihuo that is in use: see --copy" % installed(command))
    with Router(command, copies) as router:
        router.up()
        router.end(signal.SIGKILL)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Check a paihuo against SPEC.md that this command starts and stops itself."
    )
    more = "a file or folder to copy into the folder of the server first; may be repeated"
    parser.add_argument("--copy", metavar="PATH", action="append", default=[], help=more)
    parser.add_argument("--json", action="store_true", help="print one line of JSON")
    parser.add_argument("server", nargs="...", help="the command that starts the server")
    options = parser.parse_args(argv)
    if not options.server:
        parser.error("the command that starts the server is missing")
    try:
        # In a thread, as all checks: a signal breaks off only the main one.
        with ThreadPoolExecutor(1) as pool:
            pool.submit(trial, options.server, options.copy).result()
    except Stop as exc:
        if options.json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            sys.stderr.write("error: %s\n" % exc)
        return 2
    return run(options.server, options.copy, options.json)
