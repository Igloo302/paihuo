#!/usr/bin/env python3
"""ACP stub that keeps its conversations on disk. Stdlib only.

    stub_acp_memory.py <state folder> <ways>

The ways are what it says it can do: "resume", "load", "missing" (it says resume,
but does not know the method). next.json in the state folder changes how it opens
an old session, see reopen(). Every call goes into calls.log.
"""

import os
import sys
import time

import stub_json as json

STATE, WAYS = sys.argv[1], sys.argv[2].split(",")


def send(obj):
    data = (json.dumps(obj) + "\n").encode("utf-8")
    while data:
        data = data[os.write(1, data) :]


def update(session, kind, **fields):
    params = {"sessionId": session, "update": dict(fields, sessionUpdate=kind)}
    return {"jsonrpc": "2.0", "method": "session/update", "params": params}


def words(session, text, kind="agent_message_chunk"):
    return update(session, kind, content={"type": "text", "text": text})


def new_id():
    """As str(uuid.uuid4()): that module, too, would take longer than all that is done here."""
    word = os.urandom(16).hex()
    return "-".join((word[:8], word[8:12], word[12:16], word[16:20], word[20:]))


def note(*what):
    with open(os.path.join(STATE, "calls.log"), "a") as fh:
        fh.write(json.dumps(what) + "\n")


def path(session):
    return os.path.join(STATE, session + ".json")


def wait_for(gate):
    while not os.path.exists(gate):
        time.sleep(0.02)
        if not os.path.exists(STATE):
            os._exit(1)  # The test is over.


def ask(session):
    """Ask for a permission and return the answer."""
    kinds = ("allow_once", "reject_once")
    options = [{"optionId": kind, "name": kind, "kind": kind} for kind in kinds]
    params = {"sessionId": session, "toolCall": {"toolCallId": "t"}, "options": options}
    request = {"jsonrpc": "2.0", "id": "q", "method": "session/request_permission"}
    send(dict(request, params=params))
    outcome = json.loads(sys.stdin.readline())["result"]["outcome"]
    return outcome.get("optionId") or outcome["outcome"]


def reopen(method, reply, params):
    """session/load and session/resume."""
    session, how = params["sessionId"], {}
    if os.path.exists(os.path.join(STATE, "next.json")):
        with open(os.path.join(STATE, "next.json")) as fh:
            how = json.loads(fh.read())
    if method == "session/resume" and "missing" in WAYS:
        return send(dict(reply, error={"code": -32601, "message": "Method not found"}))
    if how.get("said"):
        sys.stderr.write(how["said"])
        sys.stderr.flush()
    if how.get("exit"):
        os._exit(how["exit"])
    if how.get("error"):
        return send(dict(reply, error=how["error"]))
    if not os.path.exists(path(session)):
        error = {"code": -32002, "message": "Resource not found"}
        return send(dict(reply, error=dict(error, data={"sessionId": session})))
    with open(path(session)) as fh:
        known = json.loads(fh.read())
    if known["cwd"] != params["cwd"]:
        return send(dict(reply, error={"code": -32602, "message": "another cwd"}))
    if method == "session/load":
        for prompt, answer in known["turns"]:
            send(words(session, prompt, "user_message_chunk"))
            # Never finished: it was running when the session ended.
            send(update(session, "tool_call", toolCallId="old", status="pending"))
            send(words(session, answer + "RESULT: replayed\n"))
    if how.get("ask"):
        note("answer", ask(session))
    if how.get("gate"):
        wait_for(how["gate"])
    send(dict(reply, result={}))
    if how.get("late"):
        time.sleep(0.45)  # Longer than paihuo waits for the agent to be quiet.
        send(words(session, "RESULT: late\n"))
    for _ in range(how.get("trail", 0)):
        time.sleep(0.02)
        send(words(session, "old\nRESULT: replayed late\n"))
    return known


def turn(session, known, prompt):
    """The text of the answer. The prompt is remembered first."""
    known["turns"].append([prompt, "answer\n"])
    with open(path(session), "w") as fh:
        fh.write(json.dumps(known))
    if prompt == "die":
        sys.stderr.write("it broke\n")
        sys.stderr.flush()
        os._exit(9)
    if prompt.startswith("gate "):
        send(words(session, "I look\n"))
        wait_for(prompt[5:])
    if prompt == "daemon":
        import subprocess  # Few need it, and it takes as long as all else at the start.

        # It outlives the agent, with every file that the agent had open.
        sleep = [sys.executable, "-c", "import time; time.sleep(20)"]
        files = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.DEVNULL)
        child = subprocess.Popen(sleep, close_fds=False, start_new_session=True, **files)
        note("daemon", child.pid)
    if prompt == "ask":
        return "RESULT: %s\n" % ask(session)
    if prompt == "quiet":
        return ""
    said = ", ".join(row[0] for row in known["turns"])
    return "I know: %s\nRESULT: %d turns\n" % (said, len(known["turns"]))


def main():
    known, open_prompt = {}, None
    for line in sys.stdin:
        msg = json.loads(line)
        method, params = msg.get("method"), msg.get("params") or {}
        reply = {"jsonrpc": "2.0", "id": msg.get("id")}
        session = params.get("sessionId")
        if method:
            shown = ("cwd", "mcpServers", "sessionId", "_meta")
            note(method, {key: params[key] for key in shown if key in params})
        if method == "initialize":
            can = {"loadSession": "load" in WAYS, "sessionCapabilities": {}}
            if "resume" in WAYS or "missing" in WAYS:
                can["sessionCapabilities"]["resume"] = {}
            send(dict(reply, result={"protocolVersion": 1, "agentCapabilities": can}))
        elif method == "session/new":
            session = new_id()
            known[session] = {"cwd": params["cwd"], "turns": []}
            send(dict(reply, result={"sessionId": session}))
        elif method in ("session/load", "session/resume"):
            known[session] = reopen(method, reply, params)
        elif method == "session/prompt":
            prompt = params["prompt"][0]["text"]
            text = turn(session, known[session], prompt)
            if prompt == "hang":
                send(words(session, "on it\n"))
                open_prompt = reply
                continue
            if text:
                send(words(session, text))
            send(dict(reply, result={"stopReason": "end_turn"}))
            if prompt == "leave":
                import subprocess

                # The child keeps the output open, so its end is not seen.
                subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
                os._exit(4)
        elif method == "session/cancel" and open_prompt:
            send(dict(open_prompt, result={"stopReason": "cancelled"}))
            open_prompt = None


if __name__ == "__main__":
    main()
