"""The plugins of experimental/ in a private paihuo, against tests/stub_cdp.py.

They are copied to plugins/ and run by paihuo as on a real computer. The programs
that they would open are never there: see `stand_ins`.
"""

import importlib.util
import os
import shutil
import signal
import sys
import threading
import time
import urllib.request
from unittest import mock

from tests.harness import ROOT, PluginCase
from tests.stub_cdp import Dropped, PageError, StubDevTools

FOLDER = os.path.join(ROOT, "experimental")
TARGETS = {"grokbot": "grokbot:desktop", "gemini": "gemini:web", "doubao": "doubao:desktop"}
MODULES = {"grokbot": "grokbot_desktop", "gemini": "gemini_web", "doubao": "doubao_desktop"}
APPS = {"grokbot": "GROKBOT_APP", "gemini": "GEMINI_CHROME_BIN", "doubao": "DOUBAO_APP"}
# Waits that a test need not sit through. Doubao says itself when it is done.
SHORT = {
    "grokbot": {"POLL_SEC": 0.05, "SETTLE_SEC": 0.2},
    "gemini": {
        "POLL_SEC": 0.05,
        "SETTLE_SEC": 0.2,
        "HISTORY_SETTLE_SEC": 0.5,
        "READY_SETTLE_SEC": 0,
        "PASTE_SETTLE_SEC": 0,
        "IMG_DL_BTN_GRACE_SEC": 0,
        "RETRY_DELAY_SEC": 0,
        "DEVTOOLS_ACTIVE_PORT_PATHS": (),  # Not of the real Chrome.
    },
    "doubao": {"POLL_SEC": 0.05},
}
FAILED = "acp start failed"


def load_page(name):
    """The page module of a plugin, without the plugin around it."""
    path = os.path.join(FOLDER, name, MODULES[name] + ".py")
    spec = importlib.util.spec_from_file_location(MODULES[name], path)
    page = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(page)
    if name == "gemini":
        page.DEVTOOLS_ACTIVE_PORT_PATHS = ()  # Not of the real Chrome.
    return page


class ExperimentalCase(PluginCase):
    """One of the plugins, installed and enabled. `name` says which one."""

    name = ""
    first = 1  # The number of the first answer: the stub counts the tabs, too.

    def setUp(self):
        super().setUp()
        self.target = TARGETS[self.name]
        self.mod.ACP_CANCEL_WAIT_SEC = 3  # As in paihuo: the page has to make do.
        env = mock.patch.dict(
            os.environ,
            PATH=self.stand_ins() + os.pathsep + os.environ["PATH"],
            **dict.fromkeys(APPS.values(), self.dir),  # It exists, and is no program.
        )
        env.start()
        self.addCleanup(env.stop)
        self.copy()
        self.enable(self.name)
        self.new_stub()

    def stand_ins(self):
        """A folder of programs that note that they were called, and do no more."""
        tools = os.path.join(self.dir, "tools")
        os.mkdir(tools)
        note = 'echo "$0 $*" >> "%s"\n' % os.path.join(self.dir, "opened.txt")
        for tool, code in (
            ("open", note),
            ("osascript", note),
            ("pgrep", "exit 1\n"),  # Grok Bot is not open.
            ("ps", ""),
            ("python3", 'exec "%s" "$@"\n' % sys.executable),
        ):
            self.program(os.path.join(tools, tool), code)
        return tools

    @staticmethod
    def program(path, code):
        with open(path, "w") as fh:
            fh.write("#!/bin/sh\n" + code)
        os.chmod(path, 0o755)

    def opened(self):
        """How the app was opened, one line for each time."""
        path = os.path.join(self.dir, "opened.txt")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return fh.read().splitlines()

    def copy(self, **waits):
        """Install the plugin again, as its README says, with short waits."""
        folder = os.path.join(self.dir, "plugins", self.name)
        shutil.rmtree(folder, True)
        shutil.copytree(os.path.join(FOLDER, self.name), folder)
        self.page_path = os.path.join(folder, MODULES[self.name] + ".py")
        with open(self.page_path, encoding="utf-8") as fh:
            text = fh.read()
        for wait, sec in dict(SHORT[self.name], **waits).items():
            self.assertIn("\n%s = " % wait, text)
            text += "\n%s = %r\n" % (wait, sec)
        with open(self.page_path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def new_stub(self, **settings):
        """Another window in place of the last one."""
        stub = self.stub = StubDevTools()
        self.addCleanup(stub.close)
        for name, value in settings.items():
            self.assertTrue(hasattr(stub, name), name)
            setattr(stub, name, value)
        stub.add_grok_bot()
        stub.add_doubao()
        self.use_port(stub.port)
        return stub

    @staticmethod
    def use_port(port):
        for name in TARGETS:
            os.environ[name.upper() + "_CDP_PORT"] = str(port)

    def remove_app(self):
        self.use_port(1)
        os.environ[APPS[self.name]] = "/nonexistent/app"
        del os.environ["GEMINI_CDP_PORT"]  # Whoever sets it has a browser there.

    def until_sent(self, count=1):
        self.until(lambda: len(self.stub.happened("SEND")) >= count, 15)

    def post(self, route, sid, **fields):
        return self.call("POST", route, dict({"sid": sid}, **fields))

    def ends(self, sid):
        """(activity, result, text) once the turn is over."""
        activity = self.wait(sid, 25)
        return activity, self.result(sid)["result"], self.show(sid)["markdown"]

    def refused(self, target=None, **extra):
        """The reason of a /start that fails with 502 and leaves nothing behind."""
        status, payload = self.try_start(target or self.target, **extra)
        self.assertEqual((status, payload["error"]), (502, FAILED), payload)
        self.assertEqual(self.mod.load_registry()["sessions"], {})
        self.assertEqual(self.mod.ACP_LIVE, {})
        answer = self.rows("/targets")[0]
        self.assertEqual(answer["plugins"], {self.name: "ok"})
        self.assertNotIn("experimental", answer)
        self.assertIn(self.target, self.ids())
        return payload["stderr"]


class PageTests(object):
    """What every plugin has to do. The test cases of each inherit it.

    `done` of the case is the activity after a turn.
    """

    def test_a_task_and_its_answer(self):
        sid = self.start(self.target, text='say "hi"\nin two lines')
        self.assertRegex(sid, "^acp-")
        activity, result, shown = self.ends(sid)
        self.assertEqual((activity, result), (self.done, "ok %d" % self.first))
        self.assertEqual(shown.strip(), "answer %d\nRESULT: ok %d" % (self.first, self.first))
        log = self.stub.happened("SEND", "STOP", "DELETE")
        self.assertEqual(log, [("SEND", 'say "hi"\nin two lines')])
        self.assertEqual(self.opened(), [])

    def test_a_stop_reaches_the_page_once(self):
        """Also if the page does not show yet that it can be stopped."""
        for settings in ({}, {"busy_after_sec": 0.8}):
            stub = self.new_stub(answer_sec=None, **settings)
            sid = self.start(self.target)
            self.until_sent()
            self.assertEqual(self.post("/stop", sid)[0], 200)
            self.assertEqual(self.ends(sid)[:2], ("done", "FAIL stopped"))
            self.assertEqual(len(stub.happened("STOP")), 1, settings)
            self.assertEqual(self.mod.ACP_LIVE, {})

    def test_a_conclusion_that_is_cut_off_by_a_stop_does_not_count(self):
        stub = self.new_stub(answer_sec=None, half="so far\nRESULT: the file is")
        sid = self.start(self.target)
        self.until(lambda: sum(page.halves for page in stub.pages.values()) > 1, 15)
        self.assertEqual(self.post("/stop", sid)[0], 200)
        activity, result, text = self.ends(sid)
        self.assertEqual((activity, result), ("done", "FAIL stopped"))
        self.assertIn("so far\nRESULT: the file is", text)

    def test_a_page_that_hangs_holds_up_neither_stop_nor_the_shutdown(self):
        for shutdown in (False, True):
            self.ends_with_a_page_that_hangs(shutdown)

    def test_a_connection_that_hangs_holds_up_neither_stop_nor_the_shutdown(self):
        self.copy(POLL_SEC=1)  # Time to freeze the page before it connects again.
        for shutdown in (False, True):
            self.ends_with_a_page_that_hangs(shutdown, Dropped())

    def ends_with_a_page_that_hangs(self, shutdown, *faults):
        stub = self.new_stub(answer_sec=None)
        sid = self.start(self.target)
        self.until_sent()
        stub.faults = list(faults)
        self.until(lambda: not stub.faults, 15)
        stub.frozen = True
        if faults:
            self.until(lambda: stub.happened("HANGS"), 15)
        began = time.monotonic()
        if shutdown:
            self.mod.stop_all("paihuo stopped")
            self.mod.STOPPING.clear()
        else:
            self.assertEqual(self.post("/stop", sid)[0], 200)
        # 3 seconds after the cancel, and 2 more after a SIGTERM.
        self.assertLess(time.monotonic() - began, 6)
        reason = "FAIL paihuo stopped" if shutdown else "FAIL stopped"
        self.assertEqual(self.ends(sid)[1], reason)

    def test_a_page_that_hangs_for_a_while_is_still_stopped(self):
        stub = self.new_stub(answer_sec=None)
        sid = self.start(self.target)
        self.until_sent()
        stub.frozen = True
        goes_on = threading.Timer(3, setattr, (stub, "frozen", False))
        goes_on.start()
        self.assertEqual(self.post("/stop", sid)[0], 200)
        goes_on.join()
        self.assertEqual(self.ends(sid)[1], "FAIL stopped")
        self.assertEqual(len(stub.happened("STOP")), 1)

    def test_the_end_of_paihuo_stops_the_answer(self):
        stub = self.new_stub(answer_sec=None)
        sid = self.start(self.target)
        self.until_sent()
        self.mod.stop_all("paihuo stopped")
        self.assertEqual(self.ends(sid)[:2], ("failed", "FAIL paihuo stopped"))
        self.assertEqual(len(stub.happened("STOP")), 1)

    def test_a_closed_stdin_stops_the_answer(self):
        """Nobody cancels anything if paihuo is killed."""
        stub = self.new_stub(answer_sec=None)
        sid = self.start(self.target)
        self.until_sent()
        proc = self.mod.ACP_LIVE[sid].proc
        proc.stdin.close()
        proc.wait(10)
        self.assertEqual(len(stub.happened("STOP")), 1)

    def test_a_plugin_that_somebody_ends_has_not_done_its_task(self):
        stub = self.new_stub(answer_sec=None)
        sid = self.start(self.target)
        self.until_sent()
        os.kill(self.mod.ACP_LIVE[sid].proc.pid, signal.SIGTERM)
        result = "FAIL acp error -32000: the plugin was ended"
        self.assertEqual(self.ends(sid), ("failed", result, ""))
        self.assertEqual(len(stub.happened("STOP")), 1)

    def test_what_a_dead_paihuo_has_left_does_not_stop_the_next_task(self):
        stub = self.new_stub(answer_sec=None, busy_after_sec=0.8)
        sid = self.start(self.target)
        self.until_sent()
        # As after a crash: the new paihuo does not know this process.
        left = self.mod.ACP_LIVE.pop(sid).proc
        left.stdin.close()
        self.start(self.target)
        self.until_sent(2)
        left.wait(10)
        log = [kind for kind, _text in stub.happened("SEND", "STOP")]
        self.assertEqual(log, ["SEND", "STOP", "SEND"])

    def test_a_long_answer_is_no_silence(self):
        """The text comes only at the end, and paihuo does not wait for ever."""
        self.mod.ACP_TURN_SILENCE_SEC = 1
        self.new_stub(answer_sec=3)
        ended = self.ends(self.start(self.target))[:2]
        self.assertEqual(ended, (self.done, "ok %d" % self.first))

    def test_the_time_limit_of_the_user_stops_the_answer(self):
        self.enable(self.name, timeout=1)
        stub = self.new_stub(answer_sec=None)
        late = ("failed", "FAIL acp turn hard timeout after 1s")
        self.assertEqual(self.ends(self.start(self.target))[:2], late)
        self.assertEqual(len(stub.happened("STOP")), 1)

    def test_one_task_at_a_time(self):
        self.new_stub(answer_sec=None)
        self.start(self.target)
        busy = 429, {"error": self.name + " concurrency limit"}
        self.assertEqual(self.try_start(self.target), busy)

    def test_a_few_failed_polls_do_not_end_the_turn(self):
        for fault in (Dropped(), PageError("Promise was collected")):
            stub = self.new_stub(answer_sec=0.5)
            stub.faults = [None] * 3 + [fault] * 3
            self.assertEqual(self.ends(self.start(self.target))[0], self.done)
            self.assertEqual(stub.faults, [])
            self.assertEqual(len(stub.happened("SEND")), 1)

    def test_too_many_failed_polls_stop_the_answer(self):
        stub = self.new_stub(answer_sec=None)
        sid = self.start(self.target)
        self.until_sent()
        stub.faults = [PageError("the page is broken")] * 1000
        result = "FAIL acp error -32000: the page is broken"
        self.assertEqual(self.ends(sid), ("failed", result, ""))
        self.assertEqual(len(stub.happened("STOP")), 1)

    def test_a_proxy_is_not_asked_for_this_computer(self):
        """A plugin gets no proxy from paihuo, but its page module also runs alone."""
        proxies = dict.fromkeys(("http_proxy", "HTTP_PROXY"), "http://127.0.0.1:1")
        with mock.patch.dict(os.environ, proxies):
            os.environ.pop("no_proxy", None)
            os.environ.pop("NO_PROXY", None)
            with mock.patch.object(urllib.request, "_opener", None):
                page = load_page(self.name)
                self.assertIsNotNone(page.list_targets())

    def test_a_fault_of_the_plugin_is_a_502_of_its_own_target(self):
        """It is a process of its own, so nothing else notices."""
        for code, words in (
            ("import no_such_module\n", "no_such_module"),
            ("def broken(:\n", "SyntaxError"),
            ("raise SystemExit('no, thank you')\n", "no, thank you"),
            ("import os\nos._exit(3)\n", "exit"),
        ):
            self.copy()
            with open(self.page_path, "w") as fh:
                fh.write(code)
            self.assertIn(words, self.refused(), code)
        self.copy()
        self.assertEqual(self.ends(self.start(self.target))[0], self.done)

    def test_a_bad_port_is_a_502_with_the_name_of_the_variable(self):
        variable = self.name.upper() + "_CDP_PORT"
        for value in ("abc", " ", "0", "65536", "127.0.0.1:9333", "-1"):
            with mock.patch.dict(os.environ, {variable: value}):
                self.assertIn(variable, self.refused(), value)

    def test_an_app_that_is_not_installed(self):
        self.remove_app()
        self.assertIn("not found: /nonexistent/app", self.refused())
