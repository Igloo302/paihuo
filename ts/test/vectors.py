"""Prints what the text functions of paihuo.py make of hard inputs, as JSON.

The TypeScript version has to do the same: ts/test/text.test.ts and others compare.
After a change to one of these functions in paihuo.py, write the file again:

    python3 ts/test/vectors.py > ts/test/vectors.json
"""

import base64
import functools
import hashlib
import importlib.util
import json
import os
import shutil
import signal
import sys
import tempfile
import types
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LONG = 120  # Characters. Of a longer text only the length and a hash are kept.
# Every line end that str.splitlines() knows, and characters that only look like one.
ENDS = ["\n", "\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
NO_ENDS = ["\x1f", "\t", "\0", "\x7f", "\xa0", "\u200b", "\u200e", "\u200f", "\ufeff"]
SPACES = "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680\u2000\u2005\u200a\u2028\u2029\u202f\u205f\u3000"
FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466"
FLAG = "\U0001f1e8\U0001f1f3"
MB = 1000000

# A text is a list of parts. A part is a string, or [string, how often].
TEXTS = {
    "empty": [],
    "every kind of white space": [SPACES],
    "white space around a word": [SPACES, "word", SPACES],
    "white space between words": ["a", SPACES, "b", SPACES, SPACES, "c"],
    "one line": ["RESULT: done"],
    "ends with a line end": ["RESULT: done\n"],
    "ends with two": ["a\n\n"],
    "only line ends": ["\r\n\n\r\r\n"],
    "nothing after it": ["RESULT:"],
    "only spaces after it": ["RESULT: \u3000\t"],
    "no space after it": ["RESULT:done"],
    "a space before the colon": ["RESULT : done"],
    "lower case": ["result: done"],
    "in the middle of a line": ["the RESULT: done"],
    "twice": ["RESULT: first\nmore\n  RESULT: second  \nend"],
    "twice in one line": ["RESULT: RESULT: done"],
    "a failure": ["text\nRESULT: FAIL  no   disk \n"],
    "a wide colon": ["RESULT\uff1a done"],
    "a byte order mark": ["\ufeffRESULT: done"],
    "a byte order mark after it": ["RESULT:\ufeff done\ufeff"],
    "a mark from right to left": ["\u200fRESULT: done"],
    "marks from right to left inside": ["RESULT: \u200f\u05d0\u05d1\u202e x \u202c\u200e"],
    "a family": [[FAMILY, 60]],
    "flags": [[FLAG, 200]],
    "an accent of its own": [["e\u0301", 200]],
    "chinese": [["\u6d3e\u6d3b", 200]],
    "half an emoji": ["\ud83d"],
    "the other half": ["\ude00"],
    "halves apart": ["a\ud83d b\ude00"],
    "halves in the wrong order": ["\ude00\ud83d"],
    "half before a whole one": ["\ud83d\U0001f600"],
    "half after a whole one": ["\U0001f600\ude00\ud83d"],
    "quotes": ["it's \"quoted\" \\ \x01\x7f\t\n\u200b\xad\u0378\ue000\U000e0001 \u00e9"],
    "one quote": ["it's"],
    "1 MB of one letter": [["x", MB]],
    "1 MB of spaces around a word": [[" ", MB // 2], "word", [" ", MB // 2]],
    "1 MB of spaces in a word": ["a", [" ", MB], "b"],
    "1 MB of emoji": [["\U0001f600", MB // 4]],
    "1 MB of lines": [["line\r\n", MB // 6], "RESULT: done\n", ["\u2028", 1000]],
    "1 MB of results": [["RESULT: one\n", MB // 12], "RESULT: last"],
}
for end in ENDS + NO_ENDS:
    sort = "line end" if end in ENDS else "no line end"
    name = "%s %s" % (sort, " ".join("%04x" % ord(char) for char in end))
    TEXTS[name] = ["first", end, "RESULT: one", end, "RESULT: two", end, "tail"]
    TEXTS[name + " around"] = [end, "RESULT:", end, "one", end]
CUTS = (0, 1, 2, 3, 7, 80, 300, 6000)

BYTES = {
    "empty": b"",
    "line ends": b"a\r\nb\rc\nd\r\r\n\ne\x0b\x0c\xc2\x85\xe2\x80\xa8f\r",
    "a byte order mark": b"\xef\xbb\xbfRESULT: done\r\n",
    "a cut character": b"ab\xe6\xb4",
    "a cut emoji": b"\xf0\x9f\x98 x \xf0\x9f x \xf0",
    "stray bytes": b"\x80\xbf\xff\xfe\xc0\xaf\xc1\xbf",
    "a surrogate": b"\xed\xa0\xbd\xed\xb8\x80",
    "too long a form": b"\xe0\x80\xaf\xf0\x80\x80\xaf\xf4\x90\x80\x80",
    "every byte": bytes(range(256)),
}

NUMBERS = "0 -0 1 -1 9007199254740991 9007199254740992 -9007199254740993 0.5 -1.25".split()
# With a point or an exponent it is no integer, even if it is a whole number.
FLOATS = (
    "60.0 -3.0 0.0 -0.0 0e0 1e2 1E2 1.50 5e0 0.1 100.25 1e15 1e16 -1e16 1e22 123456789012345678.0"
    " 9385358030964029760.538327 9007199254740993.0 0.0001 0.00001 1e-07 1.5e-10 5e-324 1e-400"
    " 1.7976931348623157e308 1.8e308 0.30000000000000004"
).split()
DEPTHS = [90, 100, 101, 5000]
JSONS = (
    ["", " ", "nul", "True", "'a'", '"a', '"a\nb"', '"\\x"', '"\\ud83d"', '"\\ud83d\\ude00"']
    + ['"\\ude00\\ud83d"', '"\\u0000\\u001f\\u007f\\u2028\\/"', '"\\"', '"\\\\"', '"\\\\\\""']
    + NUMBERS
    + FLOATS
    + ["01", "+1", "1.", ".5", "1e", "0x1", "1_0", "NaN", "Infinity", "-Infinity", "1e999"]
    + ["-", "--1", "1 2", "[1,]", "[,1]", "[1 2]", "[", "]", "[1}", '{"a":1,}', '{"a" 1}']
    + ["{a:1}", '{"a":1 "b":2}', '{1:2}', "{", "\ufeff1", "\xa01", "[1]x", "\v1", "[\f]"]
    + ["[]", "{}", " [ 1 , true , false , null , \"x\" ] ", '[[],{},[[]],{"a":{}}]']
    + ['{"b":1,"2027":2,"2026":3,"__proto__":4,"constructor":5,"":6}']
    + ['{"a":1,"b":2,"a":3}', '{"__proto__":{"x":1}}', '{"\\ud83d":"\\ud83d"}']
    + ["12345678901234567890", "-" + "9" * 400, '{"id":12345678901234567890}']
    + [[["1", 4000]], [["1", 4001]], ["-", ["1", 3999]], ["-", ["1", 4000]]]
    + [[["[", depth], ["]", depth]] for depth in DEPTHS]
    + [[['{"a":', depth], "1", ["}", depth]] for depth in DEPTHS]
    + [[["[", 5000]]]
)

REGISTRIES = [
    '{"runs":{},"sessions":{}}',
    '{"runs":{"b":["x"],"2026":[{"sid":"cli-1","at":"2026-01-02T03:04:05Z"}],"__proto__":[]},'
    '"sessions":{"cli-1":{"target":"cli:a","later":{"x":[]},"duration_sec":1.5,"n":null}}}',
    '{"runs":{"big":[12345678901234567890]},"sessions":{"a":{"duration_sec":3.0,"later":1e-07}}}',
    '{"runs":{"big":[12345678901234567890]},'
    '"sessions":{"a":{"result":"half \\ud83d","preview":"\\u6d3e\\u2028\\u0001\\"\\\\"}}}',
]

# createdAt, as Vibe Island and others write it.
STAMPS = [
    "2026-01-02T03:04:05Z", "2026-01-02 03:04:05", "2026-01-02T03:04:05.5Z",
    "2026-01-02T03:04:05.123456789+05:30", "2026-01-02T03:04:05-0800", "2024-02-29T00:00:00Z",
    "2026-02-29T00:00:00Z", "2026-13-01T00:00:00Z", "2026-01-32T00:00:00Z", "2026-00-01T00:00:00Z",
    "2026-01-02T24:00:00Z", "2026-01-02T23:59:60Z", "2026-01-02T23:59:59Z", "2026-01-02T03:60:00Z",
    "0001-01-01T00:00:00Z", "0050-06-01T00:00:00Z", "0000-01-01T00:00:00Z", "9999-12-31T23:59:59Z",
    "1969-12-31T23:59:59Z", "2026-01-02T03:04:05+23:59", "2026-01-02T03:04:05+24:00",
    "2026-01-02T03:04:05+05:60", "2026-01-02T03:04:05z", "2026-01-02t03:04:05Z", "2026-1-2T3:4:5Z",
    "2026-01-02T03:04:05Z\n", " 2026-01-02T03:04:05Z", "2026-01-02", "", "\ufeff", "soon",
    0, 1, -1, 1.5, 1767323045, 1767323045123, 99999999999, 100000000000, -100000000000,
    0.0, 1767323045.0, 1767323045123.0, 1e11, 1e15, 1e300,
    999999999999999, 1000000000000000, 12345678901234567890, True, None, [], {},
]
MOMENTS = [
    "1970-01-01T00:00:00Z", "2026-01-02T03:04:05Z", "2024-02-29T23:59:59Z", "2038-01-19T03:14:08Z",
]
SECONDS = [0, 0.04, 0.05, 0.06, 0.15, 0.25, 0.35, 0.75, 1.25, 1.45, 2.5, 59.95, 59.949, 600.05, 86399.96]

SIDS = [
    "cli-1", "acp-0b9c1a52-0f3e-4f3b-9d5e-0a1b2c3d4e5f", "a2a-x", "grokbot-1", "gemini-1", "doubao-1",
    "", "cli-", "cli", "CLI-1", "cli-A", "xcli-1", "cli-1\n", "\ncli-1", "cli-1/../x", "cli-..",
    "box/cli-1", "cli-1.md", "cli-\u0661", "isl-000001", " cli-1", "cli-a_b", "cli-a.b", "pull-1",
]
# What the TypeScript version has as constants of its own, or gives to a function of ts/src/os.
LIMITS = [
    "ACP_TURN_MAX", "ACP_WRITE_SEC", "CLI_CHILD_WAIT_SEC", "CLI_INTERRUPT_SEC", "JSON_DEPTH_MAX",
    "REMOTE_CONNECT_SEC",
]
SIGNALS = "SIGHUP SIGINT SIGQUIT SIGILL SIGTRAP SIGABRT SIGFPE SIGKILL SIGSEGV SIGPIPE SIGALRM SIGTERM"

# What an agent says piece by piece, and how many bytes of it a log may take.
PIECES = [
    ([], 10),
    (["", "abc", ""], 10),
    (["12345", "67890"], 10),
    (["12345", "678901", "later"], 10),
    (["\u6d3e\u6d3b", "\u6d3e\u6d3b"], 10),
    (["\U0001f600\U0001f600\U0001f600"], 10),
    (["a\ud83d", "\ude00b"], 100),
    (["a\ud83d", "b"], 100),
    (["a\ud83d", "\ud83d", "\ude00"], 100),
    (["\ud83d", "\ude00", "\ude00\ud83d"], 100),
    (["\ud83d"], 100),
    (["x" * 9, "\ud83d", "\ude00"], 10),
]


@functools.lru_cache(maxsize=1)
def compiled(source):
    """Some scripts load it for each vector anew, and nearly all of their time was for this."""
    return compile(source, "paihuo.py", "exec", dont_inherit=True)


def load(folder):
    """paihuo.py as a module of its own. It writes its key next to itself, so not here."""
    shutil.copy(os.path.join(ROOT, "paihuo.py"), folder)
    shutil.copy(os.path.join(ROOT, "paihuo_platform.py"), folder)
    path = os.path.join(folder, "paihuo.py")
    module = importlib.util.module_from_spec(importlib.util.spec_from_file_location("paihuo_for_vectors", path))
    namespace = vars(module)
    namespace["__file__"] = path
    if folder not in sys.path:
        sys.path.insert(0, folder)
    with open(path, "rb") as fh:
        exec(compiled(fh.read()), namespace)
    return module


def joined(parts):
    text = "".join(part if isinstance(part, str) else part[0] * part[1] for part in parts)
    # As it comes out of JSON: the two halves of a character are one.
    return json.loads(json.dumps(text))


def short(text):
    """The text, or of a long one what is enough to compare it."""
    if text is None or len(text) <= LONG:
        return text
    raw = text.encode("utf-16-le", "surrogatepass")
    return {"length": len(text), "sha256": hashlib.sha256(raw).hexdigest()}


def text_vector(mod, name, parts):
    text = joined(parts)
    lines = text.splitlines()
    starts = []
    for count in CUTS:
        with mock.patch.object(mod, "MAX_CHARS", count):
            starts.append(short(mod.clip(text)))
    return {
        "name": name,
        "parts": parts,
        "length": len(text),
        "lines": len(lines),
        "joined": short("\n".join(lines)),
        "strip": short(text.strip()),
        "result": short(mod.extract_result_from_text(text)),
        "one_line": short(mod.one_line(text)),
        "conclusion": short(mod.normalize_result_line(text)),
        "clean": short(mod.clean_text(text)),
        "repr": short(repr(text)),
        "starts": starts,
        "ends": [short(text[-count:] if count else "") for count in CUTS],
    }


def log_text(mod, raw):
    with open(mod.acp_log_path("cli-vector"), "wb") as fh:
        fh.write(raw)
    return mod.read_acp_log("cli-vector")


def written(mod, pieces, most):
    """The log of a turn in which an agent says this."""
    with open(mod.acp_log_path("acp-vector"), "wb"):
        pass
    client = mod.AcpClient("acp-vector", {"permission": "work"}, "/")
    with mock.patch.object(mod, "ACP_TURN_MAX", most):
        for piece in filter(None, pieces):
            client._append_turn_text(piece, None)
        client._turn_fields({})  # The end of the turn: half a character stays alone.
    with open(mod.acp_log_path("acp-vector"), "rb") as fh:
        return fh.read().decode("utf-8")


def json_vector(mod, given):
    parts = [given] if isinstance(given, str) else given
    text = joined(parts)
    value = mod.parse_json(text, strict=True)
    dump = None if value is None else short(mod.json_bytes(value).decode("utf-8"))
    return {"parts": parts, "dump": dump}


def registry_text(mod, text):
    mod.save_registry(json.loads(text))
    with open(mod.REGISTRY_PATH, encoding="utf-8") as fh:
        return fh.read()


def spent(mod, seconds):
    with mock.patch.object(mod.time, "monotonic", lambda: seconds):
        return mod.time_spent(0)


def forced_after(mod):
    """The seconds between SIGTERM and SIGKILL to a group that does not listen."""
    now = [0.0]
    sent = {}
    clock = types.SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds)
    )
    system = types.SimpleNamespace(killpg=lambda _pid, number: sent.setdefault(number, now[0]))
    deaf = types.SimpleNamespace(pid=0, poll=lambda: None, wait=lambda timeout: None)
    with mock.patch.object(mod, "time", clock), mock.patch.object(mod, "os", system):
        mod.kill_process_group(deaf)
    return round(sent[signal.SIGKILL] - sent[signal.SIGTERM], 1)


def limits(mod):
    found = {name: getattr(mod, name) for name in LIMITS}
    return dict(found, forced_after_sec=forced_after(mod))


def vectors(mod):
    mod.ensure_logs_dir()
    coded = {name: base64.b64encode(raw).decode() for name, raw in BYTES.items()}
    return {
        "cuts": CUTS,
        "limits": limits(mod),
        "texts": [text_vector(mod, name, parts) for name, parts in TEXTS.items()],
        "bytes": [
            {"name": name, "base64": coded[name], "text": log_text(mod, raw)}
            for name, raw in BYTES.items()
        ],
        "logs": [
            {"pieces": pieces, "most": most, "text": written(mod, pieces, most)}
            for pieces, most in PIECES
        ],
        "json": [json_vector(mod, text) for text in JSONS],
        "registries": [{"text": t, "file": registry_text(mod, t)} for t in REGISTRIES],
        "created": [{"value": value, "seconds": mod.created_sec(value)} for value in STAMPS],
        "moments": [{"stamp": at, "seconds": mod.begun({"at": at})} for at in MOMENTS],
        "spent": [{"seconds": value, "said": spent(mod, value)} for value in SECONDS],
        "sids": [{"sid": sid, "local": bool(mod.LOCAL_SID.fullmatch(sid))} for sid in SIDS],
        "signals": {name: -getattr(signal, name) for name in SIGNALS.split()},
    }


def main():
    with tempfile.TemporaryDirectory(prefix="paihuo-vectors-") as folder:
        found = vectors(load(folder))
    sys.stdout.write(json.dumps(found, indent=1) + "\n")


if __name__ == "__main__":
    main()
