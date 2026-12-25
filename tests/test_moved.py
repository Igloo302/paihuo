"""grokbot:desktop, gemini:web and doubao:desktop were a part of paihuo once.

They are plugins now. What /start says without the plugin, and what is left of
sessions from before.
"""

import os
import shutil
import time
import unittest
from unittest import mock

from tests.harness import PluginCase

MOVED = ("grokbot:desktop", "gemini:web", "doubao:desktop")
GROK, GEMINI, _DOUBAO = MOVED
OFF = "disabled by PAIHUO_EXPERIMENTAL"
HINT = (
    "%s is a plugin now, and it is not installed here: copy experimental/%s of the "
    "paihuo repository to plugins/%s and list it in plugins.json, see "
    "https://github.com/Igloo302/paihuo/tree/main/experimental"
)
OLD = (
    "this session is from before its target became a plugin: it can be read, but "
    "does not go on. Start a new one"
)


class MovedCase(PluginCase):
    def setUp(self):
        super().setUp()
        self.fake_island(
            "if args[0] == 'sessions' or '--list' in args:\n"
            "    print(json.dumps({'v': 1, 'targets': [], 'sessions': []}))\n"
            "else:\n"
            "    print('Island was asked')\n"
            "    sys.exit(3)\n"
        )

    def add_moved(self, name):
        """A plugin of this name. What it does is of no interest here."""
        [target] = [t.partition(":")[2] for t in MOVED if t.startswith(name + ":")]
        self.install(name, targets=[target], tier="experimental")


class StartTest(MovedCase):
    def test_without_the_plugin_it_says_how_to_install_it(self):
        for target in MOVED + ("grokbot:other", "gemini:", "doubao:"):
            name = target.partition(":")[0]
            hint = 400, {"error": HINT % (target, name, name)}
            self.enable()
            self.assertEqual(self.try_start(target), hint)
            self.add_moved(name)  # In the folder, but nobody has listed it.
            self.assertEqual(self.try_start(target), hint)
            shutil.rmtree(os.path.join(self.dir, "plugins"))
        self.assertEqual(self.mod.load_registry()["sessions"], {})

    def test_who_has_switched_it_off_is_not_invited(self):
        for value in ("0", "lab"):
            with mock.patch.dict(os.environ, PAIHUO_EXPERIMENTAL=value):
                for target in MOVED:
                    name = target.partition(":")[0]
                    off = 400, {"error": "unknown %s target: %s" % (name, OFF)}
                    self.assertEqual(self.try_start(target), off)
        with mock.patch.dict(os.environ, PAIHUO_EXPERIMENTAL="grokbot"):
            self.assertIn("is a plugin now", self.try_start(GROK)[1]["error"])

    def test_a_list_that_cannot_be_read(self):
        """The plugin may well be installed, so do not tell how to install it."""
        self.write_enabled('[{"name": "grokbot", "permission": "work"},]')
        for target in MOVED:
            status, payload = self.try_start(target)
            self.assertEqual((status, payload["error"]), (400, "plugin cannot be used"))
            self.assertIn("plugins.json is not valid JSON", payload["stderr"])

    def test_a_plugin_that_is_listed_and_cannot_be_used(self):
        self.enable("grokbot")
        refused = 400, {"error": "plugin cannot be used"}
        for prepare, words in (
            (lambda: None, "there is no plugins/grokbot/plugin.json"),
            (lambda: self.install("grokbot", api=2), "api is 2"),
        ):
            prepare()
            status, payload = self.try_start(GROK)
            self.assertIn(words, payload.pop("stderr"))
            self.assertEqual((status, payload), refused)

    def test_with_the_plugin_it_is_a_plugin_like_any_other(self):
        for target in MOVED:
            name = target.partition(":")[0]
            self.add_moved(name)
            self.enable(name)
            unknown = 400, {"error": "unknown %s target" % name}
            self.assertEqual(self.try_start(name + ":other"), unknown)
            sid = self.start(target)
            self.assertRegex(sid, "^acp-")
            self.assertEqual(self.wait(sid), "waiting_for_input")
            self.assertEqual(self.mod.local_kind(self.mod.registry_session(sid)), "acp")
            self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 200)
            self.wait(sid)
            self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
            [row] = [row for row in self.rows()[1]["sessions"] if row["sid"] == sid]
            self.assertEqual((row["target"], row["kind"]), (target, "acp"))

    def test_a_name_without_a_target_is_not_the_plugin(self):
        status, payload = self.try_start("grokbot")
        self.assertEqual((status, payload["exit_code"]), (200, 3))
        self.assertIn("Island was asked", payload["stdout"])


class OldSessionTest(MovedCase):
    """The registry still has sessions of the built-in targets."""

    def old(self, target, sid=None, days=0, **fields):
        """A session as it was recorded before the update; returns its sid."""
        kind = target.partition(":")[0]
        sid = sid or kind + "-0000-1"
        when = time.time() - days * 86400
        entry = {
            "kind": kind,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when)),
            "activity": "done",
            "result": "it is done",
            "expired": True,
            "settled": True,
        }
        self.mod.record_dispatch(sid, target, "batch", dict(entry, **fields))
        path = self.mod.acp_log_path(sid)
        with self.mod.open_private(path, os.O_TRUNC) as fh:
            fh.write("the old answer\nRESULT: it is done\n")
        os.utime(path, (when, when))
        return sid

    def post(self, route, sid):
        return self.call("POST", route, {"sid": sid, "text": "x"})

    def test_it_can_be_read_and_stopped_but_does_not_go_on(self):
        for target in MOVED:
            sid, kind = self.old(target), target.partition(":")[0]
            self.assertIn("the old answer", self.show(sid)["markdown"])
            self.assertEqual(self.result(sid)["result"], "it is done")
            self.assertEqual(self.wait(sid), "done")
            rows = {row["sid"]: row for row in self.rows()[1]["sessions"]}
            self.assertEqual((rows[sid]["kind"], rows[sid]["target"]), (kind, target))

            self.assertEqual(self.post("/send", sid), (410, {"error": OLD}))
            for route in ("/resume", "/restart"):
                no = 400, {"error": kind + " session cannot resume or restart"}
                self.assertEqual(self.post(route, sid), no)
            ended = 200, {"exit_code": 0, "stdout": "", "stderr": ""}
            self.assertEqual(self.post("/stop", sid), ended)
            self.assertEqual(self.result(sid)["result"], "it is done")

            self.assertEqual(self.post("/archive", sid)[0], 200)
            self.assertEqual(self.post("/send", sid), (410, {"error": OLD}))
            self.assertIn("the old answer", self.show(sid)["markdown"])

    def test_the_plugin_does_not_take_it_over(self):
        self.add_moved("grokbot")
        self.enable("grokbot")
        sid = self.old(GROK)
        self.assertEqual(self.post("/send", sid), (410, {"error": OLD}))

    def test_a_turn_that_was_running_during_the_update(self):
        busy = {"activity": "processing", "result": "", "expired": False, "settled": False}
        sids = [self.old(target, **busy) for target in MOVED]
        self.mod.recover_sessions()
        for sid in sids:
            self.assertEqual(self.wait(sid), "failed")
            self.assertEqual(self.result(sid)["result"], "FAIL paihuo restarted")

    def test_sids_that_are_unknown_or_ambiguous(self):
        for target in MOVED:
            kind = target.partition(":")[0]
            for number in "12":
                self.old(target, "%s-aaaa%s" % (kind, number))
            for sid, code in ((kind + "-aaaa", 409), (kind + "-zzzz", 404)):
                for route in ("/stop", "/archive", "/resume", "/restart", "/send"):
                    self.assertEqual(self.post(route, sid)[0], code, (route, sid))
                for route in ("/show?sid=", "/show?extract=result&sid=", "/wait?sid="):
                    self.assertEqual(self.call("GET", route + sid)[0], code, route)

    def test_the_clean_up_removes_it_with_its_log(self):
        old = [self.old(target, days=10) for target in MOVED]
        new = self.old(GROK, "grokbot-new-1")
        logs = [self.mod.acp_log_path(sid) for sid in old]
        self.assertTrue(all(map(os.path.exists, logs)))
        self.mod.remove_old_sessions(3)
        self.assertEqual(list(self.mod.load_registry()["sessions"]), [new])
        self.assertFalse(any(map(os.path.exists, logs)))

    def test_the_pictures_of_an_old_gemini_session(self):
        """In logs/images/<sid>, or where GEMINI_IMAGES_DIR said: that is of the user."""
        own = os.path.join(self.dir, "my-pictures")
        for sid, folder in (
            ("gemini-old-1", os.path.join(self.mod.LOGS_DIR, "images", "gemini-old-1")),
            ("gemini-old-2", own),
        ):
            os.makedirs(folder)
            path = os.path.join(folder, "gemini-1.png")
            with open(path, "wb") as fh:
                fh.write(b"picture")
            self.old(GEMINI, sid, days=10, files=[path], tab_url="https://gemini.google.com/app/1")
            self.assertEqual(self.show(sid)["files"], [path])
            self.assertEqual(self.result(sid)["files"], [path])
        self.mod.remove_old_sessions(3)
        self.assertEqual(self.mod.load_registry()["sessions"], {})
        self.assertEqual(os.listdir(os.path.join(self.mod.LOGS_DIR, "images")), [])
        self.assertEqual(os.listdir(own), ["gemini-1.png"])


if __name__ == "__main__":
    unittest.main()
