#!/usr/bin/env python3
"""A plugin whose behaviour is picked by its target. Stdlib only.

    stub_plugin.py <file for the lines it is sent> [behaviour at the start]

An ACP agent is not told a target: "as-env" makes it do what the target env does.
"""

import os
import sys
import time

import stub_json as json

# What it says it can do if its behaviour at the start is called like that.
CAN = {
    "resume": {"sessionCapabilities": {"resume": {}}},
    "choosy": {"sessionCapabilities": {"resume": {}}},
    "load": {"loadSession": True},
}


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def update(kind, **fields):
    params = {"sessionId": "s", "update": dict(fields, sessionUpdate=kind)}
    send({"jsonrpc": "2.0", "method": "session/update", "params": params})


def chunk(text):
    update("agent_message_chunk", content={"type": "text", "text": text})


def hand_back(uri):
    link = {"type": "resource_link", "name": "a file", "uri": uri}
    update("agent_message_chunk", content=link)


def do_files(folder, asked):
    """Make files and links, then hand back addresses. $F is the folder."""
    for name in asked.get("make", ()):
        path = os.path.join(folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w"):
            pass
    for name, to in asked.get("link", {}).items():
        os.symlink(to.replace("$F", folder), os.path.join(folder, name))
    for uri in asked.get("hand", ()):
        hand_back(uri.replace("$F", folder or "") if isinstance(uri, str) else uri)


def replay(folder):
    """session/load sends the old conversation again, with all its files."""
    from urllib.parse import quote  # Only here, for it takes a while.

    chunk("RESULT: replayed\n")
    for name in os.listdir(folder):
        hand_back("file://%s/%s" % (folder, quote(name)))


def garbage():
    """Everything that does not belong on stdout, around a good answer."""
    for piece in (b"debug: hello\n", b"\n", b"\xff\xfe\n", b"[1, 2]\n", b"7\n"):
        os.write(1, piece)
    for obj in ({}, {"id": 99, "result": {}}, {"method": "no/such"}):
        send(obj)
    update("agent_message_chunk", content=None)
    chunk("RESULT: still here\n")
    os.write(1, b'{"half": \n')


def ask():
    kinds = ("allow_once", "reject_once")
    options = [{"optionId": kind, "name": kind, "kind": kind} for kind in kinds]
    params = {"sessionId": "s", "toolCall": {"toolCallId": "t"}, "options": options}
    request = {"jsonrpc": "2.0", "id": "q1", "method": "session/request_permission"}
    send(dict(request, params=params))
    outcome = json.loads(sys.stdin.readline())["result"]["outcome"]
    chunk("RESULT: %s\n" % (outcome.get("optionId") or outcome["outcome"]))


def right_names(prompt):
    """The names in the JSON object of the prompt that have that value here."""
    asked = json.loads(prompt)
    found = [name for name in sorted(asked) if os.environ.get(name) == asked[name]]
    chunk("RESULT: %s\n" % ",".join(found))


def say(target, turn, prompt):
    if target == "garbage":
        garbage()
    elif target == "ask":
        ask()
    elif target == "env":
        right_names(prompt)
    elif target == "where":
        chunk("RESULT: %s\n" % os.getcwd())
    elif target == "pid":
        chunk("RESULT: %d\n" % os.getpid())
    elif target in ("mute", "refusal"):
        pass
    elif target == "files":
        chunk("RESULT: turn %d\n" % turn)
    elif target == "tell":
        chunk("RESULT: my key is ")
        chunk(os.environ.get("ECHO_TOKEN", "") + "\n")
    else:
        chunk("%s heard: %s\n" % (target, prompt))
        chunk("RESULT: turn %d\n" % turn)


def main():
    heard, start = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else ""
    if start == "crash":
        sys.stderr.write("the app is not installed\n")
        sys.stderr.flush()
        sys.exit(3)
    if start == "stubborn":
        import signal

        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    session = {} if start == "no-session" else {"sessionId": "s"}
    if start == "tell":
        # As a plugin does that prints its settings to find out what is wrong.
        session["login"] = os.environ.get("ECHO_TOKEN")
        sys.stderr.write("my key is %s\n" % os.environ.get("ECHO_TOKEN"))
        sys.stderr.flush()
    target, turn, waiting, folder, model = "plain", 0, None, None, None
    if start.startswith("as-"):
        target = start[3:]
    for line in sys.stdin:
        with open(heard, "a", encoding="utf-8") as fh:
            fh.write(line)
        msg = json.loads(line)
        method, params = msg.get("method"), msg.get("params") or {}
        reply = {"jsonrpc": "2.0", "id": msg.get("id")}
        model = params.get("_meta", {}).get("paihuo", {}).get("model", model)
        if start == "choosy" and model == "wrong" and "id" in msg:
            send(dict(reply, error={"code": -32000, "message": "unknown model wrong"}))
            continue
        if method == "initialize":
            result = {"protocolVersion": 2 if start == "v2" else 1}
            if start in CAN:
                result["agentCapabilities"] = CAN[start]
            send(dict(reply, result=result))
        elif method in ("session/new", "session/resume", "session/load"):
            told = params.get("_meta", {}).get("paihuo", {})
            target, folder = told.get("target", target), told.get("files")
            if folder:  # It may keep data of its own there, too.
                with open(os.path.join(folder, "own.json"), "w") as fh:
                    fh.write("{}")
            if method == "session/load":
                replay(folder)
            send(dict(reply, result=session))
        elif method == "session/prompt":
            turn += 1
            text = params["prompt"][0]["text"]
            asked = json.loads(text) if target == "files" else {}
            do_files(folder, asked)
            if target == "hang" or asked.get("hang"):
                chunk("on it\n")
                waiting = reply
                continue
            if target == "die":
                sys.stderr.write("it broke\n")
                sys.stderr.flush()
                os._exit(5)
            if target == "limit":
                send(dict(reply, error={"code": -32603, "message": "rate limited"}))
                continue
            say(target, turn, text)
            reason = "refusal" if target == "refusal" else "end_turn"
            send(dict(reply, result={} if target == "odd" else {"stopReason": reason}))
            if target == "leave":
                return
        elif method == "session/cancel" and waiting:
            chunk("RESULT: stopped early\n")
            send(dict(waiting, result={"stopReason": "cancelled"}))
            waiting = None
    if start == "stubborn":
        time.sleep(30)


if __name__ == "__main__":
    main()
