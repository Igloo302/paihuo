"""The agent that the checks use. It runs nothing and asks nobody.

    agent.py <state> cli [--new <id> | --resume <id>] <message>
    agent.py <state> resume | load      (ACP; the word is how it opens an old session)

Like a real agent it keeps its conversations itself, here in the folder <state>. The
first word of a message says what it does, see turn(). It ends when <state> is gone,
so none is left even if the server has a mistake.
"""

import fcntl
import json
import os
import signal
import sys
import time
import uuid

STATE, WAY = sys.argv[1:3]
KINDS = ("allow_once", "allow_always", "reject_once", "reject_always")
LOCKS = []  # They are held until the process ends.


def nap():
    time.sleep(0.05)
    if not os.path.isdir(STATE):
        os._exit(1)


def alive(name):
    """Lock a file until this process ends. So the checker sees when it has."""
    path = os.path.join(STATE, name)
    LOCKS.append(open(path + ".new", "w"))
    fcntl.flock(LOCKS[-1], fcntl.LOCK_EX)
    os.rename(path + ".new", path)  # From the first moment on it is locked.


def child(name):
    """What an agent has started, and what does not care for a friendly signal."""
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, signal.SIG_IGN)
    alive(name)
    while True:
        nap()


def save(talk, heard):
    with open(os.path.join(STATE, talk + ".json"), "w") as fh:
        json.dump({"folder": os.getcwd(), "heard": heard}, fh)


def known(talk):
    """The messages of a conversation. Like real agents it knows them only in their folder."""
    with open(os.path.join(STATE, talk + ".json")) as fh:
        saved = json.load(fh)
    if saved["folder"] != os.getcwd():
        raise LookupError("no such conversation in " + os.getcwd())
    return saved["heard"]


def turn(talk, message, ask):
    """Take a message and return the conclusion."""
    heard = known(talk) + [message]
    save(talk, heard)
    word, _space, rest = message.partition(" ")
    if word == "fail":
        sys.exit("no credit left")
    if word == "ask":
        return ask()
    if word == "variables":  # Which of these it has, never what is in them.
        return " ".join(name for name in rest.split() if name in os.environ)
    if word == "hold":  # Until the checker writes the file <rest>.go.
        alive(rest)
        while not os.path.exists(os.path.join(STATE, rest + ".go")):
            nap()
    if word in ("hang", "stay"):  # With "stay" the turn ends, but not the child.
        import subprocess  # Few turns need it, and it takes a while.

        alive(rest)
        command = [sys.executable, "-B", os.path.abspath(__file__), STATE, "child", rest + "-child"]
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        while word == "hang":
            nap()
    return "heard " + ", ".join(heard)


def cli(args):
    if args[0] in ("--new", "--resume"):
        way, talk, message = args
    else:
        way, talk, [message] = "", uuid.uuid4().hex, args
        print(json.dumps({"id": talk}), flush=True)
    if way != "--resume":
        save(talk, [])
    print("RESULT: " + turn(talk, message, ask=None), flush=True)


def send(**fields):
    print(json.dumps(dict(fields, jsonrpc="2.0")), flush=True)


def say(talk, text):
    update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    send(method="session/update", params={"sessionId": talk, "update": update})


def ask_for_permission(talk):
    """The kind of the option that was chosen. The ids do not tell which is which."""
    options = [{"optionId": str(n), "name": "n", "kind": kind} for n, kind in enumerate(KINDS)]
    params = {"sessionId": talk, "toolCall": {"toolCallId": "t"}, "options": options}
    send(id="ask", method="session/request_permission", params=params)
    outcome = json.loads(sys.stdin.readline())["result"]["outcome"]
    return KINDS[int(outcome["optionId"])] if "optionId" in outcome else outcome["outcome"]


def answer(method, params):
    """The result of an ACP request."""
    talk = params.get("sessionId")
    if method == "initialize":
        can = {"loadSession": WAY == "load"}
        can["sessionCapabilities"] = {"resume": {}} if WAY == "resume" else {}
        return {"protocolVersion": 1, "agentCapabilities": can}
    if "cwd" in params:
        os.chdir(params["cwd"])
    if method == "session/new":
        talk = uuid.uuid4().hex
        save(talk, [])
        return {"sessionId": talk}
    if method == "session/" + WAY:
        for message in known(talk) if WAY == "load" else ():  # ACP wants the old ones again.
            say(talk, "RESULT: an old answer to %s\n" % message)
        return {}
    if method == "session/prompt":
        text = turn(talk, params["prompt"][0]["text"], lambda: ask_for_permission(talk))
        say(talk, "RESULT: %s\n" % text)
        return {"stopReason": "end_turn"}
    raise LookupError("unknown method " + method)


def acp():
    for line in iter(sys.stdin.readline, ""):
        call = json.loads(line)
        if "id" in call and "method" in call:
            try:
                send(id=call["id"], result=answer(call["method"], call.get("params") or {}))
            except (LookupError, OSError) as exc:
                send(id=call["id"], error={"code": -32602, "message": str(exc)})


if __name__ == "__main__":
    if WAY == "child":
        child(sys.argv[3])
    elif WAY == "cli":
        cli(sys.argv[3:])
    else:
        acp()
