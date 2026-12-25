#!/usr/bin/env python3
"""Stands in for DeepSeek Harness: STATE_DIR, then the arguments of `dsh`.

It takes only the options that `dsh headless --json` has and writes the same
lines. A conversation is STATE_DIR/<id>.json. The prompt picks the behaviour.
"""

import argparse
import json
import os
import signal
import sys
import time
import uuid


def say(kind, **fields):
    print(json.dumps(dict(fields, type=kind)), flush=True)


def refuse(message):
    say("error", message=message)
    sys.exit("dsh: " + message)


def main():
    state, *args = sys.argv[1:]
    with open(os.path.join(state, "calls.log"), "a") as fh:
        fh.write(json.dumps(args) + "\n")
    parser = argparse.ArgumentParser()
    parser.add_argument("profile", choices=["headless"])
    parser.add_argument("--json", action="store_true", required=True)
    parser.add_argument("--permission-mode", required=True)
    parser.add_argument("--approval-policy", choices=["ask", "never"], required=True)
    parser.add_argument("--session-id")
    parser.add_argument("task")
    args = parser.parse_args(args)
    task, own, past = args.task, args.session_id, {"cwd": os.getcwd(), "tasks": []}
    if own:
        try:
            with open(os.path.join(state, own + ".json")) as fh:
                past = json.load(fh)
        except FileNotFoundError:
            refuse('session "%s" does not exist' % own)
        if past["cwd"] != os.getcwd():
            refuse("session belongs to another folder")
    own = own or "session-%s" % uuid.uuid4()
    past["tasks"].append(task)
    with open(os.path.join(state, own + ".json"), "w") as fh:
        json.dump(past, fh)

    say("session", sessionId=own, cwd=os.getcwd())
    say("status", phase="turn_start", turn=len(past["tasks"]))
    if task == "sleep":
        signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            say("text", text="I wait")
            time.sleep(30)
        except KeyboardInterrupt:
            # The real one exits with 130 for Ctrl-C and may still write a closing line.
            reason = {"kind": "aborted", "reason": {"kind": "disposed"}}
            say("final", sessionId=own, reason=reason, text="I wait")
            sys.exit(130)
    reason, text = {"kind": "completed"}, ""
    if task == "no key":
        error = {"code": "MISSING_CREDENTIAL", "message": "no API key"}
        reason = {"kind": "error", "error": error}
    else:
        say("thinking", text="I think")
        say("tool_call", callId="1", tool="bash", input={"command": "ls"})
        say("tool_result", callId="1", status="completed", result="a.txt")
        text = "Turn %d.\nRESULT: %s" % (len(past["tasks"]), args.permission_mode)
        if task == "long":
            text = "\u5b57" * 2800 + "\n" + text
        # As the real one does: 8 KiB at most, but the closing line has it all.
        say("text", text=text.encode()[:8192].decode(errors="ignore"))
    say("status", phase="turn_end", turn=len(past["tasks"]), reason=reason)
    say("final", sessionId=own, reason=reason, text=text)
    if task == "no key":
        sys.exit("dsh: MISSING_CREDENTIAL: no API key")


if __name__ == "__main__":
    main()
