"""Files that a plugin hands back: which ones are listed, where, and for how long."""

import contextlib
import io
import json
import os
import shutil
import stat
import sys
import unittest
from unittest import mock
from urllib.parse import quote

from tests.harness import STUB_PLUGIN, PluginCase, ServerCase
from tests.test_cleanup import KEEP, OLD, Store

# What Python 3.9 does with a thousand folders in each other.
TOO_DEEP = mock.patch("shutil.rmtree", side_effect=RecursionError("too deep"))


class FilesCase(PluginCase):
    """The prompt tells the stub what to make and what to hand back."""

    def add_files(self, start="", **fields):
        heard = os.path.join(self.dir, "heard.txt")
        fields = dict({"targets": ["files"], "files": True}, **fields)
        self.add(args=[STUB_PLUGIN, heard, start], **fields)

    def folder(self, sid, *names):
        return os.path.join(self.mod.LOGS_DIR, "files", sid, *names)

    def begin(self, sid=None, **asked):
        """Start a turn, in a new session or in this one."""
        text = json.dumps(asked)
        if sid is None:
            return self.start("echo:files", text=text)
        status, payload = self.call("POST", "/send", {"sid": sid, "text": text})
        self.assertEqual(status, 200, payload)
        return sid

    def turn(self, sid=None, **asked):
        sid = self.begin(sid, **asked)
        self.assertEqual(self.wait(sid), "waiting_for_input")
        return sid

    def stop(self, sid):
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)

    def tool_show(self, **arguments):
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
        call["params"] = {"name": "show", "arguments": arguments}
        result = self.call("POST", "/mcp", call)[1]["result"]
        self.assertFalse(result["isError"], result)
        return json.loads(result["content"][0]["text"])

    def listed(self, sid):
        """The files of the latest turn. Everything that shows a session has to agree."""
        answers = [self.show(sid), self.result(sid), self.tool_show(sid=sid)]
        answers.append(self.tool_show(sid=sid, extract="result"))
        files = [answer.get("files") for answer in answers]
        self.assertEqual(files, files[:1] * 4)
        self.assertNotEqual(files[0], [])  # Without files there is no such field.
        return files[0]

    def told(self, method):
        """What _meta.paihuo said in the last message with this method."""
        found = [m for m in map(json.loads, self.messages()) if m["method"] == method]
        return found[-1]["params"]["_meta"]["paihuo"]

    @contextlib.contextmanager
    def refused(self, sid, count):
        """Inside, paihuo says that of so many files, and nothing else on stderr."""
        with self.stderr() as said:
            yield
        self.assertEqual(said(), ["%s: a file of the plugin is not listed" % sid] * count)


class ListedTest(FilesCase):
    def test_files_in_the_folder_of_the_session(self):
        self.add_files()
        names = ["a b.png", "sub/c.txt", "\u00fc.txt"]
        hand = ["file://$F/a%20b.png", "file://localhost$F/sub/c.txt"]
        hand += ["file://$F/%C3%BC.txt", "file://$F/a%20b.png", "file://$F/sub/../a%20b.png"]
        sid = self.turn(make=names, hand=hand)
        self.assertEqual(self.listed(sid), [self.folder(sid, name) for name in names])
        self.assertEqual(self.result(sid)["result"], "turn 1")
        self.assertEqual(self.show(sid)["markdown"], "RESULT: turn 1\n")
        told = {"target": "files", "permission": "work", "files": self.folder(sid)}
        self.assertEqual(self.told("session/new"), told)
        self.assertTrue(os.path.isabs(told["files"]))
        self.assertEqual(stat.S_IMODE(os.stat(told["files"]).st_mode), 0o700)

    def test_names_of_real_files_that_are_not_printable(self):
        """A screenshot of macOS, wide and fixed spaces, and an emoji of several."""
        self.add_files()
        names = ["9.41\u202fAM.png", "\u62a5\u544a\u3000\u7ec8\u7a3f.pdf", "a\u00a0b.png"]
        names.append("\U0001f468\u200d\U0001f469\u200d\U0001f467.png")
        sid = self.turn(make=names, hand=["file://$F/" + quote(name) for name in names])
        self.assertEqual(self.listed(sid), [self.folder(sid, name) for name in names])

    def test_one_spelling_of_the_path(self):
        """macOS has more than one way to the same folder."""
        self.add_files()
        sid = self.turn(make=["a.png"])
        folder = self.folder(sid)
        here = os.stat(folder)
        ways = ["/.vol/%d/%d" % (here.st_dev, here.st_ino)]
        ways += ["/System/Volumes/Data" + folder, folder.replace("/files/", "/FILES/")]
        ways = [way + "/a.png" for way in ways if os.path.exists(way + "/a.png")]
        if not ways:
            self.skipTest("there is only one way here")
        self.turn(sid, hand=["file://" + way for way in ways])
        self.assertEqual(self.listed(sid), [self.folder(sid, "a.png")])

    def test_what_is_not_listed(self):
        self.add_files()
        odd = ["a%sb.png" % sign for sign in "\1\t\n\r\x1b\x1f\x7f\x85\x9f\u2028\u2029"]
        sid = self.turn(make=["a b.png", "\ufffd.png"] + odd)
        with contextlib.suppress(OSError):  # Only some systems have such names.
            open(self.folder(sid, "\udcff.png"), "w").close()
        os.mkfifo(self.folder(sid, "fifo"))
        outside = os.path.join(self.dir, "api-key.txt")
        self.assertTrue(os.path.isfile(outside))
        near = os.path.relpath(self.folder(sid, "a b.png"))  # From where paihuo runs.
        bad = [
            "file://" + outside,
            "file://$F/../../../api-key.txt",
            "file://$F/link",
            "file://$F/link-to-a-bad-name",
            "file://$F/a-bad%0alink",
            "file://$F",
            "file://$F/none.png",
            "file://$F/fifo",
            "http://localhost$F/a%20b.png",
            "file://elsewhere$F/a%20b.png",
            "$F/a%20b.png",
            "file:" + quote(near),
            "file:a%20b.png",
            "file://$F/a%20b.png?x",
            "file://$F/a%20b.png#x",
            "file://$F/" + "./" * 2500 + "a%20b.png",
            "file://$F/a%20b.png%00",
            "file://$F/%ff.png",
            "file://$F/\udcff.png",
            "file://$F/\ud800",
            "file://[",
            "",
            None,
            7,
            {},
        ] + ["file://$F/" + quote(name) for name in odd]
        links = {"link": outside, "link-to-a-bad-name": "$F/a\nb.png"}
        links["a-bad\nlink"] = "$F/a b.png"
        with self.refused(sid, len(bad)):
            self.turn(sid, link=links, hand=bad)
        self.assertIsNone(self.listed(sid))
        self.assertEqual(self.result(sid)["result"], "turn 2")
        self.assertIn(sid, self.mod.load_registry()["sessions"])

    def test_a_link_that_cannot_be_read(self):
        self.add_files()
        sid = self.turn(make=["a.png"])
        os.symlink(self.mod.REGISTRY_PATH, self.folder(sid, "link"))
        os.symlink(self.dir, self.folder(sid, "sub"))
        try:
            for name in ("link", "sub"):
                os.chmod(self.folder(sid, name), 0, follow_symlinks=False)
        except (NotImplementedError, OSError):
            self.skipTest("links have no mode of their own here")
        hand = ["file://$F/link", "file://$F/sub/registry.json", "file://$F/a.png"]
        with self.refused(sid, 2):
            self.turn(sid, hand=hand)
        self.assertEqual(self.listed(sid), [self.folder(sid, "a.png")])

    def test_a_link_inside_the_folder_counts_as_its_file(self):
        self.add_files()
        hand = ["file://$F/link", "file://$F/a.png"]
        sid = self.turn(make=["a.png"], link={"link": "$F/a.png"}, hand=hand)
        self.assertEqual(self.listed(sid), [self.folder(sid, "a.png")])

    def test_the_folder_of_another_session(self):
        self.add_files()
        other = self.turn(make=["a.png"])
        sid = self.turn(make=["b.png"])
        with self.refused(sid, 1):
            self.turn(sid, hand=["file://$F/../%s/a.png" % other, "file://$F/b.png"])
        self.assertEqual(self.listed(sid), [self.folder(sid, "b.png")])

    def test_a_folder_that_the_plugin_replaces_with_a_link(self):
        self.add_files()
        sid = self.turn()
        elsewhere = os.path.join(self.dir, "elsewhere")
        os.rename(self.folder(sid), elsewhere)
        os.symlink(elsewhere, self.folder(sid))
        with self.refused(sid, 2):
            self.turn(sid, make=["a.png"], hand=["file://$F/a.png", "file://%s/a.png" % elsewhere])
        self.assertIsNone(self.listed(sid))

    def test_the_user_may_keep_all_files_elsewhere(self):
        self.add_files()
        elsewhere = os.path.join(self.dir, "elsewhere")
        os.mkdir(elsewhere)
        os.symlink(elsewhere, os.path.join(self.mod.LOGS_DIR, "files"))
        sid = self.turn(make=["a.png"], hand=["file://$F/a.png"])
        self.assertEqual(self.listed(sid), [os.path.join(elsewhere, sid, "a.png")])

    def test_no_more_than_twenty(self):
        self.add_files()
        names = ["%02d.png" % number for number in range(25)]
        sid = self.turn()
        with self.refused(sid, 5):
            self.turn(sid, make=names, hand=["file://$F/" + name for name in names])
        self.assertEqual(self.listed(sid), [self.folder(sid, name) for name in names[:20]])

    def test_long_names_leave_room_for_the_answer(self):
        """/show drops what does not fit into its limit, also the text."""
        self.add_files()
        sid = self.turn()
        for turn, sign in enumerate('n"\\', 2):  # The last two are two in JSON.
            with self.subTest(sign):
                names = ["%02d" % number + sign * 248 for number in range(20)]
                paths = [self.folder(sid, name) for name in names]
                while len(json.dumps(paths)) > self.mod.FILES_CHARS_MAX:
                    paths.pop()
                hand = ["file://$F/" + quote(name) for name in names]
                with self.refused(sid, 20 - len(paths)):
                    self.turn(sid, make=names, hand=hand)
                self.assertEqual(self.listed(sid), paths)
                self.assertEqual(self.show(sid)["markdown"], "RESULT: turn %d\n" % turn)

    def test_without_the_field_nothing_is_different(self):
        """Other ACP agents may well send links to files."""
        here = "file://" + self.mod.REGISTRY_PATH
        self.start("acp:ok")  # So that there is such a file.
        heard = os.path.join(self.dir, "heard.txt")
        agent = {"name": "files", "cmd": sys.executable, "permission": "work"}
        agent["args"] = [STUB_PLUGIN, heard, "as-files"]
        with open(self.mod.ACP_TARGETS_PATH, "w") as fh:
            json.dump([agent], fh)
        with self.refused("", 0):
            for field in ({"files": False}, {"files": None}):
                self.add_files(**field)
                self.assertIsNone(self.listed(self.turn(hand=[here])))
                told = {"target": "files", "permission": "work"}
                self.assertEqual(self.told("session/new"), told)
            sid = self.start("acp:files", text=json.dumps({"hand": [here]}))
            self.wait(sid)
            self.assertIsNone(self.listed(sid))
        self.assertFalse(os.path.exists(os.path.join(self.mod.LOGS_DIR, "files")))


class TurnTest(FilesCase):
    """How long a list and a folder last."""

    def test_every_turn_has_a_list_of_its_own(self):
        self.add_files()
        sid = self.turn(make=["a.png"], hand=["file://$F/a.png"])
        self.assertEqual(self.listed(sid), [self.folder(sid, "a.png")])
        self.assertIsNone(self.listed(self.turn(sid)))
        self.assertTrue(os.path.isfile(self.folder(sid, "a.png")))
        self.turn(sid, hand=["file://$F/a.png"])
        self.assertEqual(self.listed(sid), [self.folder(sid, "a.png")])

    def test_an_idle_session_that_is_stopped_keeps_its_list(self):
        self.add_files()
        sid = self.turn(make=["a.png"], hand=["file://$F/a.png"])
        self.stop(sid)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.listed(sid), [self.folder(sid, "a.png")])

    def test_a_turn_that_is_stopped_keeps_what_came_before(self):
        self.add_files()
        sid = self.turn(make=["a.png"], hand=["file://$F/a.png"])
        self.begin(sid, make=["b.png"], hand=["file://$F/b.png"], hang=True)
        self.until(lambda: self.show(sid)["items"])
        self.assertIsNone(self.listed(sid))  # Not while the turn runs.
        self.stop(sid)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "stopped early")
        self.assertEqual(self.listed(sid), [self.folder(sid, "b.png")])

    def test_a_session_with_a_single_turn(self):
        self.add_files(multi_turn=False)
        sid = self.begin(make=["a.png"], hand=["file://$F/a.png"])
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.listed(sid), [self.folder(sid, "a.png")])

    def test_a_turn_whose_end_waits_for_room_on_the_disk(self):
        """Whoever hears that it is over reads its files at once, and maybe never again."""
        for fields in ({}, {"multi_turn": False}):
            self.add_files(**fields)
            repair = self.full_disk()
            sid = self.begin(make=["a.png"], hand=["file://$F/a.png"])
            self.assertIn(self.wait(sid), ("waiting_for_input", "done"))
            self.assertEqual(self.mod.registry_session(sid)["activity"], "processing")
            self.assertEqual(self.listed(sid), [self.folder(sid, "a.png")])
            repair()
            self.mod.record_ends()

    def test_another_process_gets_the_same_folder(self):
        for way in ("resume", "load"):
            with self.subTest(way):
                self.add_files(way)
                sid = self.turn(make=["a.png", "sub/c.png"], hand=["file://$F/a.png"])
                self.stop(sid)
                # session/load hands back once more all that is in the folder.
                with self.refused(sid, 0):
                    self.assertIsNone(self.listed(self.turn(sid, make=["b.png"])))
                told = {"target": "files", "permission": "work", "files": self.folder(sid)}
                self.assertEqual(self.told("session/" + way), told)
                self.turn(sid, hand=["file://$F/b.png", "file://$F/a.png"])
                wanted = [self.folder(sid, name) for name in ("b.png", "a.png")]
                self.assertEqual(self.listed(sid), wanted)

    def test_a_start_that_fails_leaves_no_folder(self):
        self.add_files("no-session")
        status, payload = self.try_start("echo:files")
        self.assertEqual((status, payload["error"]), (502, "acp start failed"))
        self.assertIn('"files": "/', self.messages()[1])  # It had one.
        self.assertEqual(os.listdir(os.path.join(self.mod.LOGS_DIR, "files")), [])
        with TOO_DEEP, contextlib.redirect_stderr(io.StringIO()):
            status, payload = self.try_start("echo:files")
        self.assertEqual((status, payload["error"]), (502, "acp start failed"))

    def test_a_message_that_fails_leaves_the_folder(self):
        self.add_files("resume")
        sid = self.turn(make=["a.png"])
        self.stop(sid)
        self.add_files("crash")
        status, payload = self.call("POST", "/send", {"sid": sid, "text": "{}"})
        self.assertEqual((status, payload["error"]), (502, "acp reopen failed"))
        self.assertEqual(sorted(os.listdir(self.folder(sid))), ["a.png", "own.json"])


class OldFilesTest(Store, ServerCase):
    """The clean-up of old sessions."""

    KINDS = ("files", "images")

    def setUp(self):
        super().setUp()
        self.elsewhere = self.path("elsewhere")
        self.make(self.elsewhere, "acp-old", "keep.png")

    def make(self, *parts):
        path = os.path.join(*parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.write_file(path, OLD)
        return path

    def clean(self):
        """One pass over a session that is old enough; returns stderr."""
        self.add("acp-old")
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.mod.remove_old_sessions(KEEP)
        return said.getvalue()

    def test_the_folders_go_with_the_logs(self):
        for kind in self.KINDS:
            self.make(self.path("logs", kind), "acp-old", "sub", "a.png")
            os.symlink(self.elsewhere, self.path("logs", kind, "acp-old", "link"))
            self.make(self.path("logs", kind), "acp-new", "a.png")
        self.add("acp-new", days=1)
        self.assertEqual(self.clean(), "")
        self.assertRemoved("acp-old")
        for kind in self.KINDS:
            self.assertEqual(os.listdir(self.path("logs", kind)), ["acp-new"])
        self.assertEqual(os.listdir(self.elsewhere), ["acp-old"])
        self.assertTrue(os.path.exists(self.path("elsewhere", "acp-old", "keep.png")))

    def test_what_is_kept_elsewhere_stays_there(self):
        for kind in self.KINDS:
            for depth in (("logs", kind), ("logs", kind, "acp-old")):
                with self.subTest(depth):
                    link = self.path(*depth)
                    os.makedirs(os.path.dirname(link), exist_ok=True)
                    os.symlink(self.path("elsewhere", *depth[2:]), link)
                    self.assertEqual(self.clean(), "")
                    self.assertRemoved("acp-old")
                    kept = self.path("elsewhere", "acp-old", "keep.png")
                    self.assertTrue(os.path.exists(kept))
                    os.unlink(link)
                    shutil.rmtree(self.path("logs", kind), True)

    def test_a_folder_that_cannot_be_removed_keeps_the_session(self):
        for kind in self.KINDS:
            with self.subTest(kind):
                stuck = self.make(self.path("logs", kind), "acp-old")
                said = self.clean()
                self.assertRegex(said, "^cannot remove old files: .*\n$")
                self.assertIn("acp-old", self.registry()["sessions"])
                os.unlink(stuck)
                self.assertEqual(self.clean(), "")
                self.assertRemoved("acp-old")

    def test_folders_that_are_read_only_go_as_well(self):
        """Such as those of an unpacked archive."""
        mode = os.stat(self.elsewhere).st_mode
        for kind in self.KINDS:
            top = self.path("logs", kind, "acp-old")
            self.make(top, "zip", "sub", "a.png")
            os.symlink(self.elsewhere, os.path.join(top, "zip", "link"))
            os.chmod(os.path.join(top, "zip", "sub"), 0)
            os.chmod(os.path.join(top, "zip"), 0o555)
            os.chmod(top, 0o555)
        self.assertEqual(self.clean(), "")
        self.assertRemoved("acp-old")
        for kind in self.KINDS:
            self.assertEqual(os.listdir(self.path("logs", kind)), [])
        self.assertEqual(os.stat(self.elsewhere).st_mode, mode)

    def test_folders_that_are_too_deep_keep_only_their_session(self):
        self.make(self.path("logs", "files"), "acp-old", "a.png")
        with TOO_DEEP:
            said = self.clean()
        self.assertEqual(said, "cannot remove old files: too deep\n" * 2)
        self.assertIn("acp-old", self.registry()["sessions"])


if __name__ == "__main__":
    unittest.main()
