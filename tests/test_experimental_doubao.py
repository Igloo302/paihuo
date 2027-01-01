"""experimental/doubao: the plugin through a real paihuo, and its page module."""

import os
import subprocess
import sys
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
FAULT = "FAIL acp error -32000: "
SWITCHED = FAULT + "Doubao Work switched from the cloud to this computer"
NOWHERE = ", and its page does not say where the task runs"
ALLOW = 'To let it use this computer, set "permission": "work" for doubao in plugins.json'


def block(kind, text="", name=None, inside=None):
    """A part of a message, as the page module reads it."""
    return {"id": name, "parent": inside, "type": kind, "text": text}


def says(text, **more):
    return block(10000, text, **more)


# What it does before it answers: tools, and in between it says what comes next.
STEPS = [
    block(10040, name="thought"),
    says("They want a list.", inside="thought"),
    says("I look it up.\nRESULT: not yet"),
    block(10008, name="code"),
    says("print(1)\nRESULT: printed", inside="code"),
    says("Now I write it down."),
    block(10019),
    says("One more look."),
    block(10086, name="mcp"),
]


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
            ({"doubao_cloud_ok": False}, "cloud mode switch failed", 0, 0),
            ({"doubao_signed_in": False}, "not signed in", 0, 0),
            ({"doubao_quota_spent": SPENT}, "quota exhausted", 0, 1),
        ):
            with self.subTest(settings=settings):
                stub = self.new_stub(**settings)
                self.assertIn(words, self.fails(stub))
                happened = [len(stub.happened(kind)) for kind in ("STOP", "SEND")]
                self.assertEqual(happened, [stops, sends])

    def test_tools_in_the_cloud_do_not_end_the_turn(self):
        """The answer is what comes after the last one, whatever the permission is."""
        for permission in ("readonly", "work"):
            self.enable("doubao", permission=permission)
            stub = self.new_stub(doubao_work=STEPS, answer_sec=0.5)
            ended = self.ends(self.start(self.target))
            self.assertEqual(ended, ("done", "ok 1", "answer 1\nRESULT: ok 1"))
            self.assertEqual(stub.happened("STOP"), [])

    def test_tools_that_take_long_are_no_silence(self):
        self.mod.ACP_TURN_SILENCE_SEC = 1
        self.new_stub(doubao_work=STEPS, answer_sec=3)
        self.assertEqual(self.ends(self.start(self.target))[:2], ("done", "ok 1"))

    def test_a_turn_that_ends_with_a_tool_has_no_answer(self):
        """What it has said before that is not taken for one."""
        result = self.fails(self.new_stub(doubao_work=STEPS, reply=""))
        self.assertIn("ended with a tool (调用 MCP) and wrote no answer after it", result)
        self.assertIn("What it has written is in the window of Doubao Work", result)

    def test_a_turn_that_the_app_itself_calls_failed(self):
        """What it has written until then does not count, not even a RESULT: line."""
        broken = '{"code": 5, "message": "sandbox crashed"}'
        for work, end, words in (
            (STEPS, dict(status="failed", reason="error", error=broken), "failed, error, " + broken),
            (STEPS, dict(status="user_break", reason="user_break"), "user_break"),
            (STEPS, dict(reason="", error=broken), broken),
            ([], dict(reason="error"), "error"),
        ):
            result = self.fails(self.new_stub(doubao_work=work, doubao_end=end))
            self.assertIn("did not finish the task (%s)" % words, result)
            self.assertIn("What it has written is in the window of Doubao Work", result)
        result = self.fails(self.new_stub(reply="", doubao_end={"error": broken}))
        self.assertIn("did not finish the task (succeed, %s)" % broken, result)

    def test_an_error_that_the_app_got_over(self):
        end = {"reason": "SUCCEED", "error": '{"code": 5}'}
        self.new_stub(doubao_work=STEPS, doubao_end=end)
        self.assertEqual(self.ends(self.start(self.target))[:2], ("done", "ok 1"))

    def switch(self, **settings):
        """A task whose tools run in the cloud at first, and then on this computer."""
        stub = self.new_stub(doubao_work=STEPS, answer_sec=None)
        sid = self.start(self.target)
        self.until(lambda: stub.pages["doubao"].polls > len(STEPS), 15)
        for name, value in settings.items():
            setattr(stub, name, value)
        return stub, sid

    def test_a_switch_to_this_computer_stops_the_task(self):
        self.enable("doubao", permission="readonly")
        self.copy(LOCAL_SETTLE_SEC=0.2)
        for settings, reason in (
            ({"doubao_runtime": "local"}, SWITCHED),
            (
                {"doubao_runtime": "local", "doubao_mode": "本地电脑"},
                SWITCHED + " (本地电脑)",
            ),
            # Only what is chosen for the next task, so that is all it can say.
            (
                {"doubao_runtime": "", "doubao_mode": "本地运行"},
                FAULT + "Doubao Work is set to 本地运行" + NOWHERE,
            ),
            (
                {"doubao_runtime": "", "doubao_mode": ""},
                FAULT + "Doubao Work uses a tool (调用 MCP)" + NOWHERE,
            ),
        ):
            stub, sid = self.switch(**settings)
            reason += "; task stopped. " + ALLOW
            self.assertEqual(self.ends(sid), ("failed", reason, ""))
            self.assertEqual(len(stub.happened("STOP")), 1)

    def test_a_tool_for_local_files_needs_a_sign_of_the_cloud_at_once(self):
        self.enable("doubao", permission="readonly")
        self.copy(LOCAL_SETTLE_SEC=600)
        for kind, tool in ((10028, "打开本地文件夹"), (10063, "读写本地文件")):
            work = [block(kind), block(10008)]
            for mode in ("", "云端运行"):
                stub = self.new_stub(
                    doubao_work=work, doubao_runtime="", doubao_mode=mode, answer_sec=None
                )
                reason = FAULT + "Doubao Work uses a tool (%s)" % tool + NOWHERE
                self.assertEqual(self.fails(stub), reason + "; task stopped. " + ALLOW)
                self.assertEqual(len(stub.happened("STOP")), 1)
            stub = self.new_stub(doubao_work=work)
            self.assertEqual(self.ends(self.start(self.target))[:2], ("done", "ok 1"))

    def test_an_answer_that_may_be_from_this_computer_is_not_taken(self):
        self.enable("doubao", permission="readonly")
        self.copy(LOCAL_SETTLE_SEC=600)
        for settings, reason in (
            ({"doubao_mode": "本地电脑"}, "is set to 本地电脑"),
            ({"doubao_mode": "", "doubao_work": STEPS}, "uses a tool (调用 MCP)"),
        ):
            stub = self.new_stub(doubao_runtime="", answer_sec=0.1, **settings)
            ended = "; it has finished, and its answer is not used. "
            whole = FAULT + "Doubao Work " + reason + NOWHERE + ended + ALLOW
            self.assertEqual(self.fails(stub), whole)

    def test_an_answer_without_a_tool_can_come_from_anywhere(self):
        self.enable("doubao", permission="readonly")
        self.new_stub(doubao_mode="", doubao_runtime="", answer_sec=0.1)
        self.assertEqual(self.ends(self.start(self.target))[:2], ("done", "ok 1"))

    def test_it_does_not_say_stopped_if_nothing_could_be_stopped(self):
        self.enable("doubao", permission="readonly")
        stub, sid = self.switch(doubao_runtime="local", stops=False)
        may = "; it may still be running: look at the window of Doubao Work. "
        self.assertEqual(self.ends(sid), ("failed", SWITCHED + may + ALLOW, ""))
        self.assertEqual(stub.happened("STOP"), [])

    def test_run_by_hand_does_not_ask_for_a_permission_that_it_never_reads(self):
        self.enable("doubao", permission="work")
        self.new_stub(doubao_runtime="local", answer_sec=None)
        done = subprocess.run(
            [sys.executable, self.page_path, "run", "hello"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        said = done.stderr.decode("utf-8")
        self.assertEqual((done.returncode, done.stdout), (1, b""), said)
        self.assertIn("switched from the cloud to this computer; task stopped", said)
        self.assertNotIn("plugins.json", said)

    def test_with_work_it_may_go_on_on_this_computer(self):
        self.enable("doubao", permission="work")
        self.copy(LOCAL_SETTLE_SEC=0.2)
        for settings in (
            {"doubao_runtime": "local", "doubao_mode": "本地电脑"},
            {"doubao_runtime": "", "doubao_mode": "本地电脑"},
            {"doubao_runtime": "", "doubao_mode": ""},
        ):
            stub, sid = self.switch(**settings)
            seen = stub.pages["doubao"].polls
            time.sleep(0.5)  # Longer than it takes to be sure of a switch.
            self.until(lambda: stub.pages["doubao"].polls > seen + 3, 15)
            stub.answer_sec = 0
            self.assertEqual(self.ends(sid)[:2], ("done", "ok 1"))
            self.assertEqual(stub.happened("STOP"), [])

    def test_with_work_it_still_begins_in_the_cloud(self):
        self.enable("doubao", permission="work")
        stub = self.new_stub(doubao_cloud_ok=False)
        self.assertIn("cloud mode switch failed", self.fails(stub))
        self.assertEqual(stub.happened("SEND"), [])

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

    def test_a_task_is_stopped_if_the_control_was_there_and_is_gone(self):
        db = self.page
        for look, stopped in (
            (mock.Mock(side_effect=[False, True, True, False, False]), True),
            (lambda *_args: False, False),
            (lambda *_args: True, False),  # The app does not listen.
            (mock.Mock(side_effect=db.DoubaoError("gone")), False),
        ):
            short = dict(STOP_TRY_SEC=0.3, STOP_AGAIN_SEC=0.001)
            with mock.patch.multiple(db, _stop_once=look, **short):
                self.assertIs(db._stop_task(1, self.dir), stopped)

    def test_poll_errors_after_stop_do_not_report_stopped(self):
        db = self.page
        short = dict(STOP_TRY_SEC=0.1, STOP_AGAIN_SEC=0.001)
        for prefix in ([True], [True, False]):
            calls = []

            def flaky(*_args, _prefix=prefix, _calls=calls):
                idx = len(_calls)
                _calls.append(idx)
                if idx < len(_prefix):
                    return _prefix[idx]
                raise db.DoubaoError("connection lost")

            with self.subTest(prefix=prefix), mock.patch.multiple(db, _stop_once=flaky, **short):
                self.assertIs(db._stop_task(1, self.dir), False)
                self.assertGreater(len(calls), len(prefix))

        # A transient error resets the quiet count, and later clean polls still confirm stop.
        recovered = mock.Mock(side_effect=[True, db.DoubaoError("blip"), False, False])
        with mock.patch.multiple(db, _stop_once=recovered, **short):
            self.assertIs(db._stop_task(1, self.dir), True)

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

    def test_the_answer_is_the_text_after_the_last_tool(self):
        tool, inner = block(10016, name="t"), block(10008, name="i", inside="t")
        thought = block(10040, name="think")
        for blocks, answer in (
            ([], ("", "")),
            ([says("a"), says("b")], ("ab", "")),
            ([thought, says("hm", inside="think"), says("a")], ("a", "")),
            ([says("a"), tool, says("b"), says("c")], ("bc", "调用工具")),
            ([says("a"), tool], ("", "调用工具")),
            # A tool or a text inside a tool is a part of that, also if it comes late.
            ([tool, says("a"), inner, says("x", inside="i")], ("a", "运行代码")),
            # A thought with a tool in it.
            (
                [says("a"), thought, block(10086, inside="think"), says("b")],
                ("b", "调用 MCP"),
            ),
            # All of it inside something else that this module does not know.
            (
                [block(7, name="s"), says("a", inside="s"), block(10016, inside="s")]
                + [says("b", inside="s")],
                ("b", "调用工具"),
            ),
            # Blocks that name each other, or one that is not there, end nothing.
            ([block(7, name="x", inside="y"), block(7, name="y", inside="x")], ("", "")),
            ([says("a", inside="gone")], ("a", "")),
        ):
            self.assertEqual(self.page.read_blocks(blocks), answer, blocks)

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
