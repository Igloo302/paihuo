"""gemini:web through a real paihuo, against tests/stub_cdp.py."""

import contextlib
import functools
import io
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

GEMINI = "gemini:web"
OF_THE_USER = GEMINI_START + "/of-the-user"


class PageCase(ServerCase):
    """The bridge finds the stub where Chrome would be."""

    def setUp(self):
        super().setUp()
        self.gemini = self.mod.gemini_web
        self.gemini.SETTLE_SEC = 0.2
        self.gemini.POLL_SEC = 0.05
        self.gemini.HISTORY_SETTLE_SEC = 0.5
        self.gemini.READY_SETTLE_SEC = 0.0
        self.gemini.PASTE_SETTLE_SEC = 0.0
        self.gemini.IMG_DL_BTN_GRACE_SEC = 0.0
        self.gemini.TRANSIENT_RETRY_DELAY_SEC = 0.0
        for bridge in (self.gemini,):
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
        self.gemini.CDP_PORT = stub.port
        for name, value in settings.items():
            self.assertTrue(hasattr(stub, name), name)
            setattr(stub, name, value)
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
        stub = self.stub
        sid = self.start(GEMINI, text='say "hi"\nin two lines')
        self.assertEqual(self.ends(sid)[:2], ("done", "ok %d" % stub.count))
        self.send(sid, "and again")
        text = "answer %d\nRESULT: ok %d" % (stub.count + 1, stub.count + 1)
        self.assertEqual(self.ends(sid), ("done", text[-4:], text))
        sent = [("SEND", 'say "hi"\nin two lines'), ("SEND", "and again")]
        self.assertEqual(stub.happened("SEND", "STOP", "DELETE"), sent)
        places = {where for kind, where, _text in stub.log if kind == "SEND"}
        self.assertEqual(places, {"tab1"})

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
                self.assertEqual(self.ends(self.start(GEMINI))[0], "done")


class StopTest(PageCase):
    def test_nothing_is_sent_after_a_stop_while_the_page_loads(self):
        stubs = []
        for route in ("/stop", "/archive"):
            with self.subTest(route=route):
                stub = self.new_stub(load_sec=3)
                sid = self.start(GEMINI)
                began = time.monotonic()
                self.until(lambda: "tab1" in stub.pages)
                self.assertEqual(self.post(route, sid)[0], 200)
                self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))
                self.assertLess(time.monotonic() - began, 2.5)
                stubs.append(stub)
        time.sleep(3.6)
        for stub in stubs:
            self.assertEqual(stub.happened("SEND", "TYPE"), [])

    def test_a_stop_before_the_answer_shows_that_it_can_be_stopped(self):
        self.gemini.STOP_AGAIN_SEC = 0.3  # As for a user: seven tries take longer than that.
        stub = self.new_stub(busy_after_sec=0.8, answer_sec=None)
        sid = self.start(GEMINI)
        self.until_sent()
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.ends(sid)[:2], ("done", "FAIL stopped"))
        self.assertEqual(len(stub.happened("STOP")), 1)

    def test_a_page_that_hangs_holds_up_neither_stop_nor_the_shutdown(self):
        self.mod.BRIDGE_STOP_WAIT_SEC = 1
        self.gemini.STOP_TRY_SEC = 2
        for shutdown in (False, True):
            stub = self.new_stub(answer_sec=None)
            sid = self.start(GEMINI)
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

    def test_the_time_limit_stops_the_answer(self):
        self.mod.GEMINI_TURN_HARD_SEC = 1
        stub = self.new_stub(answer_sec=None)
        sid = self.start(GEMINI)
        self.assertEqual(self.ends(sid)[:2], ("failed", "FAIL timeout after 1s"))
        self.assertEqual(len(stub.happened("STOP")), 1)

    def test_a_few_failed_polls_do_not_end_the_turn(self):
        for fault in (Dropped(), PageError("Promise was collected")):
            stub = self.new_stub(answer_sec=0.5)
            # The first poll counts the answers before the prompt.
            stub.faults = [None] * 3 + [fault] * 3
            self.assertEqual(self.ends(self.start(GEMINI))[0], "done")
            self.assertEqual(stub.faults, [])
            self.assertEqual(len(stub.happened("SEND")), 1)

    def test_too_many_failed_polls_stop_the_answer(self):
        stub = self.new_stub(answer_sec=None)
        sid = self.start(GEMINI)
        self.until_sent()
        stub.faults = [PageError("the page is broken")] * 1000
        self.assertEqual(self.ends(sid), ("failed", "FAIL the page is broken", ""))
        self.assertEqual(len(stub.happened("STOP")), 1)


class NotSentTest(PageCase):
    def test_a_lost_prompt_fails_soon(self):
        self.gemini.SEND_CHECK_SEC = 0.5
        self.mod.GEMINI_TURN_HARD_SEC = 20
        for fault, reason in (
            ("sends", "FAIL the prompt was not sent: it is still in the editor"),
            ("types", "FAIL the prompt could not be typed into the editor"),
        ):
            stub = self.new_stub(**{fault: False})
            ended = self.ends(self.start(GEMINI))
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
    """Chrome is there but not open: paihuo opens it, and that is no fault."""

    def setUp(self):
        super().setUp()
        self.gemini.CHROME_BIN = sys.executable
        self.gemini.CHROME_PROFILE = os.path.join(self.dir, "chrome-profile")
        os.mkdir(self.gemini.CHROME_PROFILE)  # `gemini_web.py launch` was used before.
        self.gemini.CDP_PORT = free_port()
        self.starts = []

    def popen(self, args, **options):
        """What a start of Chrome does. Without a stub nothing answers."""
        self.starts.append((args, options))
        if self.answers:
            self.addCleanup(StubDevTools(self.gemini.CDP_PORT).close)

    def turn(self):
        with mock.patch.object(self.gemini.subprocess, "Popen", self.popen):
            return self.ends(self.start(GEMINI))[:2]

    def test_a_closed_chrome_is_listed_and_opened_for_a_task(self):
        self.answers = True
        self.assertEqual(self.call("GET", "/health")[1]["targets"]["gemini"], 1)
        ids = [row["id"] for row in self.rows("/targets")[1]["targets"]]
        self.assertIn(GEMINI, ids)
        self.assertEqual(self.starts, [])
        for _again in range(2):
            self.assertEqual(self.turn()[0], "done")
            self.assertEqual(len(self.starts), 1)  # The second time it is open.

    def test_chrome_gets_no_token_and_outlives_paihuo(self):
        self.answers = True
        self.mod.TOKEN_ENV_NAMES.add("PAIHUO_TEST_TOKEN")
        with mock.patch.dict(os.environ, PAIHUO_TEST_TOKEN="secret"):
            self.assertEqual(self.turn()[0], "done")
        [(args, options)] = self.starts
        self.assertIn("--user-data-dir=" + self.gemini.CHROME_PROFILE, args)
        self.assertNotIn("PAIHUO_TEST_TOKEN", options["env"])
        self.assertIs(options["start_new_session"], True)

    def test_chrome_is_opened_only_if_launch_was_used(self):
        """Nobody is signed in to a new profile, and there is the everyday Chrome."""
        os.rmdir(self.gemini.CHROME_PROFILE)
        activity, result = self.turn()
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
        launch = self.gemini.launch_profile_chrome
        self.gemini.launch_profile_chrome = functools.partial(launch, timeout=0.1)
        activity, result = self.turn()
        self.assertEqual((activity, len(self.starts)), ("failed", 1))
        self.assertRegex(result, "started but debug port .* never opened")
        self.gemini.CHROME_BIN = "/nonexistent"
        with mock.patch.dict(os.environ):
            del os.environ["GEMINI_CDP_PORT"]
            body = {"target": GEMINI, "text": "x"}
            status, payload = self.call("POST", "/start", body)
        self.assertEqual(status, 400)
        self.assertIn("not found: /nonexistent", payload["error"])


class AvailabilityTest(PageCase):
    def listed(self):
        """Whether it is in /targets; /health has to agree."""
        ids = [row["id"] for row in self.rows("/targets")[1]["targets"]]
        counts = self.call("GET", "/health")[1]["targets"]
        self.assertEqual(counts["gemini"], int(GEMINI in ids))
        return GEMINI in ids

    def refused(self):
        before = self.mod.load_registry()["sessions"]
        body = {"target": GEMINI, "text": "x"}
        status, payload = self.call("POST", "/start", body)
        self.assertEqual(status, 400, payload)
        self.assertEqual(self.mod.load_registry()["sessions"], before)
        return payload["error"]

    def test_it_is_listed_only_if_there_is_a_chrome(self):
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        del os.environ["GEMINI_CDP_PORT"]
        self.gemini.CHROME_BIN = "/nonexistent/chrome"
        self.assertFalse(self.listed())
        self.assertIn("/nonexistent/chrome", self.refused())
        for name, value in (
            ("GEMINI_CDP_PORT", str(self.stub.port)),
            ("GEMINI_CDP_WS_URL", self.stub.ws()),
        ):
            with mock.patch.dict(os.environ, {name: value}):
                self.assertTrue(self.listed(), name)
                self.assertEqual(self.ends(self.start(GEMINI))[0], "done", name)
        self.gemini.CHROME_BIN = self.dir
        self.assertTrue(self.listed())

    def load(self, **env):
        """Load paihuo again; returns what it writes to stderr."""
        err = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stderr(err):
            self.mod = load_module(self.dir)
        return err.getvalue()

    def test_a_bridge_that_does_not_load_switches_off_only_itself(self):
        for value in ("abc", " ", "0", "65536", "127.0.0.1:9222", "-1"):
            said = self.load(GEMINI_CDP_PORT=value)
            self.assertEqual(said.count("\n"), 1, said)
            self.assertIn("GEMINI_CDP_PORT", said)
            self.assertIsNone(self.mod.gemini_web)
            self.assertEqual(self.mod.health_payload()["status"], "ok")
        for broken in ("import no_such_module\n", "def broken(:\n"):
            with open(os.path.join(self.dir, "gemini_web.py"), "w") as fh:
                fh.write(broken)
            said = self.load()
            self.assertEqual(said.count("\n"), 1, said)
            self.assertIn("gemini_web", said)
            self.assertEqual(self.mod.gemini_target_rows(), [])

    def test_the_general_name_of_a_chrome_port_is_not_read(self):
        with mock.patch.dict(os.environ):
            del os.environ["GEMINI_CDP_PORT"]
            self.assertEqual(self.load(CHROME_CDP_PORT="127.0.0.1:9222"), "")
        self.assertEqual(self.mod.gemini_web.CDP_PORT, 9222)


class SessionTest(PageCase):
    def test_an_archived_session_takes_no_message(self):
        sid = self.start(GEMINI)
        self.ends(sid)
        self.assertEqual(self.post("/archive", sid)[0], 200)
        expired = {"error": "gemini session expired"}
        self.assertEqual(self.send(sid, status=410), expired)
        self.assertNotEqual(self.show(sid)["markdown"], "")
        self.assertEqual(len(self.stub.happened("SEND")), 1)

    def test_a_message_and_the_archive_at_the_same_moment(self):
        """The message is refused, or its turn is ended with the session."""
        stub = self.new_stub()
        sid = self.start(GEMINI)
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
        for name, status in (
            ("last_activity", 200),  # The cleanup has not decided yet.
            ("remove_logs", 404),
            ("forget_sessions", 404),
        ):
            stub, real, replies = self.new_stub(), getattr(self.mod, name), []
            sid = self.start(GEMINI)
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
        self.stub.answer_sec = None
        # If the bridge did not find its port, it would run these.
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
            GEMINI_CDP_PORT=str(self.stub.port),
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
            (signal.SIGTERM, "FAIL paihuo stopped", 1),
        ):
            before = len(self.stub.happened("SEND"))
            sid = self.call("POST", "/start", {"target": GEMINI, "text": "x"})["sid"]
            deadline = time.monotonic() + 20
            while len(self.stub.happened("SEND")) == before:
                self.assertLess(time.monotonic(), deadline, self.stub.log)
                time.sleep(0.02)
            proc.send_signal(sig)
            proc.wait(20)
            self.assertEqual(len(self.stub.happened("STOP")), stops)
            proc = self.boot()
            shown = self.call("GET", "/show?extract=result&sid=" + sid)
            self.assertEqual(shown["result"], reason)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "started")))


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
        # Chrome would quit with its last tab: hence the blank one.
        opened = [url for _kind, url in stub.happened("OPEN")]
        self.assertEqual(opened, [GEMINI_START, "about:blank", GEMINI_START])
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
