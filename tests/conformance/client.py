"""What every check uses: requests, answers, the visit and the list of checks."""

import http.client
import ipaddress
import json
import threading
import time
import uuid
from collections import namedtuple
from urllib.parse import quote, urlsplit

GETS = ("targets", "wait", "show", "sessions", "pending", "usage", "earlier", "find")
GETS += ("tasks", "inbox", "health")
POSTS = ("start", "send", "stop", "archive", "open", "resume", "restart")
BODY_MAX = 1_000_000
REQUEST_SEC = 100  # Longer than a router waits for Vibe Island or for a peer.
HELLO_SEC = 30
STOP_SEC = 15
LATE_MAX = 2  # So many requests without an answer end the visit.
SHOWN = 200
ASKED = "Change nothing and run nothing. Answer with these two lines:\nRESULT: "
FACE = "\U0001F600"  # One character, but two for UTF-16 and four bytes.
LONG = "second  " + FACE + " 1234567890" * 30  # Too long for a row of /wait.
HELLO = "This only tests the connection."
TEXT = HELLO + " " + ASKED + "first\nRESULT: " + LONG
AGAIN = "This is another test. " + ASKED + "third\nRESULT: fourth"
FAILS = "This is a test, too. " + ASKED + "fifth\nRESULT: FAIL on purpose"
MCP_ACCEPT = "application/json, text/event-stream"  # MCP demands it of a client.
NO_SLOT = "concurrency limit"  # The error of every 429.

Check = namedtuple("Check", "section name expected needs_target run")
CHECKS = []  # In the order in which they run.


class Wrong(Exception):
    """What came is not what SPEC.md says."""


class Skip(Exception):
    """The server has nothing to check this with."""


class Stop(Exception):
    """Nothing can be checked at all."""


def check(section, name, expected, target=False):
    def add(func):
        CHECKS.append(Check(section, name, expected, target, func))
        return func

    return add


def parsed(text):
    try:
        return json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None


def is_text(value):
    return isinstance(value, str) and value != ""


def is_count(value):
    return type(value) is int and value >= 0


def is_local(host):
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def brief(value, most=SHOWN):
    """One line of ASCII that is not too long."""
    text = " ".join(str(value).split()).encode("ascii", "backslashreplace").decode("ascii")
    return text if len(text) <= most else text[:most] + "..."


class Answer(object):
    """What the server said to one request."""

    def __init__(self, status, headers, raw, key):
        self.status, self.headers, self.raw = status, headers, raw
        text = raw.decode("utf-8", "replace").replace(key, "[key]")
        self.json = parsed(text)
        self.kind = headers.get("Content-Type") or "no type"
        self.words = brief(text)

    def __str__(self):
        return "HTTP %d %s" % (self.status, self.words or "without a body")

    def field(self, *names):
        value = self.json
        for name in names:
            value = value.get(name) if isinstance(value, dict) else None
        return value

    def inner(self):
        """The JSON object that `stdout` holds as text, or {}."""
        value = parsed(self.field("stdout"))
        return value if isinstance(value, dict) else {}

    def refuses(self, *statuses):
        return self.status in statuses and is_text(self.field("error"))

    def refuses_rpc(self, status):
        """A JSON-RPC error that belongs to no request, with this status."""
        right = isinstance(self.json, dict) and self.json.get("id", "none") is None
        return right and self.status == status and type(self.field("error", "code")) is int


class Client(object):
    def __init__(self, url, key):
        if not url.isascii():
            raise Stop("the address must be ASCII")
        try:
            parts = urlsplit(url)
            self.host, self.port = parts.hostname, parts.port
        except ValueError:
            raise Stop("not an address: write http://127.0.0.1:<port>") from None
        plain = parts.scheme == "http"
        if not self.host or parts.scheme not in ("http", "https"):
            raise Stop("not an address: write http://127.0.0.1:<port> or https://<host>")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise Stop("the address must have no user name, query or fragment")
        self.local = is_local(self.host)
        if plain and not self.local:
            raise Stop("the key goes to another machine only over https")
        self.make = http.client.HTTPConnection if plain else http.client.HTTPSConnection
        self.plain, self.prefix, self.key = plain, parts.path.rstrip("/"), key
        self.answers = self.late = 0
        self.odd = []  # The answers that are not application/json.

    def ask(self, method, path, body=None, limit=None, **more):
        """One request, see exchange(). It is late after `limit` seconds, even if
        the server still sends a little now and then."""
        if self.late >= LATE_MAX:
            raise Stop("the server left %d requests without an answer" % self.late)
        limit, came = limit or REQUEST_SEC, []

        def work():
            try:
                came.append(self.exchange(method, path, body, limit=limit, **more))
            except Exception as exc:  # For the caller, not for this thread.
                came.append(exc)

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        worker.join(limit)
        if not came:
            self.late += 1
            raise TimeoutError("%s %s took more than %d seconds" % (method, path, limit))
        if isinstance(came[0], Exception):
            raise came[0]
        self.answers += 1
        is_sse = (
            method == "GET"
            and path.partition("?")[0] == "/events"
            and came[0].kind.lower().startswith("text/event-stream")
        )
        if came[0].raw and not is_sse and not came[0].kind.lower().startswith("application/json"):
            self.odd.append("%s %s: %s" % (method, path.partition("?")[0], came[0].kind))
        return came[0]

    def exchange(self, method, path, body, limit, key=None, headers=None, raw=None, chunks=None):
        """`key` is another Authorization header, "" for none."""
        headers = dict(headers or {})
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
        if raw is not None or chunks:
            headers["Content-Type"] = "application/json"
        if method == "POST" and path.startswith("/mcp"):
            headers["Accept"] = MCP_ACCEPT
        if key is None:
            headers["Authorization"] = b"Bearer " + self.key.encode("utf-8")
        elif key:
            headers["Authorization"] = key
        if chunks:
            raw = iter(chunks)
            headers["Transfer-Encoding"] = "chunked"
        conn = self.make(self.host, self.port, timeout=limit + 1)  # ask() looks first.
        try:
            try:
                path = self.prefix + path
                conn.request(method, path, raw, headers, encode_chunked=bool(chunks))
            except (BrokenPipeError, ConnectionResetError):
                pass  # It may have answered before it had the whole body.
            reply = conn.getresponse()
            return Answer(reply.status, reply.headers, reply.read(), self.key)
        finally:
            conn.close()

    def rpc(self, method, params=None, path="/mcp", number=1, **more):
        body = {"jsonrpc": "2.0", "id": number, "method": method}
        if params is not None:
            body["params"] = params
        return self.ask("POST", path, body, **more)

    def tool(self, name, arguments):
        """(isError, the JSON object in its text). Wrong if it has another form."""
        answer = self.rpc("tools/call", {"name": name, "arguments": arguments})
        content, failed = answer.field("result", "content"), answer.field("result", "isError")
        if isinstance(content, list) and len(content) == 1 and isinstance(failed, bool):
            said = content[0] if isinstance(content[0], dict) else {}
            data = parsed(said.get("text"))
            if answer.status == 200 and said.get("type") == "text" and isinstance(data, dict):
                return failed, data
        raise Wrong("tool %s: %s" % (name, answer))


class Visit(object):
    """The server, the target, and what the checks have found so far."""

    def __init__(self, client, target, limit, queue=False):
        self.client, self.target, self.limit = client, target, limit
        self.queue = queue  # Whether it may send many messages at once.
        self.ask, self.rpc, self.tool = client.ask, client.rpc, client.tool
        self.nobody = "conformance-" + uuid.uuid4().hex[:12]  # No target, sid or run.
        self.run = self.nobody + "-run"
        self.found = {}
        self.started = []  # The sids to archive at the end.
        node, slash, name = (target or "").partition("/")
        self.node = node if slash else ""
        self.kind = (name if slash else node).partition(":")[0] if ":" in (target or "") else ""
        # These do not use it: they should name it in `ignored`.
        self.unused = {"model": "none"} if self.kind in ("acp", "cli", "a2a") else {}

    def get(self, path, **query):
        pairs = ["%s=%s" % (key, quote(str(value))) for key, value in query.items()]
        return self.ask("GET", path + ("?" + "&".join(pairs) if pairs else ""))

    def post(self, path, headers=None, **body):
        return self.ask("POST", path, body, headers=headers)

    def earlier(self, name):
        """What an earlier check has found."""
        if name not in self.found:
            raise Skip("this needs the check %s to succeed" % name)
        return self.found[name]

    def peers(self):
        nodes = self.earlier("targets-list").field("nodes")
        if not isinstance(nodes, dict) or not nodes:
            raise Skip("no peer is configured")
        return nodes

    def start(self, **body):
        """POST /start. A session that comes of it is archived at the end."""
        answer = self.post("/start", **dict({"target": self.target, "text": TEXT}, **body))
        self.keep(answer.field("sid"))
        return answer

    def keep(self, sid):
        if is_text(sid) and sid not in self.started:
            self.started.append(sid)

    def wait(self, sid, seconds):
        """GET /wait, which has to block while the turn runs."""
        asked = time.monotonic()
        answer = self.get("/wait", sid=sid, timeout=seconds)
        spent = time.monotonic() - asked
        if answer.field("timed_out") is True and spent < seconds / 2:
            raise Wrong("timed out after %.1f of %d seconds: %s" % (spent, seconds, answer))
        return answer

    def turn(self, sid):
        """Wait until the turn is over. The last answer to /wait."""
        end = time.monotonic() + self.limit
        while True:
            answer = self.wait(sid, max(1, min(30, int(end - time.monotonic()))))
            if answer.status != 200 or answer.field("timed_out") is not True:
                return answer
            if time.monotonic() >= end:
                raise Skip("the turn was not over after %d seconds" % self.limit)

    def tidy(self):
        """Archive the sessions of this visit. The sids of those that stay."""
        left = []
        for sid in self.started:
            try:
                if self.post("/archive", sid=sid).status != 200:
                    left.append(sid)
            except (OSError, http.client.HTTPException, Stop):
                left.append(sid)
        return left


def every(rows):
    """Rows of (what was asked, what came, whether that is right)."""
    rows = list(rows)
    wrong = ["%s: %s" % (what, came) for what, came, right in rows if not right]
    if wrong:
        raise Wrong(wrong[0] + (" (and %d more)" % (len(wrong) - 1) if wrong[1:] else ""))
    return "that, %d of %d times" % (len(rows), len(rows))


def must(right, came):
    if not right:
        raise Wrong(str(came))
    return str(came)


def is_health(answer):
    """Whether this can be the answer of a paihuo to GET /health."""
    right = answer.status == 200 and answer.field("status") == "ok"
    right = right and is_text(answer.field("version")) and is_text(answer.field("island"))
    return right and isinstance(answer.field("targets"), dict)


def rows_of(answer, kind, key):
    """The rows in the answer of /targets, /sessions or /pending."""
    if answer.refuses(504):  # The one case in which SPEC.md lets the whole list fail.
        raise Skip("Vibe Island is open but does not answer: %s" % answer)
    rows = answer.inner().get(kind)
    right = answer.status == 200 and type(answer.field("exit_code")) is int
    right = right and isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
    must(right and all(is_text(row.get(key)) for row in rows), answer)
    return rows


def busy(answer):
    """Skip if the server or the agent cannot take the task now. That is no mistake."""
    must(answer.status != 429 or NO_SLOT in str(answer.field("error")), answer)
    if answer.refuses(429, 502, 503, 504):
        raise Skip("no task can be started now: %s" % answer)
