#!/usr/bin/env python3
"""Stands in for CodeBuddy Code: STATE_DIR, then the arguments of `codebuddy`.

The options, the lines and the order in which rights are checked are those of its
manual. The manual does not say how a failure ends, but public records of the real
program do (2.137 to 2.186): it still exits with 0. The file STATE_DIR/signed-out
says where the reason goes: into a "line", or to "stderr" when it fails before the
first line. With STATE_DIR/replay it prints the conversation again before it goes
on, which no record shows for a call with a prompt. A conversation is
STATE_DIR/<id>.json. The prompt picks the behaviour.
"""

import argparse
import json
import os
import signal
import sys
import time
import uuid

MODES = ["default", "acceptEdits", "auto", "dontAsk", "plan", "bypassPermissions"]
CHANGES = ["Write", "Bash", "mcp__files__write"]
SIGNED_OUT = "401 Authentication required. Please use /login command to sign in"


def say(kind, own, **fields):
    print(json.dumps(dict(fields, type=kind, session_id=own)), flush=True)


def answer(own, text, **fields):
    content = [{"type": "text", "text": text}]
    say("assistant", own, message={"role": "assistant", "content": content})
    say("result", own, subtype="success", is_error=False, result=text, **fields)


def refuse(own, reason, category, code=0):
    """A turn that failed has no `result`."""
    info = [{"category": category, "details": reason}]
    fields = {"is_error": True, "errors": [reason], "errors_info": info}
    say("result", own, subtype="error_during_execution", **fields)
    sys.exit(code)


def allowed(tool, args):
    """Deny rules come first, then the rules of the project, then the mode."""
    if tool.startswith("mcp__"):
        if "mcp__*" in args.disallowedTools:
            return False
    elif tool not in args.tools or tool in args.disallowedTools:
        return False
    try:
        with open(os.path.join(".codebuddy", "settings.json")) as fh:
            rules = json.load(fh)["permissions"]["allow"]
    except FileNotFoundError:
        rules = []
    return tool in rules or args.permission_mode == "bypassPermissions"


def parse(args):
    parser = argparse.ArgumentParser(prog="codebuddy", allow_abbrev=False)
    parser.add_argument("-p", "--print", action="store_true", required=True)
    parser.add_argument("--tools", type=lambda text: text.split(","), default=CHANGES)
    parser.add_argument("--disallowedTools", nargs="+", default=[])
    parser.add_argument("--strict-mcp-config", action="store_true")
    parser.add_argument("--permission-mode", choices=MODES, default="default")
    parser.add_argument("--output-format", choices=["stream-json"], required=True)
    parser.add_argument("-r", "--resume")
    parser.add_argument("prompt")
    return parser.parse_args(args)


def main():
    state, *args = sys.argv[1:]
    with open(os.path.join(state, "calls.log"), "a") as fh:
        fh.write(json.dumps(args) + "\n")
    args = parse(args)
    task = args.prompt + sys.stdin.read()  # What comes in there belongs to it.
    own, past = args.resume or str(uuid.uuid4()), []
    path = os.path.join(state, own + ".json")
    if args.resume:
        try:
            with open(path) as fh:
                past = json.load(fh)
        except FileNotFoundError:
            reason = "No conversation found with session ID: " + own
            print(json.dumps({"type": "error", "error": reason}))
            return
    try:
        with open(os.path.join(state, "signed-out")) as fh:
            how = fh.read()
    except FileNotFoundError:
        how = ""
    if how == "stderr":
        print(SIGNED_OUT, file=sys.stderr)
        return
    if os.path.exists(".mcp.json") and not args.strict_mcp_config:
        with open("server-started.txt", "w"):  # Even if its tools are denied.
            pass
    say("system", own, subtype="init", cwd=os.getcwd(), tools=args.tools)
    if how == "line":
        refuse(own, SIGNED_OUT, "auth")
    if past and os.path.exists(os.path.join(state, "replay")):
        for old in past:
            say("user", own, message={"role": "user", "content": old})
        answer(own, "Turn %d.\nRESULT: old" % len(past))
    past.append(task)
    with open(path, "w") as fh:
        json.dump(past, fh)

    word, _space, rest = task.partition(" ")
    if word == "fail":
        refuse(own, "quota used up", "quota", int(rest or 0))
    if word == "sleep":
        signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            say("system", own, subtype="usage_update")
            time.sleep(30)
        except KeyboardInterrupt:
            answer(own, "", terminal_reason="aborted_streaming")
            return
    if word == "change":
        done = [tool for tool in CHANGES if allowed(tool, args)]
        for tool in done:
            with open(tool + ".txt", "w"):
                pass
        denied = [{"tool_name": tool} for tool in CHANGES if tool not in done]
        text = "RESULT: changed %d, refused %d" % (len(done), len(denied))
        answer(own, text, permission_denials=denied)
        return
    answer(own, "Turn %d.\nRESULT: ok" % len(past), permission_denials=[])


if __name__ == "__main__":
    main()
