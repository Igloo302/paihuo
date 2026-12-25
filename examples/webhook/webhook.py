#!/usr/bin/env python3
"""A plugin for paihuo that posts a task to a web address. Stdlib only.

    webhook.py apply                    check the settings, put their names into plugin.json
    webhook.py list                     show the targets
    webhook.py try <target> "<text>"    post once, without paihuo

Without any of these it is the plugin itself: paihuo starts it for every task and
talks to it in lines of JSON, see docs/plugins.md. README.md explains the settings.
"""

import codecs
import collections
import contextlib
import difflib
import html.entities
import http.client
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import stat
import sys
import tempfile
import threading
import traceback
import uuid
from urllib.parse import unquote, unquote_plus, urljoin, urlsplit

PROGRAM = os.path.abspath(__file__)
MANIFEST = os.path.join(os.path.dirname(PROGRAM), "plugin.json")
# The key of paihuo, if this is in its plugins/. Only the place counts; nobody reads it.
PAIHUO_KEY = os.path.join(os.path.dirname(PROGRAM), "..", "..", "api-key.txt")
PLACE = "~/.config/paihuo-webhook/targets.json"
PLACE_ENV = "WEBHOOK_TARGETS"  # The name of a variable with another place.
ANSWER_MAX = 1_000_000  # Bytes.
EXCERPT_MAX = 300  # Characters of an answer in a message, and of a last line.
PIECE_MAX = 50_000  # Characters in one message to paihuo.
DIGITS_MAX = 4000  # Of one number: Python 3.9 needs minutes for a long one.
CRASH_LINES = 20  # From the beginning and from the end of a traceback in the log.
SOURCES = {"url": ("url", "url_file", "url_env"), "token": ("token_file", "token_env")}
DEFAULTS = {
    "id": None,
    "description": "",
    "method": "POST",
    "auth_header": "Authorization",
    "auth_scheme": "Bearer",
    "mode": "sync",
    "timeout_sec": 90,
    "headers": {},
    "body_template": None,
    "ok": {},
    "response_path": None,
    "extract": None,
}
FIELDS = SOURCES["url"] + SOURCES["token"] + tuple(DEFAULTS)
OWN_HEADERS = ("host", "content-length", "transfer-encoding", "connection", "cookie")
HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
# How people name a variable: SVC_TOKEN. A long name without a _ may be a key.
VARIABLE = re.compile(r"[A-Z0-9]{1,15}|(?=.*_)[A-Z0-9_]+")
# Fields and headers that somebody would write a token into.
TOKEN_NAME = re.compile(r"key|(.*[-_])?(authorization|token|secret|password|api[-_]?key)", re.I)
# Parts of an address that may be a key. A good answer may well have a name or a date
# in it that is also in the address, so there it takes more to be one.
KEY_LIKE = re.compile(r"(?=.*[0-9])(?=.*[A-Za-z]).{8,}|[A-Za-z]{20,}")
NO_WORD = re.compile(r"(?=.*[^A-Za-z]).{4,}|(?=.*[a-z][A-Z]).{8,}|[A-Za-z]{20,}")
LONG = re.compile(r".{8,}")  # For the values in a query, such as ?key=...
PLACEHOLDER = re.compile(r"\{\{(prompt|sid)\}\}")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
WEB_PAGE = re.compile(r"\s*<(!doctype\s+)?html\b", re.I)
JSON_TYPE = re.compile(r"[^;]*json\s*(;|$)", re.I)  # Also application/problem+json.
JSON_START = re.compile(r'\s*(\{\s*("|$)|\[\s*([{\["]|$))')  # Not "[a link](...)".
JSON_WORDS = ("null", "true", "false", "NaN", "Infinity", "-Infinity")
LINK = re.compile(r"(https?:(?:\\?/){2}[^/?\s\"'<>\\]+)(?:\\?/|\?)[^\s\"'<>]*")
NO_JSON = object()
CANCELLED = "cancelled"
NOTHING = "Nothing was sent."
AGAIN = "The service may be at work already: look there before you hand the task out again."
TRIGGERED = (
    "RESULT: 已触发，没有等结果（HTTP %d） / "
    "triggered, but nobody waited for the result (HTTP %d)\n"
)

Row = collections.namedtuple("Row", "name entry url token problems missing")
Answer = collections.namedtuple("Answer", "status location kind raw problem")


class Problem(Exception):
    """Why something cannot be done, in words for the user, without a secret."""


class NotSet(Problem):
    """An environment variable is missing here. paihuo may have it."""


# What is shown


def tell(text):
    """For people. paihuo keeps it in the log of the session."""
    sys.stderr.write(text.rstrip("\n") + "\n")


def say(mark, text):
    print("%-5s %s" % (mark, text))


def one_line(value):
    return " ".join(CONTROL.sub("\ufffd", str(value)).split())


def cut(text, most=EXCERPT_MAX):
    return text if len(text) <= most else text[:most] + "\u2026"


def clean(text):
    """Join split surrogate pairs; one that is left alone cannot be written anywhere."""
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def short(path):
    """A path with ~ for the home directory."""
    home = os.path.expanduser("~").rstrip("/") + "/"
    return "~/" + path[len(home) :] if path.startswith(home) else path


def apply_command():
    return "python3 %s apply" % short(PROGRAM)


def reason(exc):
    if isinstance(exc, http.client.HTTPException) and not isinstance(exc, OSError):
        return "broken HTTP"  # Its text would be that of the service.
    return one_line(getattr(exc, "strerror", None) or exc or type(exc).__name__)


def origin(url):
    """All that is ever shown of an address: many have a key in the path."""
    parts = urlsplit(url)
    host = parts.hostname
    return "%s://%s" % (parts.scheme, "[%s]" % host if ":" in host else host)


def shapes(char):
    """A pattern for one character as it is, in JSON, in an address or in HTML."""
    raw, code = char.encode("utf-16-be"), ord(char)
    units = ["%02x%02x" % tuple(raw[at : at + 2]) for at in range(0, len(raw), 2)]
    ways = [
        r"\\{0,7}" + re.escape(char),
        "".join(r"\\{1,7}u" + unit for unit in units),
        "".join("%%(?:25){0,3}%02x" % byte for byte in char.encode("utf-8")),
        "&#0{0,4}%d;" % code,
        "&#x0{0,4}%x;" % code,
        "&%s;" % html.entities.codepoint2name.get(code, "#%d" % code),
    ]
    return "(?:%s)" % "|".join(ways)


def hider(url, token, part, value):
    """A function that takes the address and the token out of a text.

    Also those parts of the address that match `part`, and the values in its query that
    match `value`: a service may name only the last part of its path.
    """
    path, query = urlsplit(url).path.rstrip("/"), urlsplit(url).query
    secrets = [text for text in (path, query) if len(text) >= 6]  # Not "/api" or "v=2".
    secrets += [path + "?" + query] if query else []
    secrets += filter(part.fullmatch, path.split("/") + re.split("[&=;]", query))
    values = [pair.partition("=")[2] for pair in re.split("[&;]", query)]
    secrets += filter(value.fullmatch, values)
    secrets += [way(text) for way in (unquote, unquote_plus) for text in secrets]
    labels = dict.fromkeys(secrets, "[address]")
    if token:
        labels = {**labels, token: "[token]"}
    if not labels:
        return str
    order = sorted(labels, key=len, reverse=True)  # One may be a part of another.
    groups = ["(%s)" % "".join(map(shapes, text)) for text in order]
    pattern = re.compile("|".join(groups), re.I)
    return lambda text: pattern.sub(lambda found: labels[order[found.lastindex - 1]], text)


# The settings


def settings_path():
    path = os.path.expanduser(os.environ.get(PLACE_ENV) or PLACE)
    if not os.path.isabs(path):
        raise Problem(PLACE_ENV + " must be an absolute path")
    return path


def read_private(path, name):
    """The text of a file that only the user can read. A message calls it `name`."""
    try:
        if os.path.exists(path) and not os.path.isfile(path):
            raise Problem(name + " is not a file")  # To open a pipe could take for ever.
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            info = os.fstat(fh.fileno())
            if info.st_uid != os.geteuid():
                raise Problem(name + " belongs to another user")
            if info.st_mode & 0o077:
                raise Problem(name + " can be read by others: run chmod 600 on it")
            return fh.read()
    except (OSError, ValueError) as exc:
        words = getattr(exc, "strerror", None) or type(exc).__name__
        raise Problem("%s cannot be read: %s" % (name, words))


def read_variable(name, way):
    if name.startswith("PAIHUO_"):
        words = " begins with PAIHUO_, and paihuo never gives such a variable to a plugin"
        raise Problem(way + words)
    if not re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", name):
        raise Problem(way + " must be the name of an environment variable")
    value = (os.environ.get(name) or "").strip()
    if value:
        return value
    words = "the environment variable named in %s is not set here" % way
    if VARIABLE.fullmatch(name):
        raise NotSet(words)
    # Not a NotSet: apply would write the name into plugin.json, which others can read.
    words += ", and the name does not look like one, such as SVC_TOKEN. If it is the secret "
    raise Problem(words + "itself, put that into a file and use " + way.replace("_env", "_file"))


def is_loopback(host):
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_address(url):
    if not re.fullmatch("[!-~]+", url) or "#" in url:
        return False
    try:
        parts = urlsplit(url)
        if not parts.hostname or parts.port == 0 or "@" in parts.netloc:
            return False  # Any other bad port raises.
    except ValueError:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and is_loopback(parts.hostname))


def check_secret(kind, value):
    if kind == "url" and not is_address(value):
        words = "the address must begin with https:// (http:// is only for this computer) and "
        words += "have only ASCII characters (others percent-encoded, in the host name as "
        words += "xn--), no space, #, user name or password, and a port from 1 to 65535"
        raise Problem(words)
    if kind == "token" and not re.fullmatch("[!-~]+", value):
        words = "the token has characters that cannot be sent, such as a space; "
        raise Problem(words + "write only the token, without a word like Bearer")


def read_source(entry, kind, folder):
    """The "url" or the "token" of a target; None if it needs no token.

    A Problem does not quote the settings: a secret may be in the wrong field.
    """
    given = [way for way in SOURCES[kind] if way in entry]
    if len(given) > 1:
        raise Problem("only one of %s can be there" % " and ".join(given))
    if not given:
        if kind == "token":
            return None
        raise Problem("the address is missing: write url, url_file or url_env")
    [way] = given
    value = entry[way]
    if not isinstance(value, str) or not value.strip():
        raise Problem(way + " must be a text")
    if way.endswith("_file"):
        path = os.path.join(folder, os.path.expanduser(value))
        if os.path.exists(path) and os.path.exists(PAIHUO_KEY):
            if os.path.samefile(path, PAIHUO_KEY):
                raise Problem("the token is the key of this paihuo, which stays here")
        value = read_private(path, way).split("\n")[0].strip()
        if not value:
            raise Problem(way + " is empty")
    elif way.endswith("_env"):
        value = read_variable(value, way)
    check_secret(kind, value)
    return value


def matches(pattern):
    return lambda value: isinstance(value, str) and bool(re.fullmatch(pattern, value))


def one_of(*values):
    return lambda value: value in values


def is_path(value):
    return isinstance(value, str) and all(step.strip() for step in value.split("."))


def is_ok_table(value):
    scalars = (str, int, float, bool, type(None))
    return isinstance(value, dict) and all(
        is_path(path) and isinstance(wanted, scalars) for path, wanted in value.items()
    )


RULES = {
    "id": (
        matches(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"),  # As docs/plugins.md has it.
        "must be 1 to 64 of A-Z, a-z, 0-9 and . _ - with a letter or a digit first",
    ),
    "description": (matches(r"(?s).{0,400}"), "must be a text of at most 400 characters"),
    "method": (one_of("POST", "PUT", "PATCH"), "must be POST, PUT or PATCH"),
    "auth_header": (
        lambda value: matches(HEADER_NAME)(value) and value.lower() not in OWN_HEADERS,
        "must be the name of a header, and not one of: " + ", ".join(OWN_HEADERS),
    ),
    "auth_scheme": (matches("[!-~]*"), "must be one word, or empty"),
    "mode": (one_of("sync", "fire_and_forget"), "must be sync or fire_and_forget"),
    "timeout_sec": (
        lambda value: type(value) is int and 1 <= value <= 540,
        "must be a whole number from 1 to 540",
    ),
    "ok": (is_ok_table, 'must be like {"code": 0}: where to look, and what has to be there'),
    "response_path": (
        lambda value: value is None or is_path(value),
        "must be names with dots between them, such as data.answer",
    ),
    "extract": (one_of(None, "last-line"), "can only be last-line"),
}


def unknown(name, known):
    near = difflib.get_close_matches(name, known, 1, 0)[0]
    words = 'unknown name "%s"; the nearest known one is "%s"'
    return words % (cut(one_line(name), 60), near)


def field_problems(entry):
    problems = []
    for name in entry:
        if name not in FIELDS and TOKEN_NAME.fullmatch(name):
            words = "%s: a token does not belong in the settings; use token_file or token_env"
            problems.append(words % cut(one_line(name), 60))
        elif name not in FIELDS:
            problems.append(unknown(name, FIELDS))
    full = dict(DEFAULTS, **entry)
    problems += ["%s %s" % (n, words) for n, (good, words) in RULES.items() if not good(full[n])]
    if not set(SOURCES["token"]) & set(entry) and {"auth_header", "auth_scheme"} & set(entry):
        problems.append("auth_header and auth_scheme need a token_file or token_env")
    if full["mode"] == "fire_and_forget" and {"response_path", "extract"} & set(entry):
        words = "response_path and extract are only for sync: fire_and_forget waits for no result"
        problems.append(words)
    return problems


def header_problem(name, value, taken):
    """What is wrong with one header, or None. `taken` are the names used before it."""
    if not HEADER_NAME.fullmatch(name):
        return "is not the name of a header"
    if name.lower() in OWN_HEADERS:
        return "cannot be set"
    if TOKEN_NAME.fullmatch(name):
        words = "is for a token, which does not belong in the settings: "
        return words + "use token_file or token_env, and auth_header for the name"
    if name.lower() in taken:
        return "is there twice, or is auth_header"
    if not matches("[ -~]*")(value):
        return "must be a text of one line, without characters outside ASCII"
    if "{{" in value:
        return "has a placeholder, but they work only in body_template"
    return None


def header_problems(entry):
    headers = entry.get("headers", {})
    if not isinstance(headers, dict):
        return ["headers must be an object with a text for each name"]
    problems, taken = [], [str(entry.get("auth_header", "")).lower()]
    for name, value in headers.items():
        problem = header_problem(name, value, taken)
        taken = taken + [name.lower()]
        if problem:
            problems.append("%s in headers %s" % (cut(one_line(name), 60), problem))
    return problems


def texts_in(value):
    """(is it a name, text) for every text in a JSON value."""
    if isinstance(value, str):
        yield False, value
    elif isinstance(value, dict):
        for name, item in value.items():
            yield True, name
            yield from texts_in(item)
    elif isinstance(value, list):
        for item in value:
            yield from texts_in(item)


def template_problems(entry):
    if "body_template" not in entry:
        return ["body_template is missing: the JSON to send, with {{prompt}} for the task"]
    problems = []
    for is_name, text in texts_in(entry["body_template"]):
        left = text if is_name else PLACEHOLDER.sub("", text)
        if "{{" in left:
            found = re.search(r"\{\{.*?(\}\}|$)", left, re.S).group()
            rule = "only {{prompt}} and {{sid}} are replaced"
            if is_name:
                rule = "placeholders work only in values, not in names"
            problems.append("body_template has %s: %s" % (cut(one_line(found), 60), rule))
    return problems


def tells(entry, word):
    """Whether the body of a target has this placeholder."""
    texts = [text for is_name, text in texts_in(entry["body_template"]) if not is_name]
    return any("{{%s}}" % word in text for text in texts)


def check_entry(entry, folder):
    """A Row with everything that is wrong with one target; without a good id, no name."""
    if not isinstance(entry, dict):
        return Row("", {}, None, None, ["it must be an object"], [])
    entry = {name: value for name, value in entry.items() if value is not None}
    problems = field_problems(entry) + header_problems(entry) + template_problems(entry)
    missing, found = [], {}
    for kind in SOURCES:
        try:
            found[kind] = read_source(entry, kind, folder)
        except NotSet as exc:
            missing.append(str(exc))
        except Problem as exc:
            problems.append(str(exc))
    name = entry["id"] if RULES["id"][0](entry.get("id")) else ""
    return Row(name, entry, found.get("url"), found.get("token"), problems, missing)


def read_targets():
    """A Row for each target in the settings, or a Problem if they cannot be read at all."""
    path = settings_path()
    place = short(path)
    if not os.path.exists(path):
        words = "%s is not there: write your targets into it as README.md says, then run: %s"
        raise Problem(words % (place, apply_command()))
    try:
        data = read_json(read_private(path, place), finite)
    except (ValueError, RecursionError) as exc:
        raise Problem("%s is not valid JSON: %s" % (place, one_line(exc)))
    if not isinstance(data, dict) or not isinstance(data.get("targets"), list):
        near = difflib.get_close_matches("targets", data) if isinstance(data, dict) else []
        words = ['%s must look like {"targets": [...]}' % place]
        words += [unknown(name, ["targets"]) for name in near if name != "targets"]
        raise Problem("; ".join(words))
    more = [unknown(name, ["targets"]) for name in data if name != "targets"]
    if not data["targets"]:
        raise Problem("%s: %s" % (place, "; ".join(more) or "there are no targets in it"))
    rows = [check_entry(entry, os.path.dirname(path)) for entry in data["targets"]]
    names = [row.name for row in rows]
    rows = [
        row._replace(problems=row.problems + ["another target has the same id"])
        if row.name and row.name in names[:number]
        else row
        for number, row in enumerate(rows)
    ]
    return rows + ([Row(os.path.basename(path), {}, None, None, more, [])] if more else [])


class Target(object):
    """A target whose settings are fine, with its address and its token."""

    def __init__(self, row):
        self.entry = dict(DEFAULTS, **row.entry)
        self.url = row.url
        self.token = row.token
        self.origin = origin(row.url)
        self.action = "%s to %s" % (self.entry["method"], self.origin)
        self.limit = self.entry["timeout_sec"]
        self.waits = self.entry["mode"] == "sync"
        self.reads = self.waits or bool(self.entry["ok"])  # Else the status is enough.
        self.hide = hider(row.url, row.token, NO_WORD, LONG)
        self.hide_keys = hider(row.url, row.token, KEY_LIKE, KEY_LIKE)

    def headers(self):
        given = [("Content-Type", "application/json"), ("User-Agent", "paihuo-webhook")]
        given += self.entry["headers"].items()
        if self.token:
            words = filter(None, [self.entry["auth_scheme"], self.token])
            given.append((self.entry["auth_header"], " ".join(words)))
        return dict({name.lower(): (name, value) for name, value in given}.values())

    def body(self, prompt, sid):
        words = {"prompt": clean(prompt), "sid": sid}
        return json.dumps(fill(self.entry["body_template"], words)).encode("ascii")


def open_target(name):
    """The target of a task. A Problem says what the user has to do."""
    rows = [row for row in read_targets() if row.name == name]
    if not rows:
        words = 'there is no target "%s" in %s. Run this, and use a name that it prints: %s'
        raise Problem(words % (name, short(settings_path()), apply_command()))
    problems = [problem for row in rows for problem in row.problems + row.missing]
    if problems:
        raise Problem("%s: %s" % (name, "; ".join(problems)))
    return Target(rows[0])


# One post


def fill(value, words):
    """The template with the words in it. What was put in is not looked at again."""
    if isinstance(value, str):
        return PLACEHOLDER.sub(lambda found: words[found.group(1)], value)
    if isinstance(value, dict):
        return {name: fill(item, words) for name, item in value.items()}
    if isinstance(value, list):
        return [fill(item, words) for item in value]
    return value


def connect(target):
    """A connection to the host of the address. It uses no proxy."""
    parts = urlsplit(target.url)
    host, limit = parts.hostname, target.limit
    port = parts.port or {"http": 80, "https": 443}[parts.scheme]
    try:
        if parts.scheme == "https":
            tls = ssl.create_default_context()  # It checks the certificate and the name.
            conn = http.client.HTTPSConnection(host, port, timeout=limit, context=tls)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=limit)
        # Each address of the name gets a share, else the first could take all the time.
        places = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
        conn.timeout = limit / len(places)
        conn.connect()
    except ssl.SSLCertVerificationError as exc:
        words = "the certificate of %s cannot be trusted: %s"
        raise Problem(words % (target.origin, one_line(exc.verify_message)))
    except (OSError, UnicodeError) as exc:  # UnicodeError: a bad host name.
        raise Problem("cannot connect to %s: %s" % (target.origin, reason(exc)))
    conn.sock.settimeout(None)  # From here on Post.run() keeps the time.
    return conn


class Response(http.client.HTTPResponse):
    """Goes on after interim answers such as 103; Python does that only after a 100."""

    def begin(self):
        super().begin()
        while 100 < self.status < 200 and self.status != 101:  # 101 is the last one.
            self.headers = None  # Else begin() does nothing.
            super().begin()


def hang_up(sock):
    try:
        # Not that of SSLSocket: it takes TLS away from a thread that still reads.
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass  # It is closed already.


def read_body(resp):
    """(up to ANSWER_MAX bytes, what is wrong with them or None)."""
    # Not read(): it has no limit for a chunk with the size -1.
    room = bytearray(ANSWER_MAX + 1)
    raw = bytes(room[: resp.readinto(room)])
    if len(raw) > ANSWER_MAX:
        return raw[:ANSWER_MAX], "the answer is larger than %d bytes" % ANSWER_MAX
    return raw, "the answer is cut off" if resp.length else None


class Post(object):
    """The one request of a task. settle() ends it, from any thread."""

    def __init__(self):
        self.lock = threading.Lock()
        self.over = threading.Event()
        self.outcome = None  # An Answer, a Problem or CANCELLED.
        self.sent = False  # Something may have gone out.
        self.sock = None

    def settle(self, outcome):
        """Close the connection. The first outcome counts."""
        with self.lock:
            if self.outcome is None:
                self.outcome = outcome
            sock = self.sock
        self.over.set()
        if sock is not None:
            hang_up(sock)

    def run(self, target, body):
        """Post, and wait until it is settled."""
        if self.over.is_set():
            return
        # In a thread, because nothing can interrupt the search for a host name.
        threading.Thread(target=self.work, args=(target, body), daemon=True).start()
        if not self.over.wait(target.limit):
            self.settle(Problem("no answer within %d s (timeout_sec)" % target.limit))

    def work(self, target, body):
        try:
            outcome = self.exchange(target, body)
        except Problem as exc:
            outcome = exc
        except (OSError, http.client.HTTPException) as exc:
            outcome = Problem("the connection broke: " + target.hide(reason(exc)))
        except Exception as exc:
            outcome = crash(target, exc)
        self.settle(outcome)

    def may_send(self, sock):
        """False if it is settled already. From here on something may have gone out."""
        with self.lock:
            self.sent = self.outcome is None
            self.sock = sock
            return self.sent

    def exchange(self, target, body):
        parts = urlsplit(target.url)
        where = (parts.path or "/") + (parts.query and "?" + parts.query)
        conn = connect(target)
        try:
            if not self.may_send(conn.sock):
                return CANCELLED
            conn.response_class = Response
            conn.request(target.entry["method"], where, body, target.headers())
            resp = conn.getresponse()
            status, raw, problem = resp.status, b"", None
            if status >= 400 or (status < 300 and target.reads):
                raw, problem = read_body(resp)
            kind = resp.getheader("Content-Type") or ""
            return Answer(status, resp.getheader("Location"), kind, raw, problem)
        finally:
            conn.close()

    def how_far(self):
        return AGAIN if self.sent else NOTHING


def crash(target, exc):
    """For a fault of this program: the details go to the log."""
    lines = [cut(line) for line in target.hide(traceback.format_exc()).splitlines()]
    if len(lines) > 2 * CRASH_LINES:
        lines = lines[:CRASH_LINES] + ["\u2026"] + lines[-CRASH_LINES:]
    tell("\n".join(lines))
    return Problem("the plugin failed (%s)" % type(exc).__name__)


def failure(target, post, exc):
    """What the user reads if a task did not work.

    What to do comes first: paihuo cuts the results of a batch after 300 characters, and
    after 200 in their summary.
    """
    why = exc if isinstance(exc, Problem) else crash(target, exc)
    return "%s Reason: %s" % (post.how_far(), why)


# What the answer means


def short_int(digits):
    if len(digits) > DIGITS_MAX:
        raise ValueError("a number is too long")
    return int(digits)


def finite(word):
    """For the settings: Python would read NaN and 1e999, but JSON has no such numbers."""
    number = float(word)
    if not math.isfinite(number):
        raise ValueError("it has NaN, Infinity or a number that is too large")
    return number


def read_json(text, number=float):
    return json.loads(text, parse_int=short_int, parse_float=number, parse_constant=number)


def parse_json(text):
    try:
        return read_json(text)
    except (ValueError, RecursionError):
        return NO_JSON


def plain(raw, whole=True):
    """The text of an answer, or None if it is not UTF-8. UTF-16 has zero bytes."""
    try:
        text = codecs.getincrementaldecoder("utf-8-sig")().decode(raw, whole)
    except UnicodeDecodeError:
        return None
    return None if "\0" in text else text


def describe(value, hide):
    """What a value is, with the names in it but not the texts."""
    if isinstance(value, dict):
        names = [cut(one_line(hide(clean(name))), 40) for name in list(value)[:12]]
        names += ["\u2026"] if len(value) > 12 else []
        return "an object with the keys " + (", ".join(names) or "(none)")
    if isinstance(value, list):
        return "a list of %d" % len(value)
    return "a text" if isinstance(value, str) else cut(hide(json.dumps(value)))


def value_at(data, path, hide):
    """What is at a path with dots. A text on the way that holds JSON is opened."""
    done = []
    for step in path.split("."):
        inside = parse_json(data) if isinstance(data, str) else None
        data = inside if isinstance(inside, (dict, list)) else data
        place = int(step) if re.fullmatch("[0-9]{1,9}", step) else -1
        if isinstance(data, dict) and step in data:
            data = data[step]
        elif isinstance(data, list) and 0 <= place < len(data):
            data = data[place]
        else:
            words = 'the answer has no "%s": %s is %s'
            raise Problem(words % (path, ".".join(done) or "it", describe(data, hide)))
        done.append(step)
    return data


def check_status(target, answer):
    status = answer.status
    if 200 <= status < 300:
        return
    if 300 <= status < 400:
        try:
            place = origin(urljoin(target.url, answer.location or ""))
            place = cut(target.hide(one_line(place)))
        except (ValueError, TypeError):
            place = "another address"
        words = "a redirect to %s, and the plugin follows none; the settings need the "
        words = words % place + "final address"
    elif status in (401, 403):
        words = "the service did not let it in; check token_file or token_env, auth_header "
        words += "and auth_scheme, and whether the task or workflow is published"
    elif status in (404, 410):
        words = "nothing is at the address; check it, and whether the task or workflow is "
        words += "published and switched on"
    elif status == 429:
        words = "too many requests"
    elif status >= 500:
        words = "the service failed"
    else:
        words = "the service did not take the request; check method, body_template and headers"
    raise Problem("HTTP %d: %s" % (status, words))


def check_ok(target, data):
    for path, wanted in target.entry["ok"].items():
        try:
            value = value_at(data, path, target.hide)
        except Problem as exc:
            raise Problem("ok does not fit: %s" % exc)
        # As in JSON: 0 is neither "0" nor false.
        if isinstance(value, bool) != isinstance(wanted, bool) or value != wanted:
            found = describe(value, target.hide)
            if isinstance(value, str):
                found = json.dumps(target.hide(one_line(clean(value))), ensure_ascii=False)
            wanted = json.dumps(wanted, ensure_ascii=False)
            raise Problem("ok does not fit: %s is %s, not %s" % (path, cut(found), wanted))


def text_at(target, data):
    path = target.entry["response_path"]
    try:
        value = value_at(data, path, target.hide)
    except Problem as exc:
        raise Problem("check response_path: %s" % exc)
    is_number = isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))
    if not isinstance(value, str) and not is_number:  # true and false count as numbers.
        words = 'check response_path: "%s" is %s, not a text'
        raise Problem(words % (path, describe(value, target.hide)))
    text = value if isinstance(value, str) else json.dumps(value)
    if not text.strip():
        raise Problem('check response_path: "%s" is empty' % path)
    return text


def whole_text(target, kind, text, data):
    """The answer itself, if there is no response_path. A bare number is a text, too."""
    if isinstance(data, (dict, list, str)):
        words = "the answer is JSON, %s; name the text in it with response_path"
        raise Problem(words % describe(data, target.hide))
    if text.strip() in JSON_WORDS:
        raise Problem("the answer is only %s, not a text" % text.strip())
    if data is NO_JSON and (JSON_TYPE.match(kind) or JSON_START.match(text)):
        raise Problem("the answer looks like JSON but cannot be read; perhaps it was cut off")
    if WEB_PAGE.match(text):
        raise Problem("the answer is a web page, perhaps one to sign in")
    return text


def with_conclusion(target, text):
    """The text, with its last line as RESULT: if the user wants that and it has none."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    has_one = any(line.startswith("RESULT:") for line in lines)
    if has_one or not target.entry["extract"]:
        return text
    return "%s\nRESULT: %s\n" % (text, cut(one_line(lines[-1])))


def read_answer(target, answer):
    """The text for the user. Anything but a good answer is a Problem."""
    check_status(target, answer)
    if answer.problem:
        raise Problem(answer.problem)
    ok, path = target.entry["ok"], target.entry["response_path"]
    if not target.reads:
        return TRIGGERED % (answer.status, answer.status)
    text = plain(answer.raw)
    if text is None:
        raise Problem("the answer is not UTF-8")
    if not text.strip():
        raise Problem("the answer is empty")
    data = parse_json(text)
    if data is NO_JSON and (ok or path):
        needs = "ok" if ok else "response_path"
        raise Problem("the answer is not JSON, and %s needs that" % needs)
    check_ok(target, data)
    if not target.waits:
        return TRIGGERED % (answer.status, answer.status)
    text = text_at(target, data) if path else whole_text(target, answer.kind, text, data)
    return with_conclusion(target, target.hide_keys(clean(text)))


def excerpt(target, raw):
    """The beginning of an answer in one line, without secrets and the ends of links.

    Empty if the answer is no text: a token in it could not be found.
    """
    text = plain(raw, whole=False) or ""  # A long one may end inside a character.
    data = parse_json(text)
    if data is not NO_JSON:
        with contextlib.suppress(RecursionError):  # Python 3.14 reads more than it writes.
            text = json.dumps(data, ensure_ascii=False)
    # Hidden first and cut afterwards: half a token would not be found.
    return cut(LINK.sub(r"\1/...", target.hide(one_line(clean(text)))))


def result_of(target, post):
    """The text for the user, or a Problem that also has the words of the service."""
    if isinstance(post.outcome, Problem):
        raise post.outcome
    try:
        return read_answer(target, post.outcome)
    except Problem as exc:
        said = excerpt(target, post.outcome.raw)
        raise Problem("%s. It said: %s" % (exc, said) if said else str(exc))


# The plugin

WRITING = threading.Lock()
QUESTION = "may-it-post"


def send(message):
    data = json.dumps(dict(message, jsonrpc="2.0")).encode("ascii") + b"\n"
    with WRITING:
        try:
            while data:
                data = data[os.write(1, data) :]
        except BrokenPipeError:
            pass  # paihuo is gone, and the end of stdin says so too.


def refuse(request, code, words):
    send({"id": request["id"], "error": {"code": code, "message": str(words)}})


class Task(object):
    """The only turn of a session."""

    def __init__(self, params):
        told = params["_meta"]["paihuo"]
        self.target = open_target(told.get("target"))
        # The folder for files is named after the sid; paihuo tells it in no other way.
        self.sid = os.path.basename(told.get("files") or "")
        self.made_up = not self.sid
        if self.made_up:
            self.sid = "webhook-" + uuid.uuid4().hex[:12]
        self.post = Post()
        self.session = None
        self.answered = threading.Event()
        self.allowed = False
        self.worker = None

    def begin(self, request):
        """In a thread, so that a cancel is read in the meantime."""
        self.session = request["params"]["sessionId"]
        self.worker = threading.Thread(target=self.run, args=(request,))
        self.worker.start()

    def cancel(self):
        self.post.settle(CANCELLED)
        self.answered.set()

    def update(self, kind, **fields):
        params = {"sessionId": self.session, "update": dict(fields, sessionUpdate=kind)}
        send({"method": "session/update", "params": params})

    def ask(self):
        """Whether it may post. With "readonly" paihuo says no."""
        options = [
            {"optionId": "yes", "name": "Allow", "kind": "allow_once"},
            {"optionId": "no", "name": "Reject", "kind": "reject_once"},
        ]
        call = {"toolCallId": "post", "title": self.target.action}
        params = {"sessionId": self.session, "toolCall": call, "options": options}
        send({"id": QUESTION, "method": "session/request_permission", "params": params})
        self.answered.wait()
        return self.allowed

    def hear(self, message):
        """An answer from paihuo. There is only one question."""
        if message.get("id") == QUESTION:
            outcome = (message.get("result") or {}).get("outcome") or {}
            self.allowed = outcome.get("optionId") == "yes"
            self.answered.set()

    def work(self, prompt):
        """Everything between the task and its answer; returns the text."""
        if not self.ask() and not self.post.over.is_set():
            words = 'the plugin may not post: write "permission": "work" for it in plugins.json'
            raise Problem(words)
        # While a tool call is open, paihuo does not take silence for a fault.
        self.update("tool_call", toolCallId="post", title=self.target.action, status="in_progress")
        self.post.run(self.target, self.target.body(prompt, self.sid))
        self.update("tool_call_update", toolCallId="post", status="completed")
        if self.post.outcome == CANCELLED:
            return "Stopped. " + self.post.how_far()
        text = result_of(self.target, self.post)
        if self.made_up and tells(self.target.entry, "sid"):
            return "{{sid}}: %s\n\n%s" % (self.sid, text)
        return text

    def run(self, request):
        prompt = "".join(part.get("text", "") for part in request["params"]["prompt"])
        try:
            text = self.work(prompt)
        except Exception as exc:
            refuse(request, -32603, failure(self.target, self.post, exc))
            return
        for at in range(0, len(text), PIECE_MAX):
            piece = {"type": "text", "text": text[at : at + PIECE_MAX]}
            self.update("agent_message_chunk", content=piece)
        stopped = self.post.outcome == CANCELLED
        result = {"stopReason": "cancelled" if stopped else "end_turn"}
        send({"id": request["id"], "result": result})


def serve():
    """Talk to paihuo until it closes stdin."""
    task = None
    for line in sys.stdin.buffer:
        message = json.loads(line)
        method = message.get("method")
        if method == "initialize":
            send({"id": message["id"], "result": {"protocolVersion": 1}})
        elif method == "session/new":
            try:
                task = Task(message["params"])
            except Problem as exc:
                refuse(message, -32000, exc)
            else:
                send({"id": message["id"], "result": {"sessionId": "webhook"}})
        elif method == "session/prompt" and task:
            task.begin(message)
        elif method == "session/cancel" and task:
            task.cancel()
        elif method is None and task:
            task.hear(message)
        elif method and "id" in message:
            refuse(message, -32601, "method not found")
    if task:  # paihuo has closed stdin, or is gone. Python waits for the thread.
        task.cancel()
    return 0


# The commands


def read_manifest():
    try:
        with open(MANIFEST, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise Problem("plugin.json cannot be read: %s" % reason(exc))
    if not isinstance(data, dict):
        raise Problem("plugin.json has to hold a JSON object")
    return data


def write_manifest(data):
    """All of it or nothing: paihuo may read it at any time."""
    path, temporary = os.path.realpath(MANIFEST), None
    try:
        fd, temporary = tempfile.mkstemp(".tmp", ".plugin-", os.path.dirname(path))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        os.chmod(temporary, stat.S_IMODE(os.stat(path).st_mode))
        os.replace(temporary, path)
    except OSError as exc:
        if temporary:
            os.unlink(temporary)
        raise Problem("plugin.json cannot be written: %s" % reason(exc))


def variables_of(row):
    return [row.entry[way] for way in ("url_env", "token_env") if way in row.entry]


def with_names(manifest, rows):
    """The manifest with the names of these targets and of the variables they use."""
    variables = {name for row in rows for name in variables_of(row)} - {PLACE_ENV}
    names = [row.name for row in rows]
    return dict(manifest, targets=names, env=[PLACE_ENV] + sorted(variables))


def shown_row(row):
    mode = row.entry.get("mode", DEFAULTS["mode"])
    place = origin(row.url) if row.url else "(the variable with the address is not set here)"
    return "%-20s %-16s %s" % (row.name, mode, place)


def say_problems(rows):
    """Print what is wrong with the targets; returns how much there is."""
    count = 0
    for number, row in enumerate(rows, 1):
        for problem in row.problems:
            say("FAIL", "%s: %s" % (row.name or "target %d" % number, problem))
            count += 1
    return count


def say_notes(rows):
    for row in rows:
        if not tells(row.entry, "prompt"):
            words = ": body_template has no {{prompt}}, so the text of a task is not sent"
            say("note", row.name + words)
        template = row.entry["body_template"]
        if isinstance(template, str) and JSON_START.match(PLACEHOLDER.sub("0", template)):
            words = ": body_template is a text; write the object itself, without quotes around it"
            say("note", row.name + words)
        if variables_of(row):
            words = ": its variables have to be set where paihuo is started; "
            say("note", row.name + words + "a service does not have those of your terminal")
    if os.environ.get(PLACE_ENV):
        say("note", PLACE_ENV + " is set here; it has to be the same where paihuo is started")


def apply():
    rows = read_targets()
    count = say_problems(rows)
    if count:
        print("\nplugin.json was not changed: %d to fix, see FAIL above." % count)
        return 1
    manifest = read_manifest()
    wanted = with_names(manifest, rows)
    if wanted != manifest:
        write_manifest(wanted)
    for row in rows:
        say("ok", shown_row(row))
    say_notes(rows)
    how = "had nothing to change" if wanted == manifest else "now has these targets"
    print("\n%s %s: %s" % (short(MANIFEST), how, ", ".join(wanted["targets"])))
    return 0


def show_targets():
    rows = read_targets()
    for row in rows:
        if not row.problems:
            print(shown_row(row))
            if row.entry.get("description"):
                print("    " + one_line(row.entry["description"]))
    if say_problems(rows):
        return 1
    manifest = read_manifest()
    if with_names(manifest, rows) != manifest:
        say("note", "paihuo does not know these names yet; run: " + apply_command())
    return 0


def attempt(name, text):
    """Post once and print the answer. All else goes to stderr."""
    try:
        target = open_target(name)
    except Problem as exc:
        tell("FAIL  %s" % exc)
        return 1
    post, sid = Post(), "try-" + uuid.uuid4().hex[:12]
    extra = ", {{sid}} is " + sid if tells(target.entry, "sid") else ""
    tell("%s, for up to %d s%s" % (target.action, target.limit, extra))
    try:
        post.run(target, target.body(text, sid))
        answer = CONTROL.sub("\ufffd", result_of(target, post))
    except KeyboardInterrupt:
        post.settle(CANCELLED)
        tell("Stopped. " + post.how_far())
        return 130
    except Exception as exc:
        tell("FAIL  " + failure(target, post, exc))
        return 1
    print(answer, end="" if answer.endswith("\n") else "\n")
    return 0


def main(args):
    if not args and not sys.stdin.isatty():
        return serve()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    commands = {"apply": apply, "list": show_targets}
    try:
        if len(args) == 1 and args[0] in commands:
            return commands[args[0]]()
        if len(args) == 3 and args[0] == "try":
            return attempt(*args[1:])
    except Problem as exc:
        say("FAIL", exc)
        return 1
    asked = args in (["-h"], ["--help"])
    print(__doc__, file=sys.stdout if asked else sys.stderr)
    return 0 if asked else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
