"""An A2A agent for the tests. It answers from a script and records every request."""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.harness import ServerCase

CARD_PATH = "/.well-known/agent-card.json"
OLD_CARD_PATH = "/.well-known/agent.json"


class Fault(object):
    """A JSON-RPC error."""

    def __init__(self, code, message="no", status=200):
        self.error = {"code": code, "message": message}
        self.status = status


class Raw(object):
    """An HTTP answer as it is. Without a status the connection is closed."""

    def __init__(self, status=None, body=b"", **headers):
        self.status = status
        self.body = body
        self.headers = headers


def a_message(text, old=False, **fields):
    parts = text if isinstance(text, list) else [{"text": text}]
    message = {"messageId": "r1", "role": "ROLE_AGENT", "parts": parts}
    if old:
        message.update(kind="message", role="agent")
        message["parts"] = [dict(part, kind="text") for part in parts]
    return dict(message, **fields)


def a_task(state, *outputs, note=None, old=False, **fields):
    """A task in a state such as "input-required"; each output is an artifact."""
    name = "TASK_STATE_" + state.upper().replace("-", "_")
    task = {"id": "task-1", "status": {"state": state if old else name}}
    if note is not None:
        task["status"]["message"] = a_message(note, old)
    if outputs:
        task["artifacts"] = [
            {"artifactId": str(n), "parts": a_message(output, old)["parts"]}
            for n, output in enumerate(outputs)
        ]
    if old:
        task["kind"] = "task"
    return dict(task, **fields)


class StubAgent(object):
    """Replies by JSON-RPC method: a list is used up, its last reply repeats.

    A reply is a Task, a Message, a Fault, a Raw, or a function that is given
    the params and returns one of them.
    """

    def __init__(self, version="1.0", port=0):
        self.old = version == "0.3"
        self.requests = []  # (HTTP method, path, headers, body)
        self.replies = {}
        self.lock = threading.Lock()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                stub.requests.append(("GET", self.path, self.headers, b""))
                self.reply(stub.cards.get(self.path, Raw(404, b"no such page")))

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.reply(stub.answer(("POST", self.path, self.headers, body)))

            def reply(self, answer):
                if not isinstance(answer, Raw):
                    answer = Raw(200, json.dumps(answer).encode("utf-8"))
                if answer.status is None:
                    return
                try:
                    self.send_response(answer.status)
                    headers = {"Content_Length": str(len(answer.body))}
                    for name, value in dict(headers, **answer.headers).items():
                        self.send_header(name.replace("_", "-"), value)
                    self.end_headers()
                    self.wfile.write(answer.body)
                except OSError:
                    pass  # The client has hung up.

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.origin = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.url = self.origin + "/"
        self.cards = {CARD_PATH: self.card(version)}
        thread = threading.Thread(target=self.httpd.serve_forever, args=(0.05,))
        thread.daemon = True
        thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def card(self, *versions):
        """A card of 0.3 for "0.3" alone, else one of 1.0."""
        url = self.origin + "/rpc"
        if versions == ("0.3",):
            return {"name": "stub", "url": url, "protocolVersion": "0.3.0"}
        interfaces = [
            {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": version}
            for version in versions
        ]
        return {"name": "stub", "supportedInterfaces": interfaces}

    def script(self, method, *replies):
        with self.lock:
            self.replies[method] = list(replies)

    def answer(self, request):
        call = json.loads(request[3].decode("utf-8"))
        method, params = call["method"], call["params"]
        with self.lock:
            self.requests.append(request)
            left = self.replies.get(method) or [Fault(-32601, "Method not found")]
            reply = left.pop(0) if len(left) > 1 else left[0]
        if callable(reply):
            reply = reply(params)
        if isinstance(reply, Raw):
            return reply
        envelope = {"jsonrpc": "2.0", "id": call["id"]}
        if isinstance(reply, Fault):
            body = json.dumps(dict(envelope, error=reply.error)).encode("utf-8")
            return Raw(reply.status, body)
        if method in ("SendMessage", "message/send"):
            context = params["message"].get("contextId", "ctx-of-agent")
            reply = dict({"contextId": context}, **reply)
            if not self.old:
                reply = {"task" if "id" in reply else "message": reply}
        return dict(envelope, result=reply)

    def calls(self, method=None):
        """The JSON-RPC requests, or the params of those with this method."""
        posts = [
            body for kind, _path, _headers, body in self.requests if kind == "POST"
        ]
        found = [json.loads(body.decode("utf-8")) for body in posts]
        if method is None:
            return [call["method"] for call in found]
        return [call["params"] for call in found if call["method"] == method]


class RemoteCase(ServerCase):
    """paihuo as the client of a StubAgent."""

    def setUp(self):
        super().setUp()
        self.mod.REMOTE_POLL_SEC = self.mod.REMOTE_POLL_MAX_SEC = 0.02
        self.mod.REMOTE_SETTLE_SEC = 0.1

    def targets(self, *entries):
        with open(os.path.join(self.dir, "a2a-targets.json"), "w") as fh:
            json.dump(entries, fh)

    def agent(self, version="1.0", **config):
        """A stub that is the target a2a:far. It answers "done" at once."""
        stub = StubAgent(version)
        self.addCleanup(stub.close)
        self.targets(dict({"name": "far", "url": stub.url}, **config))
        send = "message/send" if stub.old else "SendMessage"
        stub.script(send, a_task("completed", "RESULT: done", old=stub.old))
        return stub

    def dispatch(self, stub, *replies, **extra):
        """Script the answers to one message, start it and return the sid."""
        method = "message/send" if stub.old else "SendMessage"
        stub.script(method, *replies)
        before = len(stub.calls(method))
        sid = self.start("a2a:far", **extra)
        self.until(lambda: len(stub.calls(method)) > before)
        return sid

    def ends(self, sid):
        """(activity, result, text) when the turn is over."""
        activity = self.wait(sid)
        found = self.result(sid)
        text = self.show(sid)["markdown"]
        return activity, found["result"] if found["found"] else None, text

    def refused(self, **extra):
        """The reason why a start failed."""
        body = dict({"target": "a2a:far", "text": "hello"}, **extra)
        status, payload = self.call("POST", "/start", body)
        self.assertEqual((status, payload.get("error")), (502, "a2a start failed"))
        return payload["stderr"]

    def entry(self, sid):
        return self.mod.load_registry()["sessions"][sid]

    def row(self, sid, path="/sessions"):
        rows = [row for row in self.rows(path)[1]["sessions"] if row["sid"] == sid]
        return rows[0] if rows else None

    def until(self, func, limit=8):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if func():
                return
            time.sleep(0.02)
        self.fail("it did not happen")
