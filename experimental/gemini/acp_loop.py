"""The ACP side of a plugin that drives a page: one turn at a time, in a thread.

The plugins in experimental/ all have this file. The copies are the same, and a test
keeps them so: a plugin is one folder that is copied alone.
"""

import fcntl
import json
import os
import pathlib
import signal
import sys
import threading

NO_LIMIT = 86400  # For the modules: paihuo has the time limit, and cancels.
WRITING = threading.Lock()
SELF = open(__file__, "rb")  # Locked from the first turn to the end of the process.


def send(message):
    with WRITING:
        sys.stdout.write(json.dumps(dict(message, jsonrpc="2.0")) + "\n")
        sys.stdout.flush()


def refuse(request, exc, code=-32000):
    reason = " ".join(str(exc).split()) or type(exc).__name__
    send({"id": request["id"], "error": {"code": code, "message": reason}})


def update(session, kind, **fields):
    params = {"sessionId": session, "update": dict(fields, sessionUpdate=kind)}
    send({"method": "session/update", "params": params})


def wait_for_the_last_one(stop):
    """Until no other process of this plugin is left, 5 seconds at most.

    One that a dead paihuo has left behind still stops its answer, and would stop
    the next one as well.
    """
    for _ in range(50):
        try:
            fcntl.flock(SELF, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            if stop.wait(0.1):
                return


def one_turn(request, turn, stop, cancelled, told):
    params = request["params"]
    session = params["sessionId"]
    prompt = "".join(part.get("text", "") for part in params["prompt"])
    # While a tool call is open, paihuo does not take silence for a fault.
    update(session, "tool_call", toolCallId="turn", title="Waiting", status="pending")
    try:
        wait_for_the_last_one(stop)
        done = turn(prompt, stop, session, told)
        if done["status"] == "stopped" and not cancelled.is_set():
            raise RuntimeError("the plugin was ended")
        if done["status"] != "stopped" and not done["text"].strip():
            raise RuntimeError("the answer is empty")
        text = done["text"]
        if text and done["status"] == "stopped":
            text += "\nRESULT: FAIL stopped"  # Its own conclusion may be cut off.
        parts = [{"type": "text", "text": text}] if text else []
        for path in done.get("files", ()):
            uri, name = pathlib.Path(path).as_uri(), os.path.basename(path)
            parts.append({"type": "resource_link", "uri": uri, "name": name})
        for content in parts:
            update(session, "agent_message_chunk", content=content)
    except Exception as exc:
        refuse(request, exc)
    else:
        reason = "cancelled" if done["status"] == "stopped" else "end_turn"
        send({"id": request["id"], "result": {"stopReason": reason}})


def serve(begin, turn, resume=None, leave=None):
    """Talk to paihuo until it closes stdin.

    begin(told) returns the id of a new session. turn(prompt, stop, id, told) returns
    the status, the text and, if there are any, the files. resume(id, told) raises if
    the session is gone; without it paihuo cannot open one again. leave(told) comes at
    the end of a process that had a turn: the session may go on in another one, so it
    keeps what that needs. `told` is _meta.paihuo, with what a later prompt has changed;
    in a turn, `named` in it lists what has come with this very task.
    """
    can = {"sessionCapabilities": {"resume": {}}} if resume else {}
    stop, cancelled, told, named = threading.Event(), threading.Event(), {}, {}
    worker = None
    # paihuo waits 3 seconds after a cancel, and 2 more after this signal. The turn
    # uses them to stop the answer: Python exits when its thread has ended.
    signal.signal(signal.SIGTERM, lambda *_args: sys.exit())
    try:
        for line in sys.stdin.buffer:
            message = json.loads(line)
            method, params = message.get("method"), message.get("params") or {}
            if method == "initialize":
                result = {"protocolVersion": 1, "agentCapabilities": can}
                send({"id": message["id"], "result": result})
            elif method == "session/new":
                told = named = params["_meta"]["paihuo"]
                try:
                    result = {"sessionId": begin(told)}
                except Exception as exc:
                    refuse(message, exc)
                else:
                    send({"id": message["id"], "result": result})
            elif method == "session/resume" and resume:
                told = params["_meta"]["paihuo"]
                try:
                    resume(params["sessionId"], told)
                except Exception as exc:
                    refuse(message, exc, -32002)
                else:
                    send({"id": message["id"], "result": {}})
            elif method == "session/prompt":
                stop.clear()
                cancelled.clear()
                named = dict(named, **(params.get("_meta") or {}).get("paihuo", {}))
                told = dict(told, **named)
                args = (message, turn, stop, cancelled, dict(told, named=list(named)))
                named = {}
                worker = threading.Thread(target=one_turn, args=args)
                worker.start()
            elif method == "session/cancel":
                cancelled.set()
                stop.set()
            elif "id" in message:
                refuse(message, "method not found", -32601)
    finally:
        stop.set()
        if leave and worker:
            worker.join()
            leave(told)
