"""experimental/grokbot: the plugin through a real paihuo, and its page module."""

import threading
import time
import unittest
from unittest import mock

from tests.experimental import ExperimentalCase, PageTests, load_page
from tests.harness import ROOT, free_port
from tests.stub_cdp import Dropped, FakeSocket, PageError, StubDevTools


class GrokbotCase(ExperimentalCase):
    name = "grokbot"
    done = "waiting_for_input"

    def send(self, sid, text="go on"):
        reply = self.post("/send", sid, text=text)
        self.assertEqual(reply[0], 200, reply)

    def bots(self):
        """The bots that got a prompt, one after the other."""
        return [where for kind, where, _text in self.stub.log if kind == "SEND"]


class SharedTest(PageTests, GrokbotCase):
    pass


class BotTest(GrokbotCase):
    def test_the_model_names_the_bot_and_the_session_stays_with_it(self):
        body = {"model": "foo", "folder": self.dir, "effort": "high"}
        status, payload = self.try_start(self.target, **body)
        self.assertEqual((status, payload["ignored"]), (200, ["folder", "effort"]))
        sid = payload["sid"]
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 1"))
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 2"))
        # It has ended, but the chat with the bot is still there.
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.send(sid, "and again")
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 3"))
        self.assertEqual(self.bots(), ["b2"] * 3)
        self.assertEqual(self.stub.happened("SEND")[-1], ("SEND", "and again"))
        self.assertEqual(self.post("/archive", sid)[0], 200)
        self.assertEqual(self.post("/send", sid, text="x")[0], 410)

    def test_without_a_model_it_is_the_bot_with_the_name_of_the_app(self):
        self.ends(self.start(self.target))
        self.assertEqual(self.bots(), ["b1"])

    def test_an_unknown_bot_is_refused_with_the_names_of_the_others(self):
        self.assertIn("Bots: Grok Bot, Foo", self.refused(model="nobody"))
        self.assertEqual(self.bots(), [])

    def test_a_question_of_the_bot(self):
        self.new_stub(asks=True, reply="Which one?")
        sid = self.start(self.target)
        activity, result, text = self.ends(sid)
        self.assertEqual((activity, result), (self.done, "FAIL needs_input"))
        self.assertIn("Which one?", text)
        self.stub.asks, self.stub.reply = False, "RESULT: the first"
        self.send(sid, "the first")
        self.assertEqual(self.ends(sid)[1], "the first")

    def test_a_question_with_a_result_keeps_it(self):
        self.new_stub(asks=True)
        self.assertEqual(self.ends(self.start(self.target))[1], "ok 1")


class SendingTest(GrokbotCase):
    def test_nothing_is_sent_after_a_stop_while_the_chat_loads(self):
        stubs = []
        for route in ("/stop", "/archive"):
            stub = self.new_stub(open_sec=3)
            stubs.append(stub)
            sid = self.start(self.target)
            self.until(lambda: stub.pages["grok"].sending, 15)
            began = time.monotonic()
            self.assertEqual(self.post(route, sid)[0], 200)
            self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))
            self.assertLess(time.monotonic() - began, 2.5)
        time.sleep(3.6)
        self.assertEqual([stub.happened("SEND") for stub in stubs], [[], []])

    def test_a_stop_or_an_error_before_grok_bot_returns_the_key(self):
        stub = self.new_stub(key_sec=3, answer_sec=None)
        sid = self.start(self.target)
        self.until_sent()
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.ends(sid)[:2], ("done", "FAIL stopped"))
        self.assertEqual(len(stub.happened("STOP")), 1)
        for fault in (Dropped(), PageError("the page is broken")):
            stub = self.new_stub(faults=[fault], answer_sec=None)
            self.assertEqual(self.ends(self.start(self.target))[0], "failed")
            self.assertEqual(stub.faults, [])
            self.assertEqual(stub.happened("SEND", "STOP")[1:], [("STOP", "")])

    def test_a_lost_prompt_fails_soon(self):
        self.copy(SEND_CHECK_SEC=0.5)
        stub = self.new_stub(sends=False)
        reason = "the prompt did not show up in the chat with Grok Bot"
        result = "FAIL acp error -32000: " + reason
        self.assertEqual(self.ends(self.start(self.target)), ("failed", result, ""))
        self.assertEqual(stub.happened("SEND"), [])


class AppTest(GrokbotCase):
    """Grok Bot is not open, or not as the plugin needs it."""

    def setUp(self):
        super().setUp()
        self.cdp_port = free_port()
        self.use_port(self.cdp_port)

    def open_window(self):
        """What the app does once it is opened: `open` here only makes a note."""
        self.until(self.opened, 15)
        self.window = StubDevTools(self.cdp_port)
        self.addCleanup(self.window.close)
        self.window.add_grok_bot()

    def test_a_closed_app_is_opened_for_a_task_and_only_then(self):
        self.assertIn(self.target, self.ids())
        self.assertEqual(self.opened(), [])
        app = threading.Thread(target=self.open_window)
        app.start()
        sid = self.start(self.target)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 1"))
        app.join()
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 2"))
        [line] = self.opened()  # Only once: then it is open.
        self.assertIn("-a %s --args" % self.dir, line)
        self.assertIn("--remote-debugging-port=%d" % self.cdp_port, line)
        self.assertIn("--remote-debugging-address=127.0.0.1", line)

    def test_an_app_without_its_debug_port_is_not_quit(self):
        self.program(self.dir + "/tools/pgrep", "exit 0\n")
        words = "open without debug port %d. Quit it" % self.cdp_port
        self.assertIn(words, self.refused())
        self.assertEqual(self.opened(), [])


class PageModuleTest(unittest.TestCase):
    """grokbot_desktop.py alone."""

    def setUp(self):
        self.page = load_page("grokbot")

    def test_the_app_outlives_the_plugin_and_shares_no_pipe_with_it(self):
        with mock.patch.object(self.page.subprocess, "Popen") as started:
            self.page._start_app()
        options = started.call_args[1]
        self.assertEqual(options["stdin"], self.page.subprocess.DEVNULL)
        self.assertIs(options["start_new_session"], True)
        self.assertNotIn("env", options)  # That of a plugin is filtered already.

    def test_an_app_that_never_opens_its_port(self):
        page = self.page
        with mock.patch.multiple(
            page, APP_PATH=ROOT, list_targets=lambda port=None: None,
            _pgrep_running=lambda: False, _start_app=mock.Mock(),
        ):
            with self.assertRaisesRegex(page.GrokbotError, "never opened"):
                page.launch(timeout=0)
            page._start_app.assert_called_once_with()

    def test_helpers_and_ws_safety(self):
        gb = self.page
        bots = [
            {"id": "1", "name": "Alpha"},
            {"id": "2", "name": "Grok Bot"},
            {"id": "3", "name": "Beta"},
        ]
        self.assertEqual(gb.pick_bot(bots)["id"], "2")
        self.assertEqual(gb.pick_bot(bots[:1])["id"], "1")
        self.assertEqual(gb.pick_bot(bots, "3")["name"], "Beta")
        self.assertEqual(gb.pick_bot(bots, "alp")["id"], "1")
        with self.assertRaises(gb.GrokbotError):
            gb.pick_bot(bots, "missing")
        self.assertEqual(gb.extract_result("a\nRESULT: first\nRESULT: last\n"), "last")
        self.assertIsNone(gb.extract_result("no marker"))

        ws = gb._WS.__new__(gb._WS)
        ws.sock = FakeSocket()
        ws._send_pong(b"x" * 200)
        self.assertEqual(ws.sock.sent[1] & 0x7F, 125)

        fake = FakeSocket()
        with mock.patch.object(gb.socket, "create_connection", return_value=fake):
            with self.assertRaises(gb.GrokbotError):
                gb._WS("ws://127.0.0.1:9999/test")
        self.assertTrue(fake.closed)

        for bad_url in (
            "wss://127.0.0.1:9999/test",
            "http://127.0.0.1:9999/test",
            "ws://example.com:9999/test",
        ):
            with mock.patch.object(gb.socket, "create_connection") as dial:
                with self.assertRaises(gb.GrokbotError):
                    gb._WS(bad_url)
                dial.assert_not_called()


if __name__ == "__main__":
    unittest.main()
