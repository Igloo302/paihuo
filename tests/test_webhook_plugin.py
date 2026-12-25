"""examples/webhook: a task for a service that has nothing but a web address.

The services are stand-ins on this computer. Nothing here goes out to the network.
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from tests.harness import MISSING, ROOT, PluginCase, free_port

EXAMPLE = os.path.join(ROOT, "examples", "webhook")
TOKEN = "tok-5+Zx/9&q="
PATH = "/hook/3f9a-Kd82/run"
QUERY = "key=Zz9%2Fyy81&v=2"
SECRETS = (TOKEN, PATH, QUERY, "3f9a-Kd82", "Zz9%2Fyy81", "Zz9/yy81")
AGAIN = "The service may be at work already: look there before you hand the task out again."
NOTHING = "Nothing was sent."
JSON = {"Content-Type": "application/json"}
UNKNOWN = "unknown webhook target"  # Said by paihuo itself; the README explains it.


def load_program():
    path = os.path.join(EXAMPLE, "webhook.py")
    spec = importlib.util.spec_from_file_location("webhook_plugin", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Service(object):
    """Notes every request and gives the same answer to each of them."""

    def __init__(self):
        self.requests = []  # (method, path, headers, body)
        self.answer(200, {"answer": "done"})
        self.go = threading.Event()  # What a slow answer waits for.
        self.go.set()
        self.hung_up = threading.Event()  # The client has left before the answer.
        service = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def handle_any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                service.requests.append((self.command, self.path, self.headers, body))
                try:
                    service.reply(self)
                except OSError:
                    service.hung_up.set()
                self.close_connection = True

            do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = handle_any

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.origin = "http://127.0.0.1:%d" % self.port
        self.url = "%s%s?%s" % (self.origin, PATH, QUERY)
        thread = threading.Thread(target=self.httpd.serve_forever, args=(0.05,))
        thread.daemon = True
        thread.start()

    def close(self):
        self.go.set()
        self.httpd.shutdown()
        self.httpd.server_close()

    def answer(self, status, body=b"", **headers):
        """A dictionary or a list goes out as JSON, a text as it is."""
        if isinstance(body, (dict, list)):
            body, headers = json.dumps(body), dict(JSON, **headers)
        raw = body if isinstance(body, bytes) else body.encode("utf-8")
        headers = dict({"Content-Length": str(len(raw))}, **headers)

        def reply(handler):
            while not self.go.wait(0.02):
                handler.connection.settimeout(0.001)
                try:
                    if not handler.connection.recv(1):
                        raise OSError("the client has left")
                except socket.timeout:
                    pass
            handler.send_response(status)
            for name, value in headers.items():
                handler.send_header(name.replace("_", "-"), value)
            handler.end_headers()
            handler.wfile.write(raw)

        self.reply = reply

    def bodies(self):
        return [json.loads(body.decode("utf-8")) for _m, _p, _h, body in self.requests]


class WebhookCase(PluginCase):
    """The plugin, copied and enabled as the README says, in a home of its own."""

    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.dir, "home")
        self.config = os.path.join(self.home, ".config", "paihuo-webhook")
        os.makedirs(self.config)
        env = mock.patch.dict(os.environ, {"HOME": self.home})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("WEBHOOK_TARGETS", None)
        self.plugin = os.path.join(self.dir, "plugins", "webhook")
        shutil.copytree(EXAMPLE, self.plugin)
        self.program = os.path.join(self.plugin, "webhook.py")
        self.enable("webhook")
        self.service = Service()
        self.addCleanup(self.service.close)

    def private(self, name, text, mode=0o600):
        path = os.path.join(self.config, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, mode)
        return path

    def entry(self, **fields):
        entry = {
            "id": "svc",
            "url_file": "~/.config/paihuo-webhook/svc.url",
            "token_file": "~/.config/paihuo-webhook/svc.token",
            "body_template": {"text": "{{prompt}}"},
            "response_path": "answer",
        }
        entry.update(fields)
        return {key: value for key, value in entry.items() if value is not MISSING}

    def settings(self, *entries):
        self.private("svc.url", self.service.url + "\n")
        self.private("svc.token", TOKEN + "\n")
        self.private("targets.json", json.dumps({"targets": entries}))

    def command(self, *args, env=None, stdin=subprocess.DEVNULL):
        """Returns (exit code, stdout, stderr). No secret is ever in them."""
        done = subprocess.run(
            [sys.executable, self.program] + list(args),
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(os.environ, **(env or {})),
            cwd=self.dir,
            timeout=60,
        )
        out, err = done.stdout.decode("utf-8"), done.stderr.decode("utf-8")
        self.no_secret_in(out + err)
        self.assertNotIn("Traceback", err)
        return done.returncode, out, err

    def no_secret_in(self, text):
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def apply(self, *entries):
        """Write the settings and run apply, which has to like them."""
        self.settings(*entries)
        code, out, err = self.command("apply")
        self.assertEqual((code, err), (0, ""), out)
        return out

    def manifest(self):
        with open(os.path.join(self.plugin, "plugin.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def attempt(self, **fields):
        """`try` with one target; returns (exit code, what it said)."""
        self.settings(self.entry(**fields))
        code, out, err = self.command("try", "svc", "hello")
        return code, out if code == 0 else err

    def says(self, wanted, **fields):
        """`try` works out and gives this answer."""
        self.assertEqual(self.attempt(**fields), (0, wanted), fields)

    def fails(self, *words, **fields):
        """`try` fails with these words, after a single request."""
        before = len(self.service.requests)
        code, said = self.attempt(**fields)
        self.assertEqual(code, 1, said)
        for word in words + (AGAIN,):
            self.assertIn(word, said)
        self.assertNotIn(NOTHING, said)
        self.assertEqual(len(self.service.requests), before + 1)
        return said

    def run_task(self, **extra):
        """(activity, conclusion or None, the whole text) of a task that is over."""
        sid = self.start("webhook:svc", **extra)
        return self.ended(sid)

    def ended(self, sid):
        activity = self.wait(sid, 30)
        found = self.result(sid)
        text = self.show(sid)["markdown"]
        return activity, found["result"] if found["found"] else None, text


class SettingsTest(WebhookCase):
    """apply and list, and what they refuse."""

    def refused(self, *entries):
        """apply fails and changes nothing; returns what is to be fixed."""
        before = self.manifest()
        self.settings(*entries)
        code, out, err = self.command("apply")
        self.assertEqual((code, err), (1, ""), out)
        self.assertEqual(self.manifest(), before)
        rows = out.splitlines()
        found = [row[6:] for row in rows if row.startswith("FAIL")]
        self.assertIn("plugin.json was not changed: %d to fix" % len(found), out)
        return found

    def test_the_manifest_as_it_is_shipped(self):
        manifest = self.manifest()
        self.assertEqual(self.mod.manifest_problems(manifest, "webhook"), [])
        self.assertEqual(manifest["targets"], ["run-apply-first"])
        self.assertEqual(manifest["env"], ["WEBHOOK_TARGETS"])
        self.assertIs(manifest["multi_turn"], False)
        self.assertNotIn("tier", manifest)
        self.assertNotIn("accepts", manifest)

    def test_apply_changes_only_the_names(self):
        path = os.path.join(self.plugin, "plugin.json")
        before = dict(self.manifest(), later="kept", about="\u732b")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(before, fh)
        os.chmod(path, 0o640)
        files = sorted(os.listdir(self.plugin))
        far = self.entry(id="far.2", url_file=MISSING, url_env="FAR_URL")
        out = self.apply(self.entry(token_file=MISSING, token_env="SVC_TOKEN"), far)
        after = self.manifest()
        self.assertEqual(list(after), list(before))
        wanted = dict(before, targets=["svc", "far.2"])
        wanted["env"] = ["WEBHOOK_TARGETS", "FAR_URL", "SVC_TOKEN"]
        self.assertEqual(after, wanted)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)
        self.assertEqual(sorted(os.listdir(self.plugin)), files)
        self.assertEqual(self.mod.manifest_problems(after, "webhook"), [])
        self.assertIn("/plugins/webhook/plugin.json now has these targets: svc, far.2", out)
        self.assertRegex(out, "note  .*where paihuo is started")
        self.assertIn("nothing to change", self.command("apply")[1])
        self.assertEqual(self.states(), {"webhook": "ok"})
        self.assertIn("webhook:far.2", self.ids())
        self.apply(self.entry())
        self.assertEqual(self.manifest()["env"], ["WEBHOOK_TARGETS"])

    @unittest.skipIf(os.geteuid() == 0, "root can write everywhere")
    def test_a_manifest_that_cannot_be_written(self):
        self.settings(self.entry())
        os.chmod(self.plugin, 0o500)
        self.addCleanup(os.chmod, self.plugin, 0o700)
        code, out, _err = self.command("apply")
        self.assertEqual(code, 1)
        self.assertIn("FAIL  plugin.json cannot be written: Permission denied", out)

    def test_a_manifest_that_cannot_be_replaced(self):
        program, before = load_program(), sorted(os.listdir(self.plugin))
        program.MANIFEST = os.path.join(self.plugin, "plugin.json")
        fault = mock.Mock(side_effect=OSError(5, "no luck"))
        with mock.patch.object(program.os, "replace", fault):
            with self.assertRaisesRegex(program.Problem, "cannot be written: no luck"):
                program.write_manifest({})
        self.assertEqual(sorted(os.listdir(self.plugin)), before)

    def test_all_problems_come_at_once_with_the_id(self):
        found = self.refused(
            self.entry(id="one", respons_path="x", method="GET"),
            self.entry(id="two", timeout_sec=541),
            self.entry(id="two"),
            self.entry(id="no good"),
            7,
        )
        starts = [row.split(": ")[0] for row in found]
        self.assertEqual(starts, ["one", "one", "two", "two", "target 4", "target 5"])
        self.assertIn('"respons_path"', found[0])
        self.assertIn('"response_path"', found[0])
        self.assertIn("the same id", found[3])

    def test_every_field(self):
        wrong = (
            ("url_file", MISSING, "url, url_file or url_env"),
            ("url", "https://example.com/x", "only one of"),
            ("url_file", "", "url_file must be"),
            ("url_file", 5, "url_file must be"),
            ("token_env", "SVC", "only one of"),
            ("description", "x" * 401, "400"),
            ("description", ["x"], "description must be"),
            ("method", "post", "POST, PUT or PATCH"),
            ("mode", "async", "sync or fire_and_forget"),
            ("timeout_sec", 0, "1 to 540"),
            ("timeout_sec", 1.5, "1 to 540"),
            ("timeout_sec", True, "1 to 540"),
            ("auth_header", "X Key", "auth_header"),
            ("auth_header", "Host", "auth_header"),
            ("auth_scheme", "a\nb", "auth_scheme"),
            ("headers", ["x"], "headers must be"),
            ("headers", {"X-A": "1", "x-a": "2"}, "twice"),
            ("headers", {"AUTHORIZATION": "Bearer x"}, "is for a token"),
            ("headers", {"X-Api-Key": "x"}, "is for a token"),
            ("headers", {"X-A": "a\r\nHost: b"}, "X-A"),
            ("headers", {"X-A": "\u732b"}, "X-A"),
            ("headers", {"X-A": 5}, "X-A"),
            ("headers", {"X A": "5"}, "X A"),
            ("headers", {"X-A": "{{sid}}"}, "only in body_template"),
            ("headers", {"content-length": "5"}, "content-length"),
            ("headers", {"Transfer-Encoding": "chunked"}, "Transfer-Encoding"),
            ("headers", {"Connection": "close"}, "Connection"),
            ("headers", {"Host": "x"}, "Host"),
            ("headers", {"Cookie": "x"}, "Cookie"),
            ("body_template", MISSING, "body_template is missing"),
            ("body_template", {"a": ["{{promt}}"]}, "{{promt}}"),
            ("body_template", {"a": "{{ prompt }}"}, "{{ prompt }}"),
            ("body_template", {"a": "{{pro{{prompt}}mpt}}"}, "only {{prompt}} and {{sid}}"),
            ("body_template", {"{{prompt}}": 1}, "only in values"),
            ("ok", [1], "ok must be"),
            ("ok", {"a..b": 1}, "ok must be"),
            ("ok", {"a": {"b": 1}}, "ok must be"),
            ("response_path", "a..b", "response_path must be"),
            ("response_path", 0, "response_path must be"),
            ("extract", "first-line", "last-line"),
            ("mode", "fire_and_forget", "response_path"),
        )
        for name, value, words in wrong:
            with self.subTest(name, value=value):
                found = self.refused(self.entry(**{name: value}))
                self.assertEqual(len(found), 1, found)
                self.assertIn(words, found[0])
        found = self.refused(self.entry(token_file=MISSING, auth_scheme=""))
        self.assertIn("token_file or token_env", found[0])
        found = self.refused(self.entry(auth_header="X-Trace", headers={"x-trace": "1"}))
        self.assertIn("auth_header", found[0])

    def test_a_token_in_the_place_of_a_name(self):
        """plugin.json has the names of the variables, and others can read it."""
        for name in ("pat_9f3kd82LmQz71xYw", "Zk81mPq7", "svc_token", "AB12CD34EF56GH78"):
            for field, other in (("token_env", "token_file"), ("url_env", "url_file")):
                with self.subTest(name, field=field):
                    entry = self.entry(**{other: MISSING, field: name})
                    [found] = self.refused(entry)
                    self.assertRegex(found, "%s is not set here, and .*%s$" % (field, other))
                    self.assertNotIn(name, found)
        self.settings(self.entry(token_file=MISSING, token_env="svc_token"))
        code, out, _err = self.command("apply", env={"svc_token": TOKEN})
        self.assertEqual(code, 0, out)
        self.assertEqual(self.manifest()["env"], ["WEBHOOK_TARGETS", "svc_token"])

    def test_unknown_names(self):
        for name, near in (("tokenfile", "token_file"), ("timeout", "timeout_sec")):
            [found] = self.refused(self.entry(**{name: "x"}))
            self.assertIn('the nearest known one is "%s"' % near, found)
        near = 'unknown name "target"; the nearest known one is "targets"'
        for entries in ([], [self.entry(method="GET")]):
            settings = {"targets": entries, "target": entries}
            self.private("targets.json", json.dumps(settings))
            code, out, _err = self.command("apply")
            self.assertEqual((code, near in out), (1, True), out)
            self.assertEqual("svc: method" in out, bool(entries), out)

    def test_a_list_that_is_missing(self):
        """The examples in the README are entries: somebody will write one as the whole file."""
        shown = 'FAIL  ~/.config/paihuo-webhook/targets.json must look like {"targets": [...]}'
        for data, rest in (
            (self.entry(), ""),
            ({}, ""),
            ({"target": []}, '; unknown name "target"; the nearest known one is "targets"'),
        ):
            self.private("targets.json", json.dumps(data))
            code, out, _err = self.command("apply")
            self.assertEqual((code, out), (1, shown + rest + "\n"))

    def test_left_out_is_the_same_as_null(self):
        self.apply(self.entry(url=None, token_env=None, extract=None, headers=None))

    def test_settings_that_cannot_be_read(self):
        path = os.path.join(self.config, "targets.json")
        shown = "~/.config/paihuo-webhook/targets.json"

        def said():
            code, out, err = self.command("apply")
            self.assertEqual((code, err), (1, ""), out)
            return out

        self.assertRegex(said(), re.escape(shown) + " is not there: .*webhook.py apply")
        self.private("targets.json", "{}", 0o644)
        self.assertIn(shown + " can be read by others", said())
        self.assertIn("chmod 600", said())
        for text in ("{", "[]", "{}", '{"targets": {}}', '{"targets": []}', "[" * 99999):
            self.private("targets.json", text)
            self.assertIn(shown, said())
        for number in ("NaN", "Infinity", "-Infinity", "1e999"):
            self.private("targets.json", '{"targets": [{"body_template": {"x": %s}}]}' % number)
            self.assertRegex(said(), re.escape(shown) + " is not valid JSON: .*NaN.*too large")
        os.remove(path)
        os.mkfifo(path, 0o600)
        self.assertIn(shown + " is not a file", said())

    def test_files_with_secrets(self):
        cases = (
            ("svc.token", "", 0o600, "token_file is empty"),
            ("svc.token", "\n" + TOKEN, 0o600, "token_file is empty"),
            ("svc.token", "Bearer " + TOKEN, 0o600, "characters that cannot be sent"),
            ("svc.token", TOKEN, 0o640, "token_file can be read by others"),
            ("svc.token", TOKEN, 0o604, "token_file can be read by others"),
            ("svc.url", self.service.url, 0o644, "url_file can be read by others"),
            ("svc.url", "", 0o600, "url_file is empty"),
            ("svc.url", "http://example.com/zq1", 0o600, "https"),
            ("svc.url", "http://127.0.0.1.example.com/zq1", 0o600, "https"),
            ("svc.url", "https://me:pw@example.com/zq1", 0o600, "the address"),
            ("svc.url", "https://example.com/zq1#y", 0o600, "the address"),
            ("svc.url", "https://example.com/zq1 b", 0o600, "the address"),
            ("svc.url", "https:///zq1", 0o600, "the address"),
            ("svc.url", "https://example.com:zq1/", 0o600, "the address"),
            ("svc.url", "ftp://example.com/zq1", 0o600, "the address"),
            ("svc.url", "https://\u4f8b\u5b50.com/zq1", 0o600, "ASCII"),
            ("svc.url", "https://example.com/zq1\u201d", 0o600, "ASCII"),
            ("svc.url", "https://example.com:99999/zq1", 0o600, "a port from 1 to 65535"),
        )
        self.settings(self.entry())
        for name, text, mode, words in cases:
            with self.subTest(name, text=text, mode=mode):
                self.settings(self.entry())
                self.private(name, text, mode)
                code, out, _err = self.command("apply")
                self.assertEqual(code, 1, out)
                self.assertIn("FAIL  svc: ", out)
                self.assertIn(words, out)
                self.no_secret_in(out.replace("zq1", TOKEN))
        self.settings(self.entry())
        os.remove(os.path.join(self.config, "svc.token"))
        self.assertIn("token_file cannot be read: No such file", self.command("apply")[1])

    def test_files_of_somebody_else(self):
        """Nobody can make such a file for a test, so somebody else asks."""
        program = load_program()
        self.settings(self.entry())
        with mock.patch.object(program.os, "geteuid", lambda: os.getuid() + 1):
            with self.assertRaisesRegex(program.Problem, "belongs to another user"):
                program.read_targets()

    def test_a_secret_in_the_wrong_field_is_not_shown(self):
        for fields in (
            {"token_file": TOKEN},
            {"token_file": MISSING, "token_env": TOKEN},
            {"url_file": MISSING, "url_env": self.service.url},
            {"url_file": self.service.url},
            {"token": TOKEN},
        ):
            with self.subTest(sorted(fields)):
                self.no_secret_in("".join(self.refused(self.entry(**fields))))
        [found] = self.refused(self.entry(token=TOKEN))
        self.assertIn("a token does not belong in the settings", found)

    def test_the_key_of_paihuo_stays_here(self):
        key = os.path.join(self.dir, "api-key.txt")
        link = os.path.join(self.config, "link")
        os.symlink(key, link)
        for path in (key, link):
            [found] = self.refused(self.entry(token_file=path))
            self.assertIn("the token is the key of this paihuo, which stays here", found)

    def test_variables_that_paihuo_keeps(self):
        for field, other in (("url_env", "url_file"), ("token_env", "token_file")):
            [found] = self.refused(self.entry(**{other: MISSING, field: "PAIHUO_X"}))
            self.assertRegex(found, "PAIHUO_.*never gives")

    def test_another_place_for_the_settings(self):
        self.apply(self.entry())
        path = self.private("other.json", json.dumps({"targets": [self.entry(id="b")]}))
        code, out, _err = self.command("apply", env={"WEBHOOK_TARGETS": path})
        self.assertEqual(code, 0, out)
        self.assertRegex(out, "note  WEBHOOK_TARGETS")
        self.assertEqual(self.manifest()["targets"], ["b"])
        self.assertEqual(self.command("apply", env={"WEBHOOK_TARGETS": "x.json"})[0], 1)
        with mock.patch.dict(os.environ, {"WEBHOOK_TARGETS": path}):
            self.assertEqual(self.wait(self.start("webhook:b")), "done")

    def test_a_template_without_the_task_is_allowed_with_a_note(self):
        out = self.apply(self.entry(body_template={"go": True}))
        self.assertRegex(out, "note  svc: .*{{prompt}}")

    def test_a_template_that_is_json_as_text(self):
        for template, noted in (
            ('{"text": "{{prompt}}"}', True),
            (' ["{{prompt}}"]', True),
            ("{{prompt}}", False),
            ("[{{sid}}] {{prompt}}", False),
            ({"text": '{"q": "{{prompt}}"}'}, False),
        ):
            out = self.apply(self.entry(body_template=template))
            self.assertEqual("note  svc: body_template is a text; write the object" in out, noted)

    def test_list(self):
        fire = self.entry(id="fire", mode="fire_and_forget", response_path=MISSING)
        self.settings(self.entry(description="\u67e5\u8d44\u6599\nfast"), fire)
        code, out, err = self.command("list")
        self.assertEqual((code, err), (0, ""))
        self.assertRegex(out, r"(?m)^svc +sync +http://127\.0\.0\.1$")
        self.assertIn("\n    \u67e5\u8d44\u6599 fast\n", out)
        self.assertRegex(out, r"(?m)^fire +fire_and_forget +http://127\.0\.0\.1$")
        self.assertIn("webhook.py apply", out)
        self.command("apply")
        self.assertNotIn("webhook.py apply", self.command("list")[1])
        os.remove(os.path.join(self.config, "svc.url"))
        code, out, _err = self.command("list")
        self.assertEqual(code, 1)
        self.assertRegex(out, "FAIL  svc: url_file cannot be read")

    def test_list_says_that_an_address_is_in_a_variable(self):
        self.settings(self.entry(url_file=MISSING, url_env="SVC_URL"))
        code, out, _err = self.command("list")
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"(?m)^svc +sync +.*not set here")
        out = self.command("list", env={"SVC_URL": self.service.url})[1]
        self.assertRegex(out, r"(?m)^svc +sync +http://127\.0\.0\.1$")

    def test_wrong_usage(self):
        self.settings(self.entry())
        for args in (["x"], ["apply", "x"], ["try"], ["try", "svc"], ["list", "-v"]):
            code, out, err = self.command(*args)
            self.assertEqual((code, out), (2, ""), args)
            self.assertIn("webhook.py try <target>", err)
        code, out, err = self.command("--help")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("webhook.py apply", out)
        main, terminal = os.openpty()
        self.addCleanup(os.close, main)
        self.addCleanup(os.close, terminal)
        self.assertEqual(self.command(stdin=terminal)[0], 2)
        self.assertEqual(self.service.requests, [])


class AnswerTest(WebhookCase):
    """What becomes of an answer, seen with `try`."""

    def test_the_text_at_the_path(self):
        answer = {
            "answer": "a\n\u732b \U0001f408  b\n",
            "data": {"list": [{"text": "second"}], "7": "seven"},
            "number": 12.5,
            "long": 10**400,
            "zero": 0,
            "no": False,
            "nested": json.dumps({"output": "in a text", "code": 0}),
        }
        self.service.answer(200, answer)
        self.says("a\n\u732b \U0001f408  b\n")
        for path, wanted in (
            ("data.list.0.text", "second"),
            ("data.7", "seven"),
            ("number", "12.5"),
            ("long", "1" + "0" * 400),
            ("zero", "0"),
            ("no", "false"),
            ("nested.output", "in a text"),
        ):
            self.says(wanted + "\n", response_path=path)

    def test_no_text_at_the_path(self):
        answer = {"answer": {"b": "x", "a": 1}, "list": ["x", "y"], "null": None, "empty": " \n"}
        self.service.answer(200, answer)
        for path, words in (
            ("reply", 'has no "reply": it is an object with the keys answer, list, null, empty'),
            ("answer.reply", 'has no "answer.reply": answer is an object with the keys b, a'),
            ("answer", '"answer" is an object with the keys b, a, not a text'),
            ("answer.c", "the keys b, a"),
            ("answer.b.c", "a text"),
            ("list", "a list of 2"),
            ("list.2", "a list of 2"),
            ("list.x", "a list of 2"),
            ("null", "null"),
            ("empty", '"empty" is empty'),
        ):
            with self.subTest(path):
                said = self.fails(words, "response_path", response_path=path)
                self.assertNotIn("RESULT", said)

    def test_a_whole_text(self):
        self.service.answer(201, "plain\nwords\n")
        self.says("plain\nwords\n", response_path=MISSING)
        self.service.answer(200, "Accepted")
        self.fails("is not JSON", "Accepted")
        for body in ({"code": 7, "msg": "no"}, ["x"]):
            self.service.answer(200, body)
            self.fails("is JSON", "response_path", response_path=MISSING)
        self.service.answer(200, '"in quotes"')
        self.fails("is JSON, a text", response_path=MISSING)
        self.service.answer(200, "  <!DOCTYPE html><title>Sign in</title>")
        self.fails("a web page", response_path=MISSING)
        self.service.answer(200, b"\xff\xfe\x00")
        self.fails("UTF-8", response_path=MISSING)
        for body in ("", " \n"):
            self.service.answer(200, body)
            self.fails("empty", response_path=MISSING)
            self.fails("empty")
        self.service.answer(204)
        self.fails("empty")

    def test_json_that_cannot_be_read_is_no_text(self):
        """A connection that breaks is enough to make such a one."""
        cut = '{"error": "quota exceeded, noth'
        long = '{"error": "quota exceeded", "n": %s}'
        for kind, body in (
            ("application/json", cut),
            ("application/problem+json; charset=utf-8", "no luck"),
            ("text/plain", cut),
            ("text/plain", ' [ {"error": "quota'),
            ("text/plain", "{"),
            ("text/plain", long % ("9" * 4001)),
            ("text/plain", long % ("[" * 200_000)),
        ):
            with self.subTest(kind, body=body[:40]):
                self.service.reply = self.without_length(kind, body)
                said = self.fails("JSON but cannot be read", response_path=MISSING)
                self.assertNotIn("RESULT", said)
        for word in ("null", "true", "false", " NaN\n", "-Infinity"):
            self.service.answer(200, word)
            self.fails("the answer is only " + word.strip(), response_path=MISSING)
        for text in ("12", "[docs](https://docs.example/a) say so", "{name} is free", "[1] yes"):
            self.service.answer(200, text)
            self.says(text + "\n", response_path=MISSING)

    @staticmethod
    def without_length(kind, body):
        head = "HTTP/1.1 200 OK\r\nContent-Type: %s\r\n\r\n" % kind
        return lambda handler: handler.wfile.write((head + body).encode("utf-8"))

    def test_numbers_that_json_does_not_have(self):
        for number, shown in (("NaN", "NaN"), ("-Infinity", "-Infinity"), ("1e999", "Infinity")):
            self.service.answer(200, '{"answer": %s, "score": 1}' % number)
            self.fails('"answer" is %s, not a text' % shown)
            self.says("1\n", response_path="score")
            self.fails("answer is %s, not 0" % shown, ok={"answer": 0}, response_path="score")

    def test_an_answer_that_is_nested_too_deep(self):
        """Python 3.14 reads it but cannot write it, and its error would have the token."""
        for depth in (900, 80_000):
            deep = "{%s: %s1%s}" % (json.dumps(TOKEN), '{"a":' * depth, "}" * depth)
            self.service.answer(401, deep)
            self.assertLess(len(self.fails("HTTP 401", "[token]")), 900)
            self.service.answer(200, '{"answer": %s}' % deep)
            self.assertLess(len(self.fails("response_path", "[token]")), 900)

    def test_ok(self):
        self.service.answer(200, {"answer": "half", "code": 0, "data": {"state": "0"}})
        self.says("half\n", ok={"code": 0, "data.state": "0"})
        self.service.answer(200, {"answer": "half", "code": 4100, "msg": "\u4ee4\u724c no"})
        said = self.fails("code is 4100, not 0", "\u4ee4\u724c no", ok={"code": 0})
        self.assertNotIn("RESULT", said)
        self.service.answer(200, {"answer": "half", "code": "0", "yes": True, "one": 1})
        self.fails('code is "0", not 0', ok={"code": 0})
        self.fails("one is 1, not true", ok={"one": True})
        self.fails('no "code.x"', ok={"code.x": 0})
        self.service.answer(200, {"answer": "half", "code": "bad token " + TOKEN})
        self.fails('code is "bad token [token]", not 0', ok={"code": 0})
        self.service.answer(200, "fine")
        self.fails("is not JSON", ok={"code": 0}, response_path=MISSING)

    def test_a_status_that_is_no_success(self):
        for status, words in (
            (400, "body_template"),
            (401, "token_file"),
            (403, "token_file"),
            (404, "published"),
            (405, "check method"),
            (429, "too many"),
            (500, "failed"),
            (503, "failed"),
        ):
            with self.subTest(status):
                self.service.answer(status, {"error": "no \u732b", "answer": "RESULT: ok"})
                said = self.fails("HTTP %d" % status, words, "no \u732b")
                self.assertEqual(len(said.splitlines()), 2, said)
        self.service.answer(500, "x" * 5000)
        self.assertLess(len(self.fails("HTTP 500")), 700)

    def test_conclusions(self):
        self.service.answer(200, {"answer": "words\n\n  the   last one \n\n"})
        self.says("words\n\n  the   last one \n\n")
        self.says(
            "words\n\n  the   last one \n\n\nRESULT: the last one\n", extract="last-line"
        )
        for text in ("a\n RESULT: b\nc", "a\u2028RESULT: b"):
            self.service.answer(200, {"answer": text})
            self.says(text + "\n", extract="last-line")
        self.service.answer(200, {"answer": "word " * 400})
        last = self.attempt(extract="last-line")[1].splitlines()[-1]
        self.assertRegex(last, "^RESULT: word .*\u2026$")
        self.assertLess(len(last), 330)

    def test_fire_and_forget(self):
        wanted = r"^RESULT: 已触发，没有等结果（HTTP 202） / triggered, .*\(HTTP 202\)\n$"
        fields = {"mode": "fire_and_forget", "response_path": MISSING}
        self.service.answer(202, {"code": 0, "answer": "RESULT: all done"})
        for more in ({}, {"ok": {"code": 0}}):
            code, said = self.attempt(**dict(fields, **more))
            self.assertEqual(code, 0, said)
            self.assertRegex(said, wanted)
        self.fails("code is 0, not 1", ok={"code": 1}, **fields)
        self.service.answer(500, "no")
        self.fails("HTTP 500", **fields)

    def test_an_echo_shows_no_secret(self):
        """command() looks for the secrets in everything that comes back."""
        shapes = (
            TOKEN,
            "Bearer " + TOKEN,
            self.service.url,
            PATH + "?" + QUERY,
            "POST 3f9a-Kd82 is not registered",
            json.dumps(PATH + TOKEN).replace("/", "\\/"),
            TOKEN.replace("+", "\\u002B").replace("=", "\\u003d"),
            "tok-5%2BZx%2f9%26q%3D",
            "tok-5%252BZx%252F9%2526q%253D",
            "tok-5&#43;Zx&#x2F;9&amp;q&#61;",
            "key=Zz9%2Fyy81&amp;v=2",
            "the key Zz9/yy81 is not known",
        )
        hidden = re.compile("9.{0,8}q|Kd82|yy81|Zx")
        for shape in shapes:
            for status, body in (
                (404, "Cannot POST " + shape),
                (404, {"error": {"path": shape, shape: 1}}),
                (200, {shape: "x"}),
                (200, {"answer": "you sent " + shape}),
                (200, {"answer": json.dumps([shape])}),
            ):
                with self.subTest(shape, status=status):
                    self.service.answer(status, body)
                    said = self.attempt()[1]
                    self.assertNotRegex(said, hidden)
                    self.assertRegex(said, r"\[(token|address)\]|https?://127\.0\.0\.1/\.\.\.")
        for code in ("utf-16", "utf-16-le"):
            for status in (401, 200):
                self.service.answer(status, ("bad key " + TOKEN).encode(code))
                for path in ("answer", MISSING):
                    said = self.fails(response_path=path)
                    self.assertNotIn("said", said)
                    self.assertNotRegex(said, "Z.x")
        self.service.answer(400, {"see": "https://run.example/r/1?sig=abc", "v": 1})
        self.assertIn('"https://run.example/..."', self.fails("HTTP 400"))
        self.service.answer(200, {"answer": "see https://docs.example/a?b=c"})
        self.says("see https://docs.example/a?b=c\n")

    def test_a_token_that_is_a_number(self):
        self.private("number.token", "123456789012")
        self.service.answer(200, {"code": 123456789012})
        for fields in ({"ok": {"code": 0}}, {"response_path": "code.x"}):
            said = self.fails("code is [token]", token_file="number.token", **fields)
            self.assertNotIn("123456789012", said)

    def test_a_key_of_letters_only(self):
        """It could be a word, so only a failure is without it."""
        key = "QmXkRtYpWzLnVbGh"
        for path in ("/webhook/" + key, "/w?key=" + key, "/w?v=2&key=" + key.lower()):
            url = self.service.origin + path
            self.service.answer(404, 'The webhook "POST %s" is not known' % path[-len(key) :])
            said = self.fails('"POST [address]" is not known', url_file=MISSING, url=url)
            self.assertNotIn(path[-len(key) :], said)

    def test_a_good_answer_keeps_its_words(self):
        """Only a key is taken out of it, not what any address has."""
        url = "/api/chat-messages/9f8e7d6c5b?api-version=2026-12-25&v=2"
        text = "on 2026-12-25 v=2 of /api got chat-messages"
        self.service.answer(200, {"answer": text + " 9f8e7d6c5b"})
        url = self.service.origin + url
        self.says(text + " [address]\n", url_file=MISSING, url=url)
        self.service.answer(404, 'The webhook "POST chat-messages" is not registered')
        said = self.fails("HTTP 404", url_file=MISSING, url=url)
        self.assertIn('The webhook "POST [address]" is not registered', said)
        self.service.answer(404, "no /api?v=2 here")
        said = self.fails("HTTP 404", url_file=MISSING, url=self.service.origin + "/api?v=2")
        self.assertIn("no [address] here", said)

    def test_control_characters_do_not_reach_the_terminal(self):
        self.service.answer(200, {"answer": "a\x1b[31mb\tc\nd"})
        self.says("a\ufffd[31mb\tc\nd\n")
        self.service.answer(400, "a\x1b]0;x\x07b")
        self.assertNotIn("\x1b", self.fails("HTTP 400"))


class WireTest(WebhookCase):
    """What goes out, and what can go wrong on the way."""

    def sent_nothing(self, *words, **fields):
        code, said = self.attempt(**fields)
        self.assertEqual(code, 1, said)
        for word in words + (NOTHING,):
            self.assertIn(word, said)
        self.assertNotIn(AGAIN, said)
        self.assertEqual(self.service.requests, [])
        return said

    def test_the_request(self):
        template = {
            "text": "{{prompt}}",
            "deep": [{"both": "<{{sid}}> {{prompt}}{{prompt}}"}, 5, None, True],
        }
        self.settings(self.entry(body_template=template, headers={"X-More": "a b"}))
        text = "say \"no\"\\ {{sid}} {{prompt}}\nnew line \u732b \U0001f408 \x01"
        code, out, err = self.command("try", "svc", text)
        self.assertEqual((code, out), (0, "done\n"), err)
        [(method, path, headers, raw)] = self.service.requests
        self.assertEqual((method, path), ("POST", PATH + "?" + QUERY))
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["X-More"], "a b")
        self.assertEqual(headers["Host"], "127.0.0.1:%d" % self.service.port)
        [body] = self.service.bodies()
        sid = body["deep"][0]["both"].split(">")[0][1:]
        self.assertRegex(sid, r"^try-[0-9a-f]{12}$")
        self.assertIn(sid, err)
        both = "<%s> %s%s" % (sid, text, text)
        self.assertEqual(body, {"text": text, "deep": [{"both": both}, 5, None, True]})
        raw.decode("ascii")

    def test_half_a_character_is_not_sent(self):
        self.settings(self.entry())
        body = load_program().open_target("svc").body("\ud83d\udc08 \ud83d", "x")
        self.assertEqual(json.loads(body.decode("ascii")), {"text": "\U0001f408 \ufffd"})

    def test_other_ways_to_send_it(self):
        self.says(
            "done\n",
            method="PUT",
            auth_header="x-make-apikey",
            auth_scheme="",
            headers={"content-type": "application/vnd.api+json"},
        )
        [(method, _path, headers, _body)] = self.service.requests
        self.assertEqual((method, headers["X-Make-Apikey"]), ("PUT", TOKEN))
        self.assertIsNone(headers["Authorization"])
        self.assertEqual(headers.get_all("Content-Type"), ["application/vnd.api+json"])
        url = "http://localhost:%d" % self.service.port
        self.says("done\n", url_file=MISSING, url=url, token_file=MISSING)
        _method, path, headers, _body = self.service.requests[1]
        self.assertEqual((path, headers["Authorization"]), ("/", None))

    def test_proxies_are_not_used(self):
        self.settings(self.entry())
        proxy = "http://127.0.0.1:%d" % free_port()
        env = {name: proxy for name in ("http_proxy", "HTTP_PROXY", "ALL_PROXY")}
        self.assertEqual(self.command("try", "svc", "x", env=env)[0], 0)

    def test_redirects_are_never_followed(self):
        other = Service()
        self.addCleanup(other.close)
        for status in (301, 302, 303, 307, 308):
            for place, host in (
                (other.url.replace("127.0.0.1", "localhost"), "http://localhost"),
                ("/hook/next", "http://127.0.0.1"),
                ("//[", "another address"),
            ):
                with self.subTest(status, place=place):
                    self.service.answer(status, "moved", Location=place)
                    said = self.fails("HTTP %d" % status, "redirect", host)
                    self.assertNotIn("/hook", said)
                    self.assertNotIn("moved", said)
        self.assertEqual(other.requests, [])
        self.assertEqual({request[1] for request in self.service.requests}, {PATH + "?" + QUERY})
        self.private("host.token", "tok-5abc9xyz")
        for place, shown in (
            ("https://tok-5abc9xyz.example.com/x", "https://[token].example.com"),
            ("https://tok%2D5abc9xyz.example.com/x", "https://[token].example.com"),
            ("//3f9a-kd82/run/", "http://[address]"),
        ):
            self.service.answer(302, "", Location=place)
            self.fails("a redirect to %s, and" % shown, token_file="host.token")

    def test_an_interim_answer_is_not_the_answer(self):
        def reply(handler):
            for status in (b"100 Continue", b"102 Processing", b"103 Early Hints", b"103 More"):
                handler.wfile.write(b"HTTP/1.1 " + status + b"\r\nLink: </x>\r\n\r\n")
            real(handler)

        real, self.service.reply = self.service.reply, reply
        self.says("done\n")
        self.service.reply = lambda handler: handler.wfile.write(b"HTTP/1.1 101 Other\r\n\r\n")
        self.fails("HTTP 101")

    def test_a_slow_service(self):
        self.service.go.clear()
        began = time.monotonic()
        self.fails("no answer within 1 s", timeout_sec=1)
        self.assertLess(time.monotonic() - began, 10)
        self.assertTrue(self.service.hung_up.wait(5))

    def test_the_time_counts_for_the_whole_answer(self):
        def drip(handler):
            handler.send_response(200)
            handler.end_headers()
            for _ in range(100):
                handler.wfile.write(b"x")
                time.sleep(0.1)

        self.service.reply = drip
        began = time.monotonic()
        self.fails("no answer within 1 s", timeout_sec=1, response_path=MISSING)
        self.assertLess(time.monotonic() - began, 8)

    def test_a_connection_that_breaks(self):
        self.service.reply = lambda handler: None
        self.fails("the connection broke")
        self.service.answer(200, "short", **{"Content-Length": "50"})
        self.fails("cut off", response_path=MISSING)
        self.service.answer(200, "5\r\nab", **{"Transfer-Encoding": "chunked"})
        self.fails("the connection broke", response_path=MISSING)
        self.service.reply = lambda handler: handler.wfile.write(b"no luck 5\r\n\r\n")
        self.assertNotIn("no luck", self.fails("the connection broke: broken HTTP"))

    def test_the_reason_of_a_broken_connection_has_no_secret(self):
        program = load_program()
        self.settings(self.entry())
        target, post = program.open_target("svc"), program.Post()
        fault = mock.Mock(side_effect=OSError("lost " + TOKEN))
        with mock.patch.object(program, "read_body", fault):
            post.run(target, b"{}")
        self.assertEqual(str(post.outcome), "the connection broke: lost [token]")

    def test_a_large_answer(self):
        self.service.answer(200, {"answer": "x" * 999_000})
        code, said = self.attempt()
        self.assertEqual((code, len(said)), (0, 999_001))
        self.service.answer(200, {"answer": "x" * 1_000_001})
        self.fails("larger than 1000000 bytes")
        self.service.answer(500, "\u732b" * 400_000)  # The limit is inside a character.
        self.fails("HTTP 500", "It said: \u732b\u732b")
        for body in ("[" * 200_000, "9" * 900_000):
            self.service.answer(200, body)
            self.fails("is not JSON")

    def test_no_connection(self):
        """No first byte has gone out, and it says so."""
        shut = "http://127.0.0.1:%d/x" % free_port()
        self.sent_nothing("cannot connect", "refused", url_file=MISSING, url=shut)
        nowhere = "https://%s.invalid/x" % ("a" * 64)
        self.sent_nothing("cannot connect", url_file=MISSING, url=nowhere)

    def test_the_port_of_an_address(self):
        program = load_program()
        for url, wanted in (
            ("http://[::1]/x", ("::1", 80)),
            ("http://[::1]:81/x", ("::1", 81)),
            ("https://127.0.0.1/x", ("127.0.0.1", 443)),
        ):
            self.settings(self.entry(url_file=MISSING, url=url))
            seen = []

            def note(conn):
                seen.append((conn.host, conn.port))
                raise OSError(61, "stop here")

            kind = program.http.client.HTTPConnection
            if url.startswith("https"):
                kind = program.http.client.HTTPSConnection
            with mock.patch.object(kind, "connect", note):
                with self.assertRaisesRegex(program.Problem, "stop here"):
                    program.connect(program.open_target("svc"))
            self.assertEqual(seen, [wanted])

    def test_each_address_of_a_host_gets_a_share_of_the_time(self):
        program, seen = load_program(), []

        def note(conn):
            seen.append(conn.timeout)
            raise OSError(61, "stop here")

        self.settings(self.entry(timeout_sec=90))
        found = mock.patch.object(program.socket, "getaddrinfo", lambda *args: [None] * 3)
        with found, mock.patch.object(program.http.client.HTTPConnection, "connect", note):
            with self.assertRaisesRegex(program.Problem, "stop here"):
                program.connect(program.open_target("svc"))
        self.assertEqual(seen, [30])

    def test_a_search_for_a_host_can_be_given_up(self):
        """Nothing interrupts it, so it goes on. But then nothing may be sent."""
        program, go, back = load_program(), threading.Event(), threading.Event()
        real = socket.getaddrinfo

        def search(*args):
            go.wait(30)
            back.set()
            return real(*args)

        for outcome in (program.CANCELLED, None):
            go.clear()
            back.clear()
            self.settings(self.entry(timeout_sec=1))
            target, post = program.open_target("svc"), program.Post()
            with mock.patch.object(program.socket, "getaddrinfo", search):
                if outcome:
                    threading.Timer(0.1, post.settle, [outcome]).start()
                began = time.monotonic()
                post.run(target, b"{}")
                self.assertLess(time.monotonic() - began, 5)
                if outcome:
                    self.assertEqual(post.outcome, outcome)
                else:
                    with self.assertRaisesRegex(program.Problem, "no answer within 1 s"):
                        program.result_of(target, post)
                    self.assertEqual(post.how_far(), NOTHING)
                go.set()
                self.assertTrue(back.wait(5))
                self.until(lambda: post.sock is not None)
            time.sleep(0.2)
            self.assertEqual((post.sent, self.service.requests), (False, []))

    def test_the_connection_is_closed_at_once(self):
        """Not only when the process ends."""
        program = load_program()
        self.service.go.clear()
        self.settings(self.entry())
        target, post = program.open_target("svc"), program.Post()
        threading.Thread(target=post.run, args=(target, b"{}"), daemon=True).start()
        self.until(lambda: self.service.requests)
        post.settle(program.CANCELLED)
        self.assertTrue(self.service.hung_up.wait(5))
        self.assertTrue(post.sent)

    def test_a_trigger_does_not_wait_for_a_body(self):
        def headers_only(handler):
            handler.send_response(202)
            handler.send_header("Content-Length", "10")
            handler.end_headers()
            handler.connection.recv(1)

        self.service.reply = headers_only
        code, said = self.attempt(mode="fire_and_forget", response_path=MISSING, timeout_sec=5)
        self.assertEqual(code, 0, said)
        self.assertIn("HTTP 202", said)

    def test_a_fault_of_the_program_is_told_without_secrets(self):
        program, noise = load_program(), io.StringIO()
        self.settings(self.entry())
        target, post = program.open_target("svc"), program.Post()
        fault = mock.Mock(side_effect=RuntimeError(self.service.url + TOKEN))
        with mock.patch.object(program, "read_body", fault), contextlib.redirect_stderr(noise):
            post.run(target, b"{}")
        with self.assertRaisesRegex(program.Problem, "RuntimeError"):
            program.result_of(target, post)
        self.assertIn("RuntimeError: http://127.0.0.1", noise.getvalue())
        self.no_secret_in(noise.getvalue())

    def test_a_fault_after_the_answer(self):
        """`try` says that something went out, and the log does not get endless lines."""
        program, noise = load_program(), io.StringIO()
        self.settings(self.entry())
        fault = mock.Mock(side_effect=RuntimeError(TOKEN + "\n" + "a line\n" * 50_000 + "z" * 9999))
        with mock.patch.object(program, "read_answer", fault), contextlib.redirect_stderr(noise):
            self.assertEqual(program.attempt("svc", "x"), 1)
        said = noise.getvalue()
        self.no_secret_in(said)
        self.assertIn("RuntimeError: [token]", said)
        self.assertIn("FAIL  %s Reason: the plugin failed (RuntimeError)" % AGAIN, said)
        self.assertLess(len(said), 5000)

    def test_ctrl_c(self):
        self.service.go.clear()
        self.settings(self.entry())
        code = "import signal, runpy, sys; "
        code += "signal.signal(signal.SIGINT, signal.default_int_handler); "
        code += "del sys.argv[0]; runpy.run_path(sys.argv[0], run_name='__main__')"
        proc = subprocess.Popen(
            [sys.executable, "-c", code, self.program, "try", "svc", "x"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(proc.kill)
        self.until(lambda: self.service.requests)
        proc.send_signal(2)
        out, err = proc.communicate(timeout=30)
        self.assertEqual((proc.returncode, out), (130, b""), err)
        self.assertIn(AGAIN, err.decode("utf-8"))
        self.assertNotIn(b"Traceback", err)
        self.assertTrue(self.service.hung_up.wait(5))


OPENSSL_CONFIG = """
[req]
distinguished_name = name
x509_extensions = extensions
prompt = no
[name]
CN = localhost
[extensions]
subjectAltName = DNS:localhost
basicConstraints = critical, CA:TRUE
"""


@unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a certificate")
class TlsTest(WebhookCase):
    """The certificate is for localhost, new in each run, and nobody trusts it."""

    def setUp(self):
        super().setUp()
        folder = tempfile.mkdtemp(prefix="paihuo-tls-")
        self.addCleanup(shutil.rmtree, folder)
        config, key, self.cert = (os.path.join(folder, n) for n in ("config", "key", "cert"))
        with open(config, "w", encoding="utf-8") as fh:
            fh.write(OPENSSL_CONFIG)
        command = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes"]
        command += ["-days", "2", "-config", config, "-keyout", key, "-out", self.cert]
        subprocess.run(command, check=True, capture_output=True, timeout=60)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(self.cert, key)
        self.service.httpd.socket = tls.wrap_socket(
            self.service.httpd.socket, server_side=True
        )

    def test_certificates_are_checked(self):
        for host in ("localhost", "127.0.0.1"):
            url = "https://%s:%d%s" % (host, self.service.port, PATH)
            code, said = self.attempt(url_file=MISSING, url=url)
            self.assertEqual(code, 1, said)
            self.assertIn("the certificate of https://%s " % host, said)
            self.assertIn(NOTHING, said)
        self.assertEqual(self.service.requests, [])

    def test_a_certificate_that_is_known(self):
        program = load_program()
        real = ssl.create_default_context
        known = mock.patch.object(ssl, "create_default_context", lambda: real(cafile=self.cert))
        for host, works in (("localhost", True), ("127.0.0.1", False)):
            url = "https://%s:%d%s" % (host, self.service.port, PATH)
            self.settings(self.entry(url_file=MISSING, url=url))
            target, post = program.open_target("svc"), program.Post()
            with known:
                post.run(target, b"{}")
            self.assertEqual(post.sent, works)
            if works:
                self.assertEqual(program.result_of(target, post), "done")
        self.assertEqual(len(self.service.requests), 1)


class TaskTest(WebhookCase):
    """Tasks from /start to /show."""

    def test_a_task(self):
        self.apply(self.entry(body_template={"text": "{{prompt}}", "id": "{{sid}}"}))
        self.service.answer(200, {"answer": "looked it up\nRESULT: 42"})
        status, payload = self.try_start("webhook:svc", folder=self.dir, model="x", report=True)
        self.assertEqual((status, payload["ignored"]), (200, ["folder", "model"]), payload)
        sid = payload["sid"]
        self.assertEqual(self.ended(sid), ("done", "42", "looked it up\nRESULT: 42"))
        [body] = self.service.bodies()
        self.assertEqual(body, {"text": "hello\n\n" + self.mod.REPORT_SUFFIX, "id": sid})
        self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 400)
        self.assertEqual(len(self.service.requests), 1)

    def test_without_a_conclusion_none_is_made_up(self):
        self.apply(self.entry())
        self.service.answer(200, {"answer": "some\nwords"})
        self.assertEqual(self.run_task(), ("done", None, "some\nwords"))

    def test_the_last_line_as_conclusion(self):
        self.apply(self.entry(extract="last-line"))
        self.service.answer(200, {"answer": "some\nwords\n"})
        text = "some\nwords\n\nRESULT: words\n"
        self.assertEqual(self.run_task(), ("done", "words", text))

    def test_fire_and_forget_does_not_look_like_a_result(self):
        self.apply(self.entry(mode="fire_and_forget", response_path=MISSING))
        activity, result, _text = self.run_task()
        self.assertEqual(activity, "done")
        self.assertIn("已触发，没有等结果（HTTP 200）", result)

    def test_a_long_answer_keeps_its_last_line(self):
        self.apply(self.entry())
        words = "\u732b\U0001f408 " * 40_000
        self.service.answer(200, {"answer": words + "\nRESULT: whole"})
        sid = self.start("webhook:svc")
        self.assertEqual(self.ended(sid)[:2], ("done", "whole"))
        self.assertEqual(self.mod.read_acp_log(sid), words + "\nRESULT: whole")

    def test_readonly_posts_nothing(self):
        self.apply(self.entry())
        self.enable("webhook", permission="readonly")
        activity, result, _text = self.run_task()
        self.assertEqual(activity, "failed")
        self.assertIn('"permission": "work"', result)
        self.assertIn(NOTHING, result)
        self.assertEqual(self.service.requests, [])

    def test_a_failure(self):
        self.apply(self.entry())
        self.service.answer(401, {"msg": "bad token " + TOKEN})
        activity, result, text = self.run_task()
        self.assertEqual((activity, text), ("failed", ""))
        words = re.escape(AGAIN) + r" Reason: HTTP 401: .* It said: .*bad token \[token\]"
        self.assertRegex(result, "^FAIL .*" + words)

    def test_a_batch_keeps_the_warning(self):
        """paihuo cuts each result of a batch, and even more in its summary."""
        self.apply(self.entry(ok={"code": 0}))
        for status, body in (
            (500, {"error": {"type": "internal", "message": "word " * 50}}),
            (401, {"code": "unauthorized", "message": "Access token is invalid", "status": 401}),
            (404, {"code": 404, "message": "not registered", "hint": "Click the button " * 9}),
            (200, {"code": "word " * 90}),
            (200, {name * 40: 1 for name in "abcdefgh"}),
        ):
            with self.subTest(status, body=body):
                self.service.answer(status, body)
                tasks = {"tasks": [{"target": "webhook:svc", "text": "x"}]}
                run = self.call("POST", "/start", tasks)[1]["run"]
                _status, payload = self.call("GET", "/wait?run=%s&timeout=30" % run)
                self.assertEqual(payload["counts"]["failed"], 1, payload)
                self.assertIn(AGAIN, payload["sessions"][0]["result"])
                self.assertIn(AGAIN, payload["summary"])

    def test_silence_is_fine_while_it_waits(self):
        self.mod.ACP_TURN_SILENCE_SEC = 0.5
        self.apply(self.entry())
        self.service.go.clear()
        sid = self.start("webhook:svc")
        self.until(lambda: self.service.requests)
        time.sleep(1.5)
        self.service.go.set()
        self.assertEqual(self.ended(sid)[0], "done")

    def test_stop_closes_the_connection_at_once(self):
        self.mod.ACP_CANCEL_WAIT_SEC = 30
        self.apply(self.entry())
        self.service.go.clear()
        sid = self.start("webhook:svc")
        self.until(lambda: self.service.requests)
        began = time.monotonic()
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertLess(time.monotonic() - began, 10)
        self.assertTrue(self.service.hung_up.wait(5))
        activity, result, text = self.ended(sid)
        self.assertEqual((activity, result), ("done", "FAIL stopped"))
        self.assertIn(AGAIN, text)
        self.assertEqual(len(self.service.requests), 1)

    def test_the_time_limit(self):
        self.apply(self.entry(timeout_sec=1))
        self.service.go.clear()
        activity, result, _text = self.run_task()
        self.assertEqual(activity, "failed")
        self.assertRegex(result, re.escape(AGAIN) + " Reason: no answer within 1 s")

    def test_a_plugin_that_was_never_applied(self):
        def said(name="run-apply-first"):
            status, payload = self.try_start("webhook:" + name)
            self.assertEqual(status, 502, payload)
            self.assertIn("webhook.py apply", payload["stderr"])
            return payload["stderr"]

        self.assertIn("~/.config/paihuo-webhook/targets.json is not there", said())
        self.settings(self.entry())
        self.assertEqual(self.try_start("webhook:svc"), (400, {"error": UNKNOWN}))
        self.assertIn('no target "run-apply-first"', said())
        self.command("apply")
        self.settings(self.entry(id="other"))
        self.assertIn('no target "svc"', said("svc"))
        self.assertEqual(self.service.requests, [])

    def test_only_the_target_of_the_task_has_to_be_fine(self):
        self.private("b.token", TOKEN)
        self.apply(self.entry(), self.entry(id="b", token_file="b.token"))
        os.remove(os.path.join(self.config, "b.token"))
        self.assertEqual(self.run_task()[0], "done")
        status, payload = self.try_start("webhook:b")
        self.assertEqual(status, 502)
        self.assertIn("b: token_file cannot be read", payload["stderr"])

    def test_variables(self):
        entry = self.entry(url_file=MISSING, token_file=MISSING)
        self.apply(dict(entry, url_env="SVC_URL", token_env="SVC_TOKEN"))
        status, payload = self.try_start("webhook:svc")
        self.assertEqual(status, 502)
        self.assertIn("the environment variable named in url_env is not set", payload["stderr"])
        env = {"SVC_URL": self.service.url, "SVC_TOKEN": TOKEN}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.run_task()[0], "done")
        self.assertEqual(self.service.requests[0][2]["Authorization"], "Bearer " + TOKEN)

    def test_no_secret_is_left_on_the_disk(self):
        self.apply(self.entry())
        self.service.answer(200, {"answer": "%s %s" % (self.service.url, TOKEN)})
        self.run_task()
        self.service.answer(403, "%s %s" % (self.service.url, TOKEN))
        self.run_task()
        self.service.reply = lambda handler: None
        self.run_task()
        seen = 0
        for folder, _folders, files in os.walk(self.dir):
            for name in files:
                if folder != self.config:
                    with open(os.path.join(folder, name), "rb") as fh:  # Python's cache, too.
                        self.no_secret_in(fh.read().decode("utf-8", "replace"))
                    seen += 1
        self.assertGreater(seen, 5)

    def test_check_plugin(self):
        def check(*args):
            done = subprocess.run(
                [sys.executable, "-B", "paihuo.py", "--check-plugin", self.plugin] + list(args),
                cwd=self.dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=90,
            )
            out = done.stdout.decode("utf-8")
            self.no_secret_in(out)
            self.assertEqual(done.stderr, b"")
            return done.returncode, out

        code, out = check()
        self.assertEqual(code, 1)
        self.assertIn("webhook.py apply", out)
        self.apply(self.entry())
        code, out = check()
        self.assertEqual(code, 0, out)
        self.assertIn("ended when it was told to stop", out)
        code, out = check("--prompt", "hello")
        self.assertEqual(code, 1)
        self.assertIn('"permission": "work"', out)
        self.assertEqual(self.service.requests, [])


class ProtocolTest(WebhookCase):
    """The program alone, with a paihuo that does unusual things."""

    def setUp(self):
        super().setUp()
        self.settings(self.entry(body_template={"text": "{{prompt}}", "id": "{{sid}}"}))
        self.proc = subprocess.Popen(
            [sys.executable, self.program], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        self.addCleanup(self.proc.stdout.close)
        self.addCleanup(self.proc.kill)
        self.tell("initialize", id=1, params={"protocolVersion": 1})
        self.assertEqual(self.hear()["result"], {"protocolVersion": 1})
        told = {"_meta": {"paihuo": {"target": "svc"}}, "cwd": "/", "mcpServers": []}
        self.tell("session/new", id=2, params=told)
        self.session = self.hear()["result"]

    def tell(self, method=None, **fields):
        message = dict({"jsonrpc": "2.0"}, **fields)
        if method:
            message["method"] = method
        self.proc.stdin.write(json.dumps(message).encode("utf-8") + b"\n")
        self.proc.stdin.flush()

    def hear(self):
        line = self.proc.stdout.readline()
        self.assertTrue(line, "it said no more")
        return json.loads(line)

    def prompt(self):
        """A turn up to its question; returns the question."""
        prompt = [{"type": "text", "text": "hello"}]
        self.tell("session/prompt", id=3, params=dict(self.session, prompt=prompt))
        asked = self.hear()
        self.assertEqual(asked["method"], "session/request_permission")
        self.no_secret_in(json.dumps(asked))
        self.assertEqual(self.service.requests, [])
        return asked

    def allow(self, asked, option="allow_once"):
        [choice] = [o["optionId"] for o in asked["params"]["options"] if o["kind"] == option]
        outcome = {"outcome": "selected", "optionId": choice}
        self.tell(id=asked["id"], result={"outcome": outcome})

    def rest(self):
        """Everything up to the end of the turn: (updates, the last message)."""
        updates = []
        while True:
            message = self.hear()
            if message.get("id") == 3:
                return updates, message
            updates.append(message["params"]["update"])

    def test_an_id_of_its_own_when_paihuo_tells_none(self):
        self.allow(self.prompt())
        updates, end = self.rest()
        self.assertEqual(end["result"], {"stopReason": "end_turn"})
        kinds = [update["sessionUpdate"] for update in updates]
        self.assertEqual(kinds[:2], ["tool_call", "tool_call_update"])
        self.assertEqual(updates[1]["status"], "completed")
        text = "".join(update["content"]["text"] for update in updates[2:])
        [body] = self.service.bodies()
        self.assertRegex(body["id"], "^webhook-[0-9a-f]{12}$")
        self.assertEqual(text, "{{sid}}: %s\n\ndone" % body["id"])

    def test_answers_that_mean_no(self):
        asked = self.prompt()
        for answer in ({"outcome": {"optionId": "yes"}}, {}, {"outcome": None}):
            self.tell(id="something else", result=answer)
            time.sleep(0.2)
        self.tell(id=asked["id"], result={"outcome": {"outcome": "cancelled"}})
        _updates, end = self.rest()
        self.assertIn(NOTHING, end["error"]["message"])
        self.assertEqual(self.service.requests, [])

    def test_a_cancel_before_the_permission(self):
        asked = self.prompt()
        self.tell("session/cancel", params=self.session)
        updates, end = self.rest()
        self.assertEqual(end.get("result"), {"stopReason": "cancelled"}, end)
        self.assertIn(NOTHING, updates[-1]["content"]["text"])
        self.allow(asked)
        self.tell("no/such/thing", id=4)
        self.assertEqual(self.hear()["error"]["code"], -32601)
        self.assertEqual(self.service.requests, [])

    def test_a_paihuo_that_dies(self):
        self.service.go.clear()
        self.allow(self.prompt())
        self.until(lambda: self.service.requests)
        self.proc.stdin.close()
        self.assertEqual(self.proc.wait(timeout=30), 0)
        self.assertTrue(self.service.hung_up.wait(5))


class ReadmeTest(WebhookCase):
    """The README does what it says, and says the same in both languages."""

    # What the documents of the services show: a good answer and the ones that are none.
    ANSWERS = {
        "feishu-aily": (
            {"data": {"code": "0", "data": {"answer": "yes"}, "message": "success"}},
            {"data": {"code": "0", "data": "7312", "message": "success"}},
            {"data": {"code": "5", "data": {"answer": "yes"}}},
        ),
        "dify-workflow": (
            {"data": {"status": "succeeded", "outputs": {"result": "yes"}, "error": None}},
            {"data": {"status": "failed", "outputs": {"result": "yes"}, "error": "no"}},
            {"data": {"status": "paused", "outputs": {}}},
        ),
        "dify-chat": (
            {"event": "message", "answer": "yes"},
            {"event": "workflow_paused", "answer": "half"},
        ),
        "coze-workflow": (
            {"code": 0, "msg": "", "data": '{"output": "yes"}'},
            {"code": 4100, "msg": "access token invalid"},
            {"code": 0, "msg": "", "interrupt_data": {}},
        ),
        "n8n-workflow": ({"answer": "yes"}, {"message": "Workflow executed"}),
        "make-scenario": ({"answer": "yes"}, "Accepted"),
    }

    def setUp(self):
        super().setUp()
        with open(os.path.join(EXAMPLE, "README.md"), encoding="utf-8") as fh:
            self.halves = fh.read().split("\n---\n")
        with open(self.program, encoding="utf-8") as fh:
            self.source = fh.read()

    def blocks(self, kind, half):
        found = re.findall(r"(?ms)^( *)```%s\n(.*?)^ *```" % kind, half)
        return [re.sub("(?m)^" + space, "", text) for space, text in found]

    def test_both_languages_say_the_same(self):
        self.assertEqual(len(self.halves), 2)
        for pattern in (r"^#+ ", r"^- ", r"^\| ", r"^\d+\. ", r"^\*\*"):
            counts = [len(re.findall("(?m)" + pattern, half)) for half in self.halves]
            self.assertEqual(*counts, pattern)
            self.assertGreater(counts[0], 1, pattern)
        for pattern in (r"\]\((http.*?)\)", r"(?m)^\| ((?:`[^`]*`(?:, |、)?)+) \|"):
            found = [re.findall(pattern, half) for half in self.halves]
            found = [[text.replace("、", ", ") for text in texts] for texts in found]
            self.assertEqual(*found)
        for kind in ("json", "bash"):
            texts = ["".join(self.blocks(kind, half)) for half in self.halves]
            self.assertEqual(*(re.sub(r'"description": ".*?"', "", text) for text in texts))

    def test_the_tables_are_those_of_the_program(self):
        program = load_program()
        for half in self.halves:
            rows = re.findall(r"(?m)^\| ((?:`[^`]*`(?:, |、)?)+) \| (.*?) \|", half)
            names, defaults = [], {}
            for first, second in rows:
                found = re.findall("`(.*?)`", first)
                if found[0] in program.FIELDS:
                    names += found
                    defaults[found[0]] = re.findall("`(.*?)`", second)
                else:
                    for words in found:
                        words = "HTTP %d" if words.startswith("HTTP") else words
                        self.assertTrue(words in self.source + UNKNOWN, words)
            self.assertEqual(sorted(names), sorted(program.FIELDS))
            self.assertIn("`%s`" % UNKNOWN, half)
            for name in ("auth_header", "auth_scheme", "method", "mode", "timeout_sec"):
                self.assertEqual(defaults[name], [str(program.DEFAULTS[name])])

    def examples(self):
        with open(os.path.join(EXAMPLE, "targets.example.json"), encoding="utf-8") as fh:
            found = json.load(fh)["targets"]
        for half in self.halves:
            entries = [json.loads(text) for text in self.blocks("json", half)]
            found += [entry for entry in entries if isinstance(entry, dict)]
        return found

    def test_every_example_is_fine(self):
        program, seen = load_program(), set()
        for entry in self.examples():
            for way, text in (("url_file", "https://example.com/x1y2z3w4"), ("token_file", "t")):
                if way in entry:
                    folder, name = os.path.split(os.path.expanduser(entry[way]))
                    self.assertEqual(folder, self.config)
                    self.private(name, text)
            self.private("targets.json", json.dumps({"targets": [entry]}))
            [row] = program.read_targets()
            self.assertEqual((row.name, row.problems, row.missing), (entry["id"], [], []))
            target = program.open_target(entry["id"])
            self.assertIn(b'"say \\"it\\""', target.body('say "it"', "acp-1"))
            if target.waits:
                seen.add(entry["id"])
                self.answers(program, target)
        self.assertEqual(seen, set(self.ANSWERS))

    def answers(self, program, target):
        good, *bad = self.ANSWERS[target.entry["id"]]
        for answer in [good] + bad:
            text = answer if isinstance(answer, str) else json.dumps(answer)
            post = program.Post()
            post.settle(program.Answer(200, None, "", text.encode("utf-8"), None))
            if answer is good:
                self.assertEqual(program.result_of(target, post), "yes")
            else:
                with self.assertRaises(program.Problem):
                    program.result_of(target, post)

    def test_the_first_target_word_for_word(self):
        """In a home that has nothing but paihuo, with a stand-in for the service."""
        shutil.rmtree(os.path.join(self.dir, "plugins"))
        shutil.rmtree(self.config)
        self.write_enabled("[]")
        os.symlink(self.dir, os.path.join(self.home, ".paihuo"))
        commands = self.blocks("bash", self.halves[0])
        copy, folder, url, token, settings, apply, attempt, start = commands
        fed = {url: self.service.url + "\n", token: TOKEN + "\n"}
        answer = {"code": "0", "data": {"answer": "RESULT: hello"}, "message": "success"}
        self.service.answer(200, {"data": answer, "status_code": "0"})
        said = {}
        for command in (copy, folder, url, token, settings, apply, attempt):
            said[command] = self.bash(command, fed.get(command, ""))
        self.assertIn("feishu-aily", said[apply])
        self.assertEqual(said[attempt], "RESULT: hello\n")
        for name in os.listdir(self.config):
            mode = os.stat(os.path.join(self.config, name)).st_mode & 0o777
            self.assertEqual((name, mode), (name, 0o600))
        [enabled] = [text for text in self.blocks("json", self.halves[0]) if text[0] == "["]
        self.write_enabled(enabled)
        self.assertEqual(self.states(), {"webhook": "ok"})
        check = r"`(python3 \S+paihuo\.py --check-plugin .*?)`"
        checks = [re.findall(check, half) for half in self.halves]
        self.assertEqual(*checks)
        self.assertIn("ended when it was told to stop", self.bash(*checks[0]))
        sid = json.loads(self.bash(start))["sid"]
        self.assertEqual(self.ended(sid), ("done", "hello", "RESULT: hello"))
        prompts = [body["prompt"] for body in self.service.bodies()]
        self.assertEqual(prompts[1], prompts[0] + "\n\n" + self.mod.REPORT_SUFFIX)

    def bash(self, script, fed=""):
        script = script.replace("127.0.0.1:8977", "127.0.0.1:%d" % self.port)
        script = script.replace("python3 ", "'%s' " % sys.executable)
        done = subprocess.run(
            ["bash", "-c", script],
            input=fed.encode("utf-8"),
            cwd=self.home,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        self.no_secret_in((done.stdout + done.stderr).decode("utf-8"))
        self.assertEqual(done.returncode, 0, script + done.stderr.decode("utf-8"))
        return done.stdout.decode("utf-8")


if __name__ == "__main__":
    unittest.main()
