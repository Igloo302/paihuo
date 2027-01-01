"""examples/antigravity: who gets in to the sidecar, the program itself, its files."""

import errno
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import time
import types
import unittest
from unittest import mock

from tests.harness import ROOT, free_port
from tests.stub_antigravity import (
    IDLE,
    PLUGIN,
    SIDECAR,
    STOP,
    SidecarCase,
    load_sidecar,
    readme_blocks,
)

CARD = "/.well-known/agent-card.json"


class DoorTest(SidecarCase):
    """What gets in to the sidecar at all."""

    def test_the_key(self):
        path = os.path.join(self.app.data, "token")
        with open(path) as fh:
            key = fh.read().strip()
        self.assertGreaterEqual(len(key), 43)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        wrong = (None, "", "Bearer ", "Bearer", "Bearer x" + key, "Bearer " + key[:-1], key,
                 "Basic " + key, "Bearer \u00e9")
        for given in wrong:
            for method, where in (("GET", CARD), ("POST", "/")):
                with self.subTest(given=given, method=method):
                    status, raw = self.http(method, where, Authorization=given)
                    self.assertEqual((status, raw), (401, b'{"error": "Unauthorized"}'))
        card = json.loads(self.http("GET", CARD)[1].decode("utf-8"))
        self.assertEqual(card["version"], self.side.VERSION)

        os.chmod(path, 0o644)
        self.restart_sidecar()
        with open(path) as fh:
            self.assertEqual(fh.read().strip(), key)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        for text in ("", "\n", "short\n", "a b" * 20 + "\n", "\u00e9" * 40):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            self.restart_sidecar()
            with open(path) as fh:
                self.assertRegex(fh.read(), r"^[\w-]{43}\n$")
            self.assertEqual(self.http("GET", CARD)[0], 200)
            self.assertEqual(self.http("GET", CARD, Authorization="Bearer ")[0], 401)

    def test_paihuo_says_what_is_wrong_with_the_key(self):
        start = {"target": "a2a:antigravity", "text": "x"}
        self.targets(self.config(token_file=None))
        status, payload = self.call("POST", "/start", start)
        self.assertEqual((status, payload["stderr"]), (502, "auth rejected (HTTP 401)"))
        self.targets(self.config(token_file="/nonexistent"))
        status, payload = self.call("POST", "/start", start)
        self.assertEqual(status, 502)
        self.assertIn("token_file cannot be read", payload["stderr"])
        self.targets(self.config())
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: ok")
        self.ends(sid)
        self.door.key = b"x" * 43
        self.send(sid)
        self.assertEqual(self.fails(sid), "FAIL auth rejected (HTTP 401)")

    def test_requests_that_are_refused(self):
        port = self.door.server_port
        big = b"x" * 1_000_001
        cases = [
            (403, {"Host": None}), (403, {"Host": "example.com:%d" % port}),
            (403, {"Host": "127.0.0.1"}), (403, {"Host": "127.0.0.1:%d.example.com" % port}),
            (403, {"Origin": "http://127.0.0.1:%d" % port}), (403, {"Origin": "null"}),
            (403, {"Origin": "", "Authorization": None}),
            (404, {"path": "/x"}), (404, {"path": "/?x=1"}), (404, {"path": CARD}),
            (404, {"method": "GET", "path": "/"}), (404, {"method": "GET", "path": CARD + "/"}),
            (411, {"Content_Length": None}), (411, {"Content_Length": "-1"}),
            (411, {"Content_Length": "x"}), (411, {"Content_Length": "\u00b2"}),
            (413, {"body": big}), (501, {"method": "OPTIONS"}), (501, {"method": "PUT"}),
        ]
        for wanted, request in cases:
            shown = {key: value for key, value in request.items() if key != "body"}
            with self.subTest(status=wanted, request=shown):
                self.assertEqual(self.http(**request)[0], wanted)
        self.assertEqual(self.http("GET", CARD, Host="localhost:%d" % port)[0], 200)
        self.assertEqual(self.app.calls, [])

    def test_calls_that_are_refused(self):
        def code(body):
            status, raw = self.http(body=body)
            self.assertEqual(status, 200)
            return json.loads(raw.decode("utf-8"))["error"]["code"]

        for body in (b"", b"{", b"\xff", b"[" * 99999):
            self.assertEqual(code(body), -32700)
        for body in (b"[]", b"null", b"5", b"{}", b'{"jsonrpc": "2.0", "method": 5}',
                     b'{"jsonrpc": "2.0", "method": "GetTask", "params": [1]}',
                     b'{"jsonrpc": "1.0", "method": "GetTask"}'):
            with self.subTest(body=body):
                self.assertEqual(code(body), -32600)
        self.assertEqual(self.rpc("ListTasks", {})["code"], -32601)
        self.assertEqual(self.rpc("SendMessage", {})["code"], -32004)
        unknown = self.message("x", "5b0f3a8e-0000-4000-8000-000000000000")
        self.assertEqual(self.rpc("SendMessage", unknown)["code"], -32602)
        odd = {"message": {"parts": [{"text": "x"}], "contextId": ["x"]}}
        self.assertEqual(self.rpc("SendMessage", odd)["code"], -32602)
        self.assertEqual(self.app.calls, [])

    def test_only_the_latest_task_of_its_own_conversations(self):
        sid, cid = self.begin()
        self.app.says(cid, "RESULT: one")
        self.ends(sid)
        self.send(sid)
        self.app.begin("5b0f3a8e-0000-4000-8000-000000000000", "USER_INPUT", "of the user")
        others = [cid + ":1", cid + ":3", cid, cid + ":", cid + ":02", ":", "", None, 5,
                  "5b0f3a8e-0000-4000-8000-000000000000:1", "../" + cid + ":2"]
        for method in ("GetTask", "CancelTask"):
            for task in others:
                error = {"code": -32001, "message": "Task not found"}
                self.assertEqual(self.rpc(method, {"id": task}), error)
        self.assertEqual(self.app.asked(STOP), [])

    def test_a_client_that_says_nothing_is_not_kept(self):
        self.assertEqual(self.side.Handler.timeout, 30)
        self.side.Handler.timeout = 0.2
        place = ("127.0.0.1", self.door.server_port)
        with socket.create_connection(place, timeout=5) as sock:
            self.assertEqual(sock.recv(1), b"")

    def test_only_an_app_that_does_not_answer_has_gone(self):
        """No free file in the sidecar, for one, says nothing about the app."""
        full, gone = OSError(errno.EMFILE, "Too many open files"), ConnectionRefusedError()
        tries = [full] * 5 + [gone, gone, mock.Mock(), gone, socket.timeout(), full, gone, gone]
        connect = mock.Mock(side_effect=tries)
        self.side.socket = types.SimpleNamespace(create_connection=connect, timeout=socket.timeout)
        self.side.CHECK_SEC = 0
        with mock.patch.object(os, "_exit", side_effect=SystemExit) as leave:
            self.assertRaises(SystemExit, self.side.watch_app)
        leave.assert_called_once_with(1)
        self.assertEqual(connect.call_count, len(tries) - 1)

    def test_two_sidecars_never_share_the_port(self):
        with self.assertRaises(OSError):
            self.side.Server(("127.0.0.1", self.door.server_port), self.side.Handler)

    def test_a_mistake_in_the_sidecar_shows_only_its_place(self):
        self.side.answer = lambda call, _gone: {}[call["params"]["message"]["parts"][0]["text"]]
        error = self.rpc("SendMessage", self.message("private"))
        self.assertEqual(error, {"code": -32603, "message": "KeyError in the sidecar"})
        self.assertRegex(self.lines[-1], r"^KeyError in line \d+$")

    def test_a_stop_that_is_late_does_not_undo_the_next_turn(self):
        sid, cid = self.begin()
        first = self.side.TABLE[cid]
        self.app.says(cid, "RESULT: one")
        self.ends(sid)
        self.send(sid)
        self.side.keep(cid, dict(first, canceled=True))
        self.assertEqual(self.side.TABLE[cid]["turn"], 2)

    def test_the_table_stays_small_and_a_full_disk_ends_nothing(self):
        self.side.KEEP_MAX = 2
        path = os.path.join(self.app.data, "conversations.json")
        cids = []
        for _ in range(3):
            sid, cid = self.begin()
            cids.append(cid)
            self.app.says(cid, "RESULT: ok")
            self.ends(sid)
        with open(path) as fh:
            self.assertEqual(sorted(json.load(fh)), sorted(cids[1:]))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        os.chmod(self.app.data, 0o500)
        self.addCleanup(os.chmod, self.app.data, 0o700)
        if os.geteuid():  # root may write there all the same.
            sid, cid = self.begin()
            self.app.says(cid, "RESULT: ok")
            self.assertEqual(self.ends(sid)[1], "ok")
            self.assertIn("conversations.json cannot be written (Permission denied)", self.lines)
        os.chmod(self.app.data, 0o700)
        self.assertEqual(sorted(os.listdir(self.app.data)), ["conversations.json", "token"])


class ProgramCase(SidecarCase):
    """The program itself, started the way the app does it."""

    def run_sidecar(self, port=None):
        self.port_of_sidecar = port or free_port()
        self.door = mock.Mock(server_port=self.port_of_sidecar)

    def stop_sidecar(self):
        pass  # boot() sees to it.

    def boot(self, folder=os.path.dirname(SIDECAR), **limits):
        with open(os.path.join(folder, "sidecar.json"), encoding="utf-8") as fh:
            config = json.load(fh)
        script, _port = config["args"]
        command = [sys.executable, script, str(self.port_of_sidecar)]
        if limits:
            code = "import runpy, sys; side = runpy.run_path(sys.argv[0]); " \
                   "side['main'].__globals__.update(%r); side['main']()" % limits
            command[1:2] = ["-c", "import sys; sys.argv[:1] = []; " + code, script]
        self.log = os.path.join(self.dir, "sidecar.log")
        with open(self.log, "ab") as log:
            self.proc = subprocess.Popen(
                command, cwd=folder, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        self.addCleanup(self.proc.wait)
        self.addCleanup(self.proc.kill)
        return self.proc

    def logged(self):
        return self.read(self.log)

    def read(self, *names):
        with open(os.path.join(*names), encoding="utf-8") as fh:
            return fh.read()


class ProgramTest(ProgramCase):
    def test_it_listens_here_only_and_keeps_its_secrets(self):
        self.boot()
        ready = "listening on 127.0.0.1:%d\n" % self.port_of_sidecar
        self.until(lambda: self.logged().endswith(ready))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            try:
                sock.connect(("192.0.2.1", 9))  # Sends nothing.
                here = sock.getsockname()[0]
            except OSError:
                here = "127.0.0.1"  # No network, so there is no other address.
        if not here.startswith("127."):
            with self.assertRaises(OSError):
                socket.create_connection((here, self.port_of_sidecar), timeout=2).close()

        self.app.tells = [(1, '{"error": "%s refused"}' % self.app.token, 0)]
        self.assertIn("[token] refused", self.fails())
        self.app.fault("ListConversations", 500, self.app.token)
        self.fails()
        self.app.fault("ListConversations", 500, {"code": "a private reason"})
        self.fails()
        sid, cid = self.begin("a private task")
        self.app.step(cid, "a private kind", "x", "a private status")
        self.until(lambda: "last step ?/?" in self.logged())
        self.app.says(cid, "a private answer", IDLE)
        self.ends(sid)
        self.assertGreaterEqual(self.entry(sid)["duration_sec"], 2)
        self.send(sid, "another private task")
        self.stop(sid)
        self.proc.kill()
        self.proc.wait()

        log = self.logged()
        self.assertIn("%s turn 1: RUN_STATE_IDLE, last step PLANNER_RESPONSE/DONE, final\n"
                      % cid[:8], log)
        self.assertNotIn(cid, log)
        self.assertNotIn(self.read(self.app.data, "token").strip(), log)
        self.assertNotIn(self.app.address, log)
        own = [self.log] + [os.path.join(self.app.data, n) for n in os.listdir(self.app.data)]
        for path in own:
            with open(path, "rb") as fh:
                self.assertNotIn(b"private", fh.read(), path)
        for place, _dirs, files in os.walk(self.dir):
            for name in files:
                with open(os.path.join(place, name), "rb") as fh:
                    self.assertNotIn(self.app.token.encode("ascii"), fh.read(), name)

    def test_a_port_that_is_taken(self):
        holder = socket.socket()
        self.addCleanup(holder.close)
        holder.bind(("127.0.0.1", self.port_of_sidecar))
        holder.listen(1)
        self.boot(PORT_SEC=0.1)
        self.until(lambda: "%d is taken" % self.port_of_sidecar in self.logged())
        time.sleep(0.5)
        self.assertIsNone(self.proc.poll())
        self.assertEqual(len(self.logged().splitlines()), 1)
        self.assertFalse(os.path.exists(os.path.join(self.app.data, "token")))
        holder.close()
        self.until(lambda: "listening on" in self.logged())
        self.begin()

    def test_it_ends_with_the_app(self):
        self.boot(CHECK_SEC=0.1)
        self.until(lambda: "listening on" in self.logged())
        time.sleep(0.5)
        self.assertIsNone(self.proc.poll())
        self.app.close()
        self.assertEqual(self.proc.wait(timeout=10), 1)
        self.assertTrue(self.logged().endswith("the app has gone\n"))

    def test_the_app_restarts_during_a_task(self):
        self.mod.REMOTE_POLL_SEC = self.mod.REMOTE_POLL_MAX_SEC = 1
        old = self.boot(CHECK_SEC=0.1, PORT_SEC=0.1)
        self.until(lambda: "listening on" in self.logged())
        sid, cid = self.begin()
        self.app.close()
        self.app.open()
        self.set_env(**self.app.env())
        self.boot(CHECK_SEC=0.1, PORT_SEC=0.1)  # While the old one still ends.
        self.assertEqual(old.wait(timeout=10), 1)
        self.app.says(cid, "RESULT: ok")
        self.assertEqual(self.ends(sid)[1], "ok")

    def test_it_does_not_run_without_the_app(self):
        with mock.patch.dict(os.environ):
            del os.environ["ANTIGRAVITY_EXECUTABLE_DATA_DIR"]
            self.assertEqual(self.boot().wait(timeout=10), 1)
        self.assertIn("The Antigravity app starts this program", self.logged())

    def test_a_folder_that_cannot_be_used(self):
        os.makedirs(os.path.join(self.app.data, "token"))
        self.assertEqual(self.boot().wait(timeout=10), 1)
        self.assertRegex(self.logged(), r"^\w+Error in line \d+\n")
        self.assertNotIn(self.dir, self.logged())


class FilesTest(ProgramCase):
    """The manifests, and the commands of the README."""

    def test_the_manifests(self):
        plugin = json.loads(self.read(PLUGIN, "plugin.json"))
        fields = {"$schema", "name", "displayName", "version", "description", "homepage",
                  "license"}
        self.assertEqual(set(plugin), fields)
        self.assertRegex(plugin["name"], r"^[a-z0-9]+(-[a-z0-9]+)*$")
        self.assertEqual(plugin["version"], load_sidecar().VERSION)
        sidecar = json.loads(self.read(PLUGIN, "sidecars", "a2a", "sidecar.json"))
        fields = {"display_name", "description", "command", "args", "restart_policy"}
        self.assertEqual(set(sidecar), fields)
        self.assertEqual((sidecar["command"], sidecar["restart_policy"]), ("python3", "always"))
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(SIDECAR), sidecar["args"][0])))

    def bash(self, script, home):
        script = script.replace("127.0.0.1:8977", "127.0.0.1:%d" % self.port)
        done = subprocess.run(["bash", "-c", script], cwd=home, capture_output=True,
                              env=dict(os.environ, HOME=home), timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, b""), script)
        return done.stdout.decode("utf-8")

    def tree(self, top):
        return sorted(os.path.relpath(os.path.join(place, name), top)
                      for place, _dirs, files in os.walk(top) for name in files
                      if not name.endswith(".pyc"))

    def test_the_readme(self):
        """Its steps, one after the other, in the home of nobody."""
        zh_copy, zh_try, copy, attempt = readme_blocks("bash")
        self.assertEqual((zh_copy, zh_try), (copy, attempt))
        [zh_entry, entry] = map(json.loads, readme_blocks("json"))
        self.assertEqual(zh_entry, entry)
        home = os.path.join(self.dir, "user")
        shutil.copytree(os.path.join(ROOT, "examples"), os.path.join(home, ".paihuo", "examples"))
        plugin = os.path.join(home, ".gemini", "config", "plugins", "paihuo")
        for _ in range(2):  # To install it, and to update it.
            self.assertEqual(self.bash(copy, home), "")
            self.assertEqual(self.tree(plugin), self.tree(PLUGIN))

        [item] = entry
        folder = os.path.join(plugin, "sidecars", "a2a")
        port = json.loads(self.read(folder, "sidecar.json"))["args"][1]
        self.assertEqual(item["url"], "http://127.0.0.1:%s/" % port)
        self.assertEqual(item["token_file"], "~/" + os.path.relpath(self.app.data, home) + "/token")
        with open(self.mod.A2A_TARGETS_PATH, "w") as fh:
            json.dump(entry, fh)
        self.assertEqual([t["name"] for t in self.mod.load_a2a_targets()], ["antigravity"])

        self.set_env(HOME=home)
        self.targets(dict(item, url="http://127.0.0.1:%d/" % self.port_of_sidecar))
        self.boot(folder)
        self.until(lambda: "listening on" in self.logged())
        with open(os.path.join(home, ".paihuo", "api-key.txt"), "w") as fh:
            fh.write(self.mod.API_KEY + "\n")
        sid = json.loads(self.bash(attempt, home))["sid"]
        self.until(lambda: self.entry(sid)["remote"]["task"])
        cid = self.entry(sid)["remote"]["context"]
        self.app.says(cid, "RESULT: ok")
        self.assertEqual(self.ends(sid)[1], "ok")

    def test_the_main_readme_names_the_same_target(self):
        for name in ("README.md", "README_zh.md"):
            text = self.read(ROOT, name)
            self.assertTrue("(examples/antigravity/README.md)" in text, name)
            self.assertTrue("`a2a:antigravity`" in text, name)


if __name__ == "__main__":
    unittest.main()
