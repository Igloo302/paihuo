"""grokbot:desktop and gemini:web through a real paihuo, against tests/stub_cdp.py."""

import contextlib
import functools
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.harness import ServerCase, free_port, http_json, load_module, write_state_dir
from tests.stub_cdp import GEMINI_START, Dropped, PageError, StubDevTools

GROK, GEMINI = BOTH = ("grokbot:desktop", "gemini:web")
DOUBAO = "doubao:desktop"
ALL_BRIDGES = (GROK, GEMINI, DOUBAO)
OF_THE_USER = GEMINI_START + "/of-the-user"


class PageCase(ServerCase):
    """The bridges find the stub where the programs would be."""

    def setUp(self):
        super().setUp()
        self.grok, self.gemini, self.doubao = (
            self.mod.grokbot_desktop,
            self.mod.gemini_web,
            self.mod.doubao_desktop,
        )
        self.grok.APP_PATH = self.dir  # Something that exists.
        self.grok._start_app = lambda: self.fail("it would start Grok Bot")
        self.grok._pgrep_running = lambda: False
        self.doubao.APP_PATH = self.dir  # Something that exists.
        self.doubao.PROFILE_DIR = os.path.join(self.dir, "doubao-profile")
        self.doubao._start_app = lambda *_a, **_kw: self.fail("it would start Doubao Work")
        self.doubao._running_copies = lambda: []
        for bridge in (self.grok, self.gemini):
            bridge.SETTLE_SEC = 0.2
            bridge.POLL_SEC = 0.05
        self.doubao.POLL_SEC = 0.05
        self.gemini.HISTORY_SETTLE_SEC = 0.5
        self.gemini.READY_SETTLE_SEC = 0.0
        self.gemini.PASTE_SETTLE_SEC = 0.0
        self.gemini.IMG_DL_BTN_GRACE_SEC = 0.0
        self.gemini.TRANSIENT_RETRY_DELAY_SEC = 0.0
        for bridge in (self.grok, self.gemini, self.doubao):
            # A real page needs a moment after a click. This one has always done it already.
            pause = bridge._pause
            bridge._pause = lambda event, seconds=0, pause=pause: pause(event, min(seconds, 0.05))
            bridge.STOP_AGAIN_SEC = 0.05
        self.gemini._MANAGED_TABS.clear()
        self.gemini._OWN_CHROME_LAUNCHED = False
        self.gemini._LAST_ACTIVITY = None
        self.new_stub()

    def new_stub(self, **settings):
        """Another browser in place of the last one."""
        stub = self.stub = StubDevTools()
        self.addCleanup(stub.close)
        self.grok.CDP_PORT = self.gemini.CDP_PORT = self.doubao.CDP_PORT = stub.port
        for name, value in settings.items():
            self.assertTrue(hasattr(stub, name), name)
            setattr(stub, name, value)
        stub.add_grok_bot()
        stub.add_doubao()
        return stub

    def until(self, check, limit=15):
        deadline = time.monotonic() + limit
        while not check():
            self.assertLess(time.monotonic(), deadline, self.stub.log)
            time.sleep(0.01)

    def until_sent(self, count=1):
        self.until(lambda: len(self.stub.happened("SEND")) >= count)

    def post(self, route, sid, **fields):
        return self.call("POST", route, dict({"sid": sid}, **fields))

    def send(self, sid, text="go on", status=200):
        reply = self.post("/send", sid, text=text)
        self.assertEqual(reply[0], status, reply)
        return reply[1]

    def ends(self, sid):
        """(activity, result, text) once the turn is over."""
        activity = self.wait(sid, 25)
        return activity, self.result(sid)["result"], self.show(sid)["markdown"]


class TurnTest(PageCase):
    def test_a_task_and_a_follow_up(self):
        for target in BOTH:
            stub = self.new_stub()
            sid = self.start(target, text='say "hi"\nin two lines')
            self.assertEqual(self.ends(sid)[:2], ("done", "ok %d" % stub.count))
            text = "answer %d\nRESULT: ok %d" % (stub.count + 1, stub.count + 1)  # Before it is there.
            self.send(sid, "and again")
            self.assertEqual(self.ends(sid), ("done", text[-4:], text))
            sent = [("SEND", 'say "hi"\nin two lines'), ("SEND", "and again")]
            self.assertEqual(stub.happened("SEND", "STOP", "DELETE"), sent)
            places = {where for kind, where, _text in stub.log if kind == "SEND"}
            self.assertEqual(places, {"b1"} if target == GROK else {"tab1"})

    def test_the_model_names_the_bot(self):
        self.ends(self.start(GROK, model="foo"))
        self.assertEqual(self.stub.log[0][:2], ("SEND", "b2"))

    def test_the_address_of_gemini_may_be_the_bare_host(self):
        self.gemini.GEMINI_URL = "https://gemini.google.com"
        sid = self.start(GEMINI)
        self.assertEqual(self.ends(sid)[:2], ("done", "ok 2"))
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], ("done", "ok 3"))
        self.assertEqual(len(self.stub.happened("OPEN")), 1)

    def test_a_proxy_is_not_asked_for_this_computer(self):
        proxies = dict.fromkeys(("http_proxy", "HTTP_PROXY"), "http://127.0.0.1:1")
        with mock.patch.dict(os.environ, proxies):
            os.environ.pop("no_proxy", None)
            os.environ.pop("NO_PROXY", None)
            with mock.patch("urllib.request._opener", None):  # It keeps old settings.
                for target in BOTH:
                    self.assertEqual(self.ends(self.start(target))[0], "done", target)

    def test_a_follow_up_goes_to_the_bot_that_start_has_named(self):
        port, self.grok.CDP_PORT = self.grok.CDP_PORT, 1
        self.grok._pgrep_running = lambda: True
        sid = self.start(GROK, model="Foo")
        self.assertIn("Quit it and try again", self.ends(sid)[1])
        self.grok.CDP_PORT = port
        self.send(sid)
        self.assertEqual(self.ends(sid)[0], "done")
        self.assertEqual(self.stub.log[0][:2], ("SEND", "b2"))


class StopTest(PageCase):
    def test_nothing_is_sent_after_a_stop_while_the_page_loads(self):
        stubs = []
        for target, slow, route in (
            (GROK, "load_sec", "/stop"),
            (GROK, "open_sec", "/archive"),
            (GEMINI, "load_sec", "/stop"),
            (GEMINI, "load_sec", "/archive"),
        ):
            with self.subTest(target=target, slow=slow, route=route):
                stub = self.new_stub(**{slow: 3})
                sid = self.start(target)
                began = time.monotonic()
                if target == GEMINI:
                    self.until(lambda: "tab1" in stub.pages)
                elif slow == "open_sec":
                    self.until(lambda: stub.pages["grok"].sending)
                self.assertEqual(self.post(route, sid)[0], 200)
                self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))
                self.assertLess(time.monotonic() - began, 2.5)
                stubs.append(stub)
        time.sleep(3.6)
        for stub in stubs:
            self.assertEqual(stub.happened("SEND", "TYPE"), [])

    def test_a_stop_before_the_answer_shows_that_it_can_be_stopped(self):
        self.grok.STOP_AGAIN_SEC = self.gemini.STOP_AGAIN_SEC = 0.3  # As for a user: seven tries take longer than that.
        for target in BOTH:
            stub = self.new_stub(busy_after_sec=0.8, answer_sec=None)
            sid = self.start(target)
            self.until_sent()
            self.assertEqual(self.post("/stop", sid)[0], 200)
            self.assertEqual(self.ends(sid)[:2], ("done", "FAIL stopped"))
            self.assertEqual(len(stub.happened("STOP")), 1, target)

    def test_a_stop_or_an_error_before_grok_bot_returns_the_key(self):
        stub = self.new_stub(key_sec=3, answer_sec=None)
        sid = self.start(GROK)
        self.until_sent()
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.ends(sid)[:2], ("done", "FAIL stopped"))
        self.assertEqual(len(stub.happened("STOP")), 1)
        for fault in (Dropped(), PageError("the page is broken")):
            stub = self.new_stub(faults=[fault], answer_sec=None)
            self.assertEqual(self.ends(self.start(GROK))[0], "failed")
            self.assertEqual(stub.faults, [])
            self.assertEqual(stub.happened("SEND", "STOP")[1:], [("STOP", "")])

    def test_a_page_that_hangs_holds_up_neither_stop_nor_the_shutdown(self):
        self.mod.BRIDGE_STOP_WAIT_SEC = 0.5
        self.grok.STOP_TRY_SEC = self.gemini.STOP_TRY_SEC = 1
        for shutdown in (False, True):
            for target in BOTH:
                stub = self.new_stub(answer_sec=None)
                sid = self.start(target)
                self.until_sent()
                stub.frozen = True
                began = time.monotonic()
                if shutdown:
                    self.mod.stop_all("paihuo stopped")
                    self.mod.STOPPING.clear()
                else:
                    self.assertEqual(self.post("/stop", sid)[0], 200)
                self.assertLess(time.monotonic() - began, 5, target)
                reason = "FAIL paihuo stopped" if shutdown else "FAIL stopped"
                self.assertEqual(self.ends(sid)[1], reason)

    def test_the_time_limit_stops_the_answer(self):
        self.mod.GROKBOT_TURN_HARD_SEC = self.mod.GEMINI_TURN_HARD_SEC = 1
        for target in BOTH:
            stub = self.new_stub(answer_sec=None)
            sid = self.start(target)
            self.assertEqual(self.ends(sid)[:2], ("failed", "FAIL timeout after 1s"))
            self.assertEqual(len(stub.happened("STOP")), 1, target)

    def test_a_few_failed_polls_do_not_end_the_turn(self):
        for target in BOTH:
            for fault in (Dropped(), PageError("Promise was collected")):
                stub = self.new_stub(answer_sec=0.5)
                # The first poll of Gemini counts the answers before the prompt.
                stub.faults = [None] * 3 + [fault] * 3
                self.assertEqual(self.ends(self.start(target))[0], "done", target)
                self.assertEqual(stub.faults, [])
                self.assertEqual(len(stub.happened("SEND")), 1)

    def test_too_many_failed_polls_stop_the_answer(self):
        for target in BOTH:
            stub = self.new_stub(answer_sec=None)
            sid = self.start(target)
            self.until_sent()
            stub.faults = [PageError("the page is broken")] * 1000
            failed = ("failed", "FAIL the page is broken", "")
            self.assertEqual(self.ends(sid), failed, target)
            self.assertEqual(len(stub.happened("STOP")), 1, target)


class NotSentTest(PageCase):
    def test_a_lost_prompt_fails_soon(self):
        for bridge in (self.grok, self.gemini):
            bridge.SEND_CHECK_SEC = 0.5
        for target, fault, reason in (
            (GROK, "sends", "FAIL the prompt did not show up in the chat with Grok Bot"),
            (GEMINI, "sends", "FAIL the prompt was not sent: it is still in the editor"),
            (GEMINI, "types", "FAIL the prompt could not be typed into the editor"),
        ):
            self.mod.GROKBOT_TURN_HARD_SEC = self.mod.GEMINI_TURN_HARD_SEC = 20
            stub = self.new_stub(**{fault: False})
            ended = self.ends(self.start(target))
            self.assertEqual(ended, ("failed", reason, ""))
            self.assertEqual(stub.happened("SEND"), [])


class ConversationTest(PageCase):
    """gemini:web /send, after something has happened to the tab."""

    def talked(self, **settings):
        """(stub, sid, tab) after a first turn."""
        stub = self.new_stub(reply="RESULT: tests pass", **settings)
        sid = self.start(GEMINI)
        self.assertEqual(self.ends(sid)[1], "tests pass")
        stub.reply = "Sorry, I cannot do that."
        return stub, sid, stub.pages["tab1"]

    def test_an_earlier_answer_is_not_taken_for_the_new_one(self):
        self.gemini.HISTORY_SETTLE_SEC = 2
        stub, sid, tab = self.talked(history_sec=0.5, history_polls=2)
        earlier = stub.chats[tab.url] = ["one", "two", "RESULT: tests pass"]
        del stub.pages["tab1"]
        self.send(sid, "now deploy it")
        self.assertEqual(self.ends(sid), ("done", "", stub.reply))
        opened = [("OPEN", GEMINI_START), ("OPEN", tab.url)]
        self.assertEqual(stub.happened("OPEN"), opened)
        self.assertEqual(stub.chats[tab.url], earlier)
        self.assertEqual(earlier[3:], [stub.reply])

    def test_nothing_is_sent_into_a_conversation_that_does_not_load(self):
        stub, sid, _tab = self.talked()
        del stub.pages["tab1"]
        stub.history_sec = 60
        self.gemini.LOAD_TIMEOUT_SEC = 2
        self.send(sid)
        activity, result, _text = self.ends(sid)
        self.assertEqual(activity, "failed")
        self.assertIn("earlier messages", result)
        self.assertEqual(len(stub.happened("SEND")), 1)

    def test_a_message_after_a_stop_that_has_left_no_answer(self):
        self.gemini.LOAD_TIMEOUT_SEC = 2
        stub = self.new_stub(answer_sec=None)
        sid = self.start(GEMINI)
        self.until_sent()
        self.post("/stop", sid)
        self.ends(sid)
        tab, stub.answer_sec = stub.pages["tab1"], 0
        stub.chats[tab.url] = []
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], ("done", "ok 3"))
        self.assertEqual(stub.happened("OPEN"), [("OPEN", GEMINI_START)])

    def test_a_tab_that_shows_something_else_is_left_alone(self):
        for elsewhere in ("https://mail.example/new", OF_THE_USER):
            stub, sid, tab = self.talked()
            address, tab.url, tab.draft = tab.url, elsewhere, "Dear"
            self.send(sid)
            self.assertEqual(self.ends(sid)[2], stub.reply)
            self.assertEqual((tab.url, tab.draft), (elsewhere, "Dear"))
            [_first, (_kind, new_tab, _url)] = [e for e in stub.log if e[0] == "OPEN"]
            self.assertEqual(stub.log[-1][:2], ("SEND", new_tab))
            self.assertEqual(stub.happened("OPEN")[-1], ("OPEN", address))

    def test_a_tab_that_shows_something_else_during_the_answer(self):
        """That is not the result, and the next message does not go there."""
        self.gemini.STOP_TRY_SEC = 0.5
        for turn, elsewhere in (
            (1, OF_THE_USER),
            (2, OF_THE_USER),
            (1, GEMINI_START),
            (1, "https://mail.example/new"),
        ):
            stub = self.new_stub(answer_sec=None)
            stub.chats[OF_THE_USER] = ["private one", "RESULT: private two"]
            sid = self.start(GEMINI)
            self.until(lambda: self.mod.registry_session(sid).get("tab_url"))
            tab = stub.pages["tab1"]
            address = tab.url
            if turn == 2:
                stub.answer_sec = 0
                self.assertEqual(self.ends(sid)[0], "done")
                stub.answer_sec = None
                self.send(sid)
                self.until_sent(2)
            tab.visit(elsewhere)
            tab.draft = "Dear"
            activity, result, text = self.ends(sid)
            self.assertEqual((activity, text), ("failed", ""))
            self.assertIn("another site or conversation", result)
            stub.answer_sec = 0
            self.send(sid)
            self.assertEqual(self.ends(sid)[0], "done")
            self.assertEqual((tab.url, tab.draft), (elsewhere, "Dear"))
            self.assertEqual(stub.happened("OPEN")[1:], [("OPEN", address)])

    def test_a_tab_that_shows_something_else_before_the_prompt(self):
        stub, sid, tab = self.talked()
        self.gemini.HISTORY_SETTLE_SEC = 2
        stub.chats[OF_THE_USER] = ["private one"]
        stub.faults = [None, None]
        self.send(sid)
        self.until(lambda: not stub.faults)  # It has polled twice.
        tab.visit(OF_THE_USER)
        self.assertIn("another site or conversation", self.ends(sid)[1])
        self.assertEqual(len(stub.happened("TYPE")), 1)

    def test_a_stop_does_not_cut_off_an_answer_for_the_user(self):
        stub, sid, tab = self.talked()
        stub.answer_sec = None
        self.send(sid)
        self.until_sent(2)
        tab.visit(OF_THE_USER)
        tab.begin(tab.id, "a question of the user")
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.ends(sid)[:2], ("done", "FAIL stopped"))
        self.assertEqual(stub.happened("STOP"), [])


class LaunchTest(PageCase):
    """python3 gemini_web.py launch, and the DevToolsActivePort of the other Chrome."""

    def setUp(self):
        super().setUp()
        self.gemini.CDP_PORT = free_port()
        self.gemini.CHROME_BIN = sys.executable
        self.gemini.CHROME_PROFILE = os.path.join(self.dir, "chrome-profile")

    def everyday_chrome(self, port):
        path = os.path.join(self.dir, "DevToolsActivePort")
        with open(path, "w") as fh:
            fh.write("%d\n/devtools/browser/stub\n" % port)
        self.gemini.DEVTOOLS_ACTIVE_PORT_PATHS = (path,)

    def launch(self):
        """What it returns, and the arguments of the Chrome that it starts."""
        started = []

        def popen(args, **_options):
            started.append(args[1:])
            self.addCleanup(StubDevTools(self.gemini.CDP_PORT).close)

        with mock.patch.object(self.gemini.subprocess, "Popen", popen):
            return self.gemini.launch_profile_chrome(), started

    def test_launch_looks_only_at_its_own_port(self):
        for port in (free_port(), self.stub.port):
            self.everyday_chrome(port)
            self.gemini.CDP_PORT = free_port()
            launched, [args] = self.launch()
            expected = {"port": self.gemini.CDP_PORT, "launched": True, "mode": "http"}
            self.assertEqual(launched, expected)
            for arg in (
                "--remote-debugging-port=%d" % self.gemini.CDP_PORT,
                "--remote-debugging-address=127.0.0.1",
                "--user-data-dir=" + self.gemini.CHROME_PROFILE,
            ):
                self.assertIn(arg, args)
            self.assertEqual(self.launch(), (dict(expected, launched=False), []))

    def test_launch_starts_no_chrome_if_its_port_is_taken(self):
        self.stub.http = False
        self.everyday_chrome(self.stub.port)
        self.gemini.CDP_PORT = self.stub.port
        with mock.patch.object(self.gemini.subprocess, "Popen") as popen:
            with self.assertRaises(self.gemini.GeminiWebError) as raised:
                self.gemini.launch_profile_chrome(timeout=1)
        self.assertIn("GEMINI_CDP_PORT", str(raised.exception))
        popen.assert_not_called()
        self.assertEqual(self.ends(self.start(GEMINI))[0], "done")

    def test_a_port_file_counts_only_if_something_answers(self):
        self.everyday_chrome(free_port())
        self.assertFalse(self.gemini.cdp_status()["ok"])
        self.assertIn("not reachable", self.ends(self.start(GEMINI))[1])
        self.everyday_chrome(self.stub.port)
        self.assertEqual(self.gemini.cdp_status()["mode"], "active_port")
        self.assertEqual(self.ends(self.start(GEMINI))[0], "done")


class ClosedAppTest(PageCase):
    """The program is there but not open: paihuo opens it, and that is no fault."""

    def setUp(self):
        super().setUp()
        self.gemini.CHROME_BIN = sys.executable
        self.gemini.CHROME_PROFILE = os.path.join(self.dir, "chrome-profile")
        os.mkdir(self.gemini.CHROME_PROFILE)  # `gemini_web.py launch` was used before.
        self.starts = []
        self.grok._start_app = lambda: self.open_app(self.grok)
        self.doubao._start_app = lambda *_args: self.open_app(self.doubao)
        for bridge in (self.grok, self.gemini, self.doubao):
            bridge.CDP_PORT = free_port()

    def popen(self, args, **options):
        self.chrome = args, options
        self.open_app(self.gemini)

    def open_app(self, bridge):
        """What a start of this program does. Without a stub nothing answers."""
        self.starts.append(bridge)
        if self.answers:
            stub = StubDevTools(bridge.CDP_PORT)
            self.addCleanup(stub.close)
            stub.add_grok_bot()
            stub.add_doubao()

    def turn(self, target):
        with mock.patch.object(self.gemini.subprocess, "Popen", self.popen):
            return self.ends(self.start(target))[:2]

    def test_a_closed_program_is_listed_and_opened_for_a_task(self):
        self.answers = True
        counts = self.call("GET", "/health")[1]["targets"]
        self.assertEqual([counts[k] for k in ("grokbot", "gemini", "doubao")], [1, 1, 1])
        ids = [row["id"] for row in self.rows("/targets")[1]["targets"]]
        self.assertLessEqual(set(ALL_BRIDGES), set(ids))
        self.assertEqual(self.starts, [])
        for target, bridge in zip(ALL_BRIDGES, (self.grok, self.gemini, self.doubao)):
            self.assertEqual(self.turn(target)[0], "done", target)
            self.assertEqual(self.starts.pop(), bridge)
            self.assertEqual(self.starts, [])
        self.assertEqual(self.turn(GEMINI)[0], "done")
        self.assertEqual(self.starts, [], "it is open already")

    def test_chrome_gets_no_token_and_outlives_paihuo(self):
        self.answers = True
        self.mod.TOKEN_ENV_NAMES.add("PAIHUO_TEST_TOKEN")
        with mock.patch.dict(os.environ, PAIHUO_TEST_TOKEN="secret"):
            self.assertEqual(self.turn(GEMINI)[0], "done")
        args, options = self.chrome
        self.assertIn("--user-data-dir=" + self.gemini.CHROME_PROFILE, args)
        self.assertNotIn("PAIHUO_TEST_TOKEN", options["env"])
        self.assertIs(options["start_new_session"], True)

    def test_chrome_is_opened_only_if_launch_was_used(self):
        """Nobody is signed in to a new profile, and there is the everyday Chrome."""
        os.rmdir(self.gemini.CHROME_PROFILE)
        activity, result = self.turn(GEMINI)
        self.assertEqual((activity, self.starts), ("failed", []))
        self.assertIn("gemini_web.py launch", result)

    def test_a_stop_while_chrome_starts(self):
        self.answers = False
        with mock.patch.object(self.gemini.subprocess, "Popen", self.popen):
            sid = self.start(GEMINI)
            self.until(lambda: self.starts)
            began = time.monotonic()
            self.assertEqual(self.post("/stop", sid)[0], 200)
            self.assertEqual(self.ends(sid)[:2], ("done", "FAIL stopped"))
            self.assertLess(time.monotonic() - began, 5)

    def test_the_reason_tells_the_cases_apart(self):
        self.answers = False
        for bridge in (self.grok, self.gemini, self.doubao):
            name = "launch_profile_chrome" if bridge is self.gemini else "launch"
            short = functools.partial(getattr(bridge, name), timeout=0.1)
            setattr(bridge, name, short)
        for target in ALL_BRIDGES:
            activity, result = self.turn(target)
            self.assertEqual((activity, len(self.starts)), ("failed", 1), target)
            self.assertRegex(result, "started but debug port .* never opened")
            del self.starts[:]
        self.grok._pgrep_running = lambda: True
        self.doubao._running_copies = lambda: ["/x/DoubaoWork.app/Contents/MacOS/DoubaoWork"]
        for target in (GROK, DOUBAO):
            self.assertRegex(self.turn(target)[1], "without debug port .* Quit it")
        self.assertEqual(self.starts, [])
        self.grok.APP_PATH = self.doubao.APP_PATH = self.gemini.CHROME_BIN = "/nonexistent"
        with mock.patch.dict(os.environ):
            del os.environ["GEMINI_CDP_PORT"]
            for target in ALL_BRIDGES:
                status, payload = self.call("POST", "/start", {"target": target, "text": "x"})
                self.assertEqual(status, 400)
                self.assertIn("not found: /nonexistent", payload["error"])


class AvailabilityTest(PageCase):
    def listed(self):
        """The bridges in /targets; /health has to agree."""
        ids = [row["id"] for row in self.rows("/targets")[1]["targets"]]
        counts = self.call("GET", "/health")[1]["targets"]
        self.assertEqual(counts["grokbot"], int(GROK in ids))
        self.assertEqual(counts["gemini"], int(GEMINI in ids))
        self.assertEqual(counts["doubao"], int(DOUBAO in ids))
        return [target for target in BOTH if target in ids]

    def refused(self, target):
        before = self.mod.load_registry()["sessions"]
        body = {"target": target, "text": "x"}
        status, payload = self.call("POST", "/start", body)
        self.assertEqual(status, 400, payload)
        self.assertEqual(self.mod.load_registry()["sessions"], before)
        return payload["error"]

    def test_only_programs_that_are_there_are_listed(self):
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        del os.environ["GEMINI_CDP_PORT"]
        self.gemini.CHROME_BIN = "/nonexistent/chrome"
        self.assertEqual(self.listed(), [GROK])
        self.assertIn("/nonexistent/chrome", self.refused(GEMINI))
        for name, value in (
            ("GEMINI_CDP_PORT", str(self.stub.port)),
            ("GEMINI_CDP_WS_URL", self.stub.ws()),
        ):
            with mock.patch.dict(os.environ, {name: value}):
                self.assertEqual(self.listed(), [GROK, GEMINI], name)
                self.assertEqual(self.ends(self.start(GEMINI))[0], "done", name)
        self.gemini.CHROME_BIN = self.dir
        self.assertEqual(self.listed(), [GROK, GEMINI])
        self.grok.APP_PATH = "/nonexistent/app"
        self.assertEqual(self.listed(), [GEMINI])
        self.assertIn("/nonexistent/app", self.refused(GROK))

    def load(self, **env):
        """Load paihuo again; returns what it writes to stderr."""
        err = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stderr(err):
            self.mod = load_module(self.dir)
        return err.getvalue()

    def test_a_bridge_that_does_not_load_switches_off_only_itself(self):
        for value in ("abc", " ", "0", "65536", "127.0.0.1:9333", "-1"):
            said = self.load(GROKBOT_CDP_PORT=value)
            self.assertEqual(said.count("\n"), 1, said)
            self.assertIn("GROKBOT_CDP_PORT", said)
            self.assertIsNone(self.mod.grokbot_desktop)
            self.assertIsNotNone(self.mod.gemini_web)
        self.assertIn("GEMINI_CDP_PORT", self.load(GEMINI_CDP_PORT="abc"))
        self.assertIsNone(self.mod.gemini_web)
        self.assertIsNotNone(self.mod.doubao_desktop)
        for value in ("abc", " ", "0", "65536", "127.0.0.1:9334", "-1"):
            said = self.load(DOUBAO_CDP_PORT=value)
            self.assertEqual(said.count("\n"), 1, said)
            self.assertIn("DOUBAO_CDP_PORT", said)
            self.assertIsNone(self.mod.doubao_desktop)
            self.assertIsNotNone(self.mod.gemini_web)
        for broken in ("import no_such_module\n", "def broken(:\n"):
            with open(os.path.join(self.dir, "gemini_web.py"), "w") as fh:
                fh.write(broken)
            said = self.load()
            self.assertEqual(said.count("\n"), 1, said)
            self.assertIn("gemini_web", said)
            self.assertIsNotNone(self.mod.grokbot_desktop)
            self.assertEqual(self.mod.gemini_target_rows(), [])

    def test_the_general_name_of_a_chrome_port_is_not_read(self):
        with mock.patch.dict(os.environ):
            del os.environ["GEMINI_CDP_PORT"]
            self.assertEqual(self.load(CHROME_CDP_PORT="127.0.0.1:9222"), "")
        self.assertEqual(self.mod.gemini_web.CDP_PORT, 9222)


class SessionTest(PageCase):
    def test_an_archived_session_takes_no_message(self):
        for target in BOTH:
            sid = self.start(target)
            self.ends(sid)
            self.assertEqual(self.post("/archive", sid)[0], 200)
            kind = target.partition(":")[0]
            expired = {"error": kind + " session expired"}
            self.assertEqual(self.send(sid, status=410), expired)
            self.assertNotEqual(self.show(sid)["markdown"], "")
            self.assertEqual(len(self.stub.happened("SEND")), 1 + BOTH.index(target))

    def test_a_message_and_the_archive_at_the_same_moment(self):
        """The message is refused, or its turn is ended with the session."""
        for target in BOTH:
            stub = self.new_stub()
            sid = self.start(target)
            self.ends(sid)
            stub.answer_sec = None
            real = self.mod.update_registry_session

            def after_a_send(*args):
                self.mod.update_registry_session = real
                self.send(sid)
                self.until_sent(2)
                return real(*args)

            self.mod.update_registry_session = after_a_send
            self.assertEqual(self.post("/archive", sid)[0], 200)
            self.assertEqual(self.ends(sid)[:2], ("done", "FAIL stopped"))
            self.assertEqual(len(stub.happened("STOP")), 1)
            self.assertTrue(self.mod.registry_session(sid)["archived"])

    def age(self, sid):
        """Make the session ten days old."""
        when = time.time() - 10 * 86400
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))
        self.mod.update_registry_session(sid, {"at": at})
        os.utime(self.mod.acp_log_path(sid), (when, when))

    def test_a_message_and_the_cleanup_at_the_same_moment(self):
        """Either the message is sent and nothing is removed, or it is refused."""
        for target in BOTH:
            for name, status in (
                ("last_activity", 200),  # The cleanup has not decided yet.
                ("remove_logs", 404),
                ("forget_sessions", 404),
            ):
                stub, real, replies = self.new_stub(), getattr(self.mod, name), []
                sid = self.start(target)
                self.ends(sid)
                self.age(sid)

                def after_a_send(*args):
                    setattr(self.mod, name, real)
                    replies.append(self.post("/send", sid, text="go on"))
                    return real(*args)

                setattr(self.mod, name, after_a_send)
                self.mod.remove_old_sessions(3)
                self.assertEqual([reply[0] for reply in replies], [status], name)
                if status == 200:
                    self.assertEqual(self.ends(sid)[0], "done")
                    self.mod.forget_sessions([sid])
                else:
                    self.assertEqual(replies[0][1], {"error": "sid not found"})
                    self.assertEqual(self.mod.load_registry()["sessions"], {})
                    self.assertFalse(os.path.exists(self.mod.acp_log_path(sid)))
                sent = 2 if status == 200 else 1
                self.assertEqual(len(stub.happened("SEND")), sent, name)


class ProcessTest(unittest.TestCase):
    """Runs the real main() in a child process, in which nothing is replaced."""

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        write_state_dir(self.dir)
        self.stub = StubDevTools()
        self.addCleanup(self.stub.close)
        self.stub.add_grok_bot()
        self.stub.add_doubao()
        self.stub.answer_sec = None
        # If a bridge did not find its port, it would run these.
        tools = os.path.join(self.dir, "tools")
        os.mkdir(tools)
        for name in ("open", "pgrep", "osascript"):
            with open(os.path.join(tools, name), "w") as fh:
                fh.write('#!/bin/sh\necho "$0 $@" >> "%s/started"\nexit 1\n' % self.dir)
            os.chmod(os.path.join(tools, name), 0o755)
        self.port = free_port()
        self.env = dict(
            os.environ,
            HOME=self.dir,
            PATH=tools + os.pathsep + os.environ["PATH"],
            PAIHUO_PORT=str(self.port),
            GROKBOT_APP=self.dir,
            GROKBOT_CDP_PORT=str(self.stub.port),
            GEMINI_CDP_PORT=str(self.stub.port),
            DOUBAO_APP=self.dir,
            DOUBAO_CDP_PORT=str(self.stub.port),
        )

    def boot(self):
        proc = subprocess.Popen(
            [sys.executable, os.path.join(self.dir, "paihuo.py")],
            cwd=self.dir,
            env=self.env,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                http_json(self.port, "GET", "/health")
                break
            except OSError:
                time.sleep(0.05)
        with open(os.path.join(self.dir, "api-key.txt")) as fh:
            self.key = fh.read().strip()
        return proc

    def call(self, method, path, body=None):
        status, payload = http_json(self.port, method, path, body, self.key)
        self.assertEqual(status, 200, payload)
        return payload

    def test_a_turn_that_paihuo_does_not_see_to_its_end(self):
        proc = self.boot()
        for sig, reason, stops in (
            (signal.SIGKILL, "FAIL paihuo restarted", 0),
            (signal.SIGTERM, "FAIL paihuo stopped", 3),
        ):
            before = len(self.stub.happened("SEND"))
            sids = [
                self.call("POST", "/start", {"target": target, "text": "x"})["sid"]
                for target in ALL_BRIDGES
            ]
            deadline = time.monotonic() + 20
            while len(self.stub.happened("SEND")) < before + 3:
                self.assertLess(time.monotonic(), deadline, self.stub.log)
                time.sleep(0.02)
            proc.send_signal(sig)
            proc.wait(20)
            self.assertEqual(len(self.stub.happened("STOP")), stops)
            proc = self.boot()
            for sid in sids:
                shown = self.call("GET", "/show?extract=result&sid=" + sid)
                self.assertEqual(shown["result"], reason)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "started")))


class DoubaoPageTest(PageCase):
    """doubao:desktop through a real paihuo against tests/stub_cdp.py."""

    def test_happy_path_and_proxy_ignored(self):
        proxies = dict.fromkeys(("http_proxy", "HTTP_PROXY"), "http://127.0.0.1:1")
        with mock.patch.dict(os.environ, proxies):
            os.environ.pop("no_proxy", None)
            os.environ.pop("NO_PROXY", None)
            with mock.patch("urllib.request._opener", None):
                sid = self.start(DOUBAO, text="line 1\nline 2")
                self.assertEqual(self.ends(sid)[:2], ("done", "ok %d" % self.stub.count))
        self.assertEqual(self.stub.happened("SEND"), [("SEND", "line 1\nline 2")])
        self.assertEqual(self.send(sid, status=400), {"error": "doubao session cannot send"})

    def test_safety_guards_stop_and_fail(self):
        for settings, expected_part in (
            ({"doubao_acts": ["运行代码"], "answer_sec": None}, "运行代码"),
            ({"doubao_runtime": "local", "answer_sec": None}, "local"),
            ({"doubao_mode": "本地电脑", "doubao_runtime": "", "answer_sec": 0.1}, "本地电脑"),
            ({"doubao_acts": [], "doubao_runtime": "cloud", "doubao_cloud_ok": False}, "cloud mode switch failed"),
            ({"doubao_signed_in": False}, "not signed in"),
            ({"doubao_quota_spent": "本月额度已用完，下个月恢复为你服务。\n升级正式订阅"}, "quota exhausted"),
        ):
            with self.subTest(settings=settings):
                stub = self.new_stub(**settings)
                sid = self.start(DOUBAO)
                activity, result, _text = self.ends(sid)
                self.assertEqual(activity, "failed")
                self.assertIn(expected_part, result)
                if settings.get("doubao_acts") or settings.get("doubao_runtime") == "local":
                    self.assertEqual(len(stub.happened("STOP")), 1)
                if settings.get("doubao_cloud_ok") is False or settings.get("doubao_signed_in") is False:
                    self.assertEqual(stub.happened("SEND"), [])

    def test_stop_while_loading_sends_nothing(self):
        stub = self.new_stub(load_sec=3)
        sid = self.start(DOUBAO)
        began = time.monotonic()
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))
        self.assertLess(time.monotonic() - began, 2.5)
        time.sleep(3.5)
        self.assertEqual(stub.happened("SEND"), [])

    def test_stop_timeout_faults_and_lost_prompt(self):
        self.doubao.SEND_CHECK_SEC = 0.5
        stub = self.new_stub(sends=False)
        self.assertEqual(
            self.ends(self.start(DOUBAO)),
            ("failed", "FAIL the prompt did not show up in Doubao Work", ""),
        )
        self.assertEqual(stub.happened("SEND"), [])

        stub = self.new_stub(types=False)
        self.assertEqual(
            self.ends(self.start(DOUBAO)),
            ("failed", "FAIL the prompt could not be typed into the editor", ""),
        )

        stub = self.new_stub(answer_sec=None)
        sid = self.start(DOUBAO)
        self.until_sent()
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.ends(sid)[:2], ("done", "FAIL stopped"))
        self.assertEqual(len(stub.happened("STOP")), 1)

        self.mod.DOUBAO_TURN_HARD_SEC = 1
        stub = self.new_stub(answer_sec=None)
        sid = self.start(DOUBAO)
        self.assertEqual(self.ends(sid)[:2], ("failed", "FAIL timeout after 1s"))
        self.assertEqual(len(stub.happened("STOP")), 1)

        self.mod.DOUBAO_TURN_HARD_SEC = 20
        stub = self.new_stub(answer_sec=0.5)
        stub.faults = [Dropped(), PageError("Promise was collected"), Dropped()]
        self.assertEqual(self.ends(self.start(DOUBAO))[0], "done")
        self.assertEqual(stub.faults, [])

        stub = self.new_stub(answer_sec=None)
        sid = self.start(DOUBAO)
        self.until_sent()
        stub.faults = [PageError("the page is broken")] * 1000
        self.assertEqual(self.ends(sid), ("failed", "FAIL the page is broken", ""))
        self.assertEqual(len(stub.happened("STOP")), 1)

    def test_frozen_page_does_not_hold_up_stop_or_shutdown(self):
        self.mod.BRIDGE_STOP_WAIT_SEC = 0.5
        self.doubao.STOP_TRY_SEC = 1
        for shutdown in (False, True):
            stub = self.new_stub(answer_sec=None)
            sid = self.start(DOUBAO)
            self.until_sent()
            stub.frozen = True
            began = time.monotonic()
            if shutdown:
                self.mod.stop_all("paihuo stopped")
                self.mod.STOPPING.clear()
            else:
                self.assertEqual(self.post("/stop", sid)[0], 200)
            self.assertLess(time.monotonic() - began, 5)
            reason = "FAIL paihuo stopped" if shutdown else "FAIL stopped"
            self.assertEqual(self.ends(sid)[1], reason)

    def test_missing_app_not_listed(self):
        self.doubao.APP_PATH = "/nonexistent/doubao"
        ids = [row["id"] for row in self.rows("/targets")[1]["targets"]]
        self.assertNotIn(DOUBAO, ids)
        self.assertEqual(self.call("GET", "/health")[1]["targets"]["doubao"], 0)
        status, payload = self.call("POST", "/start", {"target": DOUBAO, "text": "x"})
        self.assertEqual(status, 400)
        self.assertIn("/nonexistent/doubao", payload["error"])


class GeminiEnhancementsAndLifecycleTest(PageCase):
    def test_mode_and_effort_selection_and_negative_guards(self):
        stub = self.new_stub()
        targets = {row["id"]: row for row in self.rows("/targets")[1]["targets"]}
        self.assertIn("models", targets[GEMINI])
        self.assertIn("efforts", targets[GEMINI])

        status, payload = self.call(
            "POST",
            "/start",
            {"target": GEMINI, "text": "calc", "model": "helium", "effort": "medium"},
        )
        self.assertEqual(status, 200, payload)
        self.assertNotIn("ignored", payload)
        sid = payload["sid"]
        self.assertEqual(self.ends(sid)[0], "done")
        tab = stub.pages["tab1"]
        self.assertEqual((tab.mode, tab.effort), ("Helium", "Medium"))

        # Switch on /send
        status, _p = self.call(
            "POST",
            "/send",
            {"sid": sid, "text": "again", "model": "neon", "effort": "low"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.ends(sid)[0], "done")
        self.assertEqual((tab.mode, tab.effort), ("Neon", "Low"))

        # Locked model fails and closes its throwaway tab
        status, payload = self.call(
            "POST",
            "/start",
            {"target": GEMINI, "text": "hi", "model": "carbon"},
        )
        self.assertEqual(status, 200)
        activity, result, _md = self.ends(payload["sid"])
        self.assertEqual(activity, "failed")
        self.assertIn("locked", result.lower())
        self.assertTrue(stub.happened("CLOSE"))

        # Auto + effort fails and closes its throwaway tab
        before_closes = len(stub.happened("CLOSE"))
        status, payload = self.call(
            "POST",
            "/start",
            {"target": GEMINI, "text": "hi", "model": "auto", "effort": "high"},
        )
        self.assertEqual(status, 200)
        activity, result, _md = self.ends(payload["sid"])
        self.assertEqual(activity, "failed")
        self.assertIn("not available", result.lower())
        self.assertGreater(len(stub.happened("CLOSE")), before_closes)

    def test_image_prompt_omits_report_suffix_and_text_keeps_it(self):
        stub = self.new_stub()
        sid_img = self.start(GEMINI, text="请画一张极简风格的白色背景咖啡杯图标", report=True)
        self.assertEqual(self.ends(sid_img)[0], "done")
        sent_img = stub.happened("SEND")[-1][1]
        self.assertNotIn("RESULT:", sent_img)

        sid_txt = self.start(GEMINI, text="请计算 12 乘以 12 等于多少", report=True)
        self.assertEqual(self.ends(sid_txt)[0], "done")
        sent_txt = stub.happened("SEND")[-1][1]
        self.assertIn("RESULT:", sent_txt)

    def test_transient_refusal_retries_once_and_closes_old_tab(self):
        stub = self.new_stub(reply="身为一个语言模型，我没办法提供这方面的帮助。")
        orig_next = stub.next_answer
        count = {"n": 0}

        def next_ans():
            count["n"] += 1
            if count["n"] == 1:
                return "身为一个语言模型，我没办法提供这方面的帮助。"
            return "recovered\nRESULT: retry ok"

        stub.next_answer = next_ans
        sid = self.start(GEMINI, text="hello")
        activity, result, _md = self.ends(sid)
        self.assertEqual((activity, result), ("done", "retry ok"))
        self.assertEqual(len(stub.happened("OPEN")), 2)
        self.assertEqual(len(stub.happened("CLOSE")), 1)
        stub.next_answer = orig_next

    def test_managed_tab_lru_archive_and_idle_browser_reap(self):
        stub = self.new_stub()
        user_tab = stub.open_tab(OF_THE_USER)
        old_max = self.gemini.MAX_MANAGED_TABS
        old_idle = self.gemini.TAB_IDLE_SEC
        old_browser_idle = self.gemini.IDLE_CLOSE_BROWSER_SEC
        self.addCleanup(
            lambda: (
                setattr(self.gemini, "MAX_MANAGED_TABS", old_max),
                setattr(self.gemini, "TAB_IDLE_SEC", old_idle),
                setattr(self.gemini, "IDLE_CLOSE_BROWSER_SEC", old_browser_idle),
            )
        )
        self.gemini.MAX_MANAGED_TABS = 2
        self.gemini.TAB_IDLE_SEC = 0
        self.gemini.IDLE_CLOSE_BROWSER_SEC = 10

        sids = []
        for i in range(3):
            sid = self.start(GEMINI, text="msg %d" % i)
            self.assertEqual(self.ends(sid)[0], "done")
            sids.append(sid)

        # User tab stays untouched; oldest managed tab was evicted by LRU cap=2
        self.assertIn(user_tab.id, stub.pages)
        self.assertEqual(len(self.gemini._MANAGED_TABS), 2)
        self.assertTrue(stub.happened("CLOSE"))

        # Archiving a session whose tab was moved away by user leaves it open
        moved_entry = self.mod.registry_session(sids[1])
        moved_tab = stub.pages.get(moved_entry["target_id"])
        if moved_tab is not None:
            moved_tab.url = "https://mail.example/inbox"
            self.assertEqual(self.post("/archive", sids[1])[0], 200)
            self.assertIn(moved_tab.id, stub.pages)

        # Archiving a session still on its conversation closes its managed tab
        last_entry = self.mod.registry_session(sids[2])
        last_tid = last_entry["target_id"]
        self.assertIn(last_tid, stub.pages)
        self.assertEqual(self.post("/archive", sids[2])[0], 200)
        self.assertNotIn(last_tid, stub.pages)

        # Idle browser close refuses active_port/everyday Chrome
        self.gemini._LAST_ACTIVITY = time.monotonic() - 20
        self.gemini._OWN_CHROME_LAUNCHED = False
        with mock.patch.object(
            self.gemini,
            "cdp_status",
            return_value={"ok": True, "mode": "active_port", "port": stub.port, "ws_url": stub.ws()},
        ):
            res_everyday = self.gemini.reap_idle(port=stub.port, busy=False)
        self.assertFalse(res_everyday["closed_browser"])
        self.assertEqual(stub.happened("BROWSER_CLOSE"), [])

        # Idle browser close succeeds for own-profile HTTP Chrome when idle
        self.gemini._OWN_CHROME_LAUNCHED = True
        self.gemini._LAST_ACTIVITY = time.monotonic() - 20
        res_own = self.gemini.reap_idle(port=stub.port, busy=False)
        self.assertTrue(res_own["closed_browser"])
        self.assertEqual(len(stub.happened("BROWSER_CLOSE")), 1)


if __name__ == "__main__":
    unittest.main()
