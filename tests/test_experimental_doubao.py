"""experimental/doubao: the plugin through a real paihuo, and its page module."""

import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests.experimental import ExperimentalCase, PageTests, load_page
from tests.harness import free_port
from tests.stub_cdp import FakeSocket, StubDevTools

WORK = "/Applications/DoubaoWork.app/Contents/MacOS/DoubaoWork"
SPENT = "本月额度已用完，下个月恢复为你服务。\n升级正式订阅"


class DoubaoCase(ExperimentalCase):
    name = "doubao"
    done = "done"

    def fails(self, stub):
        """The result of a turn that fails and shows no answer."""
        activity, result, text = self.ends(self.start(self.target))
        self.assertEqual((activity, text), ("failed", ""), stub.log)
        return result


class SharedTest(PageTests, DoubaoCase):
    pass


class TurnTest(DoubaoCase):
    def test_one_question_and_one_answer(self):
        body = {"model": "auto", "folder": self.dir, "effort": "high"}
        status, payload = self.try_start(self.target, **body)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["ignored"], ["folder", "model", "effort"])
        sid = payload["sid"]
        self.assertEqual(self.ends(sid)[0], "done")
        no = 400, {"error": "acp session cannot send"}
        self.assertEqual(self.post("/send", sid, text="more"), no)

    def test_safety_guards_stop_and_fail(self):
        for settings, words, stops, sends in (
            ({"doubao_acts": ["运行代码"], "answer_sec": None}, "运行代码", 1, 1),
            ({"doubao_runtime": "local", "answer_sec": None}, "local", 1, 1),
            (
                {"doubao_mode": "本地电脑", "doubao_runtime": "", "answer_sec": 0.1},
                "本地电脑",
                0,
                1,
            ),
            ({"doubao_cloud_ok": False}, "cloud mode switch failed", 0, 0),
            ({"doubao_signed_in": False}, "not signed in", 0, 0),
            ({"doubao_quota_spent": SPENT}, "quota exhausted", 0, 1),
        ):
            with self.subTest(settings=settings):
                stub = self.new_stub(**settings)
                self.assertIn(words, self.fails(stub))
                happened = [len(stub.happened(kind)) for kind in ("STOP", "SEND")]
                self.assertEqual(happened, [stops, sends])

    def test_an_empty_answer_is_a_fault(self):
        reason = "FAIL acp error -32000: the answer is empty"
        self.assertEqual(self.fails(self.new_stub(reply=" ")), reason)

    def test_the_hint_to_sign_in_can_be_copied(self):
        result = self.fails(self.new_stub(doubao_signed_in=False))
        self.assertIn("Run: python3 %s launch and sign in" % self.page_path, result)

    def test_nothing_is_sent_after_a_stop_while_the_page_loads(self):
        stub = self.new_stub(load_sec=3)
        sid = self.start(self.target)
        began = time.monotonic()
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))
        self.assertLess(time.monotonic() - began, 2.5)
        time.sleep(3.5)
        self.assertEqual(stub.happened("SEND"), [])

    def test_a_lost_prompt_fails_soon(self):
        self.copy(SEND_CHECK_SEC=0.5)
        for fault, reason in (
            ("sends", "the prompt did not show up in Doubao Work"),
            ("types", "the prompt could not be typed into the editor"),
        ):
            stub = self.new_stub(**{fault: False})
            self.assertEqual(self.fails(stub), "FAIL acp error -32000: " + reason)
            self.assertEqual(stub.happened("SEND"), [])


class AppTest(DoubaoCase):
    """Doubao Work is not open, or not as the plugin needs it."""

    def setUp(self):
        super().setUp()
        self.cdp_port = free_port()
        self.use_port(self.cdp_port)
        # No bundle: that would be opened with the real /usr/bin/open.
        os.environ["DOUBAO_APP"] = app = os.path.join(self.dir, "tools", "doubao")
        self.program(app, 'echo "$*" >> "%s/opened.txt"\n' % self.dir)

    def open_window(self):
        """What the app does once it is opened."""
        self.until(self.opened, 15)
        self.window = StubDevTools(self.cdp_port)
        self.addCleanup(self.window.close)
        self.window.add_doubao()

    def test_a_closed_app_is_opened_for_a_task_and_only_then(self):
        self.assertIn(self.target, self.ids())
        self.assertEqual(self.opened(), [])
        app = threading.Thread(target=self.open_window)
        app.start()
        self.assertEqual(self.ends(self.start(self.target))[:2], ("done", "ok 1"))
        app.join()
        self.assertEqual(self.ends(self.start(self.target))[:2], ("done", "ok 2"))
        [line] = self.opened()  # Only once: then it is open.
        self.assertIn("--remote-debugging-port=%d" % self.cdp_port, line)
        self.assertIn("--remote-debugging-address=127.0.0.1", line)
        # Next to plugins/, where an update of the plugin does not remove it.
        profile = os.path.join(self.dir, "doubao-profile")
        self.assertIn("--user-data-dir=" + profile, line)
        self.assertEqual(os.stat(profile).st_mode & 0o777, 0o700)

    def opened_with(self, profile):
        """How a task opens the app with this DOUBAO_PROFILE."""
        app = threading.Thread(target=self.open_window)
        app.start()
        with mock.patch.dict(os.environ, DOUBAO_PROFILE=profile):
            self.ends(self.start(self.target))
        app.join()
        return self.opened()[0]

    def test_another_profile(self):
        profile = os.path.join(self.dir, "mine")
        self.assertIn("--user-data-dir=" + profile, self.opened_with(profile))

    def test_a_profile_that_is_not_absolute_is_in_the_folder_of_paihuo(self):
        """Not in workspace/, where a plugin runs, and other agents too."""
        profile = os.path.join(self.dir, "mine")
        self.assertIn("--user-data-dir=" + profile, self.opened_with("mine"))
        self.assertEqual(os.listdir(self.mod.WORKSPACE_DIR), [])

    def test_an_app_without_its_debug_port_is_not_quit(self):
        self.program(self.dir + "/tools/ps", "echo %s\n" % WORK)
        os.environ["DOUBAO_APP"] = self.dir
        result = self.fails(self.stub)
        self.assertIn("without debug port %d" % self.cdp_port, result)
        self.assertIn("Quit it and try again", result)
        self.assertEqual(self.opened(), [])


class PageModuleTest(unittest.TestCase):
    """doubao_desktop.py alone."""

    def setUp(self):
        self.page = load_page("doubao")
        folder = tempfile.TemporaryDirectory(prefix="paihuo-test-")
        self.addCleanup(folder.cleanup)
        self.dir = os.path.realpath(folder.name)

    def test_the_app_outlives_the_plugin_and_shares_no_pipe_with_it(self):
        with mock.patch.object(self.page.subprocess, "Popen") as started:
            self.page._start_app(profile_dir=os.path.join(self.dir, "profile"))
        options = started.call_args[1]
        self.assertEqual(options["stdin"], self.page.subprocess.DEVNULL)
        self.assertIs(options["start_new_session"], True)
        self.assertNotIn("env", options)  # That of a plugin is filtered already.

    def test_an_app_that_is_open_and_one_that_never_opens_its_port(self):
        db, copies = self.page, [WORK]
        profile = os.path.join(self.dir, "profile")
        with mock.patch.multiple(
            db,
            APP_PATH=self.dir,
            find_running_port=lambda *_a, **_kw: None,
            _port_is_open=lambda _port: False,
            _running_copies=lambda: copies,
            _start_app=mock.Mock(),
        ):
            with self.assertRaisesRegex(db.DoubaoError, "Quit it and try again") as raised:
                db.launch(timeout=0, profile_dir=profile)
            self.assertIn(self.dir, str(raised.exception))  # Which app has to be quit.
            db._start_app.assert_not_called()
            copies = []
            with self.assertRaisesRegex(db.DoubaoError, "never opened"):
                db.launch(timeout=0, profile_dir=profile)
            db._start_app.assert_called_once_with(db.CDP_PORT, profile)

    def test_the_other_doubao_app_does_not_matter(self):
        """Doubao and Doubao Work are two apps, and only one of them is started."""
        db = self.page
        plain = "/Applications/Doubao.app/Contents/MacOS/Doubao"
        listed = mock.Mock(returncode=0, stdout="/sbin/launchd\n%s\n%s --x\n" % (WORK, plain))
        for app, copies in (
            ("/Applications/DoubaoWork.app", [WORK]),
            (WORK, [WORK]),
            ("/Applications/Doubao.app", [plain + " --x"]),
            ("/opt/other", [WORK, plain + " --x"]),  # Nobody knows which one that is.
        ):
            with mock.patch.object(db, "APP_PATH", app), mock.patch.object(
                db.subprocess, "run", lambda *_a, **_kw: listed
            ):
                self.assertEqual(db._running_copies(), copies, app)

    def test_helpers_and_ws_safety(self):
        db = self.page
        self.assertTrue(db.is_chat_url("doubaowork://doubaowork-chat/chat/123"))
        self.assertTrue(db.is_chat_url("chrome://doubao-chat/chat"))
        self.assertFalse(db.is_chat_url("https://example.com"))
        self.assertTrue(db.owns([{"type": "page", "url": "doubaowork://doubaowork-chat/chat"}]))
        self.assertFalse(db.owns([{"type": "page", "url": "https://example.com"}]))
        self.assertFalse(db._line_matches_app("/Library/Input Methods/DoubaoIme.app/Contents/MacOS/DoubaoIme", ""))
        self.assertFalse(db._line_matches_app(WORK + " --type=renderer", ""))
        self.assertTrue(db._line_matches_app(WORK + " --user-data-dir=/tmp/x", ""))
        self.assertTrue(db._line_matches_app("/Applications/Doubao.app/Contents/MacOS/Doubao", ""))
        self.assertEqual(db.extract_result("a\nRESULT: first\nRESULT: last\n"), "last")
        self.assertIsNone(db.extract_result("no marker"))
        self.assertIsNotNone(db.spent_notice(SPENT))
        self.assertIsNone(db.spent_notice("这里只是提到额度已用完，但这是一段正常回复。"))

        with open(os.path.join(self.dir, "DevToolsActivePort"), "w", encoding="utf-8") as fh:
            fh.write("50707\n/devtools/browser/abc\n")
        self.assertEqual(db._profile_active_port(self.dir), 50707)

        ws = db._WS.__new__(db._WS)
        ws.sock = FakeSocket()
        ws._send_pong(b"z" * 200)
        self.assertEqual(ws.sock.sent[1] & 0x7F, 125)

        fake = FakeSocket()
        with mock.patch.object(db.socket, "create_connection", return_value=fake):
            with self.assertRaises(db.DoubaoError):
                db._WS("ws://127.0.0.1:9999/test")
        self.assertTrue(fake.closed)

        for bad_url in (
            "wss://127.0.0.1:9999/test",
            "http://127.0.0.1:9999/test",
            "ws://example.com:9999/test",
        ):
            with mock.patch.object(db.socket, "create_connection") as dial:
                with self.assertRaises(db.DoubaoError):
                    db._WS(bad_url)
                dial.assert_not_called()


if __name__ == "__main__":
    unittest.main()
