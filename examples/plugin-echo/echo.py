#!/usr/bin/env python3
"""The smallest plugin for paihuo that is worth copying. Stdlib only.

paihuo starts it once for every session and talks to it in lines of JSON:
requests come in on stdin, answers go out on stdout. Nothing else may go to
stdout; notes for people go to stderr. docs/plugins.md explains every message.
"""

import json
import sys
import threading

PAUSE_SEC = 0.02  # Between two pieces of an answer.
WRITING = threading.Lock()


def send(message):
    """Write one message as one line, at once."""
    with WRITING:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()


def answer(request, result):
    send({"jsonrpc": "2.0", "id": request["id"], "result": result})


def refuse(request, code, reason):
    error = {"code": code, "message": reason}
    send({"jsonrpc": "2.0", "id": request["id"], "error": error})


def say(session_id, text):
    """Send a piece of the answer. paihuo shows it while the turn still runs."""
    content = {"type": "text", "text": text}
    update = {"sessionUpdate": "agent_message_chunk", "content": content}
    params = {"sessionId": session_id, "update": update}
    send({"jsonrpc": "2.0", "method": "session/update", "params": params})


class Session(object):
    """What this program knows about its only session."""

    def __init__(self, params):
        told = params.get("_meta", {}).get("paihuo", {})
        self.target = told.get("target", "plain")
        self.model = told.get("model")  # Only if the task names one.
        self.turns = 0
        self.cancelled = threading.Event()
        self.worker = None

    def begin(self, request):
        """Answer in a thread, so that a cancel is read in the meantime."""
        self.cancelled.clear()
        self.turns += 1
        self.worker = threading.Thread(target=self.run_turn, args=(request,))
        self.worker.start()

    def run_turn(self, request):
        params = request["params"]
        parts = [part.get("text", "") for part in params["prompt"]]
        text = "".join(parts)
        if self.target == "loud":
            text = text.upper()
        name = "echo (%s)" % self.model if self.model else "echo"
        for piece in ("%s, turn %d: %s" % (name, self.turns, text)).split(" "):
            say(params["sessionId"], piece + " ")
            if self.cancelled.wait(PAUSE_SEC):
                answer(request, {"stopReason": "cancelled"})
                return
        # /show?extract=result, /wait and /sessions look for the last such line.
        say(params["sessionId"], "\nRESULT: words sent back: %d\n" % len(text.split()))
        answer(request, {"stopReason": "end_turn"})

    def end(self):
        """Stop the turn, if there is one, and wait for its last message."""
        self.cancelled.set()
        if self.worker:
            self.worker.join()


def main():
    session = None
    for line in sys.stdin:
        message = json.loads(line)
        method = message.get("method")
        if method == "initialize":
            answer(message, {"protocolVersion": 1})
        elif method == "session/new":
            session = Session(message["params"])
            answer(message, {"sessionId": "echo-1"})
        elif method == "session/prompt":
            session.begin(message)
        elif method == "session/cancel" and session:
            session.cancelled.set()
        elif "id" in message:
            refuse(message, -32601, "method not found")
    # paihuo has closed stdin, or is gone: nobody needs this program any more.
    if session:
        session.end()


if __name__ == "__main__":
    main()
