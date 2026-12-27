"""Prints what paihuo.py makes of plugins: their manifests, plugins.json, the files that they hand back, and --check-plugin.

The modules in ts/src/core have to do the same: ts/test/plugins.test.ts and others compare.
After a change to one of these functions in paihuo.py, write the file again:

    python3 ts/test/plugin_vectors.py > ts/test/plugin_vectors.json
"""

import contextlib
import io
import json
import os
import re
import sys
from unittest import mock
from urllib.parse import quote

from core_vectors import HOME, installation, write
from vectors import FAMILY

LIMITS = ("ACP_TURN_HARD_SEC", "FILES_CHARS_MAX", "FILES_MAX", "PLUGIN_API", "TARGET_TIMEOUT_MAX_SEC")
WORDS = ("PLUGIN_ENV", "PLUGIN_FIELDS", "PLUGIN_OPTIONS", "PLUGIN_RESERVED")
GOOD = {"api": 1, "name": "echo", "version": "0.1.0", "cmd": "python3", "args": ["echo.py"], "targets": ["plain", "loud"]}
MISSING = object()
LONG = "x" * 65
# (field, values that may be in it, good or bad)
FIELDS = (
    ("api", (MISSING, None, "1", 1, 1.0, True, 0, 2, -1, [1], {"a": 1}, 12345678901234567890, "\u6d3e" * 70, "\ud83d", False)),
    ("name", (MISSING, None, "", 5, "Echo", "1echo", "e_cho", "e" * 32, "e" * 33, "\u00e9", "echo\n", " echo", "e-1", ["echo"], "acp", "island", "paihuo", "o\"ther")),
    ("version", (MISSING, None, "", "  ", 1, "1\n2", "v" * 40, "v" * 41, "\U0001f600" * 40, "1\u00a02", "1 2", "a\u200bb", "\u6d3e\u6d3b", "\u0378", "\ue000", "a\x7f", [])),
    ("about", (5, ["x"], {}, None, "", "\u6d3e\nmore", False)),
    ("cmd", (MISSING, None, "", " ", 5, ["python3"], "a\0b", " ./run.sh ", "~/bin/x", "@a/b", "/bin/x", "\u3000", "run.py")),
    ("args", ("x", 5, None, [], [5], [None], {"a": "b"}, ["a\0b"], ["run.py", "./a", "b/c", "~/d", "/e", "-u", " word ", "@x/y", "--c=./x.json", "", "http://x/y", ".", ".."])),
    ("targets", (MISSING, None, [], "plain", {"plain": 1}, [5], [""], ["a b"], ["a/b"], ["a:b"], [".a"], ["-a"], ["a\n"], [LONG], [LONG[1:]], ["plain", "plain"], ["A.b_c-9"], ["a", "b", 5], [["a"], ["a"]])),
    ("accepts", ("model", [5], ["run"], ["model", "text"], {"model": True}, None, [], ["effort", "model", "folder"], ["model", "model"], [["model"]])),
    ("multi_turn", (1, 0, "false", [], None, True, False)),
    ("concurrent", (0, -1, 1.0, True, "1", [1], None, 1, 99, 12345678901234567890)),
    ("env", ("A", [5], [""], ["A B"], ["A=1"], ["1A"], {"A": "1"}, None, [], ["_x1", "A", "A"], ["A\n"], ["\u00c9"])),
    ("files", (1, 0, "true", "", [], {}, None, True, False)),
    ("homepage", ("https://example.com/", {"a": [1]})),
)
# plugin.json as a text. None stands for a folder, "link" for a link into nowhere.
TEXTS = ["", " ", "{", "[]", '"echo"', "null", "5", "{}", "[" * 1200, "\ufeff{}", '{"api": %s}' % ("1" * 5000), '{"api": 1,}', '{"api": 1, "api": 2}']
INSTALLED = {
    "echo": GOOD,
    "more": dict(GOOD, name="more", cmd="./run.sh", args=["a.py", "-u"], accepts=["model"], multi_turn=False, concurrent=2, env=["A"], files=True, about="x"),
    "bad": dict(GOOD, name="other", api=2, targets=[]),
}
WORK = {"permission": "work"}
LISTS = [
    "", "nul", "{", "{}", '"x"', "5", "null", "[]", "[" * 1200, "[5, null, {}, [], \"echo\"]", '[{"name": 5}, {"name": " "}]',
    [dict(WORK, name="echo")], [dict(WORK, name=" echo ", timeout=60, note="mine")], [dict(permission="readonly", name="more"), dict(WORK, name="echo")],
    [dict(WORK, name="bad"), dict(WORK, name="gone"), dict(WORK, name="echo")], [dict(WORK, name="echo"), dict(WORK, name="more"), dict(permission="readonly", name="echo")],
    [dict(WORK, name="echo")] * 3, [{}, dict(WORK, name="echo"), 5], [{"name": "Echo"}], [dict(WORK, name=name) for name in ("../echo", "/echo", "echo/..", "..", "Echo", "e" * 33, "\u6d3e")],
] + [
    [dict(name="echo", **({} if value is MISSING else {"permission": value}))] for value in (MISSING, None, "", "all", True, "readonly", ["work"])
] + [[dict(WORK, name="echo", timeout=value)] for value in (None, 1, 86400, 0, -1, 86401, 1.5, "60", True, [60], 12345678901234567890)]

# What there is in the folder of a session, and next to it.
MADE = ["a b.png", "sub/c.txt", "\u00fc.txt", "\u62a5\u544a\u3000\u7ec8.pdf", "9.41\u202fAM.png", FAMILY + ".png", "100%25.png", "a#b?.png", "\ufffd.png", "a\nb.png", "a\x7fb.png", "a\u2028b.png", "../outside.txt", "../near/x"]
LINKS = {
    "to-file": "a b.png", "to-folder": "sub", "to-outside": "../outside.txt", "to-bad-name": "a\nb.png", "to-nowhere": "nothing", "to-itself": "to-itself",
    "to-parent": "..", "bad\nlink": "a b.png", "to-folder-outside": "../near",
}
URIS = [
    "file://$F/a%20b.png", "file://localhost$F/sub/c.txt", "file://$F/%C3%BC.txt", "file://$F/\u00fc.txt", "file://$F/%c3%bc.txt", "file://$F/sub/../a%20b.png", "file://$F//sub/./c.txt",
    "file://$F/a b.png", "FILE://$F/sub/c.txt", "file://LOCALHOST$F/sub/c.txt", "file:$F/sub/c.txt", "file:/$F/sub/c.txt", "file:///$F/sub/c.txt", "file:///$F//sub/c.txt",
    "file://$F/100%2525.png", "file://$F/100%25.png", "file://$F/a%23b%3F.png", "file://$F/a#b?.png", "file://$F/%EF%BF%BD.png", "file://$F/%ff.png", "file://$F/%ff\ufffd.png",
    "file://$F/a%0ab.png", "file://$F/a%7fb.png", "file://$F/a%E2%80%A8b.png", "file://$F/a\u2028b.png", "file://$F/a\nb.png", "file://$F/su\tb/c.t\r\nxt", "file://$F/%zz", "file://$F/%",
    "file://$F/to-file", "file://$F/to-folder/c.txt", "file://$F/to-outside", "file://$F/to-bad-name", "file://$F/to-nowhere", "file://$F/to-itself", "file://$F/bad%0alink",
    "file://$F/to-parent/outside.txt", "file://$F/to-folder-outside/x", "file://$F/to-folder-outside/../$N/a%20b.png", "file://$F/../outside.txt", "file://$F/../$N/a%20b.png",
    "file://$F", "file://$F/", "file://$F/sub", "file://$F/sub/", "file://$F/sub/c.txt/", "file://$F/sub/c.txt/.", "file://$F/none.png", "file://$F/fifo", "file://$F/a%20b.png/x",
    "http://localhost$F/a%20b.png", "file://elsewhere$F/a%20b.png", "file://localhost:80$F/a%20b.png", "file://me@localhost$F/a%20b.png", "file://127.0.0.1$F/a%20b.png", "$F/a%20b.png",
    "file:a%20b.png", "file:", "file://", "file://localhost", "file:///", "file://[", "file://[]$F/a%20b.png", "file://$F/a%20b.png?x", "file://$F/a%20b.png?", "file://$F/a%20b.png#x", "file://$F/a%20b.png#",
    "file://$F/a%20b.png?#", "file://$F/a%20b.png;x", "file://$F/a%20b.png%00", "file://$F/\udcff.png", "file://$F/\ud800", "file://$F/" + "./" * 2500 + "a%20b.png", "file://$F/" + quote("\u6d3e" * 90),
    "", None, 7, {}, [], ["file://$F/a%20b.png"], True, MISSING, "file", "://$F/a%20b.png", "file ://$F/a%20b.png", "file%3A//$F/a%20b.png",
]
VARIABLES = "PATH HOME USER LOGNAME SHELL LANG LC_ALL LC_TIME LC_ LCX TMPDIR TZ DISPLAY WAYLAND_DISPLAY XAUTHORITY XDG_RUNTIME_DIR".split()
VARIABLES += "DBUS_SESSION_BUS_ADDRESS ECHO_TOKEN OTHER_TOKEN SSH_AUTH_SOCK BOX_KEY HERMES_KEY PAIHUO_PORT PAIHUO_FOLDERS PWD SHLVL HTTPS_PROXY path".split()
DECLARED = [[], ["ECHO_TOKEN", "NOT_SET", "ECHO_TOKEN"], ["ECHO_TOKEN", "BOX_KEY", "HERMES_KEY", "PAIHUO_PORT", "PAIHUO_FOLDERS", "HTTPS_PROXY"]]

# Values of variables, and what a check says that has them in it.
SECRETS = [
    (["s3cret-token"], ["a s3cret-token b s3cret-token", "s3cret", '{"x": "s3cret-token"}']),
    (["abc", ""], ["abc"]), (["alice", "alice:s3cret"], ["alice:s3cret and alice", "ALICE"]), (["--- begin ---\nline-one\r\nabc\nline-two"], ["line-one", "line-two\nabc", "--- begin ---\nline-one\r\nabc\nline-two"]),
    (['p\u00e4"qu\\ote'], ['p\u00e4"qu\\ote', '"p\\u00e4\\"qu\\\\ote"', '"p\u00e4\\"qu\\\\ote"']), (["\U0001f600\U0001f600"], ["x\U0001f600\U0001f600", "\U0001f600" * 5]), (["aaaa"], ["a" * 11]),
    (["tab\there", "\u6d3e\u6d3b\u6d3e\u6d3b"], ["tab\there tab\\there", "\u6d3e\u6d3b\u6d3e\u6d3b \\u6d3e\\u6d3b\\u6d3e\\u6d3b"]), (["[token]"], ["a [token]"]),
]
SAID = [("ok", "x"), ("FAIL", ""), ("note", "one\ntwo\r\nthree\u2028four\n"), ("text", "\n"), ("text", "a\n\nb"), ("text", "x" * 6001), ("text", "a\ud83d")]
# As after `python3 paihuo.py`. Not among them: what the versions of Python answer in different ways, such as "-5x".
LINES = [
    ["--check-plugin"], ["--check-plugin", "x"], ["--check-plugin=x"], ["--check-plugin="], ["--check-plugin", ""], ["--check-plugin", "-"], ["--check-plugin", "x", "--target", "a", "--prompt", "b c"],
    ["--prompt=a=b", "--check-plugin", "x", "--target="], ["--check-plugin", "x", "--prompt"], ["--check-plugin", "x", "--promt", "y"], ["--check-plugin", "x", "--promt=y"], ["--check-plugin", "x", "more"],
    ["more", "--check-plugin", "x"], ["--check-plugin", "x", "y", "z", "--foo"], ["--check-plugin", "x", "--foo", "y"], ["--check-plugin", "x", "-x"], ["--check-plugin", "x", "-5"], ["--check-plugin", "x", "a b"],
    ["--check-plugin", "x", "--prompt", "-5"], ["--check-plugin", "x", "--prompt", "-.5"], ["--check-plugin", "x", "--prompt", "-5.5"], ["--check-plugin", "x", "--prompt", "- a"], ["--check-plugin", "x", "--prompt", "-a b"],
    ["--check-plugin", "x", "--prompt", "--target b"], ["--check-plugin", "x", "--prompt", "--target=b c"], ["--check-plugin", "x", "--prompt", "--promt=b c"], ["--check-plugin", "x", "--prompt", "--promt"],
    ["--check-plugin", "x", "--prompt", ""], ["--check-plugin", "x", "--prompt", " -x"], ["--check-plugin", "x", "--prompt", "a", "--prompt", "b"], ["--check-plugin", "x", "--check-plugin", "y"],
    ["--check-plugin", "--", "-x"], ["--check-plugin", "x", "--", "y"], ["--check-plugin", "x", "--prompt", "--", "y"], ["--check-plugin", "x", "--"], ["--", "--check-plugin", "x"], ["--check-plugin", "x", "--", "--help"],
    ["--check-plugin", "x", "--help"], ["--check-plugin", "x", "-h", "--foo"], ["--check-plugin", "x", "--foo", "--help"], ["--check-plugin", "-h"], ["--check-plugin", "x", "--help=1"], ["--check-plugin", "x", "-h=1"],
    ["--target", "a", "--prompt", "--check-plugin"], ["--check-plugin", "x", "--prompt", "--help"], ["--check-plugin", "\u6d3e", "--prompt", "\U0001f600"],
]


def with_field(field, value):
    fields = dict(GOOD, **{field: value})
    return {name: value for name, value in fields.items() if value is not MISSING}


def told(problems):
    """Without what Python says of a text that is no JSON."""
    return [re.sub(r"(is not valid JSON): .*", r"\1", problem, flags=re.S) for problem in problems]


def manifest_vectors(mod, folder):
    rows = [json.dumps(with_field(field, value)) for field, values in FIELDS for value in values]
    rows += [json.dumps({}), json.dumps({"api": 7, "name": "x", "cmd": "", "targets": [], "env": [5]})] + TEXTS
    place, found = os.path.join(folder, "plugins", "echo"), []
    os.makedirs(place)
    for text in rows:
        write(os.path.join(place, "plugin.json"), text)
        data, problems = mod.read_manifest(place, "plugins/echo", "echo")
        free = mod.read_manifest(place, place)[1]  # Elsewhere it may have any name.
        config = None if problems else mod.plugin_config(data, place, "work", 7)
        config = config and json.dumps(config, ensure_ascii=False).replace(folder, "{folder}")
        found.append({"text": text, "problems": told(problems), "elsewhere": len(free), "config": config})
    return found


def list_vector(mod, folder, given):
    """What becomes of plugins.json. The second look says nothing new."""
    text = given if isinstance(given, str) else json.dumps(given)
    write(mod.PLUGINS_PATH, text)
    with contextlib.redirect_stderr(io.StringIO()) as said:
        mod.PLUGINS_PROBLEM = None
        mod.load_plugins()
        plugins = mod.load_plugins()
    states = [[plugin["name"], plugin.get("problem", "ok")] for plugin in plugins]
    limits = [[plugin["permission"], plugin["timeout"]] for plugin in plugins if "problem" not in plugin]
    ids = [row["id"] for row in mod.plugin_target_rows()]
    return {"text": text, "states": states, "limits": limits, "ids": ids, "said": told(said.getvalue().splitlines())}


def lists(mod, folder):
    for name, manifest in INSTALLED.items():
        os.makedirs(os.path.join(folder, "plugins", name), exist_ok=True)
        write(os.path.join(folder, "plugins", name, "plugin.json"), json.dumps(manifest))
    return [list_vector(mod, folder, given) for given in LISTS]


def file_vectors(mod, folder):
    """Which addresses stand for a file in the folder of a session."""
    folder = os.path.realpath(folder)
    here = os.path.join(folder, "logs", "files", "acp-1")
    for name in MADE:
        path = os.path.join(here, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write(path, "")
    for name, to in LINKS.items():
        os.symlink(to, os.path.join(here, name))
    os.mkfifo(os.path.join(here, "fifo"))
    rows = []
    for uri in URIS:
        content = {"type": "resource_link", "name": "x"}
        if uri is not MISSING:
            content["uri"] = uri.replace("$F", here).replace("$N", "acp-1") if isinstance(uri, str) else uri
        found = mod.handed_file(content, here)
        text = json.dumps(content).replace(here, "$F")
        rows.append({"content": text, "path": found and found.replace(here, "$F")})
    return {"made": MADE, "links": LINKS, "rows": rows}


def variable_vectors(mod, folder):
    remote = {"name": "x", "url": "http://127.0.0.1:1/"}
    write(mod.A2A_TARGETS_PATH, json.dumps([dict(remote, token_env="HERMES_KEY")]))
    write(mod.NODES_PATH, json.dumps([dict(remote, token_env="BOX_KEY")]))
    with mock.patch.dict(os.environ, {name: "of " + name for name in VARIABLES}, clear=True):
        return {"all": sorted(VARIABLES), "given": [[names, sorted(mod.plugin_env(names))] for names in DECLARED]}


def secret_vector(mod, values, texts):
    report = mod.CheckReport()
    names = ["V%d" % number for number in range(len(values))]
    with mock.patch.dict(os.environ, dict(zip(names, values))):
        report.hide(names + ["NOT_SET"])
    return {"values": values, "texts": [[text, report.without_secrets(text)] for text in texts]}


def said_vector(mod, mark, text):
    report = mod.CheckReport()
    with contextlib.redirect_stdout(io.StringIO()) as out:
        report.say(mark, text)
    return {"mark": mark, "text": text, "said": out.getvalue(), "failures": report.failures}


def line_vector(mod, words):
    """What a command line asks for, or with what words it is refused."""
    asked, out = [], io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    nothing = mock.patch.multiple(mod.signal, signal=mock.DEFAULT, pthread_sigmask=mock.DEFAULT)
    width = mock.patch.dict(os.environ, COLUMNS="80", NO_COLOR="1")
    with nothing, width, mock.patch.object(sys, "stdout", out), mock.patch.object(mod, "check_plugin", lambda *given: asked.append(given) or 0):
        try:
            mod.check_plugin_command(words)
            return {"words": words, "asked": asked[0]}
        except SystemExit as exc:
            out.flush()
            shown = out.buffer.getvalue().decode("utf-8").replace("optional arguments:", "options:")  # Before 3.10.
            return {"words": words, "code": exc.code or 0, "shown": shown} if not exc.code else {"words": words, "refusal": exc.code}


def main():
    with mock.patch.dict(os.environ, HOME=HOME), installation() as (mod, folder, _said):
        found = {
            "limits": {name: getattr(mod, name) for name in LIMITS},
            "words": {name: getattr(mod, name) for name in WORDS},
            "manifests": manifest_vectors(mod, folder),
            "installed": INSTALLED,
            "lists": lists(mod, folder),
            "files": file_vectors(mod, folder),
            "variables": variable_vectors(mod, folder),
            "secrets": [secret_vector(mod, *row) for row in SECRETS],
            "said": [said_vector(mod, *row) for row in SAID],
            "lines": [line_vector(mod, words) for words in LINES],
        }
    sys.stdout.write(json.dumps(found, indent=1) + "\n")


if __name__ == "__main__":
    main()
