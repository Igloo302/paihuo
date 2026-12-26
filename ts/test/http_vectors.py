"""Prints what paihuo.py makes of requests, keys, web pages and its environment, as JSON.

The modules in ts/src/ingress and ts/src/settings.ts have to do the same. After a change to
one of these functions in paihuo.py, write the file again:

    python3 ts/test/http_vectors.py > ts/test/http_vectors.json
"""

import io
import json
import os
import sys
import tempfile
import types
from unittest import mock
from urllib.parse import parse_qs, urlparse

from vectors import load

KEY = "Some-Key_1"
# What a request asks for. Only what Node takes too: no white space, no byte above 127.
TARGETS = [
    "/", "/health", "/health?", "/health?x=1", "/health#x", "/health?a#b?c=d", "/health;x", "/a;b/c", "/a;b/c;d?e=;f",
    "//health", "///health?x=1", "/./health", "/a/../health", "/HEALTH", "/health/", "/%68ealth", "/show%3Fsid=x",
    "*", "http://x:1/health?a=1", "HTTP://x/health", "http://x", "http://x?a=1", "http://x#/health", "http://a@b/c;d",
    "https://[::1]:5/show?sid=a", "/http://x/y", "/show?sid=a;b", "/a:b/c", "/show?u=http://x/?y=1#z",
    # The fields.
    "/x?sid=a&sid=b", "/x?sid=&sid=b", "/x?sid", "/x?sid=", "/x?=a", "/x?&&sid=a&", "/x?sid=a=b=", "/x?sid=a+b%2Bc",
    "/x?sid=%E6%B4%BE%e6%b4%bb", "/x?sid=%E6%B4", "/x?sid=%ff%fe", "/x?sid=%ED%A0%BD", "/x?sid=%F0%9F%98%80%F0%9F",
    "/x?sid=%", "/x?sid=%4", "/x?sid=%zz%41", "/x?sid=%%41", "/x?sid=%2541", "/x?sid=%u0041", "/x?sid=%00%0A%0d",
    "/x?%73id=a", "/x?s%2Bid=a&s+id=b", "/x?__proto__=a&constructor=b", "/x?2=b&1=a", "/x?sid=%EF%BB%BFa", "/x?a=b?c=d",
    "/x?sid=%C3%A9%41%C3", "/x?sid=\"<>\\^`{|}",
]
HEADERS = [
    None, "", "Bearer", "Bearer ", "Bearer " + KEY, "bearer " + KEY, "BEARER   " + KEY + " ", "Bearer\t" + KEY,
    "Bearer " + KEY + "x", "Bearer " + KEY[:-1], "Bearer " + KEY.lower(), "Bearer" + KEY, KEY, "Basic " + KEY,
    "Bearer x " + KEY, "Bearer " + KEY + " x", " Bearer " + KEY, "Bearer \xa0" + KEY + "\x85", "Bearer \xe9", "B\xe9arer " + KEY,
]
# (the key in the file, the header as its bytes look in latin-1)
OTHER_KEYS = [
    ("\u6d3e", "Bearer \xe6\xb4\xbe"), ("\u6d3e", "Bearer \u6d3e".encode("utf-8").decode("latin-1") + "x"),
    ("\xe9", "Bearer \xe9"), ("\xe9", "Bearer \xc3\xa9"), ("voil\xe0", "Bearer voil\xc3\xa0"), ("a b", "Bearer a b"),
]
ORIGINS = [
    None, "", "null", "http://localhost", "https://localhost", "HTTP://LOCALHOST:80", "http://localhost:3000",
    "http://localhost:123456", "http://localhost:", "http://localhost/", "http://127.0.0.1:1", "http://127.0.0.2",
    "http://[::1]", "https://[::1]:5", "http://[::2]", "http://localhost.evil.example", "http://evil.example",
    "https://evil.example", "https://box.example", "https://BOX.example", "http://box.example", "https://box.example:443",
    "https://box.example.evil", "ftp://localhost", "http://localhost http://evil.example", "https://", "file://",
]
HOSTS = [None, "", "box.example", "Box.Example", "box.example:443", "evil.example:80"]
NUMBERS = [
    "0", "1", "080", "8977", "65535", "65536", "-1", "+1", "80.5", "1e3", "abc", "", " ", " 9000", "9000\n", "1_0",
    "999999999", "1000000000", "9" * 30, "9" * 4000, "9" * 4001, "\u0663", "\xb2", "it's", "x" * 50, "0x10",
]
FOLDERS = [
    None, "", "~", "~/work", "{home}/work", "{home}/work:~", "{home}/link", "{home}/work/../work/", "{home}//work",
    ":", "{home}/work:", "work", "./work", "{home}/none", "{home}/file", "~nobody-has-this-name", "/", "{home}/wo rk", "'",
]
A2A_PATHS = [
    "/a2a/acp:mock", "/a2a/acp:mock/", "/a2a/acp:mock/.well-known/agent-card.json", "/a2a/acp:mock/.well-known/agent.json",
    "/a2a/acp:mock/x", "/a2a/acp:mock//", "/a2a/cli:it%27s%20one/", "/a2a/cli:it%27s%20one", "/a2a/cli%3Ait's%20one/",
    "/a2a/cli:", "/a2a/cli:none/", "/a2a/acp:it's one", "/a2a/a2a:far/", "/a2a/mock/", "/a2a/", "/a2a//", "/a2a/acp:mock%2F",
    "/a2a/cli:a%2Fb/", "/a2a/cli:a:b", "/a2a/ACP:mock", "/.well-known/agent-card.json", "/.well-known/a2a/acp:mock/",
    "/x/a2a/acp:mock/", "/a2a/acp:mock/a2a/",
]
ACP = [{"name": "mock", "cmd": "x", "permission": "work"}]
CLI = [{"name": name, "cmd": "x", "extract": "last-line"} for name in ("it's one", "a/b", "a:b")]


def target_vector(mod, target):
    """What the handler makes of a request line, in its own words."""
    handler = object.__new__(mod.Handler)
    handler.raw_requestline = ("GET %s HTTP/1.1\r\n" % target).encode("ascii")
    handler.rfile = io.BytesIO(b"\r\n")
    assert handler.parse_request(), target
    parsed = urlparse(handler.path)
    return {"target": target, "path": parsed.path, "fields": list(parse_qs(parsed.query).items())}


def key_vector(mod, key, header):
    mod.API_KEY = key
    asked = types.SimpleNamespace(headers={"Authorization": header} if header is not None else {})
    return {"key": key, "header": header, "opens": mod.Handler._authorized(asked)}


def page_vector(mod, origin, host):
    headers = {"Origin": origin, "Host": host}
    headers = {name: value for name, value in headers.items() if value is not None}
    asked = types.SimpleNamespace(headers=headers, _send_json=lambda *_args: None)
    return {"origin": origin, "host": host, "good": mod.Handler._mcp_admits(asked)}


def refused(func):
    """(what it gives, the words with which it ends the program)"""
    try:
        return func(), None
    except SystemExit as exc:
        return None, exc.code


def setting(func, name, value, home=""):
    """What a variable of the environment stands for."""
    given = {} if value is None else {name: value.replace("{home}", home)}
    with mock.patch.dict(os.environ, dict(given, HOME=home)):
        if value is None:
            os.environ.pop(name, None)
        found, said = refused(func)
    text = json.dumps([found, said], ensure_ascii=False).replace(home or "\0", "{home}")
    found, said = json.loads(text)
    return {"value": value, "found": found, "said": said}


def folder_vectors(mod):
    with tempfile.TemporaryDirectory(prefix="paihuo-vectors-") as home:
        home = os.path.realpath(home)
        os.mkdir(os.path.join(home, "work"))
        os.mkdir(os.path.join(home, "wo rk"))
        os.symlink("work", os.path.join(home, "link"))
        open(os.path.join(home, "file"), "w").close()
        return [setting(mod.read_folder_roots, "PAIHUO_FOLDERS", value, home) for value in FOLDERS]


def limit_vector(mod, raw):
    """What is said to a number in a query. None if Vibe Island would get it."""
    raw = raw.strip()
    calls = {
        "earlier": mod.exec_earlier(raw), "inbox": mod.exec_inbox(raw), "find": mod.exec_find("x", raw),
    }
    return {"raw": raw, **{name: payload.get("error") for name, (_status, payload) in calls.items()}}


def a2a_vector(mod, path):
    return {
        "path": path,
        "card": mod.a2a_target(path, mod.A2A_CARD_ENDS) is not None,
        "call": mod.a2a_target(path, mod.A2A_CALL_ENDS) is not None,
    }


def vectors(mod):
    mod.exec_island = lambda *_args, **_options: (200, {})
    for path, rows in ((mod.ACP_TARGETS_PATH, ACP), (mod.CLI_TARGETS_PATH, CLI)):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(rows, fh)
    problem = mod.A2aError("INVALID_REQUEST", "The request is larger than %d bytes" % mod.BODY_MAX)
    return {
        "version": mod.VERSION,
        "limits": {
            name: getattr(mod, name)
            for name in ("PORT", "BODY_MAX", "A2A_DROP_MAX", "SOCKET_TIMEOUT_SEC", "DROP_BODY_SEC", "A2A_LAST_ANSWER_SEC")
        },
        "mcp_versions": mod.MCP_SUPPORTED_VERSIONS,
        "too_large_for_a2a": json.dumps(mod.a2a_envelope(None, error=problem.payload())),
        "targets": [target_vector(mod, target) for target in TARGETS],
        "keys": [key_vector(mod, KEY, h) for h in HEADERS] + [key_vector(mod, key, h) for key, h in OTHER_KEYS],
        "pages": [page_vector(mod, origin, host) for origin in ORIGINS for host in HOSTS],
        "ports": [setting(mod.listen_port, "PAIHUO_PORT", value) for value in [None] + NUMBERS],
        "keep_days": [setting(mod.read_keep_days, "PAIHUO_KEEP_DAYS", value) for value in [None] + NUMBERS],
        "folders": folder_vectors(mod),
        "numbers": [limit_vector(mod, raw) for raw in NUMBERS],
        "a2a": {"acp": ACP, "cli": CLI, "paths": [a2a_vector(mod, path) for path in A2A_PATHS]},
    }


def main():
    with tempfile.TemporaryDirectory(prefix="paihuo-vectors-") as folder:
        found = vectors(load(folder))
    sys.stdout.write(json.dumps(found, indent=1) + "\n")


if __name__ == "__main__":
    main()
