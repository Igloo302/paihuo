#!/usr/bin/env python3
"""ACP stub whose behaviour is picked by argv[1]. Stdlib only."""

import os
import sys
import time

import stub_json as json


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def update(kind, **fields):
    send(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": "s", "update": dict(fields, sessionUpdate=kind)},
        }
    )


def chunk(text, **fields):
    update("agent_message_chunk", content={"type": "text", "text": text}, **fields)


def spawn_stubborn_child():
    """Start a child that ignores SIGTERM and return its pid once it is ready."""
    code = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('ready', flush=True); time.sleep(30)"
    )
    import subprocess  # Few need it, and it takes as long as all else at the start.

    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
    child.stdout.readline()
    return child.pid


def ask_permission(size):
    """Send one permission request and return the option paihuo picked."""
    kinds = ("allow_once", "allow_always", "reject_once", "reject_always")
    send(
        {
            "jsonrpc": "2.0",
            "id": 9001,
            "method": "session/request_permission",
            "params": {
                "sessionId": "s",
                "toolCall": {"toolCallId": "t", "rawInput": {"content": "x" * size}},
                "options": [{"optionId": k, "name": k, "kind": k} for k in kinds],
            },
        }
    )
    outcome = json.loads(sys.stdin.readline())["result"]["outcome"]
    return outcome.get("optionId") or outcome["outcome"]


def say(mode, turn, prompt):
    if mode == "echo" or (mode == "silent" and turn > 1):
        chunk(prompt)
    elif mode == "silent":
        pass
    elif mode == "long":
        for n in range(400):
            chunk("line %04d %s\n" % (n, "x" * 40))
        chunk("RESULT: long ok\n")
    elif mode == "wide":
        chunk("w" * 20000 + "\n")
    elif mode == "emoji":
        chunk("hi \ud83d")
        chunk("\ude00 done\nRESULT: emoji ok\n")
    elif mode == "lone":
        chunk("bad \ud83d")
        chunk("tail\nRESULT: lone ok\n")
    elif mode == "first-only":
        chunk("RESULT: first\n" if turn == 1 else "no result line here\n")
    elif mode == "tool-between":
        chunk("Let me run the tests.")
        update("tool_call", toolCallId="t", title="npm test", status="pending")
        update("tool_call_update", toolCallId="t", status="completed")
        chunk("RES")
        chunk("ULT: tests pass")
    elif mode == "message-ids":
        chunk("First message.", messageId="a")
        chunk("RESULT: second", messageId="b")
        chunk(" message", messageId="b")
    elif mode == "same-message":
        chunk("RESULT: 12 tests", messageId="a")
        update("tool_call_update", toolCallId="t", status="completed")
        chunk(" pass", messageId="a")
    elif mode == "update-inside-text":
        update("tool_call", toolCallId="t", title="build", status="in_progress")
        chunk("RESULT: fixed ")
        update("tool_call_update", toolCallId="t", status="completed")
        chunk("3 of 5 bugs")
    elif mode in ("quiet-tool", "quiet-pending-tool"):
        status = "pending" if mode == "quiet-pending-tool" else "in_progress"
        update("tool_call", toolCallId="t", title="build", status=status)
        time.sleep(1.2)
        update("tool_call_update", toolCallId="t", status="completed")
        chunk("RESULT: built\n")
    elif mode == "quiet":
        time.sleep(5)
    elif mode == "refusal":
        chunk("I will not do that.\n")
    elif mode == "permission":
        chunk("RESULT: %s\n" % ask_permission(10))
    elif mode == "big-permission":
        chunk("RESULT: %s\n" % ask_permission(1500000))
    elif mode == "cwd":
        chunk("RESULT: %s\n" % os.getcwd())
    elif mode == "stubborn-child":
        chunk("RESULT: %d\n" % spawn_stubborn_child())
    elif mode == "huge-line":
        chunk("x" * 5000000)
    else:
        chunk("RESULT: ok %d\n" % turn)


def main():
    mode = sys.argv[1]
    if mode == "crash":
        sys.stderr.write("stub: missing credentials\n")
        sys.stderr.flush()
        sys.exit(3)
    turn = 0
    open_prompt = None
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        method = msg.get("method")
        reply = {"jsonrpc": "2.0", "id": msg.get("id")}
        if method == "initialize":
            result = {"protocolVersion": 2 if mode == "v2" else 1}
            if mode == "auth":
                result["authMethods"] = [
                    {"id": "login", "name": "Log in", "description": "Run stub login"}
                ]
            send(dict(reply, result=result))
        elif method == "session/new":
            if mode == "slow-start":
                time.sleep(0.5)
            if mode == "cwd" and msg["params"]["cwd"] != os.getcwd():
                error = {"code": -32602, "message": "cwd is not where I run"}
                send(dict(reply, error=error))
                continue
            if mode == "auth":
                error = {"code": -32000, "message": "Authentication required"}
                send(dict(reply, error=error))
                continue
            send(dict(reply, result={"sessionId": "s"}))
            if mode == "deaf":
                time.sleep(30)
        elif method == "session/prompt":
            if mode == "crash-with-child":
                import subprocess

                subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
                os._exit(3)
            if mode == "crash-in-turn":
                os._exit(5)
            if mode == "wrapped-error":
                error = {"code": -32603, "message": "Internal error"}
                error["data"] = {"details": "余额不足"}
                send(dict(reply, error=error))
                continue
            if mode == "bad-text-error":
                error = {"code": -32603, "message": "cut off \ud83d"}
                send(dict(reply, error=error))
                continue
            if mode == "result-then-error":
                chunk("RESULT: all good\n")
                error = {"code": -32603, "message": "rate limited"}
                send(dict(reply, error=error))
                continue
            if mode in ("hang", "exit-on-cancel"):
                continue
            if mode == "cancellable":
                open_prompt = reply
                continue
            turn += 1
            if mode == "rpc-error" and turn == 1:
                send(dict(reply, error={"code": -32603, "message": "rate limited"}))
                continue
            if mode == "slow-second" and turn > 1:
                time.sleep(0.6)
            say(mode, turn, msg["params"]["prompt"][0]["text"])
            stop = {"refusal": "refusal", "gives-up": "cancelled"}.get(mode, "end_turn")
            send(dict(reply, result={"stopReason": stop}))
            if mode == "late-words":
                time.sleep(0.3)
                chunk("late words\n")
            if mode == "exit-after":
                return
            if mode == "exit-slowly":
                os.close(1)
                time.sleep(0.3)
                os._exit(6)
        elif method == "session/cancel" and mode == "exit-on-cancel":
            sys.exit(7)
        elif method == "session/cancel" and open_prompt:
            chunk("RESULT: stopped early\n")
            send(dict(open_prompt, result={"stopReason": "cancelled"}))


if __name__ == "__main__":
    main()
