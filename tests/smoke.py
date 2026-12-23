#!/usr/bin/env python3
"""Smoke test: start the real paihuo.py and send a task through each entry.

    python3 tests/smoke.py

It runs a copy in a temporary folder on a free port, so a paihuo that is
already running, its key and its sessions are not touched.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
START_SEC = 15
MOCK = {
    "name": "mock",
    "cmd": sys.executable,
    "args": ["examples/mock_acp.py"],
    "permission": "work",
}


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(url, key=None, body=None):
    """Returns (status, payload); the payload is None unless it is JSON."""
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        return status, json.loads(raw.decode("utf-8"))
    except ValueError:
        return status, None


def check(name, ok, got):
    print("%s  %s" % ("ok  " if ok else "FAIL", name))
    if not ok:
        raise SystemExit("got: %r" % (got,))


def wait_until_up(proc, base):
    deadline = time.monotonic() + START_SEC
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            return request(base + "/health")
        except OSError:
            time.sleep(0.1)
    return None, None


def round_trip(base, key, target):
    """Send a task to a target and return its sid."""
    task = {"target": target, "text": "smoke test", "report": True}
    status, reply = request(base + "/start", key, task)
    sid = (reply or {}).get("sid")
    check("%s: /start sends a task" % target, bool(sid), (status, reply))

    status, reply = request(base + "/wait?timeout=30&sid=" + sid, key)
    ok = status == 200 and reply.get("activity") == "waiting_for_input"
    check("%s: /wait sees it finish" % target, ok, (status, reply))

    status, reply = request(base + "/show?extract=result&sid=" + sid, key)
    ok = status == 200 and reply.get("result") == "mock acp ok"
    check("%s: /show returns its result" % target, ok, (status, reply))


def run(proc, folder, base):
    status, reply = wait_until_up(proc, base)
    ok = status == 200 and (reply or {}).get("status") == "ok"
    check("the server starts and /health answers", ok, (status, reply))
    counts = {"island": None, "acp": 1, "cli": 0, "a2a": 1, "grokbot": 0, "gemini": 1}
    check("/health counts the targets", reply.get("targets") == counts, reply)

    for path, body in (("/sessions", None), ("/start", {})):
        status = request(base + path, body=body)[0]
        check("%s without a key is 401" % path, status == 401, status)

    with open(os.path.join(folder, "api-key.txt")) as fh:
        key = fh.read().strip()
    status, reply = request(base + "/sessions", key)
    ok = status == 200 and reply.get("island") == "missing"
    check("/sessions works without Vibe Island", ok, (status, reply))

    round_trip(base, key, "acp:mock")
    a2a = base + "/a2a/acp:mock/"
    status, card = request(a2a + ".well-known/agent-card.json")
    [first, *_rest] = (card or {}).get("supportedInterfaces") or [{}]
    ok = status == 200 and first.get("url") == a2a
    check("A2A: the Agent Card needs no key", ok, (status, card))

    message = {"messageId": "1", "role": "ROLE_USER", "parts": [{"text": "smoke"}]}
    call = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage"}
    call["params"] = {"message": message}
    status = request(a2a, body=call)[0]
    check("A2A: a message without a key is 401", status == 401, status)

    status, reply = request(a2a, key, call)
    task = ((reply or {}).get("result") or {}).get("task") or {}
    ok = task.get("status", {}).get("state") == "TASK_STATE_COMPLETED"
    check("A2A: SendMessage waits for the result", ok, (status, reply))
    text = task["artifacts"][0]["parts"][0]["text"]
    ok = text == "mock acp received: smoke\nRESULT: mock acp ok"
    check("A2A: the task has the text of the agent", ok, text)

    call.update(method="GetTask", params={"id": task["id"]})
    status, reply = request(a2a, key, call)
    ok = (reply or {}).get("result") == task
    check("A2A: GetTask returns the same task", ok, (status, reply))

    # paihuo as its own remote agent: out as a client, back in as a server.
    round_trip(base, key, "a2a:self")

    status, reply = request(
        base + "/mcp",
        key,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    tool_names = [t.get("name") for t in ((reply or {}).get("result") or {}).get("tools") or []]
    ok = status == 200 and tool_names == ["targets", "start", "wait", "show", "send", "stop"]
    check("/mcp lists the six tools", ok, (status, reply))

    proc.terminate()
    code = proc.wait(timeout=30)
    check("the server stops cleanly", code == 0, code)


def main():
    with tempfile.TemporaryDirectory(prefix="paihuo-smoke-") as folder:
        shutil.copy(os.path.join(ROOT, "paihuo.py"), folder)
        for bridge in ("grokbot_desktop.py", "gemini_web.py"):
            src = os.path.join(ROOT, bridge)
            if os.path.exists(src):
                shutil.copy(src, folder)
        shutil.copytree(
            os.path.join(ROOT, "examples"), os.path.join(folder, "examples")
        )
        with open(os.path.join(folder, "acp-targets.json"), "w") as fh:
            json.dump([MOCK], fh)
        port = free_port()
        itself = "http://127.0.0.1:%d/a2a/acp:mock/" % port
        with open(os.path.join(folder, "a2a-targets.json"), "w") as fh:
            row = {"name": "self", "url": itself, "token_file": "api-key.txt"}
            json.dump([row], fh)
        # An empty home folder: no Vibe Island, whatever this machine has.
        env = dict(os.environ, HOME=folder, PAIHUO_PORT=str(port))
        env.pop("PAIHUO_KEEP_DAYS", None)
        env.pop("PAIHUO_FOLDERS", None)
        # No program is there, and nothing answers on the port.
        env.update(GROKBOT_APP="/nonexistent", GROKBOT_CDP_PORT="1")
        env.update(GEMINI_CHROME_BIN="/nonexistent", GEMINI_CDP_PORT="1")
        proc = subprocess.Popen(
            [sys.executable, os.path.join(folder, "paihuo.py")], cwd=folder, env=env
        )
        try:
            run(proc, folder, "http://127.0.0.1:%d" % port)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    print("smoke test passed")


if __name__ == "__main__":
    main()
