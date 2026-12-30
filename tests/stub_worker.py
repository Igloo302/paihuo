#!/usr/bin/env python3
"""An agent that does what its task says, and can give a task to another one through paihuo.

    stub_worker.py <door> [<task>]

With a task it is a command; without one it is an ACP agent, and so a plugin too. The door is a file
that tells where its paihuo is: {"machine", "port", "key_file"}. The first line of a task is JSON:

    {"say": "x"}         its conclusion is "x from <kind> <machine>"
    {"fail": "why"}      the turn fails
    {"hang": true}       it goes on until somebody ends it
    {"give": {"say": "x"}, "to": "cli:worker", "by": "mcp"}
                         another one gets this task, and what comes back is the conclusion
    {"ring": ["cli:worker", "acp:worker"], "by": "http"}
                         the next one gets the same task, and so on until nobody takes it, or
                         for RING_MAX times

The kind is what it was started as: cli, acp or plugin. With "begun" it writes a file of this name
first, and with "after" it waits until there is one.
"""

import json
import os
import sys
import time

LIMIT = 90  # Seconds. Only a test that fails ever waits this long.
RING_MAX = 20  # More than all places. If no limit held, a ring would start one agent after the other without end.
GETS = ("wait", "show", "sessions", "targets")


class Failed(Exception):
    """The turn has failed, for this reason."""


class Paihuo(object):
    """What a client of paihuo does, with its routes ("http") or its tools ("mcp")."""

    def __init__(self, port, key):
        self.port = port
        self.key = key

    def request(self, method, path, body=None):
        """(status, the JSON of the answer)"""
        import http.client  # It takes as long as all the rest, and most of the agents never get here.

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=LIMIT)
        try:
            headers = {"Authorization": "Bearer " + self.key, "Content-Type": "application/json"}
            conn.request(method, path, None if body is None else json.dumps(body), headers)
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read().decode("utf-8"))
        finally:
            conn.close()

    def ask(self, by, name, **fields):
        """(whether it was refused, what it says)"""
        if by == "mcp":
            call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": fields}}
            result = self.request("POST", "/mcp", call)[1]["result"]
            return result["isError"], json.loads(result["content"][0]["text"])
        if name in GETS:
            query = "&".join("%s=%s" % field for field in fields.items())  # No value has a special character.
            status, said = self.request("GET", "/%s?%s" % (name, query) if query else "/" + name)
        else:
            status, said = self.request("POST", "/" + name, fields)
        return status != 200, said

    def finish(self, by, sid):
        """(activity, conclusion) of a session when its turn is over."""
        deadline = time.monotonic() + LIMIT
        while time.monotonic() < deadline:
            refused, said = self.ask(by, "wait", sid=sid, timeout=30)
            if refused:
                raise Failed("wait: %s" % said)
            if not said["timed_out"]:
                shown = self.ask(by, "show", sid=sid, extract="result")[1]
                return said["activity"], shown["result"] if shown["found"] else None
        raise Failed("%s did not end" % sid)


def get_ready(order):
    if order.get("begun"):
        with open(order["begun"], "w"):
            pass
    deadline = time.monotonic() + LIMIT
    while order.get("after") and not os.path.exists(order["after"]):
        if time.monotonic() > deadline:
            raise Failed("nobody has made " + order["after"])
        time.sleep(0.02)


def conclusion(order, door, kind):
    """What comes of a task."""
    if "fail" in order:
        raise Failed(order["fail"])
    if "say" in order:
        return "%s from %s %s" % (order["say"], kind, door["machine"])
    with open(door["key_file"], encoding="utf-8") as fh:
        paihuo = Paihuo(door["port"], fh.read().strip())
    by = order["by"]
    if "give" in order:
        refused, said = paihuo.ask(by, "start", target=order["to"], text=json.dumps(order["give"]))
        if refused:
            raise Failed("%s: %s" % (order["to"], said["error"]))
        return "%s by way of %s %s" % (paihuo.finish(by, said["sid"])[1], kind, door["machine"])
    number = order.get("number", 0) + 1
    if number == RING_MAX:
        return "%d of them, then: nobody has refused it" % number
    target = order["ring"][number % len(order["ring"])]
    refused, said = paihuo.ask(by, "start", target=target, text=json.dumps(dict(order, number=number)))
    if refused:
        return "%d of them, then: %s" % (number, said["error"])
    return paihuo.finish(by, said["sid"])[1]


def order_of(text):
    return json.loads(text.splitlines()[0])


def command(door, text):
    order = order_of(text)
    try:
        get_ready(order)
        if order.get("hang"):
            time.sleep(LIMIT)
        print("working\nRESULT: " + conclusion(order, door, "cli"))
    except Failed as exc:
        sys.stderr.write("%s\n" % exc)
        sys.exit(4)


def send(**fields):
    sys.stdout.write(json.dumps(dict(fields, jsonrpc="2.0")) + "\n")
    sys.stdout.flush()


def agent(door):
    waiting, kind = None, "acp"
    for line in sys.stdin:
        call = json.loads(line)
        method, number = call.get("method"), call.get("id")
        if method == "initialize":
            send(id=number, result={"protocolVersion": 1})
        elif method == "session/new":
            if "_meta" in call["params"]:  # Only a plugin is told the name of its target.
                kind = "plugin"
            send(id=number, result={"sessionId": "s"})
        elif method == "session/prompt":
            order = order_of(call["params"]["prompt"][0]["text"])
            try:
                get_ready(order)
                if order.get("hang"):
                    waiting = number
                    continue
                text = "working\nRESULT: " + conclusion(order, door, kind)
            except Failed as exc:
                send(id=number, error={"code": -32603, "message": str(exc)})
                continue
            update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
            send(method="session/update", params={"sessionId": "s", "update": update})
            send(id=number, result={"stopReason": "end_turn"})
        elif method == "session/cancel" and waiting is not None:
            send(id=waiting, result={"stopReason": "cancelled"})
            waiting = None


def main():
    with open(sys.argv[1], encoding="utf-8") as fh:
        door = json.load(fh)
    if len(sys.argv) > 2:
        command(door, sys.argv[2])
    else:
        agent(door)


if __name__ == "__main__":
    main()
