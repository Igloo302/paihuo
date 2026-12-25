#!/usr/bin/env python3
"""Stands in for the command that shows a conversation in an app.

argv: STATE_DIR ID. It notes every call in STATE_DIR/opened.log and, as the real one
may do, refuses to work without a terminal. The file STATE_DIR/open-how picks what it
does then.
"""

import json
import os
import subprocess
import sys
import time

# An app that writes to the terminal of the command, and notes that it still can.
APP = """
import sys, time
for _ in range(3000):
    print("x" * 999, flush=True)
    with open(sys.argv[1], "a") as fh:
        fh.write(".")
    time.sleep(0.01)
"""


def picked():
    try:
        with open(os.path.join(state, "open-how")) as fh:
            return fh.read()
    except FileNotFoundError:
        return ""


state, own = sys.argv[1:]
with open(os.path.join(state, "opened.log"), "a") as fh:
    fh.write(json.dumps({"id": own, "cwd": os.getcwd()}) + "\n")
if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
    sys.exit("needs a terminal")
how = picked()
if how == "wait":  # For another word.
    while how in ("wait", ""):
        time.sleep(0.02)
        how = picked()
if how == "fail":
    sys.exit("No conversation found\nwith session ID: " + own)
left = os.getpid()  # What may stay behind.
if how == "app":  # The app itself goes on when the command has ended.
    lives = os.path.join(state, "app-lives")
    left = subprocess.Popen([sys.executable, "-c", APP, lives]).pid
with open(os.path.join(state, "left.pid"), "w") as fh:
    fh.write(str(left))
if how == "hang":
    print("Download the app? [y/n] ", end="", flush=True)
    time.sleep(30)
print("Opening session " + own)
